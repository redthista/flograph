"""In what order a flow is opened and saved, and who is told: the question about
the file, the one about unsaved work, the pages, the app view, the line over a
page, and what the window knows of its file."""
from pathlib import Path

import pytest

from flograph import places
from flograph.core import (
    Graph, NodeRegistry, Page, Tile, container, serialization)
from flograph.ui import ask_first, mainwindow
from flograph.ui.commands import SetLabelCommand
from flograph.ui.mainwindow import MainWindow, QFileDialog, QMessageBox

TABLE = "flograph.io.table"


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def window(qtbot, registry):
    win = MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    return win


@pytest.fixture
def file(registry, tmp_path):
    """A flow with one step and one dashboard page that shows it."""
    graph = Graph()
    node = graph.add_node(registry.instantiate(TABLE))
    graph.add_page(Page(id="d"))
    graph.add_tile("d", Tile(id="t", node_id=node.id, rect=(0, 0, 400, 300)))
    path = str(tmp_path / "numbers.flograph")
    serialization.save(graph, path)
    return path


@pytest.fixture
def order(window, monkeypatch):
    """Who was asked or told, in order."""
    seen = []

    def note(owner, name, as_name=None):
        real = getattr(owner, name)

        def noted(*args, **kwargs):
            seen.append(as_name or name)
            return real(*args, **kwargs)
        monkeypatch.setattr(owner, name, noted)
    note(ask_first, "may_open")
    note(window, "_confirm_discard")
    note(mainwindow.opening, "read")
    note(ask_first, "let_in")
    note(window, "_replace_graph")
    note(window.keeping, "opened", "keeping")
    note(window.app_view, "opened", "app view")
    note(window, "_restore_cache")
    note(window.page_notice, "opened", "notice")
    return seen


def _edit(window):
    node = window.graph.add_node(window.registry.instantiate(TABLE))
    window.undo_stack.push(SetLabelCommand(window.graph, node.id, "Changed"))
    return node


@pytest.fixture
def asked(monkeypatch):
    """The questions in boxes of their own, each answered with Discard."""
    texts = []

    def question(parent, title, text, *args):
        texts.append(text)
        return QMessageBox.Discard
    monkeypatch.setattr(QMessageBox, "question", question)
    return texts


# -------------------------------------------------------------- opening

def test_a_flow_is_opened_in_order(window, file, order):
    assert window.open_path(file)
    assert order == ["may_open", "_confirm_discard", "read", "let_in",
                     "_replace_graph", "keeping", "app view",
                     "_restore_cache", "notice"]


def test_nothing_happens_while_the_file_is_asked_about(
        window, file, order, asked, monkeypatch):
    node, then = _edit(window), []
    monkeypatch.setattr(ask_first, "may_open", lambda win, path, go_on: (
        then.append((path, go_on)), False)[1])
    assert not window.open_path(file, confirm=False, view="edit")
    assert order == [] and asked == []
    assert node.id in window.graph.nodes and window._project_path is None
    [(path, go_on)] = then
    assert path == file
    forced = []
    monkeypatch.setattr(window.app_view, "opened",
                        lambda path, view="": forced.append((path, view)))
    assert go_on()
    # the file isn't asked about again, and the rest is as it was wanted
    assert len(then) == 1 and asked == []
    assert forced == [(file, "edit")]
    assert window._project_path == file


def test_file_open_asks_to_save_once_and_not_before_the_file(
        window, file, order, asked, monkeypatch):
    _edit(window)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (
        order.append("choose"), (file, ""))[1])
    window.action_open.trigger()
    assert order[:4] == ["choose", "may_open", "_confirm_discard", "read"]
    assert len(asked) == 1 and window._project_path == file


def test_file_open_without_a_file_asks_nothing(window, order, asked,
                                               monkeypatch):
    _edit(window)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: ("", ""))
    window.action_open.trigger()
    assert order == [] and asked == []


def test_a_flow_without_a_file_has_nothing_to_be_known_by(
        window, file, monkeypatch):
    window.open_path(file)
    assert window.keeping.stamp == container.stamp(file)
    told = []
    monkeypatch.setattr(window.app_view, "opened",
                        lambda path, forced="": told.append(path))
    for show in (window._new_project,
                 lambda: window._open_example(Path(file)),
                 lambda: window.show_unsaved_graph(Graph(), None, "New", "")):
        window.open_path(file)
        show()
        assert window.keeping.stamp is None and window.graph.place is None
    assert told == [file, ""] * 3


