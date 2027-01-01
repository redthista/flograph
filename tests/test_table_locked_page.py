"""A Table on a locked page: figures can be typed in, and nothing else of it is
changed. Every command of the grid is in a table below with whether it is for
there, and so is every way the grid writes to its table; one that isn't fails
the test, so that somebody has to say."""
import inspect
import json

import pytest
from PySide6.QtCore import (QEvent, QItemSelectionModel, QMimeData, QPoint,
                            QPointF, Qt)
from PySide6.QtGui import QContextMenuEvent, QMouseEvent, QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView,
                               QApplication, QDialog, QInputDialog, QLabel,
                               QPushButton)

from flograph.core import Graph, NodeRegistry, Page, Tile
from flograph.core.sheet import COLUMN_TYPES
from flograph.core.sheet.autosum import FUNCTIONS
from flograph.engine import ExecutionEngine
from flograph.ui.dashboard.dashboard_scene import DashboardScene
from flograph.ui.dashboard.dashboard_view import DashboardView
from flograph.ui.spreadsheet import SheetModel, menus
from flograph.ui.spreadsheet.delegates import CellEdit, SheetDelegate
from flograph.ui.spreadsheet.ribbon import RibbonButton

LOCKED = "This page is locked, so only figures can be typed in."

YES, NO = True, False


def _all(names, there):
    return dict.fromkeys(names.split(), there)


#: Every command of the grid, and whether it is there on a locked page
THERE = {
    # values in and out
    **_all("cut copy paste paste_values clear open_dropdown", YES),
    **_all("copy_headers save_excel", YES),
    **_all("undo redo submit discard", YES),
    # looking: none of these changes the table
    **_all("find goto goto_special next_problem note_next", YES),
    **_all("select_row select_col select_all", YES),
    **_all("select_formulas select_constants select_blanks select_errors"
           " select_problems select_notes", YES),
    **_all("filter filter_value filter_clear", YES),
    **_all("hide_detail show_detail collapse_all expand_all", YES),
    **_all("fit fit_all", YES),
    # more than a value in a cell that is there
    **_all("paste_special paste_transpose replace", NO),
    **_all("fill_down fill_right fill_series", NO),
    # rows and columns
    **_all("row_above row_below row_delete row_up row_down header", NO),
    **_all("col_left col_right col_delete col_move_left col_move_right", NO),
    **_all("insert_smart delete_smart rename dedupe split", NO),
    **_all("sort_asc sort_desc sort_custom sort_clear", NO),
    # what a column takes
    **_all("col_type dropdown validation", NO),
    **{f"type_{kind}": NO for kind in COLUMN_TYPES},
    # looks, and how the table is laid out
    **_all("fmt_b fmt_i fmt_u fmt_wrap align_left align_center align_right"
           " fill_color font_color clear_formats format_painter", NO),
    **_all("format_cells number_format fmt_currency fmt_percent"
           " fmt_thousands dec_more dec_less fmt_general", NO),
    **_all("cond_format cf_manage totals_row total_menu", NO),
    **_all("row_height row_autofit row_hide row_unhide col_hide col_unhide"
           " unhide_all", NO),
    **_all("group ungroup clear_outline", NO),
    **_all("freeze freeze_row freeze_col unfreeze", NO),
    **_all("note_edit note_delete", NO),
    # formulas and names
    **_all("define_name name_manager reference insert_function"
           " show_formulas", NO),
    **_all("trace_precedents trace_dependents remove_arrows"
           " select_precedents select_dependents", NO),
    **{"autosum" if func == "SUM" else f"autosum_{func.lower()}": NO
       for func, _label in FUNCTIONS},
    # steps beside it, how its edits are taken, and the full editor
    **_all("pivot chart chart_bar chart_line chart_area chart_pie"
           " chart_scatter chart_histogram", NO),
    **_all("auto open_editor", NO),
}

SHEET = {"version": 2,
         "columns": [{"name": "Region"}, {"name": "Plan"}, {"name": "Actual"},
                     {"name": "Gap"}, {"name": "Done", "type": "bool"},
                     {"name": "State", "choices": ["Open", "Closed"]}],
         "rows": [["North", "10", "8", "=C1-B1", "TRUE", "Open"],
                  ["South", "20", "22", "=C2-B2", "FALSE", "Open"],
                  ["East", "30", "28", "=C3-B3", "=B3>9", "=F1"],
                  ["West", "40", "41", "=C4-B4", "", "Closed"]]}
PLAN, ACTUAL, GAP, DONE, STATE = 1, 2, 3, 4, 5


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture(autouse=True)
def no_dialog(monkeypatch):
    """Nothing may ask anything there."""
    def asked(*args, **_kw):
        raise AssertionError("a dialog was opened")
    monkeypatch.setattr(QDialog, "exec", asked)
    for name in ("getText", "getInt"):
        monkeypatch.setattr(QInputDialog, name, asked)


