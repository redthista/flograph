"""Canvas shortcuts (Delete/Backspace/F/arrows) must not steal keystrokes
from a focused in-canvas editor (note editor, table cell)."""
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from flograph.core import Graph, NodeRegistry, Page, Tile
from flograph.ui.canvas import NodeGraphScene
from flograph.ui.canvas.view import NodeGraphView
from flograph.ui.edit_commands import keyboard_widget
from flograph.ui.mainwindow import MainWindow
from flograph.ui.spreadsheet.filter import FilterPopup


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def env(qtbot, registry):
    graph = Graph()
    stack = QUndoStack()
    scene = NodeGraphScene(graph, stack, registry=registry)
    view = NodeGraphView(scene)
    qtbot.addWidget(view)
    view.show()
    return graph, stack, scene, view


def test_backspace_in_note_editor_edits_text_not_delete_node(env, registry):
    graph, stack, scene, view = env
    note = graph.add_node(registry.instantiate("flograph.util.note"))
    item = scene.node_items[note.id]
    item.start_note_edit()
    editor = item._note_editor_widget
    editor.setFocus()
    editor.selectAll()

    QTest.keyClick(editor, Qt.Key_Backspace)

    assert note.id in graph.nodes
    assert editor.toPlainText() == ""


def test_letter_f_in_note_editor_types_not_frame(env, registry):
    graph, stack, scene, view = env
    note = graph.add_node(registry.instantiate("flograph.util.note"))
    item = scene.node_items[note.id]
    item.start_note_edit()
    editor = item._note_editor_widget
    editor.setFocus()
    editor.clear()

    QTest.keyClick(editor, Qt.Key_F)

    assert editor.toPlainText() == "f"


def test_arrow_keys_in_table_move_cell_cursor_not_node(env, registry):
    graph, stack, scene, view = env
    table = graph.add_node(registry.instantiate("flograph.io.table"))
    item = scene.node_items[table.id]
    grid = item._table_widget
    grid.setCurrentIndex(grid.model().index(0, 0))
    grid.setFocus()
    before_pos = item.pos()

    QTest.keyClick(grid, Qt.Key_Right)

    assert grid.currentIndex().column() == 1
    assert item.pos() == before_pos


def test_delete_is_for_the_cells_after_a_columns_list(env, registry, qtbot):
    """The step went, with all that was typed in it."""
    graph, stack, scene, view = env
    table = graph.add_node(registry.instantiate("flograph.io.table"))
    item = scene.node_items[table.id]
    item.setSelected(True)
    grid = item._table_widget
    view.activateWindow()
    qtbot.waitUntil(view.isActiveWindow)
    view.setFocus()
    scene.setFocusItem(grid.window().graphicsProxyWidget())
    grid.setFocus()
    assert keyboard_widget() is grid                            # setup

    grid.open_column_filter(0)
    popup = QApplication.activePopupWidget()
    assert isinstance(popup, FilterPopup)                       # setup
    QTest.keyClick(popup, Qt.Key_Escape)

    assert QApplication.activePopupWidget() is None
    assert keyboard_widget() is grid
    QTest.keyClick(view, Qt.Key_Delete)
    assert table.id in graph.nodes

    grid.open_column_filter(0)
    graph.remove_node(table.id)
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    QApplication.activePopupWidget().close()    # and no complaint


def test_delete_key_still_removes_selected_node_when_nothing_focused(env, registry):
    graph, stack, scene, view = env
    note = graph.add_node(registry.instantiate("flograph.util.note"))
    item = scene.node_items[note.id]
    item.setSelected(True)
    view.setFocus()

    QTest.keyClick(view, Qt.Key_Backspace)

    assert note.id not in graph.nodes


class TestEscDuringARun:
    """Esc is the window's Stop then. What has the keyboard comes first, if
    there is something for Esc to end in it, and the next Esc stops the run."""

    @pytest.fixture
    def window(self, qtbot, registry):
        window = MainWindow(registry)
        window.confirm_close = False
        qtbot.addWidget(window)
        window.show()
        qtbot.waitUntil(window.isActiveWindow)
        return window

    def a_note(self, window, qtbot):
        """Being written."""
        item = self.item(window, "util.note")
        item.start_note_edit()
        self.keyboard_on(window, qtbot, item._note_editor_widget)
        return lambda: item._note_editor_widget is not None

    def a_pick(self, window, qtbot):
        """In a Show Table that filters by a click."""
        import pandas as pd
        item = self.item(window, "viz.show_table", on_click="select many",
                         selected='{"cells": {"region": ["N"]}}')
        window.engine.cache.set(item.node.id, {"table": pd.DataFrame(
            {"region": ["N", "S"]})}, 0.0)
        window._on_table_viewer_node_succeeded(item.node.id)
        table = item._table_viewer_view
        self.keyboard_on(window, qtbot, table)
        return lambda: bool(table.picks_text())

    def a_painter(self, window, qtbot):
        """The format painter of a Table."""
        grid = self.item(window, "io.table")._table_widget
        self.keyboard_on(window, qtbot, grid)
        grid.start_painter(sticky=True)
        return lambda: grid.painting

    def a_fill(self, window, qtbot):
        """Cells being filled by dragging, in a Table."""
        grid = self.item(window, "io.table")._table_widget
        self.keyboard_on(window, qtbot, grid)
        grid._fill._source = (0, 0, 0, 0)
        return lambda: grid._fill.dragging

    def a_tile(self, window, qtbot, kind="viz.show_plot"):
        """One that fills its page."""
        node = self.item(window, kind).node
        window.graph.add_page(Page(id="p", title="Page"))
        window.graph.add_tile("p", Tile(id="t", node_id=node.id,
                                        port=node.spec.outputs[0].name))
        window.page_bar.select_page("p")
        page = window._dashboard_pages["p"]
        page.view.setFocus()
        page.scene.toggle_fullscreen("t")
        return lambda: page.view.fullscreen_tile is not None

    def a_tile_with_cells(self, window, qtbot):
        """That one is drawn over the page, and has the keyboard."""
        return self.a_tile(window, qtbot, "io.table")

    @staticmethod
    def item(window, kind, **params):
        node = window.registry.instantiate(f"flograph.{kind}")
        node.params.update(params)
        window.graph.add_node(node)
        return window.scene.node_items[node.id]

    @staticmethod
    def keyboard_on(window, qtbot, widget):
        qtbot.waitUntil(widget.isVisible)
        window.view.setFocus()
        window.scene.setFocusItem(widget.window().graphicsProxyWidget())
        widget.setFocus()
        assert keyboard_widget() is widget

    @pytest.mark.parametrize("what", [
        "a_note", "a_pick", "a_painter", "a_fill", "a_tile",
        "a_tile_with_cells"])
    def test_it_ends_what_has_the_keyboard_first(self, window, qtbot, what,
                                                 monkeypatch):
        going_on = getattr(self, what)(window, qtbot)
        stopped = []
        window.action_cancel.triggered.connect(lambda: stopped.append(1))
        monkeypatch.setattr(window.engine, "_active", True)
        window.app_view.sync()
        assert going_on()                                       # setup
        QTest.keyClick(window.windowHandle(), Qt.Key_Escape)
        assert not going_on() and not stopped
        QTest.keyClick(window.windowHandle(), Qt.Key_Escape)
        assert stopped
