"""The key in a Table's heading: which column names the input's rows, wherever
the table is shown, and what is said when flograph has chosen it."""
import json

import pandas as pd
import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QHelpEvent, QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QGraphicsView, QLineEdit,
                               QVBoxLayout, QWidget)

from flograph.core import Graph, NodeRegistry, Page, Tile
from flograph.engine import ExecutionEngine
from flograph.ui.canvas.scene import NodeGraphScene
from flograph.ui.commands import DisconnectCommand
from flograph.ui.dashboard.dashboard_scene import DashboardScene
from flograph.ui.dashboard.dashboard_view import DashboardView
from flograph.ui.properties.params_panel import ParamsPanel
from flograph.ui.spreadsheet import SheetEditorDialog
from flograph.ui.spreadsheet.binding import commit_edit, shown_sheet
from flograph.ui.spreadsheet.delegates import SheetDelegate

INVOICES = pd.DataFrame({"Customer": ["Acme", "Bolt", "Core"],
                         "Invoice No": [2041, 2043, 2044],
                         "Net": [50.5, 60.0, 70.25]})
CUSTOMER, INVOICE, NET, PAID = range(4)
MEANS = "What you type beside these rows stays with its Invoice No."
CHANGE = (" To go by another column, choose it in Properties, under Rows are "
          "known by.")
SAYS = MEANS + CHANGE


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


class Window(QWidget):
    """The main window, as far as a grid asks for it."""

    def __init__(self) -> None:
        super().__init__()
        self.told = []
        QVBoxLayout(self)
        self.resize(900, 600)

    def show_status(self, text: str, _timeout: int = 0) -> None:
        self.told.append(text)


class Desk:
    """A step with invoices, and a Table under it with a column of its own,
    on the canvas, on a page, or filling the page."""

    def __init__(self, qtbot, registry, where, apply="live", given=INVOICES):
        self.graph, self.stack = Graph(), QUndoStack()
        self.engine = ExecutionEngine(self.graph)
        source, self.node = (self.graph.add_node(registry.instantiate(
            "flograph.io.table", pos=(x, 0))) for x in (0, 400))
        self.graph.connect(source.id, "table", self.node.id, "table")
        self.graph.set_param(self.node.id, "apply", apply)
        self.engine.cache.set(source.id, {"table": given}, 0.01)
        sheet = shown_sheet(self.graph, self.engine.cache, self.node.id)
        sheet = {**sheet, "columns": [*sheet["columns"], {"name": "Paid"}],
                 "rows": [[*row, ""] for row in sheet["rows"]]}
        commit_edit(self.graph, self.stack, self.node.id, sheet)
        self.stack.clear()
        self.window = Window()
        qtbot.addWidget(self.window)
        self.grid = getattr(self, "_" + where)(registry)
        self.model = self.grid.model()
        self.window.show()
        QApplication.processEvents()

    def _card(self, registry):
        self.scene = NodeGraphScene(self.graph, self.stack, registry=registry)
        self.scene.engine = self.engine
        self.window.layout().addWidget(QGraphicsView(self.scene))
        return self.scene.node_items[self.node.id]._table_widget

    def _tile(self, registry, locked=False):
        self.graph.add_page(Page(id="p", title="Open"))
        self.scene = DashboardScene(self.graph, self.engine, self.stack, "p")
        self.scene.registry = registry
        self.page = DashboardView(self.scene)
        self.window.layout().addWidget(self.page)
        self.graph.add_tile("p", Tile(id="t", node_id=self.node.id,
                                      port="table", rect=(0, 0, 700, 400)))
        self.scene.set_view_mode(locked)
        self.page.set_view_mode(locked)
        return self.scene.tile_items["t"]._sheet_view.view

    def _locked(self, registry):
        return self._tile(registry, locked=True)

    def _maximized(self, registry):
        self._tile(registry)
        self.window.show()
        self.page.enter_fullscreen(self.scene.tile_items["t"])
        return self.page.fullscreen_overlay.content.view

    def type(self, row: int, text: str, col: int = PAID) -> None:
        assert self.model.setData(self.model.index(row, col), text)
        QApplication.processEvents()

    def known(self) -> list:
        return json.loads(self.node.params["data"]).get("known", [])