class Desk:
    """A dashboard page with a Table on it, and the grid that is typed in:
    the tile's own, or the one that fills the page."""

    def __init__(self, qtbot, registry, monkeypatch, where="tile",
                 apply="live", locked=True):
        self.graph = Graph()
        self.graph.add_page(Page(id="p", title="Budget"))
        self.node = registry.instantiate("flograph.io.table", pos=(0, 0))
        self.graph.add_node(self.node)
        self.graph.set_param(self.node.id, "data", json.dumps(SHEET))
        self.graph.set_param(self.node.id, "apply", apply)
        self.stack = QUndoStack()
        self.scene = DashboardScene(self.graph, ExecutionEngine(self.graph),
                                    self.stack, "p")
        self.scene.registry = registry
        self.page = DashboardView(self.scene)
        qtbot.addWidget(self.page)
        self.page.resize(1000, 720)
        self.page.show()
        self.graph.add_tile("p", Tile(id="t", node_id=self.node.id,
                                      port="table", rect=(0, 0, 900, 560)))
        self.item = self.scene.tile_items["t"]
        self.model = self.item._sheet_model
        self._dress()
        self.stack.clear()
        if where == "maximized":
            self.page.enter_fullscreen(self.item)
            self.bench = self.page.fullscreen_overlay.content
        else:
            self.bench = self.item._sheet_view
        self.grid = self.bench.view
        self.said = []
        for view in {self.grid, self.item._sheet_view.view}:
            monkeypatch.setattr(view, "say", self.said.append)
            monkeypatch.setattr(view, "cell_note",
                                lambda _index, text, *_: self.said.append(text))
        if locked:
            self.lock(True)
        QApplication.processEvents()
        self.before = self.table()

    def _dress(self) -> None:
        """A table with something of everything that could be changed."""
        model = self.model
        model.set_note(0, 0, "Ask Ann")
        model.format_cells([(0, 0)], b=True, fill="#fde68a")
        model.set_column_format([PLAN], {"kind": "number", "decimals": 1})
        model.define_name("Plans", "B1:B4")
        model.set_column_total([PLAN], "sum")
        model.set_column_widths({0: 90, PLAN: 80, ACTUAL: 80, GAP: 80,
                                 DONE: 60, STATE: 80})
        model.set_row_heights({3: 30})
        assert model.group_rows(1, 2) is None

    def lock(self, on: bool) -> None:
        self.scene.set_view_mode(on)
        self.page.set_view_mode(on)

    def table(self) -> dict:
        return json.loads(self.node.params["data"])

    def cells(self) -> list:
        return self.table()["rows"]

    def unchanged(self) -> bool:
        QApplication.processEvents()
        return (self.table() == self.before and self.stack.count() == 0
                and self.model.sheet_dict()["rows"] == self.before["rows"])

    def pick(self, *cells) -> None:
        index = self.model.index
        select = self.grid.selectionModel()
        select.setCurrentIndex(index(*cells[0]),
                               QItemSelectionModel.ClearAndSelect)
        for cell in cells[1:]:
            select.select(index(*cell), QItemSelectionModel.Select)

    def type_in(self, cell, text, end=Qt.Key_Return, mods=Qt.NoModifier):
        self.pick(cell) if isinstance(cell, tuple) else self.pick(*cell)
        QTest.keyClick(self.grid, text[0])
        editor = SheetDelegate.last_editor
        QTest.keyClicks(editor, text[1:])
        QTest.keyClick(editor, end, mods)
        QApplication.processEvents()

    def double_click(self, widget, pos) -> None:
        QTest.mouseClick(widget, Qt.LeftButton, pos=pos)
        QTest.mouseDClick(widget, Qt.LeftButton, pos=pos)

    def editing(self) -> bool:
        return self.grid.state() == QAbstractItemView.EditingState

    def spot(self, row, col) -> QPoint:
        return self.grid.visualRect(self.model.index(row, col)).center()

    def paste(self, text: str = "", html: str = "") -> None:
        if text:
            mime = QMimeData()
            mime.setText(text)
            if html:
                mime.setHtml(html)
            QApplication.clipboard().setMimeData(mime)
        QTest.keyClick(self.grid, Qt.Key_V, Qt.ControlModifier)


@pytest.fixture
def desk_of(qtbot, registry, monkeypatch):
    def make(where="tile", **how):
        return Desk(qtbot, registry, monkeypatch, where, **how)
    return make


@pytest.fixture(params=["tile", "maximized"])
def desk(request, desk_of):
    return desk_of(request.param)


# ------------------------------------------------------------- the commands

def test_somebody_has_said_of_every_command_whether_it_is_there(desk):
    names = desk.grid.actions.names()
    assert set(names) == set(THERE), (
        "Say in THERE whether it is for a locked page, and in "
        "actions.ON_A_LOCKED_PAGE where it is")
    desk.pick((1, PLAN))
    shown = {name: desk.grid.actions[name].isVisible() for name in names}
    assert shown == THERE
    on = {name for name in names if desk.grid.actions[name].isEnabled()}
    assert not on - {name for name, there in THERE.items() if there}


def test_what_is_off_there_does_nothing_when_it_is_asked_for(desk):
    desk.pick((1, PLAN), (2, PLAN))
    for name, there in THERE.items():
        if not there:
            desk.grid.actions[name].trigger()
    assert desk.unchanged() and len(desk.graph.nodes) == 1
    assert len(desk.graph.pages["p"].tiles) == 1


def test_its_keys_say_why(desk):
    """The key is taken, or the window would do something of its own with it."""
    tried = 0
    for name, there in THERE.items():
        if there:
            continue
        for keys in desk.grid.actions[name].shortcuts():
            desk.pick((1, PLAN), (2, PLAN))
            desk.said.clear()
            press = keys[0]
            QTest.keyClick(desk.grid, press.key(), press.keyboardModifiers())
            assert desk.said == [LOCKED], f"{name}: {keys.toString()}"
            tried += 1
    assert tried > 15
    assert desk.unchanged()


