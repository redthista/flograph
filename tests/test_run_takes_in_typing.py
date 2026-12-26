"""F5 or Ctrl+S pressed while still typing: the run starts with what is in the
box, and the file holds it.

Real keys and clicks, all through the view that draws the card: Qt gives a
widget on a card the keyboard by way of that view, which is what kept the
window from finding the box (board card #192).
"""
import json

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractSpinBox, QApplication, QGraphicsProxyWidget,
    QLineEdit, QPlainTextEdit, QWidget,
)

from flograph.core import NodeRegistry, Page, serialization
from flograph.core.control_apply import BUTTON
from flograph.core.graph import Tile
from flograph.ui import mainwindow as mw
from flograph.ui.edit_commands import keyboard_widget
from flograph.ui.mainwindow import MainWindow
from flograph.ui.spreadsheet import SpreadsheetView

TABLE = "flograph.io.table"
NUMBER = "flograph.input.number"
TEXT = "flograph.input.text"
PANEL = "flograph.input.input_panel"
REPORT = "flograph.viz.report_card"
TWO_FIELDS = {"fields": "Top = number default=10\nWho = text customer"}
ONE_CELL = {"data": json.dumps({
    "version": 2, "columns": [{"name": "A", "type": "auto"}],
    "rows": [["1"], ["2"]]})}


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def window(qtbot, registry, tmp_path, monkeypatch):
    ini_path = str(tmp_path / "test_settings.ini")
    monkeypatch.setattr(
        mw, "QSettings",
        lambda *a, **k: QSettings(ini_path, QSettings.IniFormat))
    win = MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    win.resize(1400, 900)
    with qtbot.waitActive(win):
        win.show()
        win.activateWindow()
    return win


@pytest.fixture
def started(window, monkeypatch):
    """The settings of the one step as each run was started; nothing runs."""
    starts = []
    monkeypatch.setattr(window.engine, "run_all", lambda *a, **k: starts.append(
        [dict(node.params) for node in window.graph.nodes.values()][0]))
    monkeypatch.setattr(window.engine, "request_run", lambda *a, **k: None)
    return starts


def _step(window, type_id, params=None):
    node = window.registry.instantiate(type_id, pos=(40, 40))
    node.params.update(params or {})
    window.graph.add_node(node)
    QApplication.processEvents()
    return node


def _shown(window, node, where):
    """The view and the item that show it on its card, or on a new tile."""
    if where == "card":
        return window.view, window.scene.node_items[node.id]
    window.graph.add_page(Page(id="p", title="Board"))
    window.graph.add_tile("p", Tile(
        id="t", node_id=node.id, port=node.spec.outputs[0].name,
        rect=(20.0, 20.0, 500.0, 400.0)))
    window.page_bar.select_page("p")
    QApplication.processEvents()
    board = window._dashboard_pages["p"]
    return board.view, board.scene.tile_items["t"]


def _press(kind, *args) -> None:
    kind(QApplication.focusWidget(), *args)


def _click_into(window, view, item, kind, name="") -> None:
    """Click the widget of this kind on a card or a tile."""
    proxy, box = next(
        (child, widget) for child in item.childItems()
        if isinstance(child, QGraphicsProxyWidget) and child.widget()
        for widget in (child.widget(), *child.widget().findChildren(QWidget))
        if isinstance(widget, kind) and widget.isVisibleTo(child.widget())
        and name in widget.objectName())
    if kind is SpreadsheetView:
        at = box.visualRect(box.model().index(0, 0)).center()
        box = box.viewport()
    else:
        at = box.rect().center()
    at = box.mapTo(proxy.widget(), at)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                     view.mapFromScene(proxy.mapToScene(at.x(), at.y())))