@pytest.fixture
def desk_of(qtbot, registry):
    made = []

    def make(where="card", **how):
        made.append(Desk(qtbot, registry, where, **how))
        return made[-1]
    yield make
    for desk in made:
        desk.stack.clear()


@pytest.mark.parametrize("where", ["card", "tile", "locked", "maximized"])
def test_the_first_thing_typed_puts_a_key_in_the_heading(
        desk_of, qtbot, where):
    desk = desk_of(where)
    assert not desk.grid.key and not desk.window.told
    header = desk.grid.horizontalHeader()
    narrow = header.sectionSizeHint(INVOICE)
    desk.type(1, "60")
    assert desk.grid.key == {INVOICE} and desk.known() == ["Invoice No"]
    assert header.sectionSizeHint(INVOICE) > narrow         # there is room
    qtbot.waitUntil(lambda: desk.grid.columnWidth(INVOICE)
                    >= header.sectionSizeHint(INVOICE))
    # on a locked page it can't be changed
    says = MEANS if where == "locked" else SAYS
    assert desk.window.told == [says] and desk.grid.key_text() == says
    desk.type(2, "70")
    assert desk.grid.key == {INVOICE} and desk.window.told == [says]


@pytest.mark.parametrize("typed", [True, False])
def test_the_same_typed_again_in_a_cell_and_a_cell_only_opened(
        desk_of, qtbot, typed):
    """Bolt has two invoices, and one of them had another number when this was
    typed: is it the one? To type it again says so, and to look doesn't."""
    desk = desk_of(given=INVOICES.assign(Customer=["Acme", "Bolt", "Bolt"]))
    desk.graph.set_param(desk.node.id, "known_by", "Customer")
    desk.type(1, "60")
    data = json.loads(desk.node.params["data"])
    data["rows"][1][INVOICE] = "1999"
    desk.graph.set_param(desk.node.id, "data", json.dumps(data))
    desk.model.set_sheet(shown_sheet(desk.graph, desk.engine.cache,
                                     desk.node.id))         # as a run does
    had, at = desk.stack.count(), desk.model.index(1, PAID)
    desk.grid.setCurrentIndex(at)
    desk.grid.edit(at)
    editor = SheetDelegate.last_editor
    if typed:
        QTest.keyClicks(editor, "60")
    QTest.keyClick(editor, Qt.Key_Return)
    QApplication.processEvents()
    assert desk.model.sheet.cell(1, PAID) == "60"
    now = json.loads(desk.node.params["data"])["rows"][1][INVOICE]
    assert (desk.stack.count() - had, now) == (
        (1, "2043") if typed else (0, "1999"))


def test_undo_takes_the_choice_back_with_the_entry(desk_of):
    desk = desk_of()
    desk.type(1, "60")
    desk.stack.undo()
    QApplication.processEvents()
    assert not desk.grid.key and not desk.known()
    desk.stack.redo()
    QApplication.processEvents()
    assert desk.grid.key == {INVOICE}
    assert desk.window.told == [SAYS]       # nothing new was typed


def test_the_key_goes_by_the_setting(desk_of):
    desk = desk_of()
    desk.type(1, "60")
    desk.graph.set_param(desk.node.id, "known_by", "Customer, Invoice No")
    QApplication.processEvents()
    assert desk.grid.key == {CUSTOMER, INVOICE}
    assert desk.grid.key_text() == (
        "What you type beside these rows stays with its Customer and Invoice "
        "No." + CHANGE)
    desk.graph.set_param(desk.node.id, "known_by", "")
    QApplication.processEvents()
    assert desk.grid.key == {INVOICE} and desk.window.told == [SAYS]