def test_a_page_that_is_not_locked_is_as_it_was(desk_of):
    def state(desk):
        desk.pick((1, PLAN))
        actions, ribbon = desk.grid.actions, desk.bench.ribbon
        return ({name: (actions[name].isVisible(), actions[name].isEnabled(),
                        actions[name].toolTip()) for name in actions.names()},
                [button.isHidden() for button in
                 ribbon.findChildren(QAbstractButton)],
                desk.bench.formula_bar.isHidden(),
                [int(desk.model.flags(desk.model.index(2, col)).value)
                 for col in range(6)],
                [desk.grid.columnWidth(col) for col in range(6)])
    never, again = desk_of(locked=False), desk_of()
    again.lock(False)
    assert state(again) == state(never)
    assert all(visible for visible, _on, _tip in state(never)[0].values())
    again.type_in((0, PLAN), "=1+1")
    assert again.cells()[0][PLAN] == "=1+1"


# ------------------------------------------------------- typing and clearing

def test_figures_are_typed_undone_and_redone(desk):
    desk.type_in((0, PLAN), "12.5")
    assert desk.cells()[0][PLAN] == "12.5"
    assert desk.model.value_text(0, GAP) == "-4.5"
    desk.grid.actions["undo"].trigger()
    assert desk.table() == desk.before
    desk.grid.actions["redo"].trigger()
    assert desk.cells()[0][PLAN] == "12.5"
    kept = {**desk.table(), "rows": None}
    assert kept == {**desk.before, "rows": None}
    assert not desk.said


def test_text_beginning_with_an_equals_sign_is_not_kept(desk):
    desk.type_in((0, PLAN), "=C1*2")
    assert desk.unchanged()
    assert LOCKED in desk.said[-1]
    # the text is still there to put right, and only where it was typed
    assert desk.editing()
    editor = SheetDelegate.last_editor
    assert editor.text() == "=C1*2" and editor.isVisible()
    assert desk.grid.isAncestorOf(editor)
    QTest.keyClicks(editor, "7")
    QTest.keyClick(editor, Qt.Key_Return)
    assert desk.cells()[0][PLAN] == "7"


@pytest.mark.parametrize("how", ["type", "F2", "double click", "Delete",
                                 "Backspace", "Rename"])
@pytest.mark.parametrize("cell", [(1, GAP), (2, DONE), (2, STATE)])
def test_a_formula_stays(desk, how, cell):
    desk.pick(cell)
    if how == "type":
        QTest.keyClick(desk.grid, "5")
    elif how == "double click":
        desk.double_click(desk.grid.viewport(), desk.spot(*cell))
    elif how == "Rename":       # the window's own, which has F2 as well
        assert desk.grid.edit_command("rename")
    else:
        QTest.keyClick(desk.grid, getattr(Qt, f"Key_{how}"))
    assert desk.unchanged() and not desk.editing()
    assert desk.said and all(LOCKED in text for text in desk.said)
    name = SHEET["columns"][cell[1]]["name"]
    assert f"Row {cell[0] + 1} of “{name}” holds a formula." in desk.said[-1]


def test_f2_and_a_double_click_open_a_figure(desk):
    for open_it in (
            lambda: QTest.keyClick(desk.grid, Qt.Key_F2),
            lambda: desk.double_click(desk.grid.viewport(),
                                      desk.spot(1, ACTUAL))):
        desk.pick((1, ACTUAL))
        open_it()
        assert desk.editing()
        QTest.keyClick(SheetDelegate.last_editor, Qt.Key_Escape)
        assert not desk.editing()
    assert desk.unchanged() and not desk.said


def test_typed_into_several_cells_at_once(desk):
    picked = [(0, PLAN), (1, PLAN), (3, PLAN)]
    desk.type_in(picked, "5", mods=Qt.ControlModifier)
    assert [row[PLAN] for row in desk.cells()] == ["5", "5", "30", "5"]
    assert desk.stack.count() == 1


@pytest.mark.parametrize("cells, text", [
    ([(0, ACTUAL), (0, GAP)], "5"), ([(0, PLAN), (1, PLAN)], "=C1")])
def test_all_of_them_or_none(desk, cells, text):
    desk.type_in(cells, text, mods=Qt.ControlModifier)
    assert desk.unchanged()
    assert LOCKED in desk.said[-1]


def test_a_second_line_is_shown(desk):
    """The one look that comes with a value, or half of it is cut off."""
    desk.model.set_cells((1, 0), [["South\nand islands"]])
    assert desk.cells()[1][0] == "South\nand islands"
    assert desk.model.wraps(1, 0)
    assert desk.table()["columns"] == desk.before["columns"]


def test_a_box_is_ticked_and_one_with_a_formula_is_not(desk):
    index = desk.model.index
    assert desk.model.flags(index(1, DONE)) & Qt.ItemIsUserCheckable
    desk.pick((1, DONE))
    QTest.keyClick(desk.grid, Qt.Key_Space)
    assert desk.cells()[1][DONE] == "TRUE"
    assert not desk.model.flags(index(2, DONE)) & Qt.ItemIsUserCheckable
    assert not desk.model.setData(index(2, DONE), Qt.Checked,
                                  Qt.CheckStateRole)
    assert desk.cells()[2][DONE] == "=B3>9"


