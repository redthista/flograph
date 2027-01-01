"""core/corrections.py: what an update put right, in words.

An entry is only seen when the step's own version was raised with it, and a
saved result only goes out of date for the same reason (flograph issue #156).
"""
from __future__ import annotations

import re

import pandas as pd
import pytest

from flograph.core import (
    Graph, NodeInstance, corrections, parse_spec, varlinks,
)
from flograph.core.corrections import CORRECTIONS, number, since
from flograph.core.serialization import FLOGRAPH_VERSION, load
from flograph.engine import ExecutionEngine
from flograph.engine.cache import OutputCache
from flograph.engine.cache_persistence import (
    freeze_fingerprint, node_fingerprint, plan_project_save, register_cache,
    write_project,
)

TABLE = "flograph.io.table"


@pytest.mark.parametrize("entry", CORRECTIONS, ids=lambda e: f"{e.type_id} {e.version}")
def test_every_entry_can_be_seen(entry, registry):
    spec = registry.maybe_get(entry.type_id)
    assert spec is not None, "no built-in step of that type"
    assert number(entry.version) <= number(spec.version), (
        f"raise its script's version to {entry.version}: until "
        "then its saved results count as current")
    assert number(entry.release) <= number(FLOGRAPH_VERSION)
    # one sentence, with no code in it
    assert re.fullmatch(r"[A-Z][^.`_=]*\.", entry.says)


class TestSince:

    @pytest.mark.parametrize("step, flograph, found", [
        ("1.6", "0.1.31", True),
        ("1.7", "0.1.32", False),
        ("1.10", "0.1.40", False),
        # the result says which edition made it: that decides, not the file
        ("1.6", "0.1.32", True),
        # files from before 0.1.32 do not say
        (None, "0.1.31", True),
        (None, "0.1.4", True),
        (None, "0.1.32", False),
        (None, None, True),
    ])
    def test_goes_by_the_edition_that_made_the_result(self, step, flograph,
                                                      found):
        said = since(TABLE, step, flograph, "1.7")
        assert ([entry.version for entry in said] == ["1.7"]) is found

    def test_nothing_the_step_here_does_not_have_yet(self):
        assert since(TABLE, "1.5", "0.1.30", "1.6") == []
        # an edited copy keeps its number, and is corrected all the same
        assert since(TABLE, "1.5", None) != []

    def test_each_edition_since_then(self):
        said = since(TABLE, "1.6", None)
        assert [entry.version for entry in said][:2] == ["1.7", "1.8"]
        assert {entry.version for entry in since(TABLE, "1.7", None)} == {"1.8", "1.9"}
        assert since(TABLE, "1.9", None) == []

    def test_only_about_the_step_that_was_asked_for(self):
        assert {entry.type_id for entry in since(
            "flograph.viz.card", None, "0.1.31")} == {"flograph.viz.card"}
        assert since("flograph.viz.note", None, "0.1.31") == []


@pytest.mark.parametrize("version", [None, 1.6, 7, "", [], {}, ["1.6"], True])
def test_anything_but_text_is_no_version(version):
    assert number(version) == ()
    assert since(TABLE, version, version, "1.7")


def as_it_was(registry):
    """The Table's script from before it was corrected."""
    now = registry.get(TABLE)
    script = now.source.replace(f'"version": "{now.version}"',
                                '"version": "1.6"')
    assert '"version": "1.6"' in script
    return script


def test_an_edited_copy_is_worked_out_again_as_well(qtbot, registry, tmp_path,
                                                    monkeypatch):
    """The correction is in shared code, so the copy gives the right figure
    now, and nothing in its own code or number says so. Once: then its result
    is current, and so it stays."""
    graph, cache = Graph(), OutputCache()
    read, copy, card = (graph.add_node(registry.instantiate(type_id))
                        for type_id in ("flograph.input.slider", TABLE,
                                        "flograph.viz.card"))
    graph.set_code(copy.id, as_it_was(registry) + "\n# mine\n")
    assert copy.forked and copy.spec.version == "1.6"
    graph.connect(copy.id, "table", card.id, card.spec.inputs[0].name)
    copy.params["data"] = '{"columns": ["qty"], "rows": [["1.5"], ["2.25"]]}'
    card.params.update(column="qty", aggregation="Sum")
    cache.set(read.id, {read.spec.outputs[0].name: 1}, 0.1)
    cache.set(copy.id, {"table": pd.DataFrame({"qty": [pd.NA]})}, 0.1)
    cache.set(card.id, {"value": 0.0}, 0.1)
    for node_id in graph.nodes:
        graph.mark_clean(node_id)
    path = tmp_path / "copy.flograph"
    with monkeypatch.context() as earlier:
        earlier.setattr(corrections, "CORRECTIONS", ())
        earlier.setattr("flograph.engine.cache_persistence.FLOGRAPH_VERSION",
                        "0.1.31")
        write_project(path, plan_project_save(graph, cache))

    # as `flograph run` opens it, and as the window does
    graph = load(path, registry)
    assert register_cache(graph, OutputCache(), path) == [read.id]
    engine = ExecutionEngine(graph)
    register_cache(graph, engine.cache, path, before_update=True)
    assert engine.cache.before.keys() == {copy.id, card.id}
    graph.mark_clean(read.id)
    with qtbot.waitSignal(engine.run_finished, timeout=20000):
        engine.run_all()
    assert engine.cache.outputs_for(card.id) == {"value": 3.75}
    write_project(path, plan_project_save(graph, engine.cache))
    graph, cache = load(path, registry), OutputCache()
    assert graph.nodes[copy.id].spec.version == "1.6"
    assert set(register_cache(graph, cache, path, before_update=True)) == {
        read.id, copy.id, card.id}
    assert not cache.before


