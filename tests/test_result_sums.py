"""Every result in a project's file has a checksum, and one that hasn't got
the checksum it should isn't used: not loaded, not carried on into the next
save, and not made again by itself where the step waits to be asked."""
import hashlib
import json
import pickle
import shutil
import zipfile
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from flograph.core import (
    Graph, NodeRegistry, NodeStatus, container, serialization)
from flograph.engine import ExecutionEngine, headless
from flograph.engine import cache_persistence as cp
from flograph.engine.cache import OutputCache
from flograph.engine.runstats import RunHistory

COUNT = """
NODE = {"label": "Count", "category": "Test", "version": "1.0",
        "inputs": [("value", "any", {"optional": True})],
        "outputs": [("out", "any")]}
def run(ctx, value=0):
    ctx.log("ran")
    return {"out": (value or 0) + 1}
"""


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def path(tmp_path):
    return tmp_path / "p.flograph"


def _constants(registry, *values):
    graph, cache, ids = Graph(), OutputCache(), []
    for at, value in enumerate(values):
        node = graph.add_node(registry.instantiate("flograph.util.constant"))
        graph.set_param(node.id, "value", str(at))
        cache.set(node.id, {"value": value}, 0.1)
        ids.append(node.id)
    return graph, cache, ids


def _save(graph, cache, path, **options):
    cp.write_project(path, cp.plan_project_save(graph, cache, RunHistory()),
                     **options)


def _open(path, registry):
    graph, cache = serialization.load(path, registry), OutputCache()
    cp.register_cache(graph, cache, path)
    return graph, cache


def _sums(path):
    """`{node: (as the file lists it, of the result as it is)}`."""
    with zipfile.ZipFile(path) as archive:
        listed = json.loads(archive.read(container.MANIFEST_MEMBER))["nodes"]
        return {n: (meta.get("sha256"), hashlib.sha256(
            archive.read(container.blob_member(n))).hexdigest())
            for n, meta in listed.items() if "alias" not in meta}


def _rewrite(path, change_list=None, results=None):
    """The same file with other results in it, or another list of them."""
    was = path.with_name("was.flograph")
    shutil.move(path, was)
    with zipfile.ZipFile(was) as old, zipfile.ZipFile(path, "w") as new:
        for info in old.infolist():
            data = old.read(info)
            if info.filename == container.MANIFEST_MEMBER and change_list:
                listed = json.loads(data)
                change_list(listed["nodes"])
                data = json.dumps(listed)
            new.writestr(info.filename, (results or {}).get(
                info.filename, data))


def _another_result(path, node_id, outputs):
    _rewrite(path, results={
        container.blob_member(node_id): pickle.dumps(outputs)})


def _without_sums(path):
    """As an older flograph saved it."""
    _rewrite(path, lambda nodes: [meta.pop("sha256") for meta
                                  in nodes.values()])


# ----------------------------------------------------------------- written

@pytest.mark.parametrize("compress", [True, False])
def test_every_result_gets_its_checksum(registry, path, compress):
    graph, cache, ids = _constants(
        registry, 1, pd.DataFrame({"a": np.arange(3_000_000.0)}))
    _save(graph, cache, path, compress=compress)
    sums = _sums(path)
    assert set(sums) == set(ids)
    assert all(listed == real for listed, real in sums.values())
    # and it keeps it when the result is carried on into the next save
    _save(*_open(path, registry), path, prev_path=path)
    assert _sums(path) == sums


def test_a_result_from_an_older_flograph_gets_one_when_it_is_saved_again(
        registry, path):
    graph, cache, ids = _constants(registry, "one", "two")
    _save(graph, cache, path)
    _without_sums(path)
    graph, cache = _open(path, registry)
    assert cache.outputs_for(ids[0]) == {"value": "one"}
    _save(graph, cache, path, prev_path=path)
    assert all(listed == real for listed, real in _sums(path).values())
    assert cp.load_blob(path, ids[1]) == {"value": "two"}


# ------------------------------------------------------------- and compared

class _Noticed:
    """Leaves word when it is taken out of a file."""
    seen = []

    def __reduce__(self):
        return _Noticed.seen.append, (1,)


def test_a_result_that_was_not_saved_there_is_not_loaded(registry, path):
    graph, cache, ids = _constants(registry, "one", "two")
    _save(graph, cache, path)
    _Noticed.seen.clear()
    _another_result(path, ids[0], {"value": _Noticed()})
    graph, cache = _open(path, registry)
    with pytest.raises(cp.NotAsSaved):
        cp.load_blob(path, ids[0])
    assert not cache.materialize(ids[0])
    assert cp.load_cached_outputs(graph, path, ids[0]) is None
    assert _Noticed.seen == []
    assert cache.outputs_for(ids[1]) == {"value": "two"}


