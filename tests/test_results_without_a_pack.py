"""A flow from a colleague whose node pack isn't on this PC. Its pages show
what was saved, and nothing that has gone out of date passes for current."""
import re

import pytest

from flograph.core import Graph, NodeRegistry, Page, parse_spec, serialization
from flograph.core.graph import Tile
from flograph.engine import ExecutionEngine
from flograph.engine import cache_persistence as cp
from flograph.ui.mainwindow import MainWindow

STEP = """
NODE = {"label": "Step", "category": "Test", "version": "1.0",
        "inputs": [("a", "any", {"optional": True})],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "k", "type": "string", "default": "1"}]
def run(ctx, a=None):
    return (a or 0) * 10 + int(ctx.params["k"])
"""
OURS, LATER, PACKED, PACKED_TOO = (
    "flograph.test.step", "flograph.test.later", "pack.colleague.step",
    "pack.colleague.too")
FLOW = [("source", OURS), ("packed", PACKED), ("below", LATER),
        ("end", LATER)]


def library(*missing, newer=""):
    registry = NodeRegistry()
    registry.load_builtins()
    for type_id in (OURS, LATER, PACKED, PACKED_TOO):
        if type_id not in missing:
            source = (STEP if type_id != newer else re.sub(
                '"1.0"', '"2.0"', STEP) + "\n# corrected\n")
            registry.register(parse_spec(source, type_id,
                                         builtin=type_id in (OURS, LATER)))
    return registry


@pytest.fixture(scope="module")
def whole():
    return library()


@pytest.fixture(scope="module")
def without():
    return library(PACKED, PACKED_TOO)


def run(qtbot, engine, start=None):
    (start or engine.run_all)()
    qtbot.waitUntil(
        lambda: not engine.active and not engine.pending_request,
        timeout=20000)


def flow_of(registry, steps):
    """The steps one below the other."""
    graph = Graph()
    for node_id, type_id in steps:
        node = registry.instantiate(type_id)
        node.id = node_id
        graph.add_node(node)
        if len(graph.nodes) > 1:
            graph.connect(above, "value", node_id, "a")
        above = node_id
    return graph


def save(path, graph, engine):
    cp.write_project(path, cp.plan_project_save(
        graph, engine.cache, engine.history), prev_path=path)


@pytest.fixture
def flow(qtbot, whole, tmp_path):
    return saved(qtbot, whole, tmp_path, FLOW)


def saved(qtbot, whole, tmp_path, steps, change=None):
    graph = flow_of(whole, steps)
    page = graph.add_page(Page(id="page", title="Sales"))
    graph.add_tile(page.id, Tile(id="tile", node_id="end", port="value"))
    if change:
        change(graph)
    engine = ExecutionEngine(graph)
    run(qtbot, engine)
    path = tmp_path / "colleague.flograph"
    save(path, graph, engine)
    return path


def reopen(path, registry):
    """(the steps that are as they were saved, the graph, its engine)"""
    graph = serialization.load(path, registry)
    engine = ExecutionEngine(graph)
    back = cp.register_cache(graph, engine.cache, path, before_update=True)
    old = engine.cache.behind.union(engine.cache.before)
    for node_id in back:
        if node_id not in old:
            graph.mark_clean(node_id)
    return {n for n in graph.nodes if not graph.nodes[n].dirty}, graph, engine


EVERY = {"source", "packed", "below", "end"}


def test_all_that_was_saved_is_on_show(flow, without):
    current, graph, engine = reopen(flow, without)
    assert graph.nodes["packed"].spec.broken
    assert current == EVERY
    assert not engine.cache.before
    assert cp.load_stored(engine.cache.get("end")) == {"value": 1111}


def test_the_window_shows_the_page(qtbot, flow, without):
    window = MainWindow(without)
    window.confirm_close = False
    qtbot.addWidget(window)
    assert window.open_path(str(flow), confirm=False)
    qtbot.waitUntil(lambda: not window._warm_watch_active, timeout=20000)
    assert not any(node.dirty for node in window.graph.nodes.values())
    assert window.engine.cache.peek("end") == {"value": 1111}


def test_saved_here_and_opened_there(flow, without, whole):
    """The colleague gets it back, with the pack: nothing has to run again."""
    _current, graph, engine = reopen(flow, without)
    save(flow, graph, engine)
    current, _graph, _engine = reopen(flow, whole)
    assert current == EVERY


def test_something_above_is_changed_here(qtbot, flow, without, whole):
    """What hangs below can't be worked out here, and says it is old, on this
    PC and on the other one."""
    _current, graph, engine = reopen(flow, without)
    graph.set_param("source", "k", "2")
    assert graph.nodes["end"].dirty
    run(qtbot, engine, lambda: engine.run_targets(["source"]))
    assert not graph.nodes["source"].dirty
    save(flow, graph, engine)
    for registry in (without, whole):
        current, _graph, _engine = reopen(flow, registry)
        assert current == {"source"}


def test_a_step_above_is_another_edition_here(flow):
    """The result of the pack's step was made from what the old one gave."""
    current, _graph, engine = reopen(
        flow, library(PACKED, PACKED_TOO, newer=OURS))
    assert not current
    assert set(engine.cache.before) == EVERY, "on show, as from before"


def test_a_step_below_is_another_edition_here(flow):
    current, _graph, _engine = reopen(
        flow, library(PACKED, PACKED_TOO, newer=LATER))
    assert current == {"source", "packed"}


def test_two_steps_of_the_pack_in_a_row(qtbot, whole, without, tmp_path):
    path = saved(qtbot, whole, tmp_path, [
        ("source", OURS), ("one", PACKED), ("two", PACKED_TOO),
        ("below", LATER), ("three", PACKED), ("end", LATER)])
    current, graph, _engine = reopen(path, without)
    assert current == set(graph.nodes)


@pytest.mark.parametrize("newer, vouched", [("", True), (OURS, False)])
def test_what_is_above_kept_no_result(qtbot, whole, tmp_path, newer, vouched):
    """Then its edition says whether it is as it was."""
    path = saved(qtbot, whole, tmp_path, FLOW, lambda graph: graph.
                 set_drop_output("source", True))
    current, _graph, _engine = reopen(
        path, library(PACKED, PACKED_TOO, newer=newer))
    assert ("end" in current) is vouched


def test_the_packs_step_kept_no_result(qtbot, whole, without, tmp_path):
    """The file has no mark for it, so nobody can vouch for what is below."""
    path = saved(qtbot, whole, tmp_path, FLOW, lambda graph: graph.
                 set_drop_output("packed", True))
    current, _graph, _engine = reopen(path, without)
    assert current == {"source"}


def test_with_the_pack_the_mark_is_worked_out(flow, whole, without):
    graph = serialization.load(flow, whole)
    memo = {}
    there = cp.node_fingerprint(graph, "end", memo)
    _current, here, _engine = reopen(flow, without)
    assert here.nodes["packed"].saved_mark == memo["packed"]
    assert cp.node_fingerprint(here, "end", {}) == there
    # as when its pack is installed while the flow is open
    here.nodes["packed"].spec = whole.get(PACKED)
    here.set_param("packed", "k", "5")
    assert cp.node_fingerprint(here, "packed", {}) != memo["packed"]


def test_a_run_with_no_window_goes_by_nothing_it_lacks(flow, without):
    graph = serialization.load(flow, without)
    engine = ExecutionEngine(graph)
    back = cp.register_cache(graph, engine.cache, flow)
    assert set(back) == {"source"}
    assert not graph.nodes["packed"].saved_mark