def test_no_other_step_goes_out_of_date_for_it(registry, monkeypatch):
    graph = Graph()
    graph.add_node(registry.instantiate(TABLE))
    graph.add_node(NodeInstance.create(
        parse_spec(as_it_was(registry), TABLE, builtin=True)))
    newer = graph.add_node(registry.instantiate(TABLE))
    graph.set_code(newer.id, registry.get(TABLE).source + "\n# mine\n")
    card = graph.add_node(registry.instantiate("flograph.viz.card"))
    graph.set_code(card.id, card.source + "\n# mine\n")
    copy = graph.add_node(registry.instantiate(TABLE))
    graph.set_code(copy.id, as_it_was(registry) + "\n# mine\n")

    def hashes():
        return {node_id: (node_fingerprint(graph, node_id, {}),
                          freeze_fingerprint(graph, node_id))
                for node_id in graph.nodes}
    with_it = hashes()
    monkeypatch.setattr(corrections, "CORRECTIONS", ())
    without = hashes()
    assert {n for n in with_it if with_it[n] != without[n]} == {copy.id}
    assert not set(with_it[copy.id]) & set(without[copy.id])


FILTER, FORMULA = "flograph.transform.filter_rows", "flograph.transform.expression"


@pytest.mark.parametrize("type_id, formula, reached", [
    (FILTER, "a == '${q}'", True), (FILTER, 'a > 1 and b != "${env:Q}"', True),
    (FILTER, "`${q}` > 1", True), (FORMULA, "b = 1\nc = a + ' ${q}'", True),
    (FILTER, "", False), (FILTER, "a == 'North'", False),
    (FILTER, "a > ${q} and b == 'x'", False), (FILTER, "${q}", False),
    (FORMULA, "# not this '${q}'\nb = a * ${q}", False)])
def test_a_variable_in_quotes_is_worked_out_again(registry, monkeypatch,
                                                  type_id, formula, reached):
    """Its value goes in another way now. That is decided in shared code, and
    every other formula gives what it did: those stay up to date."""
    graph = Graph()
    step = graph.add_node(registry.instantiate(type_id))
    copy = graph.add_node(registry.instantiate(type_id))
    graph.set_code(copy.id, copy.source + "\n# mine\n")
    # one in quotes in a setting that holds no formula was always as typed
    text = graph.add_node(registry.instantiate("flograph.input.text"))
    text.params["value"] = "'${q}'"
    for node in (step, copy):
        node.params[varlinks.FORMULAS[type_id]] = formula
        node.params["conditions"] = "a = '${q}'"

    def hashes():
        return {node_id: (node_fingerprint(graph, node_id, {}),
                          freeze_fingerprint(graph, node_id))
                for node_id in graph.nodes}
    with_it = hashes()
    monkeypatch.delitem(varlinks.FORMULAS, type_id)
    without = hashes()
    assert {n for n in with_it if with_it[n] != without[n]} == (
        {step.id, copy.id} if reached else set())


def test_a_result_from_before_is_worked_out_again(qtbot, registry, tmp_path):
    """The Table lost its decimals in shared code, and its script stayed the
    same: a total saved as 0.0 opened as current, and Run All had nothing to
    do. The file here is what 0.1.31 left behind."""
    before = parse_spec(as_it_was(registry), TABLE, builtin=True)
    source = tmp_path / "qty.csv"
    source.write_text("qty\n1.5\n2.25\n", encoding="utf-8")

    graph, cache = Graph(), OutputCache()
    read, typed, again, card = (graph.add_node(node) for node in (
        registry.instantiate("flograph.io.read_csv"),
        NodeInstance.create(before), NodeInstance.create(before),
        registry.instantiate("flograph.viz.card")))
    read.params["path"] = str(source)
    card.params.update(column="qty", aggregation="Sum")
    for above, below in ((read, typed), (typed, again), (again, card)):
        graph.connect(above.id, above.spec.outputs[0].name,
                      below.id, below.spec.inputs[0].name)
    right = pd.DataFrame({"qty": [1.5, 2.25]})
    cache.set(read.id, {read.spec.outputs[0].name: right}, 0.1)
    cache.set(typed.id, {"table": right.astype("Float64")}, 0.1)
    cache.set(again.id, {"table": pd.DataFrame(
        {"qty": [pd.NA, pd.NA]}, dtype="Float64")}, 0.1)
    cache.set(card.id, {"value": 0.0}, 0.1)
    path = tmp_path / "total.flograph"
    write_project(path, plan_project_save(graph, cache))

    graph = load(path, registry)
    engine = ExecutionEngine(graph)
    current = register_cache(graph, engine.cache, path)
    assert current == [read.id]
    for node_id in current:
        graph.mark_clean(node_id)
    with qtbot.waitSignal(engine.run_finished, timeout=20000):
        engine.run_all()
    assert engine.cache.outputs_for(card.id) == {"value": 3.75}
