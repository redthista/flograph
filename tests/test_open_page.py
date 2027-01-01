"""The two ticks in the menu of a page's tab: Open on This Page, and Opens as
an App. What they change in the flow, and what is said when the second one is
set."""
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import QMessageBox

from flograph.core import Graph, Page
from flograph.core.serialization import graph_from_dict, graph_to_dict
from flograph.ui import app_view
from flograph.ui import mainwindow as mod
from flograph.ui.commands import SetOpenPageCommand, SetOpensAsAppCommand
from flograph.ui.mainwindow import MainWindow


@pytest.fixture(autouse=True)
def _own_settings(tmp_path, monkeypatch):
    path = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mod, "QSettings",
                        lambda *a, **k: QSettings(path, QSettings.IniFormat))


@pytest.fixture
def window(qtbot, registry):
    win = MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    return win


@pytest.fixture
def pages(window):
    """A dashboard, a report and a canvas tab."""
    for page in (Page(id="d", title="Sales"),
                 Page(id="r", title="Letter", kind="report"),
                 Page(id="c", title="Part", kind="canvas")):
        window.graph.add_page(page)
    window.undo_stack.setClean()
    return window.page_bar


@pytest.fixture
def boxes(monkeypatch):
    """The text of every window that asks or tells. Each is closed with OK."""
    said = []
    monkeypatch.setattr(QMessageBox, "exec",
                        lambda box: said.append(box.text()) or 0)
    return said


def _tick(bar, page_id, text):
    menu = (bar._model_menu() if page_id is None else
            bar._context_menu(bar._index_of_page(page_id), page_id))
    return next((a for a in menu.actions() if a.text() == text), None)


# ---------------------------------------------------------------- in the flow

def test_the_flow_says_so_only_when_something_changed():
    graph, told = Graph(), []
    graph.events.opening_changed.connect(lambda: told.append(1))
    graph.set_open_page("")
    graph.set_opens_as_app(False)
    assert told == []
    graph.set_open_page("d")
    graph.set_open_page("d")
    graph.set_opens_as_app(True)
    assert len(told) == 2


def test_both_can_be_taken_back():
    graph, stack = Graph(), QUndoStack()
    stack.push(SetOpenPageCommand(graph, "d"))
    stack.push(SetOpenPageCommand(graph, "r"))
    stack.push(SetOpensAsAppCommand(graph, True))
    assert (graph.open_page, graph.opens_as_app) == ("r", True)
    stack.undo()
    stack.undo()
    assert (graph.open_page, graph.opens_as_app) == ("d", False)
    stack.undo()
    assert graph.open_page == ""
    stack.redo()
    assert graph.open_page == "d"


def test_a_flow_with_neither_is_written_as_before(registry):
    written = graph_to_dict(Graph())["graph"]
    assert "open_page" not in written and "opens_as_app" not in written


def test_a_chosen_page_that_was_deleted_does_no_harm(window, pages, registry):
    window.graph.set_open_page("d")
    window._delete_page("d")
    again = graph_from_dict(graph_to_dict(window.graph), registry)
    assert again.open_page == "d" and "d" not in again.pages
    window.undo_stack.undo()                # and it is there again with it
    assert _tick(pages, "d", "Open on This Page").isChecked()


# ------------------------------------------------------------------ the ticks

def test_the_ticks_are_on_dashboards_and_reports(pages):
    for page_id in ("d", "r"):
        for text in ("Open on This Page", "Opens as an App"):
            tick = _tick(pages, page_id, text)
            assert tick.isCheckable() and not tick.isChecked()
            assert tick.isEnabled()
    assert _tick(pages, "c", "Open on This Page") is None


def test_opens_as_an_app_is_grey_without_a_page_to_show(window):
    tick = _tick(window.page_bar, None, "Opens as an App")
    assert not tick.isEnabled()
    assert "no dashboard or report" in tick.toolTip()
    window.graph.add_page(Page(id="c", title="Part", kind="canvas"))
    assert not _tick(window.page_bar, None, "Opens as an App").isEnabled()
    window.graph.add_page(Page(id="d", title="Sales"))
    assert _tick(window.page_bar, None, "Opens as an App").isEnabled()


def test_it_can_still_be_turned_off_when_the_last_page_is_gone(
        window, pages, boxes):
    _tick(pages, "d", "Opens as an App").trigger()
    for page_id in ("d", "r"):
        window._delete_page(page_id)
    tick = _tick(pages, None, "Opens as an App")
    assert tick.isEnabled() and tick.isChecked()
    tick.trigger()
    assert not window.graph.opens_as_app


def test_open_on_this_page_goes_from_one_page_to_another(window, pages):
    _tick(pages, "d", "Open on This Page").trigger()
    assert window.graph.open_page == "d"
    assert _tick(pages, "d", "Open on This Page").isChecked()
    _tick(pages, "r", "Open on This Page").trigger()
    assert window.graph.open_page == "r"
    assert not _tick(pages, "d", "Open on This Page").isChecked()
    _tick(pages, "r", "Open on This Page").trigger()
    assert window.graph.open_page == ""
    assert not window.undo_stack.isClean()
    window.undo_stack.undo()
    assert _tick(pages, "r", "Open on This Page").isChecked()


def test_the_app_view_needs_no_tick(window, pages, boxes):
    window.app_view.show_state()
    switch = window.app_view.bar.switch
    assert switch.app.isEnabled() and not window.graph.opens_as_app
    _tick(pages, "d", "Opens as an App").trigger()
    window.undo_stack.undo()
    assert switch.app.isEnabled() and not window.graph.opens_as_app
    assert len(boxes) == 1


# ------------------------------------------------------------- what it says

def test_setting_it_says_what_others_will_see(window, pages, boxes):
    _tick(pages, "d", "Opens as an App").trigger()
    assert boxes == ["Others will see only the pages. On this PC it goes on "
                     "opening for editing."]
    _tick(pages, "d", "Opens as an App").trigger()      # off, without a word
    assert len(boxes) == 1


def test_it_names_what_refresh_leaves_out_and_asks_again(
        window, pages, boxes, monkeypatch):
    monkeypatch.setattr(app_view, "not_run_by_refresh",
                        lambda graph: ["Write totals", "Send mail"])
    monkeypatch.setattr(app_view, "each_refresh_asks",
                        lambda graph: ["Orders"])
    _tick(pages, "d", "Opens as an App").trigger()
    [text] = boxes
    assert ("Refresh doesn't run Write totals and Send mail, because no page "
            "shows them.") in text
    assert "let readers run them." in text
    assert "Each Refresh runs Orders again" in text


def test_one_step_is_not_called_them(window, monkeypatch):
    monkeypatch.setattr(app_view, "not_run_by_refresh",
                        lambda graph: ["Send mail"])
    text = window.app_view.about_others().text()
    assert "because no page shows it." in text
    assert text.endswith("let readers run it.")


@pytest.mark.parametrize("names, words", [
    (["A"], "A"), (["A", "B"], "A and B"), (["A", "B", "C"], "A, B and C"),
    (list("ABCDEF"), "A, B, C, D and 2 others")])
def test_names_in_a_sentence(names, words):
    assert app_view._in_words(names) == words


def test_see_what_they_see(window, pages, monkeypatch):
    monkeypatch.setattr(QMessageBox, "exec", lambda box: 0)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box.look)
    _tick(pages, "d", "Opens as an App").trigger()
    assert window.app_view.on and window._current_page_id == "d"
