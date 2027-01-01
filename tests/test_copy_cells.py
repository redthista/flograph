"""Ctrl+C copies the selected cells, and Ctrl+X never takes a step out of the
flow, wherever the keyboard is.

Edit > Copy and Cut have window-wide shortcuts, so Qt runs them before a table
sees the key. They used to act on the steps selected on the canvas for
everything that is not a text box: Ctrl+C in a table put a step on the
clipboard, and Ctrl+X took it out of the flow, on a dashboard without a word.

The keys here go to the window's own handle (`press`), as a real one does.
Sent to the table itself they never meet the shortcuts, which is how the tests
for the table alone passed while the app failed.
"""
import json
import threading
import time
from types import SimpleNamespace

import pandas as pd
import pytest
from PySide6.QtCore import (
    QEvent, QItemSelectionModel, QMimeData, QPointF, QSettings, Qt,
)
from PySide6.QtGui import (
    QColor, QContextMenuEvent, QImage, QKeySequence, QTextCursor,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDateEdit, QGraphicsProxyWidget,
    QLabel, QLineEdit, QListWidget, QMenu, QPlainTextEdit, QPushButton,
    QSlider, QSpinBox, QTableWidgetItem, QTabWidget, QTreeWidget,
    QTreeWidgetItem, QWidget,
)
from shiboken6 import isValid

from flograph.core import Page, Tile
from flograph.ui import mainwindow as mod, table_copy
from flograph.ui.canvas.node_item import IMAGE_TYPE
from flograph.ui.commands import (
    AddNodeCommand, AddPageCommand, AddTileCommand, RemoveSelectionCommand,
    SetPageViewModeCommand, SetParamCommand,
)
from flograph.ui.dashboard import dashboard_view
from flograph.ui.data_table import DataTableView

CTRL = Qt.ControlModifier
KEEP = "what was there before"
FRAME = pd.DataFrame({"region": ["North", "South", "East"],
                      "code": ["007", "1-2", "012"],
                      "sales": [1234.5678901234, 99.5, float("nan")]})
#: The two cells `pick` selects, and all of them.
CELLS = "South\t1-2"
WHOLE = ("region\tcode\tsales\nNorth\t007\t1234.5678901234\n"
         "South\t1-2\t99.5\nEast\t012\t")


@pytest.fixture
def window(qtbot, registry, tmp_path, monkeypatch):
    ini = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mod, "QSettings",
                        lambda *a, **k: QSettings(ini, QSettings.IniFormat))
    win = mod.MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    win.resize(1400, 900)
    win.show()
    qtbot.waitExposed(win)
    win.activateWindow()
    QApplication.clipboard().clear()
    yield win
    QApplication.clipboard().clear()


@pytest.fixture
def flow(window):
    """A step called Maker, selected on the canvas, and a Show Table on the
    canvas and on a dashboard, showing FRAME."""
    maker = window.graph.add_node(window.registry.instantiate(
        "flograph.util.constant", pos=(0, 0)))
    shown = window.graph.add_node(window.registry.instantiate(
        "flograph.viz.show_table", pos=(300, 0)))
    window.undo_stack.push(AddPageCommand(window.graph,
                                          Page(id="p1", title="Board")))
    window.undo_stack.push(AddTileCommand(
        window.graph, "p1", Tile(id="t1", node_id=shown.id, port="table")))
    window.engine.cache.set(shown.id, {"table": FRAME}, 0.1)
    window._on_table_viewer_node_succeeded(shown.id)
    window.scene.node_items[maker.id].setSelected(True)
    return SimpleNamespace(maker=maker, shown=shown)


def press(window, key, modifiers=CTRL):
    QTest.keyClick(window.windowHandle(), key, modifiers)
    QApplication.processEvents()


def clip() -> str:
    return QApplication.clipboard().text()


def give_keyboard(widget):
    """As a click in it does, on a card or a tile too."""
    proxy = widget.window().graphicsProxyWidget()
    if proxy is not None:
        proxy.scene().views()[0].setFocus(Qt.MouseFocusReason)
        proxy.scene().setFocusItem(proxy)
    widget.setFocus(Qt.MouseFocusReason)
    QApplication.processEvents()
    return widget


def pick(view, cells=((1, 0), (1, 1))):
    give_keyboard(view)
    model = view.selectionModel()
    model.clearSelection()
    for row, col in cells:
        model.select(view.model().index(row, col), QItemSelectionModel.Select)
    QApplication.processEvents()
    return view


