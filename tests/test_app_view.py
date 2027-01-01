"""The app view: which view and which page a flow opens with, what is on the
bar, and that editing is as it was left when somebody comes back to it."""
import os
import re

import pytest
from PySide6.QtCore import QEvent, QPointF, QSettings, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from flograph import app, cli, opening
from flograph.core import (
    Frame, Graph, NodeInstance, NodeStatus, Page, Tile, parse_spec)
from flograph.core.serialization import save
from flograph.engine import data_read, pressure
from flograph.engine.cache import CacheEntry
from flograph.engine.check import Finding, Report
from flograph.ui import mainwindow as mod
from flograph.ui import app_refresh, edit_commands, what_changed
from flograph.ui.commands import (
    RemovePageCommand, SetLabelCommand, SetOpensAsAppCommand,
)
from flograph.ui.mainwindow import MainWindow
from flograph.ui.report import render

DASHBOARD, REPORT, CANVAS = "dashboard", "report", "canvas"


@pytest.fixture(autouse=True)
def settings(tmp_path, monkeypatch):
    path = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mod, "QSettings",
                        lambda *a, **k: QSettings(path, QSettings.IniFormat))


@pytest.fixture
def make_window(qtbot, registry):
    def make():
        win = MainWindow(registry)
        win.confirm_close = False
        qtbot.addWidget(win)
        return win
    return make


@pytest.fixture
def window(make_window):
    return make_window()


@pytest.fixture
def flow(registry, tmp_path):
    """Writes a flow whose pages are (id, kind, group), and says where."""
    def write(*pages, name="sales", app=True, first="", locked=False):
        graph = Graph()
        node = graph.add_node(registry.instantiate("flograph.viz.card"))
        for page_id, kind, group in pages:
            graph.add_page(Page(id=page_id, title=page_id.title(), kind=kind,
                                group=group, view_mode=locked))
            if kind == DASHBOARD:
                graph.add_tile(page_id, Tile(
                    id=f"t{page_id}", node_id=node.id, port="value",
                    rect=(0, 0, 400, 300)))
        graph.opens_as_app, graph.open_page = app, first
        path = str(tmp_path / f"{name}.flograph")
        save(graph, path)
        return path
    return write


TWO = (("sales", DASHBOARD, ""), ("letter", REPORT, ""))
TWELVE = tuple((f"page {n}", DASHBOARD if n % 3 else REPORT,
                "Sales" if n < 5 else "Finance" if n < 9 else "People")
               for n in range(12))


def _open(window, path, view=""):
    assert window.open_path(path, confirm=False, view=view)
    return window.app_view


def _front(window):
    return window._current_page_id


def _change(window):
    node = next(iter(window.graph.nodes))
    window.undo_stack.push(SetLabelCommand(window.graph, node, "Changed"))


def _save(window, qtbot):
    assert window._save()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)


def _switch(window):
    """The switch there is, under a title bar of our own."""
    return window.app_view.bar.switch


def _names(window):
    """The pages on the bar, as they are called there."""
    return [widget.text() for widget, page in window.app_view.bar.pages._parts
            if page is not None]


# ------------------------------------------------------- which view it opens

def test_a_flow_that_opens_as_an_app_shows_only_its_pages(window, flow):
    view = _open(window, flow(*TWO))
    assert view.on and _front(window) == "sales"
    assert not view.bar.isHidden()
    assert window.page_bar_host.isHidden()
    assert not [d for d in window._model_docks if not d.isHidden()]
    assert _names(window) == ["Sales", "Letter"]


def test_any_other_flow_opens_as_before(window, flow):
    view = _open(window, flow(*TWO, app=False))
    assert not view.on and _front(window) is None
    assert view.bar.isHidden() and not window.page_bar_host.isHidden()
    # and it can be looked at as others would see it
    _switch(window).app.click()
    assert view.on and _front(window) == "sales"
    _switch(window).edit.click()
    assert not view.on and _front(window) is None


@pytest.mark.parametrize("app, view, on", [
    (True, "edit", False), (False, "app", True), (True, "app", True)])
def test_what_somebody_says_comes_first(window, flow, app, view, on):
    assert _open(window, flow(*TWO, app=app), view).on is on


@pytest.mark.parametrize("args, view", [
    (["sales.flograph"], ""), ([], ""),
    (["--app", "sales.flograph"], "app"),
    (["sales.flograph", "--edit"], "edit"),
    (["open", "--app", "sales.flograph"], "app"),
    (["open", "sales.flograph", "--edit"], "edit")])