def test_nor_is_it_carried_on_into_the_next_save(registry, path):
    graph, cache, ids = _constants(registry, "one", "two")
    _save(graph, cache, path)
    _another_result(path, ids[0], {"value": "another"})
    left_out = []
    graph, cache = _open(path, registry)
    _save(graph, cache, path, prev_path=path, skipped=left_out)
    assert left_out == [ids[0]]
    assert set(_sums(path)) == {ids[1]}
    with zipfile.ZipFile(path) as archive:
        assert container.blob_member(ids[0]) not in archive.namelist()


def test_one_that_is_in_memory_is_written_afresh(registry, path):
    graph, cache, ids = _constants(registry, "one", "two")
    _save(graph, cache, path)
    graph, cache = _open(path, registry)
    assert cache.materialize(ids[0])
    _another_result(path, ids[0], {"value": "another"})
    left_out = []
    _save(graph, cache, path, prev_path=path, skipped=left_out)
    assert not left_out
    assert cp.load_blob(path, ids[0]) == {"value": "one"}


def test_a_key_is_looked_for_only_in_what_was_saved(registry, path):
    """The settings of an AI service are looked into before they are carried
    on, and that means loading them."""
    graph, cache, [node_id] = _constants(registry, "one")
    _save(graph, cache, path)
    _Noticed.seen.clear()
    _another_result(path, node_id, {"value": _Noticed()})
    keep_out = replace(cp.KeepOut.of(graph), configs={node_id})
    source = cp.open_cache_source(path)
    assert keep_out.passes(source, node_id)     # for the copy to find out
    source.close()
    assert _Noticed.seen == []


# --------------------------------------------------------- in a flow at work

def _chain(qtbot, registry, path, **state):
    """first -> kept -> last, run and saved, with `kept` set to `state`. Then
    the result of `kept` is another one."""
    graph = Graph()
    nodes = []
    for label in ("first", "kept", "last"):
        node = graph.add_node(registry.instantiate(
            "flograph.scripting.python_script"))
        graph.set_code(node.id, COUNT)
        graph.set_label(node.id, label)
        if nodes:
            graph.connect(nodes[-1].id, "out", node.id, "value")
        nodes.append(node)
    engine = ExecutionEngine(graph)
    with qtbot.waitSignal(engine.run_finished, timeout=20000):
        engine.run_all()
    kept = nodes[1].id
    if state.get("frozen"):
        graph.set_frozen(kept, True)
    if state.get("manual"):
        graph.set_manual(kept, True)
    _save(graph, engine.cache, path)
    _another_result(path, kept, {"out": 500})
    return [node.id for node in nodes]


def _run_again(qtbot, registry, path, ids, **options):
    """Open it, change the last step and run: `(graph, engine, who ran)`."""
    graph = serialization.load(path, registry)
    engine = ExecutionEngine(graph)
    for node_id in cp.register_cache(graph, engine.cache, path):
        graph.mark_clean(node_id)
    graph.mark_dirty(ids[2])
    ran = []
    engine.node_log.connect(lambda node_id, _text: ran.append(node_id))
    engine.run_all()
    qtbot.waitUntil(lambda: not engine.active, timeout=20000)
    return graph, engine, ran


def test_a_step_makes_its_result_again(qtbot, registry, path):
    ids = _chain(qtbot, registry, path)
    graph, engine, ran = _run_again(qtbot, registry, path, ids)
    qtbot.waitUntil(lambda: not graph.nodes[ids[2]].dirty, timeout=20000)
    assert ids[1] in ran
    assert engine.cache.outputs_for(ids[2]) == {"out": 3}


@pytest.mark.parametrize("state", ["frozen", "manual"])
def test_a_step_that_waits_to_be_asked_says_so_and_waits(qtbot, registry,
                                                         path, state):
    ids = _chain(qtbot, registry, path, **{state: True})
    graph, engine, ran = _run_again(qtbot, registry, path, ids)
    kept = graph.nodes[ids[1]]
    assert ran == []
    assert kept.status is NodeStatus.ERROR
    assert "isn't the one that was saved" in kept.status_message
    engine.run_all()
    qtbot.waitUntil(lambda: not engine.active, timeout=20000)
    assert ran == []

    with qtbot.waitSignal(engine.run_finished, timeout=20000):
        engine.run_targets([ids[1]])
    assert engine.cache.outputs_for(ids[1]) == {"out": 2}
    assert kept.status is NodeStatus.DONE
    graph.mark_dirty(ids[2])
    engine.run_all()
    qtbot.waitUntil(lambda: not engine.active, timeout=20000)
    assert ran == [ids[1], ids[2]]      # frozen again on what it has now
    assert engine.cache.outputs_for(ids[2]) == {"out": 3}


@pytest.mark.parametrize("state", ["frozen", "manual"])
def test_nor_does_it_run_where_there_is_nobody_to_ask(
        qtbot, registry, path, state, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    _chain(qtbot, registry, path, **{state: True})
    headless.main([str(path)])
    said = capsys.readouterr()
    assert "[first] ran" in said.out
    assert "[kept] ran" not in said.out and "[last] ran" not in said.out
    assert "isn't the one that was saved there" in said.err