def settle(waiting):
    """Until what was put off is shown: that is a table with nothing selected
    in it, so cells picked sooner are lost (ui.catch_up)."""
    until = time.monotonic() + 10
    while waiting() and time.monotonic() < until:
        QApplication.processEvents()
    assert not waiting()


def board(window):
    window._on_current_page_changed("p1")
    page = window._dashboard_pages["p1"]
    settle(lambda: page.scene._stale_tiles)
    return page


# ------------------------------------------------ every place there is a table

def a_card(window, flow):
    card = window.scene.node_items[flow.shown.id]
    settle(lambda: card.deferred_refreshes)
    return pick(card._table_viewer_view)


def a_tile(window, flow):
    return pick(board(window).scene.tile_items["t1"]._table_view)


def a_tile_on_a_locked_page(window, flow):
    window.undo_stack.push(SetPageViewModeCommand(window.graph, "p1", True))
    return a_tile(window, flow)


def a_maximised_tile(window, flow):
    page = board(window)
    page.scene.toggle_fullscreen("t1")
    QApplication.processEvents()
    return pick(next(v for v in page.view.findChildren(DataTableView)
                     if v.isVisible()))


def the_inspector(window, flow):
    window.inspector_dock.show()
    window.inspector_dock.raise_()
    window.inspector_panel.show_node(flow.shown.id)
    page = window.inspector_panel._tabs.currentWidget()
    return pick(page.findChild(DataTableView))


TABLES = [a_card, a_tile, a_tile_on_a_locked_page, a_maximised_tile,
          the_inspector]


@pytest.mark.parametrize("place", TABLES)
def test_a_table_with_the_keyboard_answers_for_its_cells(window, flow, place):
    view = place(window, flow)
    steps, undo = set(window.graph.nodes), window.undo_stack.index()
    picked = window.scene.selected_node_items()

    press(window, Qt.Key_C)
    assert clip() == CELLS

    QApplication.clipboard().setText(KEEP)
    press(window, Qt.Key_X)
    assert set(window.graph.nodes) == steps
    assert clip() == KEEP
    assert window.status_message() == (
        "Nothing cut: this table shows a result. Ctrl+C copies the cells.")

    press(window, Qt.Key_V)
    assert window.status_message() == (
        "Nothing pasted: this table shows a result.")

    # these are for steps, and the one selected is another than the table's
    press(window, Qt.Key_D)
    assert window.status_message() == (
        "Nothing duplicated: this table shows a result.")
    press(window, Qt.Key_F2, Qt.NoModifier)
    assert window.status_message() == (
        "Nothing renamed: this table shows a result.")

    press(window, Qt.Key_A)
    assert len(view.selectionModel().selectedIndexes()) == FRAME.size
    assert window.scene.selected_node_items() == picked
    press(window, Qt.Key_C)
    assert clip() == WHOLE
    assert window.status_message() == (
        "Copied 3 rows and 3 columns, with their headings.")
    assert (set(window.graph.nodes), window.undo_stack.index()) == (steps, undo)


@pytest.mark.parametrize("place", TABLES)
def test_the_menu_and_a_rebound_key_do_the_same(window, flow, place):
    place(window, flow)
    window.action_copy.trigger()
    assert clip() == CELLS
    QApplication.clipboard().setText(KEEP)
    window.shortcuts.set_binding("copy", QKeySequence("Ctrl+Shift+K"))
    press(window, Qt.Key_K, CTRL | Qt.ShiftModifier)
    assert clip() == CELLS


def test_the_inspectors_spec_is_a_table_too(window, flow):
    the_inspector(window, flow)
    tabs = window.inspector_panel._tabs.currentWidget()
    tabs = tabs if isinstance(tabs, QTabWidget) else tabs.findChild(QTabWidget)
    tabs.setCurrentIndex(1)
    spec = tabs.currentWidget()
    pick(spec if isinstance(spec, DataTableView)
         else spec.findChild(DataTableView), [(0, 0)])
    press(window, Qt.Key_C)
    assert clip() == "region"
    press(window, Qt.Key_X)
    assert flow.maker.id in window.graph.nodes


def test_a_real_click_on_a_cell_of_a_card(window, flow):
    """The click selects a cell and not the card's step, so what was copied
    and removed was another one altogether."""
    item = window.scene.node_items[flow.shown.id]
    window.view.centerOn(item)
    settle(lambda: item.deferred_refreshes)
    table = item._table_viewer_view
    cell = table.viewport().mapTo(table.window(), table.visualRect(
        table.model().index(1, 0)).center())
    spot = window.view.mapFromScene(
        table.window().graphicsProxyWidget().mapToScene(QPointF(cell)))
    QTest.mouseClick(window.windowHandle(), Qt.LeftButton, Qt.NoModifier,
                     window.view.viewport().mapTo(window, spot))
    QApplication.processEvents()
    window.scene.node_items[flow.maker.id].setSelected(True)
    press(window, Qt.Key_C)
    assert clip() == "South"
    press(window, Qt.Key_X)
    assert flow.maker.id in window.graph.nodes