def test_the_view_a_command_names(args, view, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert opening.view_asked_for(args) == view
    assert opening.asked_for(args) == (
        str(tmp_path / "sales.flograph") if args else "")


def test_the_window_opens_in_the_view_of_the_command(window, flow):
    app._begin(window, flow(*TWO), "edit")
    assert window._project_path and not window.app_view.on


@pytest.mark.parametrize("args, code", [
    (["--app", "a.flograph"], 0), (["a.flograph", "--edit"], 0),
    (["--app"], 2), (["--other", "a.flograph"], 2)])
def test_open_takes_a_file_and_a_view(monkeypatch, capsys, args, code):
    monkeypatch.setattr("flograph.app.main", lambda: 0)
    assert cli.main(["open", *args]) == code
    assert ("Usage" in capsys.readouterr().err) is (code == 2)


def test_it_opens_on_the_chosen_page(window, flow):
    _open(window, flow(*TWO, first="letter"))
    assert _front(window) == "letter"


def test_the_chosen_page_was_deleted(window, flow):
    view = _open(window, flow(*TWO, first="gone"))
    assert view.on and _front(window) == "sales"


def test_a_canvas_tab_is_not_a_page_to_show(window, flow):
    _open(window, flow(("part", CANVAS, ""), *TWO, first="part"))
    assert _front(window) == "sales"
    assert _names(window) == ["Sales", "Letter"]


def test_a_report_can_be_the_first(window, flow):
    _open(window, flow(("letter", REPORT, ""), ("sales", DASHBOARD, "")))
    assert _front(window) == "letter"
    assert window._dashboard_pages["letter"].view_mode()


@pytest.mark.parametrize("pages", [(), (("part", CANVAS, ""),)])
def test_without_a_page_it_opens_for_editing_and_says_so(
        window, flow, monkeypatch, pages):
    said = []
    monkeypatch.setattr(window.page_notice, "say_once",
                        lambda key, text, button=None: said.append(text))
    view = _open(window, flow(*pages))
    assert not view.on and _front(window) is None
    assert "This flow has no page to show yet." in said
    assert not window.page_bar_host.isHidden()


def test_another_flow_after_it_is_shown_in_its_own_way(window, flow):
    docks = [d for d in window._model_docks if not d.isHidden()]
    view = _open(window, flow(*TWO))
    _open(window, flow(*TWO, name="other", app=False))
    assert not view.on and not window.page_bar_host.isHidden()
    assert [d for d in window._model_docks if not d.isHidden()] == docks
    _open(window, flow(*TWO))
    assert view.on
    window._new_project()
    assert not view.on and view.bar.isHidden()
    assert window.action_new.isEnabled()


# ------------------------------------------------------ what this PC chose

def test_who_saved_it_in_editing_gets_it_for_editing(
        window, make_window, flow, qtbot):
    path = flow(*TWO)
    view = _open(window, path)
    view.leave()
    _change(window)
    _save(window, qtbot)
    assert not _open(make_window(), path).on


def test_looking_how_it_is_made_changes_nothing(window, make_window, flow):
    path = flow(*TWO)
    _open(window, path).leave()
    assert _open(make_window(), path).on


def test_what_is_saved_on_the_pages_is_no_choice(
        window, make_window, flow, qtbot):
    path = flow(*TWO)
    view = _open(window, path)
    _change(window)
    _save(window, qtbot)
    view.leave()                    # and nothing was changed there
    _save(window, qtbot)
    assert _open(make_window(), path).on


def test_who_set_the_tick_goes_on_editing(
        window, make_window, flow, monkeypatch, qtbot):
    monkeypatch.setattr(mod.QMessageBox, "exec", lambda box: 0)
    path = flow(*TWO, app=False)
    view = _open(window, path)
    view._set_opens_as_app(True)
    view.enter()                    # to look, and it is saved from there
    _save(window, qtbot)
    other = make_window()
    assert not _open(other, path).on
    assert other.graph.opens_as_app


def test_a_copy_takes_the_choice_along(
        window, make_window, flow, qtbot, tmp_path, monkeypatch):
    path = flow(*TWO)
    _open(window, path, "edit")
    _change(window)
    _save(window, qtbot)
    copy = str(tmp_path / "copy.flograph")
    monkeypatch.setattr(mod.QFileDialog, "getSaveFileName",
                        lambda *a, **k: (copy, ""))
    assert window._save_as()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)
    assert not _open(make_window(), copy).on


def test_a_copy_made_while_reading_opens_the_same_way(
        window, make_window, flow, qtbot, tmp_path, monkeypatch):
    _open(window, flow(*TWO))
    copy = str(tmp_path / "copy.flograph")
    monkeypatch.setattr(mod.QFileDialog, "getSaveFileName",
                        lambda *a, **k: (copy, ""))
    assert window._save_as()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)
    assert _open(make_window(), copy).on


def test_the_same_file_by_another_name_is_the_same_choice(
        window, make_window, flow, qtbot):
    path = flow(*TWO)
    _open(window, path, "edit")
    _change(window)
    _save(window, qtbot)
    folder, name = os.path.split(path)
    around = os.path.join(folder, "x", "..", name)
    assert _open(make_window(), path).on is False
    assert make_window().app_view._opens_as_app(around, "") is False


def test_an_unsaved_version_goes_by_its_file(window, flow, qtbot):
    """What a crash left behind: a reader's opens as an app, one's own in
    editing, and so does one that never had a file."""
    path = flow(*TWO)

    def left(at):
        graph = Graph()
        graph.add_page(Page(id="sales", title="Sales"))
        graph.opens_as_app = True
        window.show_unsaved_graph(graph, at, "sales", "")
        return window.app_view.on
    assert left(path) and not left(None)
    window.app_view.leave()
    _open(window, path, "edit")
    _change(window)
    _save(window, qtbot)
    assert not left(path)


# --------------------------------------------------- which page in editing

def test_editing_opens_where_this_pc_left_it(window, make_window, flow):
    path = flow(*TWO, app=False, first="sales")
    _open(window, path)
    assert _front(window) == "sales"        # nothing to go by yet
    window.page_bar.select_page("letter")
    other = make_window()
    _open(other, path)
    assert _front(other) == "letter"
    other.page_bar.select_page(None)
    third = make_window()
    _open(third, path)
    assert _front(third) is None


def test_reading_leaves_that_alone(window, make_window, flow):
    path = flow(*TWO)
    _open(window, path, "edit")
    window.page_bar.select_page("letter")
    window.app_view.enter()
    window.page_bar.select_page("sales")
    other = make_window()
    _open(other, path, "edit")
    assert _front(other) == "letter"


# ------------------------------------------------------------ there and back

@pytest.mark.parametrize("custom_frame", [True, False])
def test_editing_is_as_it_was_left(make_window, flow, qtbot, custom_frame):
    settings = mod.QSettings("flograph", "flograph")
    settings.setValue("window/custom_frame", custom_frame)
    settings.sync()
    window = make_window()
    window.resize(1400, 900)
    window.show()
    view = _open(window, flow(*TWO), "edit")
    window.log_dock.close()
    window._dock_host.resizeDocks([window.properties_dock], [420],
                                  mod.Qt.Horizontal)
    window._dock_host.resizeDocks([window.inspector_dock], [260],
                                  mod.Qt.Vertical)
    window.view.set_zoom(0.7)

    def state():
        # one behind the tab of another has no size to speak of
        return ({d.objectName(): (d.isHidden(), None if d.visibleRegion(
                 ).isEmpty() else d.size().toTuple())
                 for d in window._model_docks},
                round(window.view.zoom, 3), window._canvas_stack.size(),
                window._run_toolbar and window._run_toolbar.isHidden(),
                window._menu_root.isHidden(),
                window._zoom_indicator.isHidden(),
                window.resource_monitor.isHidden())

    def settled():
        """How it stands once it looks the same twice in a row."""
        seen = []
        qtbot.waitUntil(lambda: seen.append(state())
                        or seen[-2:-1] == seen[-1:], timeout=20000)
        return seen[-1]
    before = settled()
    view.enter()
    assert settled() != before and _front(window) == "sales"
    window.page_bar.select_page("letter")
    settled()
    view.leave()
    assert settled() == before
    assert _front(window) is None


def test_it_goes_back_to_the_page_it_was_entered_from(window, flow):
    view = _open(window, flow(*TWO), "edit")
    window.page_bar.select_page("letter")
    view.enter()
    assert _front(window) == "letter"           # it is there to see already
    window.page_bar.select_page("sales")
    view.leave()
    assert _front(window) == "letter"