def test_an_unsaved_version_knows_the_file_it_is_of(window, file, registry,
                                                    tmp_path):
    loaded = serialization.load(file, registry)
    window.show_unsaved_graph(loaded, file, "", "Recovered")
    assert window.keeping.stamp == container.stamp(file)
    assert window.graph.place.flow == file
    window.show_unsaved_graph(serialization.load(file, registry),
                              str(tmp_path / "gone.flograph"), "", "")
    assert window.keeping.stamp is None


def test_the_page_this_pc_showed_last(window, file):
    window.open_path(file)
    window.page_bar.select_page("d")
    window._new_project()
    assert window._current_page_id is None
    window.open_path(file)
    assert window._current_page_id == "d"


def test_what_is_of_the_flow_goes_with_it(window, file, order, monkeypatch):
    window.open_path(file)
    monkeypatch.setattr(window.app_view, "leave",
                        lambda quietly=False: order.append(("leave", quietly)))
    monkeypatch.setattr(window.page_stack, "forget",
                        lambda: order.append("forget"))
    monkeypatch.setattr(window.page_notice, "clear",
                        lambda: order.append("clear"))
    order.clear()
    window._replace_graph(Graph())
    assert order == ["_replace_graph", ("leave", True), "forget", "clear"]


# --------------------------------------------------------------- saving

def _saved(qtbot, window):
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)
    assert not window._save_failed


def _watch_saves(monkeypatch):
    """The state the file is expected to be in, for each time it is written."""
    expected, real = [], mainwindow.cache_persistence.write_project

    def write(*args, **kwargs):
        expected.append(kwargs["expected"])
        return real(*args, **kwargs)
    monkeypatch.setattr(mainwindow.cache_persistence, "write_project", write)
    return expected


@pytest.mark.parametrize("with_results", [False, True])
def test_a_save_says_what_it_takes_the_file_for(
        qtbot, window, file, tmp_path, monkeypatch, with_results):
    """Without results the window writes it itself, with them a thread does."""
    window.open_path(file)
    if with_results:
        window.engine.run_all()
        qtbot.waitUntil(lambda: not window.engine.active, timeout=20000)
    opened, expected = window.keeping.stamp, _watch_saves(monkeypatch)
    window.action_save.trigger()
    _saved(qtbot, window)
    assert expected == [opened]
    assert window.keeping.stamp == container.stamp(file) != opened
    other = str(tmp_path / "other.flograph")
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *_: (other, ""))
    assert window._save_as()
    _saved(qtbot, window)
    assert expected[1:] == [None]           # nobody has that one open
    assert window.keeping.stamp == container.stamp(other)
    assert window.graph.place.flow == other


def test_who_hears_of_a_save(qtbot, window, file, tmp_path, monkeypatch):
    window.open_path(file)
    heard = []
    monkeypatch.setattr(ask_first, "saved",
                        lambda win, stamp: heard.append(stamp))
    monkeypatch.setattr(window.keeping, "after_save",
                        lambda: heard.append("after"))
    monkeypatch.setattr(window.app_view, "saved",
                        lambda: heard.append("saved"))
    monkeypatch.setattr(window.app_view, "saved_as", heard.append)
    assert window.keeping.save()
    _saved(qtbot, window)
    assert heard == [container.stamp(file), "saved", "after"]
    heard.clear()
    other = str(tmp_path / "other.flograph")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (other, ""))
    assert window._save_as()
    _saved(qtbot, window)
    assert heard == [file, container.stamp(other), "saved", "after"]


def test_a_flow_that_cannot_stay_where_it_is(window, file, tmp_path,
                                             monkeypatch):
    window.open_path(file)
    monkeypatch.setattr(window.keeping, "cannot_stay", lambda path: True)
    monkeypatch.setattr(window.keeping, "folder_for",
                        lambda path: str(tmp_path / "elsewhere"))
    offered = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (
        offered.append(args[2]), ("", ""))[1])
    assert not window._save()
    assert offered == [str(tmp_path / "elsewhere" / "numbers.flograph")]
    # what is chosen there is where it goes, whatever kind of place it is
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (
        offered.append(args[2]), (str(tmp_path / "here.flograph"), ""))[1])
    assert window._save()
    assert len(offered) == 2 and (tmp_path / "here.flograph").exists()


# ------------------------------------------------- pages, and what they push