def test_undo_still_works_with_the_keyboard_in_a_table(window, flow):
    a_card(window, flow)
    window.undo_stack.push(SetParamCommand(
        window.graph, flow.maker.id, "value", "changed"))
    press(window, Qt.Key_Z)
    assert flow.maker.params["value"] != "changed"
    press(window, *(  # Ctrl+Y or Ctrl+Shift+Z, as the platform has it
        (Qt.Key_Y,) if QKeySequence(QKeySequence.Redo).toString() == "Ctrl+Y"
        else (Qt.Key_Z, CTRL | Qt.ShiftModifier)))
    assert flow.maker.params["value"] == "changed"


# --------------------------------------------------------- the Table's own grid

def test_the_grid_of_a_table_step_on_its_card(window, flow):
    table = window.graph.add_node(window.registry.instantiate(
        "flograph.io.table", pos=(0, 300)))
    window.undo_stack.push(SetParamCommand(
        window.graph, table.id, "data", json.dumps({
            "version": 2, "columns": [{"name": "A"}, {"name": "B"}],
            "rows": [["1", "2"], ["", ""], ["", ""]]})))
    grid = window.scene.node_items[table.id]._table_widget
    window.scene.clearSelection()
    window.scene.node_items[flow.maker.id].setSelected(True)
    pick(grid, [(0, 0)])

    press(window, Qt.Key_A)
    assert len(grid.selectedIndexes()) == 6
    assert len(window.scene.selected_node_items()) == 1
    press(window, Qt.Key_C)
    assert clip().startswith("1\t2\n")
    press(window, Qt.Key_D)                 # fills down
    assert grid.sheet_model().value_text(2, 1) == "2"
    pick(grid, [(0, 0)])
    window.action_cut.trigger()
    assert clip() == "1" and grid.sheet_model().value_text(0, 0) == ""
    assert len(window.graph.nodes) == 3


# -------------------------------------------------------- text and web pages

def _report(window):
    step = window.graph.add_node(window.registry.instantiate(
        "flograph.viz.report_card", pos=(0, 300)))
    window.undo_stack.push(SetParamCommand(
        window.graph, step.id, "text", "Some words"))
    return step


def a_report_card(window):
    return window.scene.node_items[_report(window).id]._report_view


def a_report_tile(window):
    window.undo_stack.push(AddTileCommand(window.graph, "p1", Tile(
        id="t2", node_id=_report(window).id, port="text")))
    return board(window).scene.tile_items["t2"]._report_view


@pytest.mark.parametrize("place", [a_report_card, a_report_tile])
def test_a_report_gives_its_words_and_leaves_undo_to_the_flow(
        window, flow, place):
    text = place(window)
    # the report is drawn once more a moment after an edit, with nothing
    # selected in it: on a slow PC that came between Ctrl+A and Ctrl+C
    settle(window._report_refresh.isActive)
    give_keyboard(text)
    window.scene.node_items[flow.maker.id].setSelected(True)
    text.moveCursor(QTextCursor.Start)
    text.setPlainText("Some words")
    press(window, Qt.Key_A)
    press(window, Qt.Key_C)
    assert clip() == "Some words"
    press(window, Qt.Key_X)
    assert flow.maker.id in window.graph.nodes

    window.undo_stack.push(SetParamCommand(
        window.graph, flow.maker.id, "value", "changed"))
    press(window, Qt.Key_Z)
    assert flow.maker.params["value"] != "changed"
    window.action_redo.trigger()
    assert flow.maker.params["value"] == "changed"


def test_the_log_keeps_its_own_copy(window, flow):
    window.log_dock.show()
    window.log_dock.raise_()
    log = window.log_dock.widget().findChild(QPlainTextEdit)
    log.setPlainText("a line")
    give_keyboard(log)
    log.selectAll()
    press(window, Qt.Key_C)
    assert clip() == "a line"
    press(window, Qt.Key_X)
    assert window.status_message() == "Nothing cut: this text is only to read."
    assert flow.maker.id in window.graph.nodes and log.toPlainText() == "a line"