def test_who_looked_how_it_is_made_comes_back_to_the_same_page(window, flow):
    view = _open(window, flow(*TWO))
    window.page_bar.select_page("letter")
    _switch(window).edit.click()
    assert _front(window) is None and not view.on
    _switch(window).app.click()
    assert view.on and _front(window) == "letter"


# ---------------------------------------------- App or Edit, in the title bar

def test_the_switch_is_in_the_same_place_in_both_views(window, flow, qtbot):
    view, bar, switch = _open(window, flow(*TWO)), window._title_bar, \
        _switch(window)
    window.resize(1200, 700)
    window.show()

    def place():
        bar.layout().activate()
        return switch.mapTo(window, switch.rect().topLeft()), switch.size()
    there = place()
    assert switch.isVisible() and switch.app.isChecked()
    for button, on in ((switch.edit, False), (switch.app, True),
                       (switch.app, True)):
        button.click()
        assert view.on is on and button.isChecked()
        assert place() == there
        assert switch.app.toolTip() and switch.edit.toolTip()


def test_a_flow_without_a_page_says_so_on_the_switch(window, flow, qtbot):
    view, switch = _open(window, flow(("plan", CANVAS, ""))), _switch(window)
    assert not view.on and not switch.app.isEnabled()
    assert switch.app.toolTip() == "This flow has no page to show yet."
    window.graph.add_page(Page(id="new", title="New", kind=DASHBOARD))
    qtbot.waitUntil(switch.app.isEnabled, timeout=5000)
    switch.app.click()
    assert view.on and _front(window) == "new"
    window.graph.remove_page("new")         # the last one goes, and so it does
    view.show_state()                       # and the switch with it, at once
    assert not view.on
    assert switch.edit.isChecked() and not switch.app.isEnabled()


def test_there_is_no_switch_without_a_flow_on_screen(window, flow):
    window.show_start_screen()
    assert _switch(window).isHidden()
    _open(window, flow(*TWO))
    assert not _switch(window).isHidden()


def test_the_title_bar_has_the_buttons_of_the_view_that_is_on(window, flow):
    view, bar = _open(window, flow(*TWO)), window._title_bar
    reading = (view.bar.menu_btn, view.bar.refresh, view.bar.export)
    editing = (bar._menu_btn, bar._run_btn, bar._reset_btn)
    for on in (True, False, True):
        if on is not view.on:
            (view.enter if on else view.leave)()
        for button in (*reading, *editing):
            assert button.parent() is bar and button.toolTip()
        assert [not button.isHidden() for button in reading] == [on] * 3
        assert [not button.isHidden() for button in editing] == [not on] * 3
    bar.set_compact(True)                   # Hide Button Text
    for button in reading[1:]:
        assert button.toolButtonStyle() == Qt.ToolButtonIconOnly


def test_under_the_system_s_title_bar(make_window, flow, tmp_path):
    """It takes no buttons: the app view has them on its own bar, and editing
    has the switch on the toolbar."""
    QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat).setValue(
        "window/custom_frame", False)
    window = make_window()
    assert getattr(window, "_title_bar", None) is None
    view = _open(window, flow(*TWO))
    there, toolbar = view._switches
    bar = view.bar
    for widget in (there, bar.refresh, bar.export, bar.menu_btn, bar.save):
        assert widget.parent() is bar
    assert there.app.isChecked() and toolbar.app.isChecked()
    there.edit.click()
    assert not view.on and bar.isHidden()
    assert window._run_toolbar.isAncestorOf(toolbar)
    assert toolbar.isVisibleTo(window._run_toolbar)
    assert there.edit.isChecked() and toolbar.edit.isChecked()
    toolbar.app.click()
    assert view.on and window._run_toolbar.isHidden()
    _change(window)
    view.show_state()
    assert bar.save.isVisibleTo(bar)


def test_the_pages_are_locked_only_while_it_is_on(window, flow):
    view = _open(window, flow(*TWO))
    pages = window._dashboard_pages
    assert all(pages[p].view_mode() for p in ("sales", "letter"))
    assert not any(page.view_mode for page in window.graph.pages.values())
    assert window.undo_stack.isClean()
    # a tile that was made big and small again tells the page to change
    window.graph.set_page_maximized_tile("sales", "tsales")
    window.graph.set_page_maximized_tile("sales", None)
    assert pages["sales"].view_mode()
    view.leave()
    assert not any(pages[p].view_mode() for p in ("sales", "letter"))


def test_the_canvas_can_not_be_gone_to(window, flow):
    _open(window, flow(*TWO, ("part", CANVAS, "")))
    node = next(iter(window.graph.nodes))
    for go in (lambda: window.page_bar.select_page(None),
               lambda: window.page_bar.select_page("part"),
               window._onto_the_canvas,
               lambda: window._navigate_to("node", node, keyboard=True),
               lambda: window.open_node_window(node),
               lambda: window._reveal_dock(window.editor_dock)):
        go()
        assert _front(window) == "sales"
        assert window.editor_dock.isHidden() and not window._node_windows
        assert window._canvas_stack.currentWidget() is \
            window._dashboard_pages["sales"]


def test_pages_that_go_and_come_with_undo(window, flow, qtbot):
    view = _open(window, flow(*TWO, ("costs", DASHBOARD, "")), "edit")

    def remove(page_id):
        window.undo_stack.push(RemovePageCommand(window.graph, page_id))
    remove("costs")
    view.enter()
    assert _names(window) == ["Sales", "Letter"]
    remove("sales")
    qtbot.waitUntil(lambda: _front(window) == "letter", timeout=5000)
    assert _names(window) == []             # one page needs no names
    window.undo_stack.undo()
    window.undo_stack.undo()
    qtbot.waitUntil(lambda: _names(window) == ["Sales", "Letter", "Costs"],
                    timeout=5000)
    for page_id in ("costs", "sales", "letter"):
        remove(page_id)
    qtbot.waitUntil(lambda: not view.on, timeout=5000)
    assert _front(window) is None and window.action_run.isEnabled()


def test_closing_it_keeps_the_panels_for_next_time(
        window, make_window, flow):
    def open_ones(win):
        return [d.objectName() for d in win._model_docks if not d.isHidden()]
    window.log_dock.close()
    before = open_ones(window)
    _open(window, flow(*TWO))
    assert open_ones(window) == []
    window._save_window_state()
    assert open_ones(make_window()) == before


# ----------------------------------------------- the tiles of a locked page

