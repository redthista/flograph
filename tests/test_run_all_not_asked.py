"""What the window says when Run All found nothing to do, and there are steps
whose source can't show that it has something new, such as a database. It said
that everything was up to date, and nobody had asked."""
import json

import pytest

from flograph.core import NodeInstance, NodeRegistry, parse_spec
from flograph.core.app_facts import clock
from flograph.ui import app_refresh, mainwindow

#: A step that reads something no Run looks at.
ASKS = '''
NODE = {"label": "Asks", "category": "Test",
        "outputs": [("value", "any")]}
def run(ctx):
    import urllib.request
    return {"value": 1}
'''
EARLY, LATE = 1_760_000_000.0, 1_760_100_000.0


@pytest.fixture
def window(qtbot, tmp_path):
    """One that reads a file, and what the test adds to it."""
    registry = NodeRegistry()
    registry.load_builtins()
    win = mainwindow.MainWindow(registry)
    win.confirm_close = False       # nobody is there to answer
    qtbot.addWidget(win)
    path = tmp_path / "sales.csv"
    path.write_text("n\n1\n")
    read = win.graph.add_node(registry.instantiate("flograph.io.read_csv"))
    win.graph.set_param(read.id, "path", str(path))
    win.engine.cancel()

    def asks(label, when=EARLY):
        node = win.graph.add_node(
            NodeInstance.create(parse_spec(ASKS, "user.asks")))
        win.graph.set_label(node.id, label)
        run()
        win.engine.cache.get(node.id).timestamp = when
        return node

    def run():
        win.action_run.trigger()
        qtbot.waitUntil(lambda: not win.engine.active, timeout=30000)
        return win.status_message()

    win.asks, win.run = asks, run
    run()
    return win


def test_without_one_it_is_as_before(window):
    assert window.run().startswith("Everything is up to date. Sources last ")


def test_one_step_is_named_with_when_it_was_read(window):
    window.asks("Orders")
    assert window.run() == ("Nothing new to run · Orders was not asked again, "
                            f"last read {clock(EARLY)}")


def test_several_are_counted_and_go_by_the_oldest(window):
    window.asks("Orders", LATE)
    window.asks("Rates", EARLY)
    assert window.run() == (
        "Nothing new to run · 2 steps were not asked again: Orders, Rates, "
        f"last read {clock(EARLY)}")


def test_what_else_was_left_out_is_still_said(window):
    window.asks("Orders")
    window.asks("Off").active = False
    assert window.run() == (
        "Nothing new to run · Orders was not asked again, last read "
        f"{clock(EARLY)} · 1 node is switched off")


def test_one_that_is_frozen_is_meant_to_stay_as_it_is(window):
    window.asks("Orders").frozen = True
    assert "asked" not in window.run()


def test_a_run_of_something_else_doesn_t_mention_it(window):
    window.asks("Orders")
    read = next(n for n in window.graph.nodes.values()
                if n.type_id == "flograph.io.read_csv")
    window.scene.node_items[read.id].setSelected(True)
    window.action_run_selected.trigger()
    assert window.status_message().startswith("Read CSV is up to date")


def test_a_flow_that_another_one_runs_counts(window, tmp_path, monkeypatch):
    child = tmp_path / "child.flowf"
    child.write_text(json.dumps({"graph": {"nodes": [
        {"id": "a", "type": "flograph.connect.sql_query", "params": {}}]}}))
    monkeypatch.setattr(app_refresh, "PATIENCE_S", 30.0)
    run = window.graph.add_node(
        window.registry.instantiate("flograph.scripting.run_flow"))
    window.graph.set_param(run.id, "project", str(child))
    assert app_refresh.not_asked(window.engine, [run.id]) == [run.id]
    child.write_text(json.dumps({"graph": {"nodes": []}}))
    assert app_refresh.not_asked(window.engine, [run.id]) == []
    # a drive that doesn't answer: it wasn't asked, whatever is in it
    monkeypatch.setattr(app_refresh, "PATIENCE_S", 0.0)
    monkeypatch.setattr(app_refresh.asking, "look_into", lambda *_: {})
    assert app_refresh.not_asked(window.engine, [run.id]) == [run.id]


def test_a_refresh_of_the_pages_says_it_beside_its_own_button(
        window, monkeypatch):
    window.asks("Orders")
    window.run()
    monkeypatch.setattr(window.app_view, "on", True)
    monkeypatch.setattr(window.app_view.fresh, "running", True)
    said = []
    monkeypatch.setattr(window, "_show_until_a_run",
                        lambda *words: said.append(words))
    window._on_nothing_to_run(None)
    assert said == [] and window._sources_found is None