def test_the_words_selected_in_a_message(window, flow):
    """The Inspector's message, say: Ctrl+C put a step on the clipboard."""
    label = QLabel("Could not read the file")
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    label.setFocusPolicy(Qt.StrongFocus)
    _on_a_card(window, label)
    label.setSelection(0, 9)
    press(window, Qt.Key_C)
    assert clip() == "Could not"
    for key, done in ((Qt.Key_X, "cut"), (Qt.Key_V, "pasted")):
        press(window, key)
        assert window.status_message() == (
            f"Nothing {done}: this text is only to read.")
    assert flow.maker.id in window.graph.nodes and clip() == "Could not"


def _on_a_card(window, widget):
    proxy = QGraphicsProxyWidget()
    proxy.setWidget(widget)
    window.scene.addItem(proxy)
    return give_keyboard(widget)


def test_a_web_page_answers_for_itself(window, flow):
    core = pytest.importorskip("PySide6.QtWebEngineCore")
    asked = []

    class Page(QWidget):        # a real one would start a browser for this
        def triggerPageAction(self, action):
            asked.append(action)

    page = Page()
    inner = QWidget(page)       # what has the keyboard in a real one
    for widget in (page, inner):
        widget.setFocusPolicy(Qt.StrongFocus)
    _on_a_card(window, page)
    give_keyboard(inner)
    for key in (Qt.Key_C, Qt.Key_A, Qt.Key_X):
        press(window, key)
    action = core.QWebEnginePage.WebAction
    assert asked == [action.Copy, action.SelectAll, action.Cut]
    assert flow.maker.id in window.graph.nodes and clip() == ""


# ------------------------------------------------------- boxes and controls

def _typed_in(box):
    """The part of a box for a number, a date or a choice that is typed in."""
    return box.findChild(QLineEdit)


def a_number_box(window):
    box = QSpinBox()
    box.setValue(420)
    return box


def a_date_box(window):
    return QDateEdit()


def a_list_to_type_in(window):
    box = QComboBox()
    box.setEditable(True)
    box.setEditText("420")
    return box


@pytest.mark.parametrize("make", [
    a_number_box, a_date_box, a_list_to_type_in])
def test_the_menu_does_what_the_keys_do_in_a_box(window, flow, make):
    """The keys worked, and Edit > Cut took a step out of the flow."""
    box = _on_a_card(window, make(window))
    typed = _typed_in(box)
    typed.selectAll()
    text = typed.selectedText()
    window.action_copy.trigger()
    assert text and clip() == text
    if make is a_date_box:              # what is left would be no date
        return
    window.action_cut.trigger()
    assert typed.text() == "" and flow.maker.id in window.graph.nodes
    window.action_undo.trigger()
    assert typed.text() == text


@pytest.mark.parametrize("make", [QComboBox, QCheckBox, QSlider, QPushButton])
def test_a_control_is_not_the_canvas(window, flow, make):
    """After a choice from a list on a card, Ctrl+X took out whatever step
    was selected elsewhere."""
    control = make()
    control.setFocusPolicy(Qt.StrongFocus)
    _on_a_card(window, control)
    for key, done in ((Qt.Key_C, "copied"), (Qt.Key_X, "cut")):
        press(window, key)
        assert window.status_message() == (
            f"Nothing {done}: click the canvas first.")
    assert clip() == "" and flow.maker.id in window.graph.nodes


@pytest.mark.parametrize("make", [QComboBox, QSpinBox])
def test_undo_with_the_keyboard_in_a_control_is_the_flows(
        window, flow, make):
    """There is nothing typed in it to take back."""
    window.undo_stack.push(SetParamCommand(
        window.graph, flow.maker.id, "value", "7"))
    _on_a_card(window, make())
    window.action_undo.trigger()
    assert window.graph.nodes[flow.maker.id].params["value"] != "7"


def _box_of(window, node, name):
    window.scene.clearSelection()
    window.scene.node_items[node.id].setSelected(True)
    QApplication.processEvents()
    return next(box for box in window.params_panel.findChildren(
        QPlainTextEdit, f"param_{name}") if box.isVisible())


def _type(window, text):
    for letter in text:
        QTest.keyClick(window.windowHandle(), letter)
    window.params_panel.flush_pending()
    QApplication.processEvents()


def _with_settings(window, kind):
    window.properties_dock.show()
    window.properties_dock.raise_()
    return window.graph.add_node(window.registry.instantiate(
        kind, pos=(0, 300)))