@pytest.fixture
def tile_of(window, registry):
    """`tile_of(type id)`: a tile of it on a page that isn't locked."""
    window.graph.add_page(Page(id="p", title="Board"))
    window.page_bar.select_page("p")

    def make(kind):
        node = window.graph.add_node(registry.instantiate(kind))
        window.graph.add_tile("p", Tile(id=node.id, node_id=node.id,
                                        rect=(0, 0, 500, 300)))
        return window._dashboard_pages["p"].scene.tile_items[node.id]
    return make


@pytest.mark.parametrize("lock", ["the page", "the app view"])
def test_nothing_on_a_locked_page_adds_to_it_or_sets_it_up(
        window, tile_of, lock):
    panel = tile_of("flograph.input.input_panel")._control_widget
    form = tile_of("flograph.input.user_form")._control_widget
    sheet = tile_of("flograph.io.table")._sheet_host()

    def offered():
        return (not panel._setup.isHidden(), sheet.can_chart(),
                sheet.can_pivot(), "Properties" in form._empty_hint.text(),
                "Properties" in panel._hint_words.text())
    assert offered() == (True,) * 5

    def turn(on):
        if lock == "the page":
            window._set_page_view_mode("p", on)
        else:
            window.app_view.enter() if on else window.app_view.leave()
    turn(True)
    assert offered() == (False,) * 5
    late = tile_of("flograph.input.input_panel")._control_widget
    assert late._setup.isHidden()
    turn(False)
    assert offered() == (True,) * 5


# --------------------------------------------- what is said while reading

def test_a_tile_without_a_result_names_the_button_there_is(window, flow):
    view = _open(window, flow(*TWO), "edit")
    window.page_bar.select_page("sales")
    tile = window._dashboard_pages["sales"].scene.tile_items["tsales"]
    editing = tile._placeholder.text()
    assert editing.startswith("Run the flow")
    view.enter()
    assert "Press Refresh" in tile._placeholder.text()
    view.leave()
    assert tile._placeholder.text() == editing


def test_an_embed_without_a_result_asks_for_no_run(window, flow):
    view = _open(window, flow(*TWO))
    [node] = window.graph.nodes.values()

    def said():
        return render.by_label(window.graph, window.engine.cache)(
            node.label, "")[1]
    assert "nothing to show here" in said()
    view.leave()
    assert "run the flow" in said()


def test_a_step_that_is_clicked_in_a_list_brings_its_page(
        window, flow, registry):
    _open(window, flow(("letter", REPORT, ""), ("sales", DASHBOARD, "")))
    [node] = window.graph.nodes
    window._go_to_node(node)
    assert _front(window) == "sales"
    aside = window.graph.add_node(registry.instantiate("flograph.io.table"))
    window._go_to_node(aside.id)
    assert _front(window) == "sales"
    assert window.status_message() == "No page shows Table."


#: Hands on what is in its file. It waits while there is a "wait" beside it,
#: stops while there is a "down", and loses something while there is a "less".
READS = '''
NODE = {"label": "Reads", "category": "Test", "outputs": [("value", "any")]}
PARAMS = [{"name": "where", "type": "string", "default": ""}]
def run(ctx):
    import time
    from pathlib import Path
    folder = Path(ctx.params["where"])
    while (folder / "wait").exists():
        ctx.check_cancelled()
        time.sleep(0.01)
    if (folder / "down").exists():
        raise ConnectionError("nobody there")
    if (folder / "less").exists():
        ctx.lost("2 of 9 rows were left out")
    return {"value": int((folder / "now").read_text())}
'''


class Reading:
    """The app view on a page with two steps and a button for each thing one
    can do. Totals writes a file, and no page shows it."""

    def __init__(self, window, qtbot, folder):
        self.window, self.qtbot, self.folder = window, qtbot, folder
        self.said = []
        window.engine.max_workers = 4       # also where there is one core
        tell = window._status_label.setText
        window._status_label.setText = lambda text: (
            self.said.append(text), tell(text))
        self.orders, self.rates = map(self._reads, ("Orders", "Rates"))
        self.sales = self.add("flograph.io.read_csv", "Sales",
                              path=str(folder / "sales.csv"))
        (folder / "sales.csv").write_text("n\n1\n")
        self.totals = self.add("flograph.io.write_csv", "Totals",
                               path=str(folder / "totals.csv"))
        window.graph.connect(self.sales.id, "table", self.totals.id, "table")
        for page in (Page(id="p", title="Board"),
                     Page(id="c", title="Work", kind=CANVAS)):
            window.graph.add_page(page)
        for node in (self.orders, self.rates):
            self.tile(node)
        window.engine.run_all()
        self.idle()

    def add(self, code, label, **settings):
        graph = self.window.graph
        node = graph.add_node(
            self.window.registry.instantiate(code)
            if code.startswith("flograph.")
            else NodeInstance.create(parse_spec(code, "user.test")))
        graph.set_label(node.id, label)
        for name, value in settings.items():
            graph.set_param(node.id, name, value)
        return node

    def _reads(self, label):
        (self.folder / label).mkdir()
        (self.folder / label / "now").write_text("1")
        return self.add(READS, label, where=str(self.folder / label))

    def tile(self, node, page="p"):
        self.window.graph.add_tile(page, Tile(
            id=node.id, node_id=node.id, rect=(0, 0, 300, 200)))

    def button(self, action, **settings):
        node = self.add("flograph.util.action_button", "Press me",
                        action=action, **settings)
        self.tile(node)
        return node

    def idle(self):
        engine = self.window.engine
        self.qtbot.waitUntil(lambda: not (
            engine.active or engine.pending_request
            or self.window.app_view.fresh.running), timeout=30000)

    def press(self, button):
        """The button on the page. What the status line says at the end."""
        page = self.window._dashboard_pages["p"]
        page.scene.button_fired.emit(button.id)
        self.idle()
        return self.window.status_message()


@pytest.fixture
def reading(window, qtbot, tmp_path):
    made = Reading(window, qtbot, tmp_path)
    window.app_view.enter()
    made.idle()
    made.said.clear()
    return made


@pytest.mark.parametrize("on", [True, False], ids=["reading", "editing"])
def test_a_button_runs_the_whole_flow_with_what_writes(reading, on):
    """The owner is told to put one on the page for that."""
    if not on:
        reading.window.app_view.leave()
    file = reading.folder / "totals.csv"
    file.unlink()
    whole = reading.button("Run whole flow")
    assert reading.press(whole) == "Run finished" and file.exists()
    file.unlink()
    reading.press(reading.button("Run nodes", targets="Totals"))
    assert file.exists()