def test_a_value_is_picked_from_a_cell_s_list(desk, monkeypatch):
    from flograph.ui.spreadsheet import dropdown
    monkeypatch.setattr(dropdown, "exec_menu", lambda menu, *_: next(
        a for a in menu.actions() if a.text() == "Closed").trigger())
    desk.pick((0, STATE))
    QTest.keyClick(desk.grid, Qt.Key_Down, Qt.AltModifier)
    assert desk.cells()[0][STATE] == "Closed"
    desk.pick((2, STATE))       # a formula
    QTest.keyClick(desk.grid, Qt.Key_Down, Qt.AltModifier)
    assert desk.cells()[2][STATE] == "=F1"
    assert LOCKED in desk.said[-1]


@pytest.mark.parametrize("command", ["clear", "cut"])
def test_figures_are_cleared_together_or_not_at_all(desk, command):
    desk.pick((0, PLAN), (1, PLAN), (0, ACTUAL), (1, ACTUAL))
    desk.grid.actions[command].trigger()
    assert [row[1:3] for row in desk.cells()] == [
        ["", ""], ["", ""], ["30", "28"], ["40", "41"]]
    desk.stack.undo()
    desk.pick((0, PLAN), (0, ACTUAL), (0, GAP))
    desk.grid.actions[command].trigger()
    assert desk.table() == desk.before
    assert desk.said[-1].startswith(LOCKED)
    assert desk.said[-1].endswith("Nothing was cleared.")


# ------------------------------------------------------------------ pasting

def test_figures_are_pasted(desk):
    desk.pick((1, PLAN))
    desk.paste("1\t2\r\n3\t4\r\n")
    assert [row[1:3] for row in desk.cells()] == [
        ["10", "8"], ["1", "2"], ["3", "4"], ["40", "41"]]
    assert desk.stack.count() == 1 and not desk.said
    desk.pick((0, PLAN), (1, PLAN), (2, PLAN))
    desk.paste("9")
    assert [row[PLAN] for row in desk.cells()] == ["9", "9", "9", "40"]


@pytest.mark.parametrize("cell, text", [
    ((0, PLAN), "=C1"),
    ((0, PLAN), "1\n=C1\n3"),
    ((0, PLAN), "1\n2\n3\n4\n5"),
    ((3, PLAN), "1\n2"),
    ((0, STATE), "Open\tOpen"),
    ((0, ACTUAL), "1\t2"),
    ((0, 0), "a\tb\tc\td\te\tf"),
], ids=["a formula", "one among figures", "too many rows", "from the last row",
        "too many columns", "onto a formula", "a whole row"])
def test_a_paste_goes_in_whole_or_not_at_all(desk, cell, text):
    desk.pick(cell)
    desk.paste(text)
    assert desk.unchanged()
    assert desk.said == [desk.said[0]]
    assert desk.said[0].startswith(LOCKED)
    assert desk.said[0].endswith("Nothing was pasted.")
    assert desk.grid.edit_command("paste")      # the window's Edit menu
    assert desk.unchanged() and len(desk.said) == 2


def test_copied_formulas_come_as_what_they_show(desk):
    desk.pick(*((row, GAP) for row in range(4)))
    QTest.keyClick(desk.grid, Qt.Key_C, Qt.ControlModifier)
    desk.pick((0, PLAN))
    desk.paste()
    assert [row[PLAN] for row in desk.cells()] == ["-2", "2", "-2", "1"]


def test_a_paste_leaves_looks_and_types_alone(desk):
    desk.pick((0, 0))           # bold, on a colour
    QTest.keyClick(desk.grid, Qt.Key_C, Qt.ControlModifier)
    desk.pick((1, 0))
    desk.paste()
    assert desk.cells()[1][0] == "North"
    desk.pick(*((row, ACTUAL) for row in range(4)))
    QTest.keyClick(desk.grid, Qt.Key_Delete)
    desk.pick((0, ACTUAL))
    as_text = "<td style='mso-number-format:\"\\@\"'>{}</td>"
    desk.paste("007\n008", "<table><tr>" + "</tr><tr>".join(
        as_text.format(code) for code in ("007", "008")) + "</tr></table>")
    assert [row[ACTUAL] for row in desk.cells()] == ["007", "008", "", ""]
    assert {**desk.table(), "rows": None} == {**desk.before, "rows": None}


def test_a_hidden_row_counts_where_a_paste_would_run_out(desk):
    desk.grid.set_column_filter(0, {"North", "West"})
    desk.pick((0, PLAN))
    desk.paste("1\n2")
    assert [row[PLAN] for row in desk.cells()] == ["1", "20", "30", "2"]
    desk.paste("1\n2\n3")
    assert [row[PLAN] for row in desk.cells()] == ["1", "20", "30", "2"]
    assert desk.said[-1].endswith("Nothing was pasted.")


# -------------------------------------------------------------------- mouse

def _mouse(widget, kind, pos, buttons=Qt.LeftButton):
    button = Qt.LeftButton if kind != QEvent.MouseMove else Qt.NoButton
    QApplication.sendEvent(widget, QMouseEvent(
        kind, QPointF(pos), QPointF(widget.mapToGlobal(pos)), button, buttons,
        Qt.NoModifier))


def _drag(widget, start, end) -> None:
    _mouse(widget, QEvent.MouseButtonPress, start)
    for step in range(1, 5):
        _mouse(widget, QEvent.MouseMove, start + (end - start) * step / 4)
    _mouse(widget, QEvent.MouseButtonRelease, end, Qt.NoButton)
    QApplication.processEvents()