def test_undo_in_a_box_made_anew_while_typing(window):
    """The first letter in Results decides which other settings there are, so
    the box was replaced under the caret, and has no history. Ctrl+Z in it
    did nothing at all, however often."""
    grouped = _with_settings(window, "flograph.transform.group_by")
    box = _box_of(window, grouped, "results")
    give_keyboard(box)
    _type(window, "T = sum of a")
    assert grouped.params["results"] == "T = sum of a"
    box = _box_of(window, grouped, "results")
    assert box.toPlainText() == "T = sum of a"
    # as after a pause at the first letter: nothing of its own to undo
    box.setPlainText(box.toPlainText())
    give_keyboard(box)
    press(window, Qt.Key_Z)
    assert grouped.params["results"] == ""
    press(window, Qt.Key_Y)
    assert grouped.params["results"] == "T = sum of a"


def test_a_box_undoes_its_own_first_and_redoes_it_last(window, flow):
    """A redo in the box is a change like any other: the flow would have
    nothing left to redo after it, and what Ctrl+Z had gone on to take away
    in the flow would not come back."""
    window.undo_stack.push(SetParamCommand(
        window.graph, flow.maker.id, "value", "7"))
    step = _with_settings(window, "flograph.transform.expression")
    give_keyboard(_box_of(window, step, "expressions"))
    _type(window, "t = a")
    seen = []
    for key in (Qt.Key_Z,) * 3 + (Qt.Key_Y,) * 3:
        press(window, key)
        window.params_panel.flush_pending()
        seen.append((step.params["expressions"], flow.maker.params["value"]))
    assert seen == [("", "7"), ("", "7"), ("", ""),
                    ("", "7"), ("", "7"), ("t = a", "7")]


def _type_at_the_end_of(window, node, name, text):
    """In the box of a setting, of one line or of many."""
    window.scene.clearSelection()
    window.scene.node_items[node.id].setSelected(True)
    QApplication.processEvents()
    panel = window.params_panel
    box = panel.tree.itemWidget(panel._rows[name], 1)
    if not isinstance(box, QLineEdit):
        box = box.findChild(QPlainTextEdit) or box
    give_keyboard(box)
    press(window, Qt.Key_End, Qt.NoModifier)
    _type(window, text)


def _undo_and_redo(window, node, name, keys):
    seen = []
    for key in keys:
        press(window, getattr(Qt, f"Key_{key}"))
        window.params_panel.flush_pending()
        seen.append(node.params[name])
    return seen


@pytest.mark.parametrize("kind, name", [
    ("flograph.util.constant", "value"),
    ("flograph.transform.expression", "expressions")])
def test_one_undo_too_many_does_not_cost_the_redo(window, flow, kind, name):
    """The flow's own Undo wrote the box anew, and with that the box had
    forgotten what it could redo."""
    step = _with_settings(window, kind)
    _type_at_the_end_of(window, step, name, "a = 1")
    window.scene.node_items[flow.maker.id].setSelected(True)
    _type_at_the_end_of(window, step, name, "0")
    assert _undo_and_redo(window, step, name, "ZZZ") == ["a = 1"] * 3
    assert "Redo can still bring back" in window.status_message()
    assert _undo_and_redo(window, step, name, "YY") == ["a = 10"] * 2
    window.view.setFocus()              # there Undo is the flow's
    assert _undo_and_redo(window, step, name, "ZY") == ["", "a = 10"]


@pytest.mark.parametrize("change, goes_on", [
    ({"keep_rejected": False}, True),
    # these put another row in the panel, so all boxes are made anew
    ({"match": "between"}, False),
    ({"keep_rejected": "${x}"}, False),
    (None, False)])                     # the step itself was added
def test_undo_goes_on_from_a_box_unless_that_costs_a_redo(
        window, change, goes_on):
    step = window.registry.instantiate("flograph.transform.filter_rows",
                                       pos=(0, 300))
    window.properties_dock.show()
    window.properties_dock.raise_()
    window.undo_stack.beginMacro("add")
    window.undo_stack.push(AddNodeCommand(window.graph, step))
    window.undo_stack.endMacro()
    for name, value in (change or {}).items():
        window.undo_stack.push(SetParamCommand(
            window.graph, step.id, name, value))
    before = window.undo_stack.index()
    _type_at_the_end_of(window, step, "value", "12")
    assert step.params["value"] == "12"
    assert _undo_and_redo(window, step, "value", "ZZZ") == [""] * 3
    assert window.undo_stack.index() == before - goes_on
    assert _undo_and_redo(window, step, "value", "YYY")[-1] == "12"