def test_a_button_shows_what_it_has_just_written(reading):
    """Or the page has a figure from before the file was written."""
    window, file = reading.window, reading.folder / "totals.csv"
    back = reading.add("flograph.io.read_csv", "Back", path=str(file))
    reading.tile(back)
    whole = reading.button("Run whole flow")
    only = reading.button("Run nodes", targets="Totals")

    def after(button, number):
        (reading.folder / "sales.csv").write_text(f"n\n{number}\n")
        reading.press(button)
        assert file.read_text().split() == ["n", str(number)]
        [shown] = window.engine.cache.get(back.id).outputs["table"]["n"]
        return shown, window.app_view.fresh.behind("p")
    assert after(whole, 22) == (22, False)
    # one that writes the file and leaves the step that reads it says so
    assert after(only, 333) == (22, True)
    assert after(whole, 4444) == (4444, False)


def test_no_step_is_spoken_of_to_a_reader(reading):
    """Nor F8, nor the canvas: they have none of them."""
    whole = reading.button("Run whole flow")
    some = reading.button("Run nodes", targets="Orders\nRates")
    for label in ("Orders", "Rates"):
        (reading.folder / label / "wait").write_text("")
    page = reading.window._dashboard_pages["p"]
    page.scene.button_fired.emit(some.id)
    engine = reading.window.engine
    reading.qtbot.waitUntil(lambda: {reading.orders.id, reading.rates.id}
                            <= set(reading.window._run_inflight),
                            timeout=30000)
    reading.window._status_stands_until = 0.0
    reading.window._run_last_output = 0.0       # and nothing said for hours
    reading.window._update_run_status()
    running = reading.window.status_message()
    page.scene.button_fired.emit(whole.id)      # and more of it, meanwhile
    for label, how in (("Orders", "down"), ("Rates", "less")):
        (reading.folder / label / how).write_text("")
        (reading.folder / label / "wait").unlink()
    reading.idle()
    assert "Orders" in running and "Rates" in running
    assert running.endswith("Stop ends it")
    assert reading.window.status_message().startswith(
        "Run finished with errors: Orders stopped, something was left out in "
        "Rates")
    assert any("runs too" in line for line in reading.said)
    for line in reading.said:
        assert not re.search(r"\b(steps?|nodes?|canvas|F8|Cancel)\b", line), \
            line
    reading.window.app_view.leave()
    engine.run_all()
    reading.idle()
    assert "F8" in reading.window.status_message()


#: Does something that nobody can take back, and counts how often. It has
#: done it as well when it stops for a "down".
SENDS = '''
NODE = {"label": "Sends", "category": "Test", "inputs": [("a", "any")],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "where", "type": "string", "default": ""}]
def run(ctx, a):
    from pathlib import Path
    folder = Path(ctx.params["where"])
    with (folder / "sent").open("a") as file:
        file.write("once\\n")
    if (folder / "down").exists():
        raise ConnectionError("taken, and refused")
    return {"value": len(a)}
'''
EVERYTHING = "Orders\nRates\nSales\nTotals\nBack\nMail\nPost"
#: every way to have something run from a page
WAYS = {
    "nodes": dict(action="Run nodes", targets=EVERYTHING),
    "nodes and what follows": dict(
        action="Run nodes", targets="Orders\nSales\nBack", downstream=True),
    "frame": dict(action="Run frame", frame_title="All of it"),
    "whole flow": dict(action="Run whole flow"),
    "Refresh": None,
}


def _double_click(widget, at, between):
    """What Qt makes of one: the second press is an event of its own. A quick
    flow is through by then (`between`)."""
    at = QPointF(at)
    for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                 QEvent.MouseButtonDblClick, QEvent.MouseButtonRelease):
        held = (Qt.NoButton if kind == QEvent.MouseButtonRelease
                else Qt.LeftButton)
        QApplication.sendEvent(widget, QMouseEvent(
            kind, at, widget.mapToGlobal(at), Qt.LeftButton, held,
            Qt.NoModifier))
        if between is not None:
            between()


class Sending:
    """Mail sends what Sales has. Totals writes that to a file, Back reads the
    file, and Post sends what is in it, so it comes in a later part."""

    def __init__(self, reading, way):
        self.reading, self.window = reading, reading.window
        self.folder, self.number = reading.folder, 10
        graph = self.window.graph
        back = reading.add("flograph.io.read_csv", "Back",
                           path=str(self.folder / "totals.csv"))
        for label, above in (("Mail", reading.sales), ("Post", back)):
            (self.folder / label).mkdir()
            node = reading.add(SENDS, label, where=str(self.folder / label))
            graph.connect(above.id, "table", node.id, "a")
            reading.tile(node)
        self.button = None
        if WAYS[way] is not None:
            self.button = reading.button(**WAYS[way])
            graph.move_node(self.button.id, (9000, 9000))
        graph.add_frame(Frame(id="f", title="All of it",
                              rect=(-500, -500, 3000, 3000)))
        self.window.engine.run_all()
        reading.idle()
        self.sent()

    def sent(self):
        """How often Mail and Post have sent since this was last asked."""
        counts = []
        for label in ("Mail", "Post"):
            file = self.folder / label / "sent"
            counts.append(len(file.read_text().split())
                          if file.exists() else 0)
            file.unlink(missing_ok=True)
        return counts

    def news(self):
        self.number += 1
        (self.folder / "sales.csv").write_text(f"n\n{self.number}{'0' * self.number}\n")

    def press(self):
        if self.button is None:
            self.window.app_view.action_refresh.trigger()
        else:
            self.window._dashboard_pages["p"].scene.button_fired.emit(
                self.button.id)

    def double_click(self, between=None):
        if self.button is None:
            refresh = self.window.app_view.bar.refresh
            _double_click(refresh, refresh.rect().center(), between)
            return
        page = self.window._dashboard_pages["p"]
        [tile] = [item for item in page.scene.tile_items.values()
                  if item.tile.node_id == self.button.id]
        page.view.centerOn(tile)
        _double_click(page.view.viewport(), page.view.mapFromScene(
            tile.sceneBoundingRect().center()), between)

    def until(self, done):
        self.reading.qtbot.waitUntil(done, timeout=30000)