def test_a_page_s_edits_are_the_flow_s(window, file):
    window.open_path(file)
    pages, flow = window.page_stack, window.undo_stack
    assert window._dashboard_pages["d"].scene.undo_stack is pages
    heard = []
    pages.canUndoChanged.connect(heard.append)
    pages.indexChanged.connect(heard.append)
    node = next(iter(window.graph.nodes.values()))
    pages.push(SetLabelCommand(window.graph, node.id, "One"))
    assert flow.count() == 1 and pages.canUndo() and window.isWindowModified()
    assert True in heard and 1 in heard
    window.action_undo.trigger()
    assert not pages.canUndo() and pages.canRedo() and node.label != "One"
    window.action_redo.trigger()
    assert node.label == "One"
    pages.beginMacro("two")
    pages.push(SetLabelCommand(window.graph, node.id, "Two"))
    pages.push(SetLabelCommand(window.graph, node.id, "Three"))
    pages.endMacro()
    pages.undo()
    assert node.label == "One"
    pages.redo()
    assert node.label == "Three"


def test_only_what_may_run_is_run(window, registry, monkeypatch):
    """What a change on a page would run goes through the app view."""
    slicer = window.graph.add_node(registry.instantiate("flograph.viz.slicer"))
    control = window.graph.add_node(
        registry.instantiate("flograph.input.slider"))
    table = window.graph.add_node(registry.instantiate(TABLE))
    view = window.graph.add_node(
        registry.instantiate("flograph.viz.show_table"))
    asked, ran = [], []
    monkeypatch.setattr(window.app_view, "running_only",
                        lambda ids: (asked.append(list(ids)), ["those"])[1])
    monkeypatch.setattr(window.engine, "request_run", ran.append)
    window._on_slicer_changed(slicer.id)
    window._on_control_changed(control.id)
    window._on_view_changed(view.id)
    window._on_dashboard_sheet_edited(table.id)
    window._rerun_controls([control.id])
    assert asked == [[n.id] for n in (slicer, control, view, table, control)]
    assert ran == [["those"]] * 5


# --------------------------------------------------- what stands in front

def test_the_question_stands_in_front_as_the_start_screen_does(
        window, file, monkeypatch):
    window.open_path(file)
    assert not window.front_page_visible and not window._docks_away()
    with monkeypatch.context() as patched:
        patched.setattr(ask_first, "is_up", lambda win: True)
        window._sync_start_screen_chrome()
        assert window.front_page_visible and window._docks_away()
        assert window.page_bar_host.isHidden()
        assert not window.action_run.isEnabled()
        assert not window.action_paste.isEnabled()
    window._sync_start_screen_chrome()
    assert not window.page_bar_host.isHidden()
    assert window.action_run.isEnabled() and window.action_paste.isEnabled()


def test_the_app_view_puts_its_own_bar_there(window, file, monkeypatch):
    window.open_path(file)
    window.app_view.on = True
    window._sync_start_screen_chrome()
    assert window.page_bar_host.isHidden() and not window.app_view.bar.isHidden()
    with monkeypatch.context() as patched:
        patched.setattr(ask_first, "is_up", lambda win: True)
        window._sync_start_screen_chrome()
        assert window.app_view.bar.isHidden()
    window.app_view.on = False
    window._sync_start_screen_chrome()
    assert not window.page_bar_host.isHidden() and window.app_view.bar.isHidden()


def test_closing_in_the_app_view_asks_what_to_keep(window, file, asked,
                                                   monkeypatch):
    window.open_path(file)
    _edit(window)
    said = []
    monkeypatch.setattr(window.keeping, "ask",
                        lambda: (said.append("keep"), False)[1])
    assert window._confirm_discard() and len(asked) == 1 and not said
    window.app_view.on = True
    assert not window._confirm_discard() and len(asked) == 1
    assert said == ["keep"]


def test_the_empty_line_and_bar_take_no_room(qtbot, window, file,
                                             monkeypatch):
    # it is in one here, and that is said
    monkeypatch.setattr(places, "kind_of_folder", lambda _folder: "")
    window.open_path(file)
    window.resize(1000, 700)
    window.show()
    qtbot.waitExposed(window)
    assert not window.page_notice.isVisible()
    assert not window.app_view.bar.isVisible()
    at = window._canvas_stack.mapTo(window._dock_host,
                                    window._canvas_stack.rect().topLeft())
    assert at.y() == 0
    window.page_notice.setFixedHeight(20)
    window.page_notice.show()
    window.app_view.bar.setFixedHeight(30)
    window.app_view.bar.show()
    qtbot.waitUntil(lambda: window._canvas_stack.mapTo(
        window._dock_host, window._canvas_stack.rect().topLeft()).y() == 50)