@pytest.mark.parametrize("mode", ["live", "submit"])
def test_rows_are_drawn_again_after_undo_over_a_folded_group(window, mode):
    """The grid went on hiding the places the group had been at. The rows
    there looked gone, and Delete over them emptied them unseen."""
    table = window.graph.add_node(window.registry.instantiate(
        "flograph.io.table", pos=(0, 300)))
    window.graph.set_param(table.id, "apply", mode)
    window.graph.set_param(table.id, "data", json.dumps({
        "version": 2, "columns": [{"name": "name"}],
        "rows": [[f"r{n}"] for n in range(8)]}))
    view = give_keyboard(window.scene.node_items[table.id]._table_widget)
    model = view.sheet_model()

    def seen():
        """How many rows there are, when what is drawn is what is on show."""
        rows = range(model.rowCount())
        drawn = [row for row in rows if not view.isRowHidden(row)]
        assert drawn == view.on_show(rows, ())[0]
        return len(rows)

    model.group_rows(4, 6)
    view.fold_all(True)
    assert view.isRowHidden(5) and seen() == 8
    view.select_rows([0, 1])
    view.insert_rows()
    assert seen() == 10
    for key, there in ((Qt.Key_Z, 8), (Qt.Key_Y, 10), (Qt.Key_Z, 8)):
        press(window, key)
        assert seen() == there
    view.fold_all(True)
    view.select_rows([0])
    QApplication.clipboard().setText("\n".join("abcdefgh"))
    press(window, Qt.Key_V)             # past the group, and three new rows
    assert seen() == 11
    press(window, Qt.Key_Z)
    assert seen() == 8
    view.fold_all(True)
    view.select_rows([0])
    view.delete_rows()
    assert seen() == 7
    if mode == "submit":
        view.actions["submit"].trigger()
        assert seen() == 7
        press(window, Qt.Key_Z)
        assert seen() == 7
        view.actions["discard"].trigger()
        assert seen() == 8


# -------------------------------------------- lists, and pages with no canvas

def the_library(window):
    window.library_dock.show()
    window.library_dock.raise_()
    return window.library_dock.widget().findChild(QTreeWidget)


def a_list_on_a_card(window):
    listed = QListWidget()
    listed.addItems(["one", "two"])
    return _on_a_card(window, listed)


@pytest.mark.parametrize("place", [the_library, a_list_on_a_card])
def test_a_list_is_not_the_canvas(window, flow, place):
    give_keyboard(place(window))
    QApplication.clipboard().setText(KEEP)
    for key, done in ((Qt.Key_C, "copied"), (Qt.Key_X, "cut"),
                      (Qt.Key_V, "pasted")):
        press(window, key)
        assert window.status_message() == (
            f"Nothing {done}: click the canvas first.")
    assert clip() == KEEP and flow.maker.id in window.graph.nodes


def test_the_navigator_is_a_list_of_steps(window, flow):
    window.navigator_dock.show()
    window.navigator_dock.raise_()
    give_keyboard(window.navigator_panel.findChild(QTreeWidget))
    window.scene.clearSelection()
    window.scene.node_items[flow.maker.id].setSelected(True)
    press(window, Qt.Key_C)
    assert mod._CLIPBOARD_KEY in clip()


COMMANDS = ((Qt.Key_C, CTRL, "copied"), (Qt.Key_X, CTRL, "cut"),
            (Qt.Key_V, CTRL, "pasted"), (Qt.Key_D, CTRL, "duplicated"),
            (Qt.Key_F2, Qt.NoModifier, "renamed"))


@pytest.mark.parametrize("locked", [False, True])
def test_a_dashboard_leaves_the_steps_behind_it_alone(
        window, flow, monkeypatch, locked):
    window._copy_selection()
    ours = clip()
    window.undo_stack.push(
        SetPageViewModeCommand(window.graph, "p1", locked))
    page = board(window)
    page.view.setFocus()
    page.scene.tile_items["t1"].setSelected(not locked)
    monkeypatch.setattr(mod.QInputDialog, "getText",
                        lambda *a, **k: pytest.fail("asked for a name"))
    steps, undo = set(window.graph.nodes), window.undo_stack.index()
    said = []
    for key, modifiers, done in COMMANDS:
        press(window, key, modifiers)
        said.append(window.status_message())
        assert said[-1].startswith(f"Nothing {done}")
    if locked:
        assert said[0] == "Nothing copied: this page is locked."
    else:
        assert said[0] == "Nothing copied. Right-click a tile to copy it."
        assert said[2] == ("Nothing pasted. Right-click the page to paste a "
                           "tile.")
    assert (set(window.graph.nodes), window.undo_stack.index()) == (steps, undo)
    assert clip() == ours


def test_a_report_page_does_too(window, flow):
    window.undo_stack.push(AddPageCommand(
        window.graph, Page(id="r1", title="Words", kind="report")))
    window._on_current_page_changed("r1")
    window.view.clearFocus()
    window.setFocus()
    steps = set(window.graph.nodes)
    for key, modifiers, done in COMMANDS:
        press(window, key, modifiers)
        assert window.status_message() == (
            f"Nothing {done}: the canvas is not on show.")
    assert set(window.graph.nodes) == steps