@pytest.mark.parametrize("way", WAYS)
def test_what_is_sent_is_sent_once_from_one_press(reading, way):
    """Whatever button it is, and whatever happens while it runs."""
    flow = Sending(reading, way)
    fresh, slow = reading.window.app_view.fresh, flow.folder / "Orders/wait"

    flow.news()
    flow.press()
    reading.idle()
    assert flow.sent() == [1, 1]
    assert reading.window.status_message().startswith("Run finished")

    for between in (None, reading.idle):
        flow.news()
        flow.double_click(between)
        reading.idle()
        assert flow.sent() == [1, 1] and not fresh.behind("p")

    flow.news()                         # pressed again, as nothing happens
    slow.write_text("")
    flow.press()
    flow.until(lambda: (flow.folder / "Mail/sent").exists())
    flow.press()
    assert reading.window.status_message().endswith(" is running already")
    flow.double_click() if flow.button else flow.press()
    slow.unlink()
    reading.idle()
    assert flow.sent() == [1, 1]

    flow.news()                         # stopped after Mail has sent
    slow.write_text("")
    flow.press()
    flow.until(lambda: (flow.folder / "Mail/sent").exists())
    reading.window.app_view.action_stop.trigger()
    slow.unlink()
    reading.idle()
    assert flow.sent() == [1, 0]

    flow.news()                         # Mail stops after it has sent
    (flow.folder / "Mail/down").write_text("")
    flow.press()
    reading.idle()
    assert flow.sent() == [1, 1]
    said = reading.window.status_message()
    assert said.startswith("Run finished with errors: Mail stopped")


def test_what_a_part_with_nothing_to_do_leaves_on_the_line(reading):
    """The file is as it was, so that nothing is left for the second part."""
    flow = Sending(reading, "whole flow")
    graph = reading.window.graph
    graph.set_param(flow.button.id, "clear_cache", False)
    [mail] = [nid for nid, n in graph.nodes.items() if n.label == "Mail"]
    for down, said in ((False, "Run finished"),
                       (True, "Run finished with errors: Mail stopped")):
        if down:
            (flow.folder / "Mail/down").write_text("")
        graph.mark_dirty(mail)
        assert reading.press(flow.button).startswith(said)
        assert flow.sent() == [1, 0]
    # and with nothing to do in any part it says that
    (flow.folder / "Mail/down").unlink()
    reading.press(flow.button)
    assert reading.press(flow.button).startswith("Nothing new to run")


@pytest.mark.parametrize("way", [way for way in WAYS if WAYS[way]])
def test_a_double_click_is_one_press_in_editing_too(reading, way):
    flow = Sending(reading, way)
    reading.window.app_view.leave()
    for between in (None, reading.idle):
        flow.news()
        flow.double_click(between)
        reading.idle()
        assert max(flow.sent()) == 1


def test_refresh_is_one_press_while_its_key_is_held(reading):
    """And it says that it is running, where the button is a Stop."""
    refresh = reading.window.app_view.action_refresh
    assert not refresh.autoRepeat()
    slow = reading.folder / "Orders/wait"
    slow.write_text("")
    refresh.trigger()
    assert refresh.isEnabled()
    refresh.trigger()
    assert reading.window.status_message() == "Refresh is running already"
    slow.unlink()
    reading.idle()


@pytest.fixture
def plans(monkeypatch):
    made, real = [], app_refresh.page_run.plan
    monkeypatch.setattr(app_refresh.page_run, "plan",
                        lambda *a, **k: made.append(1) or real(*a, **k))
    return made


def test_a_pick_works_out_once_who_reads_a_file(reading, plans):
    """That looks at the whole flow, and is asked for twice in a pick."""
    fresh = reading.window.app_view.fresh
    steps = [reading.sales.id, reading.totals.id]
    for _pick in range(2):
        plans.clear()
        for _question in range(2):
            fresh.running_only(steps)
        assert len(plans) == 1
        reading.qtbot.waitUntil(lambda: fresh._after is None, timeout=30000)
    fresh.running_only(steps)
    plans.clear()
    reading.window.graph.set_param(     # it writes another file now
        reading.totals.id, "path", str(reading.folder / "other.csv"))
    fresh.running_only(steps)
    assert len(plans) == 1


def test_why_nothing_ran_is_said_without_steps(reading):
    reading.window.graph.set_active(reading.orders.id, False)
    reading.window.graph.mark_dirty(reading.orders.id)
    again = reading.button("Run nodes", targets="Orders", clear_cache=False)
    assert reading.press(again) \
        == "Nothing ran: part of the flow is switched off"
    reading.window.app_view.leave()
    assert reading.press(again) == "Nothing ran: 1 node is switched off"


def test_what_leads_to_a_canvas_says_so(reading):
    """A reader has no canvas, and a click that does nothing looks broken."""
    window = reading.window
    there = reading.button("Go to page", page="c")
    assert reading.press(there) == "Work is not one of the pages here"
    assert _front(window) == "p"
    window.show_status("")
    window._follow_page_link("page:work")
    assert window.status_message() == "Work is not one of the pages here"
    window._follow_page_link("page:Gone")
    assert window.status_message() == "No page for the link “page:Gone”"
    window.app_view.leave()
    reading.press(there)
    assert _front(window) == "c"


def test_the_owner_is_told_what_leads_nowhere(reading):
    window = reading.window
    assert "nowhere" not in window.app_view.about_others().text()
    reading.button("Go to page", page="p")
    reading.button("Go to page", page="c")
    said = window.app_view.about_others().text()
    assert said.endswith("For them, Press me leads nowhere: Work is not "
                         "among the pages they see.")
    window.graph.add_page(Page(
        id="r", title="Letter", kind=REPORT,
        body="[there](page:Work) [and here](page:Board)"))
    said = window.app_view.about_others().text()
    assert "For them, Press me and a link on Letter lead nowhere: Work" in said


def test_so_does_a_link_in_a_text_on_a_dashboard(reading):
    window = reading.window
    for kind, label in (("util.note", "Read me"), ("viz.report_card", "Card")):
        reading.tile(reading.add(f"flograph.{kind}", label,
                                 text="[one](page:Board), [two](page:Work)"))
    # one that is on no page is seen by nobody
    reading.add("flograph.util.note", "Mine", text="[there](page:Work)")
    said = window.app_view.about_others().text()
    assert said.endswith("For them, a link on Read me and a link on Card lead "
                         "nowhere: Work is not among the pages they see.")


def test_nothing_is_said_of_a_canvas(window, flow):
    view = _open(window, flow(*TWO))
    for page, kind in (("sales", "copy"), ("letter", "copy")):
        window.page_bar.select_page(page)
        assert edit_commands._why_not_the_canvas(window, None, kind) \
            == ": this page is locked."
    view.leave()
    window.page_bar.select_page("letter")
    assert "canvas" in edit_commands._why_not_the_canvas(
        window, None, "copy")