@pytest.mark.parametrize("where", ["card", "tile"])
@pytest.mark.parametrize("type_id, kind, params, typed, taken", [
    (TABLE, SpreadsheetView, ONE_CELL, "77",
     lambda p: json.loads(p["data"])["rows"][0][0] == "77"),
    (NUMBER, QAbstractSpinBox, {}, "7", lambda p: p["value"] == 7),
    (TEXT, QLineEdit, {}, "north", lambda p: p["value"] == "north"),
    (TEXT, QPlainTextEdit, {"multiline": True}, "north",
     lambda p: p["value"] == "north"),
], ids=["cell", "number", "text", "lines"])
def test_on_a_card_and_a_tile(window, started, where, type_id, kind, params,
                              typed, taken):
    node = _step(window, type_id, params)
    _click_into(window, *_shown(window, node, where), kind)
    if kind is not SpreadsheetView:
        _press(QTest.keyClick, Qt.Key_A, Qt.ControlModifier)
    _press(QTest.keyClicks, typed)
    assert not taken(node.params)

    _press(QTest.keyClick, Qt.Key_F5)
    assert len(started) == 1 and taken(started[0])
    # the keyboard is where it was, and not on the canvas with the steps
    assert isinstance(keyboard_widget(), kind)
    _press(QTest.keyClick, Qt.Key_Backspace)
    assert node.id in window.graph.nodes


@pytest.mark.parametrize("where", ["card", "tile"])
@pytest.mark.parametrize("type_id, kind, params, flow", [
    (NUMBER, QAbstractSpinBox, {"maximum": 999}, 752),
    (TEXT, QLineEdit, {}, "752"),
    (TEXT, QPlainTextEdit, {"multiline": True}, "752"),
    (PANEL, QLineEdit, {"fields": "Who = text customer"}, '{"who": "752"}'),
], ids=["number", "text", "lines", "panel"])
def test_what_is_typed_after_it_is_there_when_the_run_ends(
        window, started, where, type_id, kind, params, flow):
    """The step's card wrote the old value over it, or put the cursor back to
    the start of the text."""
    node = _step(window, type_id, params)
    _click_into(window, *_shown(window, node, where), kind)
    _press(QTest.keyClick, Qt.Key_A, Qt.ControlModifier)
    for digit in "752":
        _press(QTest.keyClicks, digit)
        if digit == "7":
            _press(QTest.keyClick, Qt.Key_F5)
            assert "7" in str(node.params["value"])
        window.engine.node_succeeded.emit(node.id)
    _press(QTest.keyClick, Qt.Key_F5)
    assert node.params["value"] == flow


@pytest.mark.parametrize("where", ["card", "tile"])
@pytest.mark.parametrize("type_id, params, button, flow", [
    (TEXT, {"apply": BUTTON}, "control_apply", "north"),
    (PANEL, {"apply": BUTTON}, "panel_apply", '{"top": 25, "who": "north"}'),
    (PANEL, {"apply": BUTTON}, "panel_reset", ""),
    (PANEL, {"show_reset": True}, "control_reset", ""),
], ids=["text", "panel", "reset", "reset at the top"])
def test_apply_and_reset_are_for_it_as_well(window, started, where, type_id,
                                            params, button, flow):
    """A click on them leaves the keyboard in the box. Apply sent on the value
    from before, and what Reset should have cleared came back."""
    if type_id == PANEL:
        params = params | TWO_FIELDS
    node = _step(window, type_id, params)
    view, item = _shown(window, node, where)
    if type_id == PANEL:            # another field is changed already
        item._control_widget.field_widget("top")._spin.setValue(25)
    _click_into(window, view, item, QLineEdit, "control_text")
    box = keyboard_widget()
    _press(QTest.keyClicks, "north")
    _click_into(window, view, item, QAbstractButton, button)
    assert node.params["value"] == flow
    QApplication.focusWidget().clearFocus()
    assert box.text() == ("north" if flow else "")
    assert ("north" in f"{node.params}") == bool(flow)