def test_the_canvas_keeps_its_own_commands(window, flow):
    window.view.setFocus()
    only = window.scene.node_items[flow.maker.id]
    press(window, Qt.Key_C)
    assert mod._CLIPBOARD_KEY in clip()
    press(window, Qt.Key_V)
    assert len(window.graph.nodes) == 3
    window.scene.clearSelection()
    only.setSelected(True)
    press(window, Qt.Key_X)
    assert flow.maker.id not in window.graph.nodes
    press(window, Qt.Key_Z)
    assert flow.maker.id in window.graph.nodes
    press(window, Qt.Key_A)
    assert len(window.scene.selected_node_items()) == 3
    window.scene.clearSelection()
    window.scene.node_items[flow.maker.id].setSelected(True)
    press(window, Qt.Key_D)
    assert len(window.graph.nodes) == 4


# ------------------------------------------------- tables in their own windows

def test_the_window_an_output_is_popped_out_to(window, flow, qtbot):
    from flograph.ui.inspector.popup_view import PopupView
    popup = PopupView(window.graph, window.engine, flow.shown.id, "table",
                      parent=window)
    popup.show()
    qtbot.waitExposed(popup)
    popup.activateWindow()
    pick(popup.findChild(DataTableView))
    press(popup, Qt.Key_A)
    press(popup, Qt.Key_C)
    assert clip() == WHOLE
    assert window.status_message().startswith("Copied 3 rows")


def _fill(table, rows):
    table.setSortingEnabled(False)
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            table.setItem(r, c, QTableWidgetItem(text))
    return table


@pytest.mark.parametrize("tab", ["run_tab", "graph_tab"])
def test_statistics_copies_the_selected_rows(window, flow, qtbot, tab):
    window._show_stats()
    stats = window._stats_window
    qtbot.waitExposed(stats)
    stats.activateWindow()
    page = getattr(stats, tab)
    table = page.table
    up = table.parentWidget()
    while up is not None:               # to the front, tab by tab
        if isinstance(up, QTabWidget):
            up.setCurrentWidget(next(
                up.widget(i) for i in range(up.count())
                if up.widget(i).isAncestorOf(table)))
        up = up.parentWidget()
    columns = table.columnCount()
    _fill(table, [[f"{r}.{c}" for c in range(columns)] for r in range(3)])
    give_keyboard(table)
    table.setSelectionMode(table.SelectionMode.MultiSelection)
    for row in (0, 2):
        table.selectRow(row)
    press(stats, Qt.Key_C)
    assert clip() == "\n".join(
        "\t".join(f"{r}.{c}" for c in range(columns)) for r in (0, 2))


def test_what_changed_copies_the_row(window, flow, qtbot):
    window.action_what_changed.trigger()
    dialog = window.what_changed._dialog
    qtbot.waitExposed(dialog)
    dialog.activateWindow()
    row = ["Budget", "Overview", "amount", "1", "2", "+1"]
    dialog._tree.clear()
    dialog._tree.show()
    top = QTreeWidgetItem(dialog._tree, ["All of it"])
    dialog._tree.setCurrentItem(QTreeWidgetItem(top, row), 2)
    give_keyboard(dialog._tree)
    press(dialog, Qt.Key_C)
    assert clip() == "\t".join(
        text for column, text in enumerate(row)
        if not dialog._tree.isColumnHidden(column))


def test_the_csv_editor_copies_the_selected_cells(window, flow, qtbot):
    from flograph.ui.managed_csv_editor import ManagedCsvEditor
    editor = ManagedCsvEditor(
        "a.csv", b"region,code\nNorth,007\nSouth,1-2\n", parent=window)
    qtbot.addWidget(editor)
    editor.show()
    qtbot.waitExposed(editor)
    editor.activateWindow()
    pick(editor.grid)
    press(editor, Qt.Key_C)
    assert clip() == CELLS
    press(editor, Qt.Key_A)
    press(editor, Qt.Key_C)
    assert clip() == "region\tcode\nNorth\t007\nSouth\t1-2"


# ----------------------------------------------------------------- Copy Table

def _choose(monkeypatch, label):
    """Every menu that opens is answered with `label`. The list of what they
    offered. A real subclass, as a patched QMenu.exec opens the menu all the
    same."""
    offered = []

    class Menu(QMenu):
        def exec(self, *_args):
            labels = {a.text(): a for a in self.actions()}
            offered.append(list(labels))
            return labels.get(label)
    for module in (mod, dashboard_view):
        monkeypatch.setattr(module, "QMenu", Menu)
    return offered