def test_what_changed_names_what_there_is(window, flow, monkeypatch):
    """Its notice says what to do, and there is no Tools menu here."""
    view, changed = _open(window, flow(*TWO)), window.what_changed
    [node] = window.graph.nodes
    window.engine.cache.before[node] = CacheEntry(outputs={}, wall_time=0.0)
    changed._news = report = Report(window._project_path, "")
    report.findings[node] = Finding(node, "Total", "", "moved")
    monkeypatch.setattr(what_changed, "example", lambda *a: "")
    assert "Press Refresh to update" in changed._second_line()
    monkeypatch.setattr(what_changed, "in_short", lambda *a, **k: "Two.")
    monkeypatch.setattr(what_changed, "_is_news", lambda report: False)
    monkeypatch.setattr(Report, "exit_code", lambda report: 1)
    changed.quick = False
    changed._tell(report)
    assert window.status_message() == "Two. See What Changed in the menu."
    view.leave()
    assert "Run the flow to update" in changed._second_line()
    changed._tell(report)
    assert "Tools" in window.status_message()


# ------------------------------------------------------------------- the bar

def test_one_page_needs_no_bar_of_pages(window, flow):
    view = _open(window, flow(("sales", DASHBOARD, "")))
    assert view.on and _names(window) == []
    assert not view.bar.pages.list_btn.isVisibleTo(view.bar)


def test_pages_stand_in_their_groups(window, flow):
    _open(window, flow(*TWELVE))
    parts = [(widget.objectName(), widget.text() if hasattr(
        widget, "text") else "") for widget, _ in
        window.app_view.bar.pages._parts]
    assert [text for name, text in parts if name == "group_name"] \
        == ["Sales", "Finance", "People"]
    assert [name for name, _ in parts].count("group_line") == 2
    assert len(_names(window)) == 12


@pytest.mark.parametrize("width", [700, 800, 640])
def test_what_does_not_fit_is_in_a_list(window, flow, qtbot, width):
    view = _open(window, flow(*TWELVE))
    window.show()
    window.resize(width, 700)
    qtbot.waitUntil(lambda: view.bar.width() == window.width(), timeout=5000)
    strip = view.bar.pages
    view.show_state()
    qtbot.waitUntil(lambda: bool(strip.left_out), timeout=5000)
    shown = [page.id for widget, page in strip._parts
             if page is not None and not widget.isHidden()]
    hidden = [page.id for page in strip.left_out]
    assert shown + hidden == [page_id for page_id, *_ in TWELVE]
    assert strip.list_btn.text() == f"{len(hidden)} more"
    # nothing lies outside, or over something else
    row = [w for w, _ in strip._parts if not w.isHidden()] + [strip.list_btn]
    for left, right in zip(row, row[1:]):
        assert left.geometry().right() < right.geometry().left()
    assert row[-1].geometry().right() <= strip.width()
    export = view.bar.export
    assert export.geometry().right() <= window._title_bar.width()

    menu = strip.list_btn.menu()
    menu.aboutToShow.emit()
    entries = [a for a in menu.actions() if a.isEnabled()
               and not a.isSeparator()]
    assert len(entries) == len(hidden)
    entries[-1].trigger()
    assert _front(window) == "page 11"
    view.show_state()
    # the list is called by the page in front now, and marked
    assert strip.list_btn.text() == "Page 11"
    assert strip.list_btn.isChecked()


def test_a_group_is_not_named_without_a_page_of_it(window, flow, qtbot):
    view = _open(window, flow(*TWELVE))
    window.show()
    strip = view.bar.pages
    for width in range(600, 1500, 60):
        window.resize(width, 700)
        qtbot.wait(5)
        row = [name for name in (w.objectName() for w, _ in strip._parts
                                 if not w.isHidden())]
        assert not row or row[-1] == "page_btn"


LONG_NAME = "every open order of the year and why it is late " * 5


def test_long_names_are_cut_and_no_page_is_left_out(window, flow, qtbot):
    view = _open(window, flow(*[(f"{n} {LONG_NAME}", DASHBOARD, LONG_NAME)
                                for n in range(6)]))
    window.show()
    strip = view.bar.pages
    counts = set()
    for width in (440, 600, 1000, 1400, 2400):
        window.resize(width, 700)
        qtbot.waitUntil(lambda: view.bar.width() == window.width(),
                        timeout=5000)
        shown = [page.id for widget, page in strip._parts
                 if page is not None and not widget.isHidden()]
        assert shown + [page.id for page in strip.left_out] \
            == list(window.graph.pages)
        counts.add(len(shown))
        assert strip.list_btn.isHidden() \
            or strip.list_btn.geometry().right() <= strip.width()
    assert min(counts) == 0 and max(counts) > 1
    # and the mouse says what was cut
    for widget, page in strip._parts:
        assert LONG_NAME.strip()[:40] in widget.toolTip().lower(), page


def test_the_page_in_front_is_marked(window, flow, qtbot):
    view = _open(window, flow(*TWO))
    buttons = {page.id: widget for widget, page in view.bar.pages._parts}
    view.show_state()
    assert buttons["sales"].isChecked()
    buttons["letter"].click()
    assert _front(window) == "letter"
    qtbot.waitUntil(lambda: buttons["letter"].isChecked()
                    and not buttons["sales"].isChecked(), timeout=5000)
    buttons["letter"].click()               # and stays so
    assert buttons["letter"].isChecked()


def test_a_page_with_something_behind_has_a_dot(window, flow, monkeypatch):
    view = _open(window, flow(*TWO))
    monkeypatch.setattr(view.fresh, "behind", lambda page: page == "letter")
    view.fresh.changed.emit()
    marks = {page.id: widget.behind for widget, page in
             view.bar.pages._parts}
    assert marks == {"sales": False, "letter": True}


def test_the_words_beside_refresh(window, flow, monkeypatch):
    view, fresh = _open(window, flow(*TWO)), window.app_view.fresh
    words = "Stopped at 14:10: 5 of 9 tiles are still from 5 January"
    monkeypatch.setattr(fresh, "words", words)
    monkeypatch.setattr(fresh, "amber", True)
    fresh.changed.emit()
    assert view.bar.words.full_text() == words
    assert view.bar.words.property("amber") is True
    monkeypatch.setattr(fresh, "words", "")
    fresh.changed.emit()
    assert view.bar.words.isHidden()


def test_when_the_data_of_the_page_was_read(window, flow, monkeypatch):
    view, asked = _open(window, flow(*TWO)), []

    def behind(graph, cache, node_ids):
        asked.append(list(node_ids))
        return data_read.DataRead(first=0.0, last=0.0)
    monkeypatch.setattr(data_read, "behind", behind)
    view.show_state()
    assert view.bar.data_read.full_text().startswith("Data read on ")
    window.page_bar.select_page("letter")
    view.show_state()
    [node] = window.graph.nodes
    assert asked[0] == [node] and asked[-1] == []