@pytest.mark.parametrize("type_id, name, kind, typed, taken", [
    (NUMBER, "decimals", QAbstractSpinBox, "3", 3),
    (NUMBER, "maximum", QAbstractSpinBox, "250.5", 250.5),
    (TEXT, "caption", QLineEdit, "north", "north"),
    ("flograph.io.read_csv", "path", QLineEdit, "north.csv", "north.csv"),
], ids=["whole number", "number", "text", "file"])
def test_in_properties(window, started, type_id, name, kind, typed, taken):
    node = _step(window, type_id)
    window.scene.select_items([window.scene.node_items[node.id]])
    QApplication.processEvents()
    panel = window.params_panel
    box = panel.tree.itemWidget(panel._rows[name], 1)
    if not isinstance(box, kind):
        box = box.findChild(kind)
    box.setFocus()
    _press(QTest.keyClick, Qt.Key_A, Qt.ControlModifier)
    _press(QTest.keyClicks, typed)
    assert node.params[name] != taken

    _press(QTest.keyClick, Qt.Key_F5)
    assert [params[name] for params in started] == [taken]
    assert QApplication.focusWidget() is box


@pytest.mark.parametrize("type_id", ["flograph.util.note", REPORT])
def test_in_a_note_you_can_go_on_typing(window, started, type_id):
    node = _step(window, type_id, {"text": "Read "})
    item = window.scene.node_items[node.id]
    QTest.mouseDClick(
        window.view.viewport(), Qt.LeftButton, Qt.NoModifier,
        window.view.mapFromScene(item.mapToScene(
            item.width / 2, item.body_height / 2)))
    _press(QTest.keyClicks, "me")
    assert node.params["text"] == "Read "
    _press(QTest.keyClick, Qt.Key_F5)
    assert [params["text"] for params in started] == ["Read me"]
    _press(QTest.keyClicks, " first")
    _press(QTest.keyClick, Qt.Key_Return, Qt.ControlModifier)
    assert node.params["text"] == "Read me first"


def test_on_the_canvas_nothing_is_taken_away(window, started):
    _step(window, NUMBER)
    window.view.setFocus()
    _press(QTest.keyClick, Qt.Key_F5)
    assert len(started) == 1
    assert QApplication.focusWidget() is window.view


def _type_decimals(window, typed="3"):
    """A Number step whose Decimals box holds `typed`, not yet taken in."""
    node = _step(window, NUMBER)
    window.undo_stack.setClean()
    window.scene.select_items([window.scene.node_items[node.id]])
    QApplication.processEvents()
    panel = window.params_panel
    box = panel.tree.itemWidget(panel._rows["decimals"], 1)
    box = box if isinstance(box, QAbstractSpinBox) else box.findChild(
        QAbstractSpinBox)
    box.setFocus()
    _press(QTest.keyClick, Qt.Key_A, Qt.ControlModifier)
    _press(QTest.keyClicks, typed)
    assert node.params["decimals"] != int(typed)
    return node, box


@pytest.mark.parametrize("how", ["save", "save as", "export"])
def test_a_file_holds_what_is_being_typed(window, tmp_path, monkeypatch, how):
    node, box = _type_decimals(window)
    path = tmp_path / ("sales.flowf" if how == "export" else "sales.flograph")
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName",
                        lambda *a, **k: (str(path), ""))
    if how == "save":
        window._project_path = str(path)
        _press(QTest.keyClick, Qt.Key_S, Qt.ControlModifier)
    elif how == "save as":
        window._save_as()
    else:
        window._export_workflow()
    window._wait_for_cache_save()
    saved = serialization.load(str(path), window.registry)
    assert saved.nodes[node.id].params["decimals"] == 3
    assert QApplication.focusWidget() is box


def test_closing_asks_about_what_is_being_typed(window, monkeypatch):
    _type_decimals(window)
    asked = []
    monkeypatch.setattr(mw.QMessageBox, "question", lambda *a, **k: (
        asked.append(a[2]), mw.QMessageBox.Cancel)[1])
    assert window._confirm_discard() is False
    assert len(asked) == 1