@pytest.mark.parametrize("locked", [False, True])
def test_a_tables_tile_offers_copy_table(window, flow, monkeypatch, locked):
    window.undo_stack.push(
        SetPageViewModeCommand(window.graph, "p1", locked))
    page = board(window)
    offered = _choose(monkeypatch, "Copy Table")
    spot = page.view.mapFromScene(
        page.scene.tile_items["t1"].sceneBoundingRect().center())
    page.view.contextMenuEvent(QContextMenuEvent(
        QContextMenuEvent.Keyboard, spot, page.view.mapToGlobal(spot)))
    assert "Copy Table" in offered[0]
    assert offered[0] == ["Copy Table", "Save as Excel…"] or not locked
    assert clip() == WHOLE


def test_a_show_table_offers_copy_table(window, flow, monkeypatch):
    offered = _choose(monkeypatch, "Copy Table")
    window._show_node_menu(flow.shown.id, window.pos())
    assert clip() == WHOLE
    window._show_node_menu(flow.maker.id, window.pos())
    assert "Copy Table" in offered[0] and "Copy Table" not in offered[1]


def test_copy_table_waits_for_a_result_the_card_has_put_off(
        window, flow, monkeypatch):
    """A card too small to read shows a new result only once it is wanted."""
    item = window.scene.node_items[flow.shown.id]
    item.setPos(100_000, 0)
    window.engine.cache.set(
        flow.shown.id, {"table": pd.DataFrame({"new": [1, 2]})}, 0.1)
    window._on_table_viewer_node_succeeded(flow.shown.id)
    assert item.deferred_refreshes
    _choose(monkeypatch, "Copy Table")
    window._show_node_menu(flow.shown.id, window.pos())
    assert clip() == "new\n1\n2"


# ------------------------------------------- a spreadsheet's cells, on the canvas

def _from_a_spreadsheet(text, html=""):
    """Excel puts a picture of the cells beside them."""
    data = QMimeData()
    if text:
        data.setText(text)
    if html:
        data.setHtml(html)
    picture = QImage(20, 10, QImage.Format_RGB32)
    picture.fill(QColor("#3366cc"))
    data.setImageData(picture)
    QApplication.clipboard().setMimeData(data)


def test_a_big_copy_is_reported_though_its_step_is_gone(
        window, flow, qtbot, monkeypatch):
    """The line was looked up through the table, which was gone by then."""
    gate, make = threading.Event(), table_copy.build

    def build_later(cells, *args):
        gate.wait(10)
        return make(cells, *args)
    monkeypatch.setattr(table_copy, "AT_ONCE", 4)
    monkeypatch.setattr(table_copy, "build", build_later)
    try:
        view = a_card(window, flow)
        view.selectionModel().clearSelection()
        press(window, Qt.Key_C)
        window.undo_stack.push(
            RemoveSelectionCommand(window.graph, [flow.shown.id]))
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert not isValid(view) and clip() == ""
    finally:
        gate.set()
    qtbot.waitUntil(lambda: clip() == WHOLE, timeout=20_000)
    assert window.status_message() == (
        "Copied 3 rows and 3 columns, with their headings.")


@pytest.mark.parametrize("text, html", [
    ("a\tb\r\n1\t2\r\n", ""),
    ("only one\r\n", "<html><body><TABLE><tr><td>only one</td></tr></TABLE>"),
])
def test_cells_pasted_on_the_canvas(window, flow, text, html):
    window.view.setFocus()
    _from_a_spreadsheet(text, html)
    press(window, Qt.Key_V)
    assert len(window.graph.nodes) == 2
    assert window.status_message() == (
        "To paste cells, add a Table and paste into it.")


def test_a_picture_still_becomes_an_image_step(window, flow):
    window.view.setFocus()
    _from_a_spreadsheet("", "<img src='https://example.invalid/a.png'>")
    press(window, Qt.Key_V)
    assert IMAGE_TYPE in {n.type_id for n in window.graph.nodes.values()}


def test_paste_image_by_name_still_takes_the_picture(window, flow):
    """The row in the list of steps says what it does."""
    _from_a_spreadsheet("a\tb")
    window._show_add_node_menu(QPointF(0, 0), window.pos())
    [key] = [key for label, key in window._palette_popup._extras
             if label == "Paste Image"]
    window._palette_popup.hide()
    window._palette_extra_chosen(key)
    assert IMAGE_TYPE in {n.type_id for n in window.graph.nodes.values()}