def test_refresh_turns_into_stop(window, flow, monkeypatch):
    view, done = _open(window, flow(*TWO)), []
    fresh, button = view.fresh, view.bar.refresh
    monkeypatch.setattr(fresh, "start", lambda: done.append("start"))
    monkeypatch.setattr(fresh, "stop", lambda: done.append("stop"))
    button.click()
    assert done == ["start"] and button.text() == "Refresh"
    monkeypatch.setattr(fresh, "running", True)
    monkeypatch.setattr(fresh, "percent", 42)
    fresh.changed.emit()
    assert button.text().startswith("Stop") and "42%" in button.text()
    button.click()
    assert done == ["start", "stop"]


def test_save_is_there_while_there_is_something_to_keep(
        window, flow, monkeypatch):
    view = _open(window, flow(*TWO))
    button = view.bar.save
    view.show_state()
    assert button.isHidden()
    monkeypatch.setattr(window.keeping, "to_keep",
                        lambda: ["Figures refreshed today at 14:10"])
    view.show_state()
    assert not button.isHidden()
    # the same one as in editing, which says too that a save is going on
    window._title_bar.set_saving(True)
    view.show_state()
    assert button is window._title_bar._save_btn
    assert not button.isHidden() and "Saving" in button.text()


def test_the_export_menu_is_the_page_s(window, flow, monkeypatch):
    from flograph.ui.dashboard import page_export
    view, asked = _open(window, flow(*TWO)), []
    monkeypatch.setattr(page_export, "fill_export_menu",
                        lambda menu, win, page: asked.append(page))
    window.page_bar.select_page("letter")
    view.bar.export.menu().aboutToShow.emit()
    assert asked == ["letter"]


@pytest.mark.parametrize("way, ending", [("PDF…", ".pdf"),
                                         ("HTML…", ".html")])
def test_a_report_from_the_export_menu(window, flow, tmp_path, monkeypatch,
                                       way, ending):
    view = _open(window, flow(("letter", REPORT, "")))
    window.graph.pages["letter"].body = "# Sales\n\n![[Nothing of the kind]]"
    target = tmp_path / f"letter{ending}"
    monkeypatch.setattr(window, "_save_path_for", lambda *a, **k: str(target))
    said = []
    monkeypatch.setattr(mod.QMessageBox, "warning",
                        lambda _win, title, *_: said.append(title))
    view._fill_export()
    [entry] = [a for a in view.bar.export.menu().actions() if a.text() == way]
    entry.trigger()
    assert target.stat().st_size and view.on
    assert len(said) == 1 and "with problems" in said[0]
    # it is over, so the line below no longer says that it is going on
    assert window.status_message() == ""


def test_a_name_with_an_ampersand_is_written_out(window, flow, registry):
    view = _open(window, flow(*TWO))
    page = window.graph.pages["sales"]
    page.title = "Costs & prices"
    view.bar.pages.set_pages(view.pages())
    assert _names(window)[0] == "Costs && prices"       # so Qt shows one


# ------------------------------------------------------------ the title bar

def test_the_title_bar_has_none_of_editing(make_window, flow):
    mod.QSettings("flograph", "flograph").setValue(
        "window/custom_frame", True)
    window = make_window()
    bar, view = window._title_bar, _open(window, flow(*TWO))
    _change(window)
    for button in (bar._menu_btn, bar._run_btn, bar._reset_btn, bar._flo_btn,
                   bar._schedule_btn):
        assert button.isHidden()
    assert bar._project_btn.text() == "sales"
    assert bar._project_btn.testAttribute(
        mod.Qt.WA_TransparentForMouseEvents)
    bar.set_schedule("green", "Every day")
    assert bar._schedule_btn.isHidden()
    view.leave()
    assert not bar._menu_btn.isHidden() and not bar._save_btn.isHidden()
    assert not bar._schedule_btn.isHidden()
    assert not bar._project_btn.testAttribute(
        mod.Qt.WA_TransparentForMouseEvents)


# ------------------------------------------------- what is held in memory

def _with_results(window, sizes):
    """A result of so many bytes for each step, as if in the file."""
    for node_id, size in sizes.items():
        window.engine.cache.put_back(node_id, CacheEntry(
            outputs={}, wall_time=0.0, memory_bytes=size, spilled=True))
        window.graph.set_status(node_id, NodeStatus.DONE)


@pytest.fixture
def three(window, registry, monkeypatch):
    """A slicer fed by a table on one page, a card on a second, and a step
    that no page shows."""
    graph = window.graph
    table, slicer, card, aside = (
        graph.add_node(registry.instantiate(kind)).id for kind in (
            "flograph.io.table", "flograph.viz.slicer", "flograph.viz.card",
            "flograph.viz.show_table"))
    graph.connect(table, "table", slicer, "table")
    for page_id, node_id in (("one", slicer), ("two", card)):
        graph.add_page(Page(id=page_id, title=page_id))
        graph.add_tile(page_id, Tile(id=page_id, node_id=node_id,
                                     rect=(0, 0, 300, 200)))
    window.app_view.enter()
    _with_results(window, {n: 10 * 2**20 for n in graph.nodes})
    return table, slicer, card, aside


def test_the_results_of_all_pages_are_read(window, three, monkeypatch):
    total = 8 * 2**30
    monkeypatch.setattr(pressure, "read_memory", lambda: (0, total, total))
    table, slicer, card, aside = three
    every = list(window.graph.nodes)
    assert window._display_warm_ids(every) == [slicer, table, card]
    window.page_bar.select_page("two")          # the one in front first
    assert window._display_warm_ids(every) == [card, slicer, table]
    assert window._display_warm_ids([card]) == [card]


def test_only_as_far_as_there_is_memory(window, three, monkeypatch):
    table, slicer, _, _ = three
    total = 8 * 2**30
    monkeypatch.setattr(pressure, "read_memory", lambda: (
        total - pressure.LOW_FREE, total, pressure.LOW_FREE + 25 * 2**20))
    # the page in front, whatever it takes, and no more
    assert window._display_warm_ids(list(window.graph.nodes)) \
        == [slicer, table]


def test_undone_ticks_show_at_once(window, flow):
    """The tick is the flow's, so another window's undo has to reach it."""
    _open(window, flow(*TWO, app=False), "edit")
    window.undo_stack.push(SetOpensAsAppCommand(window.graph, True))
    assert window.page_bar.opens_as_app
    window.undo_stack.undo()
    assert not window.page_bar.opens_as_app