def test_there_is_no_fill_handle(desk):
    desk.pick((0, PLAN))
    assert desk.grid.fill_handle_rect() is None
    corner = desk.grid.visualRect(desk.model.index(0, PLAN)).bottomRight()
    _drag(desk.grid.viewport(), corner, desk.spot(3, PLAN))
    assert desk.unchanged()


@pytest.mark.parametrize("side", ["rows", "columns"])
def test_headers_are_not_dragged_to_another_place(desk, side):
    if side == "rows":
        header, at = desk.grid.verticalHeader(), lambda n: QPoint(
            header.width() - 3, header.sectionViewportPosition(n)
            + header.sectionSize(n) // 2)
        desk.grid.select_rows([0])
    else:
        header, at = desk.grid.horizontalHeader(), lambda n: QPoint(
            header.sectionViewportPosition(n) + header.sectionSize(n) // 2, 6)
        desk.grid.select_columns([0])
    _drag(header.viewport(), at(0), at(2))
    assert desk.unchanged()


def test_a_column_is_made_wider_for_reading_only(desk_of, qtbot,
                                                 monkeypatch):
    from flograph.ui.spreadsheet import view
    monkeypatch.setattr(view, "autosize_default_enabled", lambda: False)
    for where in ("tile", "maximized"):
        _made_wider(desk_of(where), qtbot)


def _made_wider(desk, qtbot) -> None:
    desk.lock(False)            # at the widths the table has
    desk.lock(True)
    header = desk.grid.horizontalHeader()
    edge = QPoint(header.sectionViewportPosition(PLAN)
                  + header.sectionSize(PLAN) - 1, 6)
    was = header.sectionSize(PLAN)
    _drag(header.viewport(), edge, edge + QPoint(60, 0))
    qtbot.waitUntil(lambda: not desk.grid._width_commit_timer.isActive())
    assert header.sectionSize(PLAN) > was
    assert desk.unchanged()
    desk.type_in((0, ACTUAL), "9")
    desk.pick((1, ACTUAL))
    desk.paste("5")
    assert header.sectionSize(PLAN) > was       # not back at the next figure
    assert desk.table()["columns"] == desk.before["columns"]
    desk.lock(False)
    assert header.sectionSize(PLAN) == was


def test_double_clicks_on_the_headers_change_nothing(desk, qtbot):
    header, rows = desk.grid.horizontalHeader(), desk.grid.verticalHeader()
    middle = header.sectionViewportPosition(PLAN) \
        + header.sectionSize(PLAN) // 2
    QTest.mouseDClick(header.viewport(), Qt.LeftButton, pos=QPoint(middle, 6))
    assert desk.said == [LOCKED]        # it would have been renamed
    header.sectionHandleDoubleClicked.emit(PLAN)
    desk.grid.select_columns([PLAN, ACTUAL])
    header.sectionHandleDoubleClicked.emit(PLAN)
    rows.sectionHandleDoubleClicked.emit(3)
    for action in ("fit", "fit_all"):
        desk.grid.actions[action].trigger()
    qtbot.waitUntil(lambda: not desk.grid._width_commit_timer.isActive()
                    and not desk.grid._height_commit_timer.isActive())
    assert desk.unchanged()


def test_hidden_columns_and_rows_stay_hidden(desk_of):
    desk = desk_of(locked=False)
    desk.model.hide_columns([ACTUAL])
    desk.model.hide_rows([1])
    desk.stack.clear()
    desk.lock(True)
    desk.before = desk.table()
    desk.grid.horizontalHeader().sectionHandleDoubleClicked.emit(PLAN)
    desk.grid.verticalHeader().sectionHandleDoubleClicked.emit(0)
    assert desk.unchanged()
    assert desk.said == [LOCKED, LOCKED]


def test_the_total_row_is_for_reading(desk, monkeypatch):
    bar = desk.bench.totals
    assert not bar.isHidden()
    monkeypatch.setattr(menus, "exec_menu", lambda *_: pytest.fail("a menu"))
    col, place = bar.column_rects()[PLAN]
    assert col == PLAN
    QTest.mouseClick(bar, Qt.LeftButton, pos=place.center())
    assert desk.said == [LOCKED]
    assert desk.unchanged()


# -------------------------------------------------------------------- menus

def _entries(menu, inside=""):
    """What a menu offers, those under its own menus as well."""
    found = []
    for action in menu.actions():
        if action.isSeparator() or not action.isVisible():
            continue
        if getattr(action, "defaultWidget", None):      # a heading
            found.append(("", action.defaultWidget().text()))
        elif action.menu():
            under = _entries(action.menu())
            assert under, f"nothing under {action.text()}"
            found += under
        else:
            found.append((action.objectName(), action.text()))
    return found


@pytest.fixture
def opened(monkeypatch):
    shown = []
    monkeypatch.setattr(menus, "exec_menu",
                        lambda menu, *_: shown.append(_entries(menu)))
    return shown


def _right_click(widget, pos) -> None:
    QApplication.sendEvent(widget, QContextMenuEvent(
        QContextMenuEvent.Mouse, pos, widget.mapToGlobal(pos)))


def test_a_right_click_on_the_corner_opens_nothing(desk, opened):
    _right_click(desk.grid.findChild(QAbstractButton), QPoint(4, 4))
    assert not opened and desk.unchanged()


@pytest.mark.parametrize("where", ["cell", "formula", "row", "column"])
@pytest.mark.parametrize("held", [False, True])
def test_a_right_click_offers_what_works(desk_of, opened, where, held):
    desk = desk_of("maximized", apply="submit" if held else "live")
    if held:
        desk.type_in((3, PLAN), "1")
    grid = desk.grid
    if where in ("cell", "formula"):
        _right_click(grid.viewport(),
                     desk.spot(1, PLAN if where == "cell" else GAP))
    else:
        header = (grid.verticalHeader() if where == "row"
                  else grid.horizontalHeader())
        header.customContextMenuRequested.emit(
            QPoint(4, header.sectionViewportPosition(1) + 4)
            if where == "row"
            else QPoint(header.sectionViewportPosition(1) + 4, 4))
    (entries,) = opened
    names = [name.removeprefix("sheet_") for name, _text in entries if name]
    assert "open_dropdown" not in names and "next_problem" not in names
    assert {"copy" if where != "column" else "copy_headers"} <= set(names)
    assert [name for name in names if not THERE.get(name)] == []
    assert len(names) == len(set(names))
    assert ("submit" in names) == ("discard" in names) == held
    # every heading has something under it
    kinds = [bool(name) for name, _text in entries] + [False]
    assert not [text for (name, text), after in zip(entries, kinds[1:])
                if not name and not after]


def test_the_window_s_own_commands_go_by_the_same_rule(desk):
    desk.pick((0, PLAN), (1, PLAN))
    assert desk.grid.edit_command("duplicate")      # fills down in a grid
    assert desk.said == [LOCKED]
    assert desk.unchanged()


def test_find_and_select_offers_what_works(desk, opened):
    find = next(button for button in _buttons(desk)
                if button._action.objectName() == "sheet_find")
    find.click()
    (entries,) = opened
    names = {name.removeprefix("sheet_") for name, _text in entries if name}
    assert {"find", "goto", "select_blanks"} <= names
    assert "replace" not in names


def test_the_list_on_a_heading_filters_and_does_not_sort(desk):
    from flograph.ui.spreadsheet.filter import FilterPopup
    popup = FilterPopup(desk.grid, 0)
    popup.setParent(desk.bench)
    popup.show()
    said = [button.text() for button in popup.findChildren(QPushButton)
            if button.isVisible()]
    assert said == ["Clear Filter", "OK"]
    for item in popup._values():
        item.setCheckState(Qt.Checked if item.data(Qt.UserRole) == "West"
                           else Qt.Unchecked)
    popup._apply()
    assert desk.grid.visible_row_count() == 1
    assert desk.unchanged()


def test_find_does_not_replace(desk_of):
    desk = desk_of(locked=False)
    desk.grid.find_replace(True)
    dialog = desk.grid._find_dialog
    assert not dialog.replace_all_button.isHidden()
    desk.lock(True)             # with the dialog still open
    assert dialog.replace_all_button.isHidden()
    desk.grid.find_replace(True)
    assert dialog.replace_all_button.isHidden()
    dialog.find_edit.setText("West")
    assert dialog.find_next()
    assert desk.grid.currentIndex().row() == 3
    dialog.close()


# ------------------------------------------------------- ribbon and Submit

def _buttons(desk) -> list:
    return [button for button in desk.bench.ribbon.findChildren(RibbonButton)
            if button.isVisibleTo(desk.bench)]


def test_the_ribbon_is_one_line_of_what_works(desk):
    ribbon = desk.bench.ribbon
    names = [button._action.objectName().removeprefix("sheet_")
             for button in _buttons(desk)]
    assert {"copy", "paste", "undo", "redo", "find", "save_excel"} \
        <= set(names)
    assert all(THERE[name] for name in names)
    assert not any(tab.isVisibleTo(ribbon) for tab in ribbon._tab_buttons)
    assert not desk.bench.formula_bar.isVisibleTo(desk.bench)
    low = ribbon.sizeHint().height()
    desk.lock(False)
    assert desk.bench.formula_bar.isVisibleTo(desk.bench)
    assert ribbon._tab_buttons[0].isVisibleTo(ribbon)
    assert ribbon.sizeHint().height() > 2 * low


def test_submit_is_in_sight_in_a_narrow_tile(desk_of):
    desk = desk_of(locked=False, apply="submit")
    desk.type_in((0, PLAN), "11")
    desk.graph.update_tile("p", "t", rect=(0, 0, 240, 300))
    desk.lock(True)
    QApplication.processEvents()
    room = desk.item._content_rect().width()
    assert desk.bench.width() <= room + 1
    for button in (desk.bench.ribbon._submit, desk.bench.ribbon._discard):
        assert button.isVisibleTo(desk.bench)
        right = button.mapTo(desk.bench, QPoint(button.width(), 0)).x()
        assert right <= desk.bench.width()


def test_a_ribbon_folded_away_elsewhere_still_shows_it(desk):
    ribbon = desk.bench.ribbon
    desk.lock(False)
    ribbon.set_collapsed(True)
    try:
        folded = ribbon.sizeHint().height()
        desk.lock(True)
        assert len(_buttons(desk)) > 5
        assert ribbon.sizeHint().height() <= 2 * folded
        assert not any(stack.isVisibleTo(ribbon)
                       for stack in ribbon._stacks.values())
        desk.lock(False)
        assert ribbon.collapsed
    finally:
        ribbon.set_collapsed(False)


def test_what_it_says_of_paste_and_copy_is_so(desk):
    tips = {name: desk.grid.actions[name].toolTip()
            for name in ("copy", "paste")}
    assert "grows" not in tips["paste"] and "formula" in tips["paste"]
    assert "come with them" not in tips["copy"]
    assert "Ctrl" in tips["paste"] or "⌘" in tips["paste"]


def test_edits_are_handed_in_or_taken_back(desk_of):
    for where in ("tile", "maximized"):
        desk = desk_of(where, apply="submit")
        ribbon = desk.bench.ribbon
        assert ribbon._submit.isVisibleTo(desk.bench)
        assert not ribbon._auto.isVisibleTo(desk.bench)
        desk.type_in((0, PLAN), "11")
        assert desk.table() == desk.before and desk.node.params["draft"]
        assert "1 change not submitted" in ribbon._pending_text.text()
        ribbon._discard.click()
        assert not desk.node.params["draft"]
        desk.type_in((0, PLAN), "12")
        QTest.keyClick(desk.grid, Qt.Key_F9)
        assert desk.cells()[0][PLAN] == "12"
        assert not desk.node.params["draft"]
        assert desk.node.params["apply"] == "submit"


# ---------------------------------------------------- the ways past a command

#: Every way the grid's model writes to its table, tried on a locked page
WRITES = {
    "clear_cells": lambda m: m.clear_cells([(0, PLAN), (0, GAP)]),
    "clear_formats": lambda m: m.clear_formats([(0, 0)]),
    "clear_outline": lambda m: m.clear_outline(),
    "define_name": lambda m: m.define_name("Other", "A1"),
    "delete_name": lambda m: m.delete_name("Plans"),
    "delete_notes": lambda m: m.delete_notes([(0, 0)]),
    "fill_cells": lambda m: m.fill_cells([(0, PLAN), (1, PLAN)], "=C1",
                                         (0, PLAN)),
    "fill_down": lambda m: m.fill_down(0, 3, [PLAN]),
    "fill_range": lambda m: m.fill_range((0, 1, 1, 1), (0, 1, 5, 1)),
    "fill_right": lambda m: m.fill_right(1, 2, [0, 1]),
    "format_cells": lambda m: m.format_cells([(1, 1)], b=True),
    "group_rows": lambda m: m.group_rows(0, 3),
    "hide_columns": lambda m: m.hide_columns([1]),
    "hide_rows": lambda m: m.hide_rows([1]),
    "insert_columns_at": lambda m: m.insert_columns_at(0),
    "insert_rows_at": lambda m: m.insert_rows_at(0),
    "move_columns": lambda m: m.move_columns([0], 2),
    "move_rows": lambda m: m.move_rows([0], 2),
    "paste_formats": lambda m: m.paste_formats((1, 1), [[{"b": True}]]),
    "promote_row_to_header": lambda m: m.promote_row_to_header(0),
    "remove_columns_at": lambda m: m.remove_columns_at([0]),
    "remove_rows_at": lambda m: m.remove_rows_at([0]),
    "rename_column": lambda m: m.rename_column(0, "Area"),
    "replace_all": lambda m: m.replace_all("North", "Nord"),
    "restore_order": lambda m: m.restore_order(SHEET["rows"][::-1]),
    "set_cells": lambda m: m.set_cells((3, PLAN), [["1"], ["2"]]),
    "set_column_choices": lambda m: m.set_column_choices(0, ["a"], True),
    "set_column_format": lambda m: m.set_column_format([2], {
        "kind": "percent"}),
    "set_column_total": lambda m: m.set_column_total([2], "mean"),
    "set_column_type": lambda m: m.set_column_type(1, "text"),
    "set_column_validation": lambda m: m.set_column_validation(
        [1], {"kind": "integer", "op": "at least", "a": "1"}),
    "set_column_widths": lambda m: m.set_column_widths({0: 300}),
    "set_freeze": lambda m: m.set_freeze(1, 1),
    "set_note": lambda m: m.set_note(1, 1, "x"),
    "set_row_heights": lambda m: m.set_row_heights({0: 60}),
    "set_show_totals": lambda m: m.set_show_totals(False),
    "sort_levels": lambda m: m.sort_levels([(1, False, False)]),
    "split_column": lambda m: m.split_column(0, [["a", "b"]] * 4,
                                             ["x", "y"], False),
    "ungroup_rows": lambda m: m.ungroup_rows(1, 2),
    "unhide_columns": lambda m: m.unhide_columns(),
    "unhide_rows": lambda m: m.unhide_rows(),
}
#: These two are the plumbing the others go through
PLUMBING = {"_structural", "_after_mutation"}


def test_no_way_of_writing_is_left_out():
    writers = {name for name, method in inspect.getmembers(
        SheetModel, inspect.isfunction)
        if any(f"{call}(" in inspect.getsource(method) for call in
               ("self._structural", "self._after_mutation",
                "self.sheet_edited.emit"))}
    assert writers - PLUMBING - {"_set_cell_text"} == set(WRITES)


@pytest.mark.parametrize("name", WRITES)
def test_the_table_itself_takes_figures_only(desk_of, name):
    desk = desk_of()
    whole = desk.model.sheet_dict()
    WRITES[name](desk.model)
    assert desk.model.sheet_dict() == whole
    assert desk.unchanged()


def test_formats_and_types_that_come_with_figures_are_left_out(desk_of):
    desk = desk_of()
    desk.model.set_cells((1, PLAN), [["5"]], cell_formats=[[{"b": True}]],
                         as_text=(PLAN,))
    assert desk.cells()[1][PLAN] == "5"
    assert {**desk.table(), "rows": None} == {**desk.before, "rows": None}


def test_a_grid_that_is_only_read_takes_nothing(qtbot):
    model = SheetModel(SHEET)
    model.set_read_only(True)
    assert not model.setData(model.index(0, PLAN), "5")
    model.set_cells((0, PLAN), [["5"]])
    model.clear_cells([(0, PLAN)])
    model.fill_cells([(0, PLAN)], "5", (0, PLAN))
    assert model.cell_source(0, PLAN) == "10"


# ----------------------------------------------------- locking and unlocking

def test_what_was_going_on_ends_when_the_page_is_locked(desk_of):
    desk = desk_of(locked=False)
    grid = desk.grid
    desk.pick((1, GAP))
    grid.trace_precedents()
    grid.set_show_formulas(True)
    grid.start_painter(sticky=True)
    assert grid.has_arrows and grid.painting
    desk.lock(True)
    assert not (grid.has_arrows or grid.painting or grid.show_formulas)
    desk.pick((1, PLAN))
    grid.painter_landed()
    assert desk.unchanged()


def test_a_grid_made_on_a_locked_page_is_locked(desk_of):
    desk = desk_of()
    tile = desk.graph.pages["p"].tiles["t"]
    desk.graph.remove_tile("p", "t")
    desk.graph.add_tile("p", tile)
    item = desk.scene.tile_items["t"]
    assert item._sheet_model is not desk.model
    assert item._sheet_model.values_only
    item.refresh_content()
    assert item._sheet_model.values_only
    assert not item._sheet_view.view.editable


def test_frozen_cells_go_by_the_same_rule(desk_of):
    desk = desk_of("maximized", locked=False)
    desk.model.set_freeze(1, 4)
    desk.stack.clear()
    desk.lock(True)
    QApplication.processEvents()
    desk.before = desk.table()
    pane = desk.grid.frozen_panes.pane_for(desk.model.index(1, GAP))
    desk.double_click(pane.viewport(), pane.visualRect(
        desk.model.index(1, GAP)).center())
    assert desk.unchanged() and LOCKED in desk.said[-1]
    desk.double_click(pane.viewport(), pane.visualRect(
        desk.model.index(1, PLAN)).center())
    editor = SheetDelegate.last_editor
    assert isinstance(editor, CellEdit) and pane.isAncestorOf(editor)
    QTest.keyClicks(editor, "3")
    QTest.keyClick(editor, Qt.Key_Return)
    assert desk.cells()[1][PLAN] == "3"


def test_an_equals_sign_does_not_make_a_click_point_at_a_cell(desk_of):
    desk = desk_of("maximized")
    desk.pick((0, PLAN))
    QTest.keyClick(desk.grid, "=")
    editor = SheetDelegate.last_editor
    assert desk.grid.ref_pointer._target(editor) is None


class TestInTheWindow:
    @pytest.fixture
    def window(self, qtbot, registry, tmp_path, monkeypatch):
        from PySide6.QtCore import QSettings

        from flograph.ui import mainwindow as mod
        path = str(tmp_path / "settings.ini")
        monkeypatch.setattr(mod, "QSettings", lambda *a, **k: QSettings(
            path, QSettings.IniFormat))
        win = mod.MainWindow(registry)
        win.confirm_close = False
        qtbot.addWidget(win)
        node = win.graph.add_node(registry.instantiate("flograph.io.table"))
        win.graph.set_param(node.id, "data", json.dumps(SHEET))
        for page_id, locked in (("open", False), ("shut", True)):
            win.graph.add_page(Page(id=page_id, title=page_id,
                                    view_mode=locked))
            win.graph.add_tile(page_id, Tile(
                id=f"t-{page_id}", node_id=node.id, port="table",
                rect=(0, 0, 600, 400)))
        return win

    @staticmethod
    def models(window) -> dict:
        return {name: window._dashboard_pages[name].scene.tile_items[
            f"t-{name}"]._sheet_model for name in ("open", "shut")}

    def test_a_page_is_locked_in_either_view(self, window):
        models = self.models(window)
        assert not models["open"].values_only and models["shut"].values_only
        window.app_view.enter()
        assert window.app_view.on
        models = self.models(window)
        assert models["open"].values_only and models["shut"].values_only
        window.app_view.leave()
        models = self.models(window)
        assert not models["open"].values_only and models["shut"].values_only
        window.graph.set_page_view_mode("open", True)
        window.graph.set_page_view_mode("shut", False)
        models = self.models(window)
        assert models["open"].values_only and not models["shut"].values_only

    def test_the_card_on_the_canvas_is_as_ever(self, window):
        window.app_view.enter()
        window.app_view.leave()
        (card,) = (item for item in window.scene.node_items.values()
                   if item._table_model is not None)
        assert not card._table_model.values_only
        assert card._table_widget.editable

    def test_the_cards_beside_it(self, window, registry):
        """A note is painted and a form hands in what is typed: neither is
        anything that a locked page would have to stop."""
        window.graph.set_page_view_mode("open", True)
        note = window.graph.add_node(registry.instantiate(
            "flograph.util.note"))
        form = window.graph.add_node(registry.instantiate(
            "flograph.input.user_form"))
        for node in (note, form):
            window.graph.add_tile("open", Tile(
                id=node.id, node_id=node.id, port="",
                rect=(700, 0, 300, 200)))
        items = window._dashboard_pages["open"].scene.tile_items
        assert items[note.id]._proxy.widget() is None \
            or not items[note.id]._proxy.isVisible()
        words = [label.text() for label in
                 items[form.id]._control_widget.findChildren(QLabel)]
        assert not any("Properties" in text for text in words)