def test_what_the_user_has_set_is_not_told_as_a_choice(desk_of):
    desk = desk_of()
    desk.graph.set_param(desk.node.id, "known_by", "Customer")
    QApplication.processEvents()
    desk.type(1, "60")
    assert desk.grid.key == {CUSTOMER} and not desk.window.told


def test_what_is_held_until_submit_has_its_key_already(desk_of):
    desk = desk_of(apply="submit")
    desk.type(1, "60")
    assert desk.grid.key == {INVOICE} and not desk.known()
    assert desk.window.told == [SAYS]


def test_the_heading_says_what_the_key_means(desk_of, monkeypatch):
    desk, shown = desk_of(), []
    monkeypatch.setattr("flograph.ui.data_table.show_tooltip",
                        lambda _at, text, *_: shown.append(text))
    desk.type(1, "60")
    header = desk.grid.horizontalHeader()
    for col in (INVOICE, NET):
        spot = QPoint(header.sectionViewportPosition(col) + 5, 5)
        QApplication.sendEvent(header.viewport(), QHelpEvent(
            QEvent.ToolTip, spot, header.mapToGlobal(spot)))
    (said,) = [text for text in shown if SAYS in text]
    assert "Invoice No" in said.split("\n")[0]


def test_there_is_no_key_while_the_wire_is_cut(desk_of):
    desk = desk_of()
    desk.type(1, "60")
    wire = desk.graph.input_connection(desk.node.id, "table")
    desk.stack.push(DisconnectCommand(desk.graph, wire.id))
    QApplication.processEvents()
    assert not desk.grid.key
    desk.stack.undo()
    QApplication.processEvents()
    assert desk.grid.key == {INVOICE}


def test_a_frozen_column_shows_its_key(desk_of, qtbot):
    desk = desk_of()
    desk.model.set_freeze(1, 2)
    QApplication.processEvents()
    panes = desk.grid._frozen.panes()
    desk.type(1, "60")
    assert desk.grid.key == {INVOICE}
    want = panes["cols"].horizontalHeader().sectionSizeHint(INVOICE)
    qtbot.waitUntil(lambda: all(
        panes[side].columnWidth(INVOICE) >= want for side in ("cols", "corner")))


def test_the_full_editor_keeps_the_choice_it_made(desk_of, qtbot):
    desk = desk_of()
    editor = SheetEditorDialog(
        shown_sheet(desk.graph, desk.engine.cache, desk.node.id), title="t",
        host=desk.grid.host, reload=lambda: shown_sheet(
            desk.graph, desk.engine.cache, desk.node.id))
    qtbot.addWidget(editor)
    editor.on_apply = lambda data: commit_edit(
        desk.graph, desk.stack, desk.node.id, data)
    editor.model.setData(editor.model.index(1, PAID), "60")
    assert not editor.view.key
    editor.apply_now()
    assert editor.view.key == {INVOICE} and desk.known() == ["Invoice No"]
    editor.model.setData(editor.model.index(2, PAID), "70")
    editor.apply_now()
    assert desk.known() == ["Invoice No"]
    assert [row[PAID] for row in json.loads(desk.node.params["data"])["rows"]
            ] == ["", "60", "70"]


def test_the_setting_shows_what_flograph_chose(desk_of, qtbot):
    desk = desk_of()
    panel = ParamsPanel(desk.graph, desk.stack, cache=desk.engine.cache)
    qtbot.addWidget(panel)
    panel.set_node(desk.node.id)

    def empty() -> str:
        box = panel.tree.itemWidget(panel._rows["known_by"], 1)
        return box.findChild(QLineEdit).placeholderText()
    assert empty() == "empty = flograph chooses"
    desk.type(1, "60")
    assert empty() == "Invoice No, chosen by flograph"
    desk.stack.undo()
    assert empty() == "empty = flograph chooses"
