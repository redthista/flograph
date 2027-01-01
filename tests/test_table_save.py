"""Save as Excel, wherever a table is on show: on a card, on a tile, in the
Inspector and a window of its own, in a Table step, and every table of a page
at once."""
import json
import os
import tempfile
import threading
import time
from types import SimpleNamespace

import openpyxl
import pandas as pd
import pytest
from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox

from flograph.core import Page, Tile
from flograph.core.table_format import style_payload
from flograph.ui import mainwindow as mod, table_save
from flograph.ui.commands import (
    AddPageCommand, AddTileCommand, SetPageViewModeCommand, SetParamCommand,
)
from flograph.ui.dashboard import dashboard_view, page_export
from flograph.ui.data_table import DataTableView

FRAME = pd.DataFrame({"region": ["North", "South", "East"],
                      "code": ["007", "1-2", "012"],
                      "sales": [1234.5678901234, 99.5, None]})
AS_SAVED = [["region", "code", "sales"], ["North", "007", 1234.5678901234],
            ["South", "1-2", 99.5], ["East", "012", None]]
LONG = 60_000           # ms: a slow machine is not a fault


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
    yield win
    qtbot.waitUntil(lambda: table_save.SaveJob.now is None, timeout=LONG)


@pytest.fixture
def boxes(monkeypatch):
    """What the message boxes said. A question is answered with Yes."""
    said = []

    def answer(_parent, title, text, *_buttons):
        said.append((title, text))
        return QMessageBox.Yes
    for kind in ("warning", "question", "critical", "information"):
        monkeypatch.setattr(QMessageBox, kind, answer)
    return said


@pytest.fixture
def save(window, qtbot, tmp_path, monkeypatch, boxes):
    """Carries out a command that saves, and gives the workbook back: its
    sheets as rows, with what the status line said."""
    path = tmp_path / "out" / "saved.xlsx"
    path.parent.mkdir()
    asked = []

    def ask(_parent, _caption, name, _filter):
        asked.append(os.path.basename(name))
        return str(path), ""
    monkeypatch.setattr(mod.QFileDialog, "getSaveFileName", ask)

    def carry_out(command):
        command()
        qtbot.waitUntil(lambda: table_save.SaveJob.now is None, timeout=LONG)
        assert not boxes, boxes
        assert [p.name for p in path.parent.iterdir()] == ["saved.xlsx"]
        made = openpyxl.load_workbook(path)
        return SimpleNamespace(
            sheets={s.title: [[c.value for c in row] for row in s.iter_rows()]
                    for s in made.worksheets},
            book=made, asked=asked[-1], said=window.status_message())
    carry_out.path = path
    return carry_out


@pytest.fixture
def menus(monkeypatch):
    """Every menu that opens is answered with `menus.choose`, as a click on it
    would. The list of what they offered."""
    class Offered(list):
        choose = None
    offered = Offered()

    class Menu(QMenu):
        def exec(self, *_args):
            labels = {a.text(): a for a in self.actions() if a.text()}
            offered.append(list(labels))
            chosen = labels.get(offered.choose)
            if chosen is not None:
                chosen.trigger()
            return chosen
    for module in (mod, dashboard_view):
        monkeypatch.setattr(module, "QMenu", Menu)
    return offered


def add(window, type_id, label="", outputs=None, **params):
    node = window.registry.instantiate(type_id, pos=(0, 0))
    node.params.update(params)
    if label:
        node.label_override = label
    window.graph.add_node(node)
    if outputs is not None:
        window.engine.cache.set(node.id, outputs, 0.1)
        node.dirty = False
    return node


def add_page(window, page_id="p1", title="Board", **more):
    window.undo_stack.push(AddPageCommand(
        window.graph, Page(id=page_id, title=title, **more)))


def add_tile(window, node, tile_id="t1", port="table",
             rect=(0, 0, 400, 300), page_id="p1"):
    window.undo_stack.push(AddTileCommand(window.graph, page_id, Tile(
        id=tile_id, node_id=node.id, port=port, rect=rect)))
    return window._dashboard_pages[page_id].scene.tile_items[tile_id]


def show_page(window, qtbot, page_id="p1"):
    window._on_current_page_changed(page_id)
    page = window._dashboard_pages[page_id]
    if hasattr(page, "scene"):
        qtbot.waitUntil(lambda: not page.scene._stale_tiles, timeout=LONG)
    return page


def right_click(page, tile_id="t1"):
    spot = page.view.mapFromScene(
        page.scene.tile_items[tile_id].sceneBoundingRect().center())
    page.view.contextMenuEvent(QContextMenuEvent(
        QContextMenuEvent.Keyboard, spot, page.view.mapToGlobal(spot)))


@pytest.fixture
def sales(window):
    """A Show Table with a result, on the canvas."""
    node = add(window, "flograph.viz.show_table", "Sales", {"table": FRAME})
    window._on_table_viewer_node_succeeded(node.id)
    return node


# ------------------------------------------------ every place there is a table

@pytest.mark.parametrize("locked", [False, True])
def test_from_a_tile(window, qtbot, sales, save, menus, locked):
    add_page(window)
    add_tile(window, sales)
    window.undo_stack.push(SetPageViewModeCommand(window.graph, "p1", locked))
    page = show_page(window, qtbot)
    menus.choose = "Save as Excel…"
    got = save(lambda: right_click(page))
    assert got.sheets["Sales"] == AS_SAVED
    assert got.asked == "Sales.xlsx"
    assert got.said == "Saved “Sales” to saved.xlsx: 3 rows and 3 columns."
    assert ["Page", "Board"] in got.sheets["About"]


def test_from_a_card_on_the_canvas(window, sales, save, menus):
    menus.choose = "Save as Excel…"
    got = save(lambda: window._show_node_menu(sales.id, window.pos()))
    assert got.sheets["Sales"] == AS_SAVED
    other = add(window, "flograph.util.constant")
    window._show_node_menu(other.id, window.pos())
    assert "Save as Excel…" in menus[0]
    assert "Save as Excel…" not in menus[1]


def test_a_card_that_put_its_new_result_off(window, sales, save, menus):
    """A card too small to read shows a new result only once it is wanted."""
    window.scene.node_items[sales.id].setPos(100_000, 0)
    window.engine.cache.set(
        sales.id, {"table": pd.DataFrame({"new": [1, 2]})}, 0.1)
    window._on_table_viewer_node_succeeded(sales.id)
    assert window.scene.node_items[sales.id].deferred_refreshes
    menus.choose = "Save as Excel…"
    got = save(lambda: window._show_node_menu(sales.id, window.pos()))
    assert got.sheets["Sales"] == [["new"], [1], [2]]


def test_from_the_inspector_and_a_window(window, qtbot, sales, save):
    from flograph.ui.inspector.popup_view import PopupView
    window.inspector_panel.show_node(sales.id)
    view = window.inspector_panel.findChild(DataTableView)
    choose(view, "Save as Excel…", save, "Sales")
    popup = PopupView(window.graph, window.engine, sales.id, "table", window)
    qtbot.addWidget(popup)
    choose(popup.findChild(DataTableView), "Save as Excel…", save, "Sales")


def choose(view, command, save, title):
    """…in a table's own menu."""
    [action] = [a for a in view.build_menu().actions() if a.text() == command]
    got = save(action.trigger)
    assert got.sheets[title] == AS_SAVED
    return got


def test_from_a_maximized_table(window, qtbot, sales, save):
    add_page(window)
    add_tile(window, sales)
    page = show_page(window, qtbot)
    page.scene.toggle_fullscreen("t1")
    got = choose(page.view.fullscreen_overlay.content, "Save as Excel…", save,
                 "Sales")
    assert ["Page", "Board"] in got.sheets["About"]


def test_any_other_result_that_is_a_table(window, qtbot, save, menus):
    """Not only a Show Table: a tile of any step shows its table."""
    node = add(window, "flograph.transform.filter_rows", "Rows",
               {"table": FRAME})
    add_page(window)
    add_tile(window, node, port=node.spec.outputs[0].name)
    window.engine.cache.set(
        node.id, {node.spec.outputs[0].name: FRAME}, 0.1)
    window.engine.node_succeeded.emit(node.id)
    window.undo_stack.push(SetPageViewModeCommand(window.graph, "p1", True))
    page = show_page(window, qtbot)
    menus.choose = "Save as Excel…"
    assert save(lambda: right_click(page)).sheets["Rows"] == AS_SAVED
    menus.choose = "Copy Table"
    right_click(page)
    assert QApplication.clipboard().text().startswith("region\tcode\tsales\n")


def test_a_list_of_tables_is_a_sheet_each(window, qtbot, save, menus):
    node = add(window, "flograph.scripting.python_script", "Parts")
    port = node.spec.outputs[0].name
    window.engine.cache.set(
        node.id, {port: [FRAME, FRAME.head(1)]}, 0.1)
    add_page(window)
    add_tile(window, node, port=port)
    page = show_page(window, qtbot)
    menus.choose = "Tables as Excel…"
    got = save(lambda: right_click(page))
    assert list(got.sheets) == ["Parts 1", "Parts 2", "About"]
    assert got.sheets["Parts 2"] == AS_SAVED[:2]
    assert got.said.startswith("Saved 2 tables of “Parts” to saved.xlsx: "
                               "4 rows and 6 columns.")


def test_from_a_table_step(window, qtbot, save):
    node = add(window, "flograph.io.table", "Prices", data=json.dumps({
        "version": 2, "columns": [{"name": "a", "type": "number"},
                                  {"name": "b", "type": "auto"}],
        "rows": [["2", "=A1*3"], ["5", "=A2*3"]]}))
    add_page(window)
    item = add_tile(window, node)
    show_page(window, qtbot)
    actions = item._sheet_view.view.actions
    actions.refresh()
    got = save(actions["save_excel"].trigger)
    assert got.sheets["Prices"] == [["a", "b"], [2, 6], [5, 15]]
    assert got.asked == "Prices.xlsx"
    # rows that are filtered out are not on show
    item._sheet_view.view._filtered_rows = {0}
    assert save(actions["save_excel"].trigger).sheets["Prices"] == [
        ["a", "b"], [5, 15]]


# ----------------------------------------------------------------- a whole page

def test_every_table_of_a_dashboard(window, qtbot, sales, save):
    """In the order they are read in, those out of sight too, and the numbers
    on its cards."""
    add_page(window)
    below = add(window, "flograph.viz.show_table", "Below", {"table": FRAME})
    empty = add(window, "flograph.viz.show_table", "Nothing")
    card = add(window, "flograph.viz.card", "Revenue", {"value": 1234.5})
    add_tile(window, below, "t1", rect=(0, 900, 400, 300))
    add_tile(window, sales, "t2")
    add_tile(window, empty, "t3", rect=(500, 0, 400, 300))
    add_tile(window, card, "t4", port="value", rect=(500, 400, 200, 100))
    window.engine.cache.set(below.id, {"table": FRAME.head(2)}, 0.1)
    window.engine.node_succeeded.emit(below.id)     # nobody looks at the page
    got = save(lambda: page_export.save_tables(window, "p1"))
    assert list(got.sheets) == ["Sales", "Below", "About"]
    assert got.sheets["Below"] == AS_SAVED[:3]
    assert ["Revenue", 1234.5] in got.sheets["About"]
    assert got.asked == "Board.xlsx"
    assert "“Nothing” has nothing to show yet and is left out." in got.said


def test_every_table_of_a_report(window, qtbot, sales, save):
    """By name, through a report card on the page, and each of them once."""
    look = style_payload({"format_rules": "sales format ,.2f", "hide": "code"})
    styled = add(window, "flograph.viz.show_table", "Styled",
                 {"table": FRAME, "style": look})
    card = add(window, "flograph.viz.report_card", "Card",
               text="![[Styled]] and ![[Card]]")
    add(window, "flograph.viz.show_table", "Waiting")
    add_page(window, kind="report", title="Monthly", body=(
        "# Hello\n\n![[Sales|rows=1]]\n\n![[Card]]\n\n![[Sales]]\n\n"
        "![[Waiting]] ![[Nobody]] `![[Styled]]`"))
    widget = window._dashboard_pages["p1"]
    got = save(widget._tables_btn.click)
    assert list(got.sheets) == ["Sales", "Styled", "About"]
    assert got.sheets["Sales"] == AS_SAVED
    assert got.sheets["Styled"][0] == ["region", "sales"]
    assert got.book["Styled"]["B2"].number_format == "#,##0.00"
    assert "“Waiting” has nothing to show yet" in got.said
    # and from the report card's own step
    assert [t.title for t in page_export.report_tables(
        window.graph, window.engine.cache, card.params["text"], card)] == [
            "Styled"]


@pytest.mark.parametrize("kind", ["dashboard", "report"])
def test_the_export_menu_of_a_page(window, qtbot, sales, save, kind):
    add_page(window, kind=kind, body="![[Sales]]")
    if kind == "dashboard":
        add_tile(window, sales)
    menu = QMenu()
    qtbot.addWidget(menu)
    page_export.fill_export_menu(menu, window, "p1")
    first, *others = menu.actions()
    assert first.text() == "Tables as Excel…" and others
    assert save(first.trigger).sheets["Sales"] == AS_SAVED


def test_the_tab_of_a_page_has_it_too(window, qtbot, sales):
    add_page(window)
    add_page(window, "p2", "Report", kind="report")
    window.undo_stack.push(SetPageViewModeCommand(window.graph, "p2", True))
    menu = window.page_bar._context_menu(1, "p1")
    [export] = [a.menu() for a in menu.actions() if a.text() == "Export"]
    assert export.actions()[0].text() == "Tables as Excel…"
    menu = window.page_bar._context_menu(2, "p2")
    assert "Tables as Excel…" in [a.text() for a in menu.actions()]


# ------------------------------------------------------- where the tables are from

def test_the_sheet_about_says_where_it_is_from(window, qtbot, sales, save,
                                               tmp_path):
    slicer = add(window, "flograph.viz.slicer", "Region",
                 selected='["North", ["South", "Store 3"]]')
    window.graph.connect(slicer.id, slicer.spec.outputs[0].name,
                         sales.id, "table")
    window._project_path = str(tmp_path / "shop.flograph")
    window.engine.cache.set(sales.id, {"table": FRAME}, 0.1)
    window._on_table_viewer_node_succeeded(sales.id)
    sales.dirty = True
    got = save(lambda: table_save.save_table(
        window.scene.node_items[sales.id]._table_viewer_view, "Sales", sales))
    about = {str(row[0]): row[1] for row in got.sheets["About"]}
    assert about["From"] == "shop.flograph"
    assert about["Table"] == "Sales"
    assert about["Chosen"] == "Region: North, South › Store 3"
    assert about["Please note"].startswith("Out of date: ")
    assert "Page" not in about


@pytest.mark.parametrize("value, words", [
    ('["a", "b"]', "a, b"), ("", ""), ("5", "5"), (True, "yes"), (2.5, "2.5"),
    ('{"Region": "North", "Years": ["2025", "2026"]}',
     "Region: North; Years: 2025, 2026"), ("[not json", "[not json")])
def test_what_was_chosen_is_said_in_words(value, words):
    assert table_save._in_words(value) == words


def test_a_control_that_holds_a_key_does_not_give_it_away(window, sales):
    key = add(window, "flograph.input.text", "API key", value="abc-123-xyz")
    path = add(window, "flograph.input.file_pick", "File",
               value="C:/Users/somebody/sales.csv")
    chosen = dict(table_save._chosen(SimpleNamespace(
        nodes=window.graph.nodes, upstream=lambda _: {key.id, path.id}),
        sales.id))
    assert chosen == {"API key": "(not shown)", "File": "sales.csv"}


# -------------------------------------------------------- while it is being made

@pytest.fixture
def held(monkeypatch):
    """The file is not made before `held.set()`."""
    gate, make = threading.Event(), table_save.book

    def make_later(*args):
        assert gate.wait(LONG / 1000)
        return make(*args)
    monkeypatch.setattr(table_save, "book", make_later)
    yield gate
    gate.set()


def test_the_window_goes_on_and_says_what_it_does(
        window, qtbot, sales, save, menus, held):
    view = window.scene.node_items[sales.id]._table_viewer_view
    table_save.save_table(view, "Sales", sales)
    job = table_save.SaveJob.now
    assert view._what_goes_on() == "Saving saved.xlsx…"
    assert window.status_message() == "Saving “Sales” to saved.xlsx…"
    # a second one waits for it, and says so
    table_save.save_table(view, "Sales", sales)
    assert table_save.SaveJob.now is job
    assert "still being saved" in window.status_message()
    # what the table shows by now is not what was asked for
    window.engine.cache.set(sales.id, {"table": FRAME.head(1)}, 0.1)
    window._on_table_viewer_node_succeeded(sales.id)
    held.set()
    assert save(lambda: None).sheets["Sales"] == AS_SAVED
    assert view._what_goes_on() == ""


def test_stopping_it_leaves_the_old_file(window, qtbot, sales, save, menus,
                                         held):
    save.path.write_bytes(b"the old one")
    menus.choose = "Save as Excel…"
    window._show_node_menu(sales.id, window.pos())
    assert table_save.SaveJob.now is not None
    menus.choose = "Stop Saving saved.xlsx"
    window._show_node_menu(sales.id, window.pos())
    held.set()
    qtbot.waitUntil(lambda: table_save.SaveJob.now is None, timeout=LONG)
    assert [p.name for p in save.path.parent.iterdir()] == ["saved.xlsx"]
    assert save.path.read_bytes() == b"the old one"
    assert window.status_message() == "Stopped: “Sales” was not saved."


def test_stop_is_heard_until_the_file_is_in_its_place(
        window, qtbot, sales, save, monkeypatch):
    made = table_save.book

    def at_the_last_moment(*given):
        workbook = made(*given)
        table_save.SaveJob.now.stop()
        return workbook
    monkeypatch.setattr(table_save, "book", at_the_last_moment)
    save.path.write_bytes(b"the old one")
    table_save.save_table(
        window.scene.node_items[sales.id]._table_viewer_view, "Sales", sales)
    qtbot.waitUntil(lambda: table_save.SaveJob.now is None, timeout=LONG)
    assert [p.name for p in save.path.parent.iterdir()] == ["saved.xlsx"]
    assert save.path.read_bytes() == b"the old one"
    assert window.status_message() == "Stopped: “Sales” was not saved."


def test_no_file_name_is_no_file(window, sales, save, monkeypatch):
    monkeypatch.setattr(mod.QFileDialog, "getSaveFileName",
                        lambda *_: ("", ""))
    table_save.save_table(
        window.scene.node_items[sales.id]._table_viewer_view, "Sales", sales)
    assert table_save.SaveJob.now is None
    assert not list(save.path.parent.iterdir())


# --------------------------------------------------- flograph closes meanwhile

@pytest.fixture
def closing(window, qtbot, sales, save, monkeypatch, tmp_path):
    """Closes the window while a file is being made, which goes on until
    `go_on` is set, and carries out `answer` on the question. What was asked,
    and whether the window closed."""
    go_on, real, temp = threading.Event(), table_save.book, tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setattr(window, "_confirm_discard", lambda: True)

    def held(tables, about, stopped):
        asked = []

        def ask():          # there is a part of it in Temp the second time
            asked.append(1)
            while len(asked) == 2 and not (go_on.is_set() or stopped()):
                time.sleep(0.01)
            return stopped()
        return real(tables, about, ask)
    monkeypatch.setattr(table_save, "book", held)

    def close(answer):
        window.confirm_close = True
        table_save.save_table(
            window.scene.node_items[sales.id]._table_viewer_view, "Sales",
            sales)
        qtbot.waitUntil(lambda: any(temp.iterdir()), timeout=LONG)
        asked = []

        def look():
            box = QApplication.activeModalWidget()
            if isinstance(box, table_save._Leaving):
                asked.append(box._words.text())
                answer(box)
            else:
                QTimer.singleShot(20, look)
        QTimer.singleShot(0, look)
        closed = window.close()
        window.confirm_close = False
        assert not list(temp.iterdir()), "half a file was left"
        return asked, closed
    close.go_on, close.path = go_on, save.path
    return close


@pytest.mark.parametrize("key", [None, Qt.Key_Return, Qt.Key_Escape],
                         ids=["a click", "Enter", "Esc"])
def test_closing_waits_for_the_file(closing, qtbot, key):
    def wait(box):
        assert not box.wait.isHidden() and not box.stop.isHidden()
        qtbot.keyClick(box, key) if key else box.wait.click()
        assert box.isVisible() and "as soon as" in box._words.text()
        qtbot.keyClick(box, Qt.Key_Escape)      # and nothing stops it now
        qtbot.keyClick(box, Qt.Key_Return)      # but the button for that
        assert box.isVisible() and not table_save.SaveJob.now.stopped
        closing.go_on.set()
    asked, closed = closing(wait)
    assert asked == ["saved.xlsx is still being saved."] and closed
    assert openpyxl.load_workbook(closing.path).sheetnames[0] == "Sales"


def test_closing_can_stop_the_save(closing):
    closing.path.write_bytes(b"the old one")
    asked, closed = closing(lambda box: box.stop.click())
    assert asked and closed
    assert [p.name for p in closing.path.parent.iterdir()] == ["saved.xlsx"]
    assert closing.path.read_bytes() == b"the old one"


def test_the_question_goes_when_the_file_is_there(closing):
    """Nobody has to come back and answer it."""
    asked, closed = closing(lambda box: closing.go_on.set())
    assert asked and closed and closing.path.exists()


def test_a_file_that_cannot_be_saved_keeps_flograph_open(closing, boxes):
    closing.path.mkdir()                # a folder of that name is in the way

    def wait(box):
        box.wait.click()
        closing.go_on.set()
    _asked, closed = closing(wait)
    assert not closed and [title for title, _ in boxes] == ["Not saved"]


# --------------------------------------------------------------- when it can't be

def refused(window, qtbot, sales, boxes):
    table_save.save_table(
        window.scene.node_items[sales.id]._table_viewer_view, "Sales", sales)
    qtbot.waitUntil(lambda: table_save.SaveJob.now is None, timeout=LONG)
    [(title, words)] = boxes
    boxes.clear()
    return title, words


def test_a_file_that_cannot_be_written(window, qtbot, sales, save, boxes):
    save.path.mkdir()                   # a folder of that name is in the way
    title, words = refused(window, qtbot, sales, boxes)
    assert title == "Not saved" and "saved.xlsx" in words
    assert not list(save.path.iterdir())


def test_too_much_for_a_sheet(window, qtbot, sales, save, boxes, monkeypatch):
    from flograph.core import table_book
    monkeypatch.setattr(table_book, "MAX_ROWS", 3)
    _, words = refused(window, qtbot, sales, boxes)
    assert words == ('"Sales" has 3 rows, and a sheet of Excel holds 2 below '
                     'the headings.')
    assert not save.path.exists()


def test_too_much_for_the_memory(window, qtbot, sales, save, boxes,
                                 monkeypatch):
    def no_room(*_args):
        raise MemoryError
    monkeypatch.setattr(table_save, "book", no_room)
    _, words = refused(window, qtbot, sales, boxes)
    assert words.startswith("There is not enough memory")


def test_without_openpyxl_it_says_what_to_install(window, sales, save, boxes,
                                                  monkeypatch):
    asked = []
    monkeypatch.setattr(table_save.importlib.util, "find_spec",
                        lambda name: None)
    monkeypatch.setattr(window, "show_packages_for", asked.append)
    table_save.save_table(
        window.scene.node_items[sales.id]._table_viewer_view, "Sales", sales)
    assert asked == [["openpyxl"]] and "openpyxl" in boxes[0][1]
    assert table_save.SaveJob.now is None


def test_a_table_that_is_not_there_yet(window, qtbot, save, menus):
    waiting = add(window, "flograph.viz.show_table", "Waiting")
    add_page(window)
    add_tile(window, waiting)
    page_export.save_tables(window, "p1")
    assert window.status_message().startswith("Nothing saved: ")
    assert not save.path.exists()


# --------------------------------------------------------------- a card's number

def test_copy_value_gives_it_in_full(window, qtbot, menus):
    card = add(window, "flograph.viz.card", "Revenue",
               {"value": 1234.5678901234}, format=",.0f")
    window._on_kpi_node_succeeded(card.id)
    menus.choose = "Copy Value"
    window._show_node_menu(card.id, window.pos())
    assert QApplication.clipboard().text() == "1234.5678901234"
    add_page(window)
    add_tile(window, card, port="value")
    window.undo_stack.push(SetPageViewModeCommand(window.graph, "p1", True))
    page = show_page(window, qtbot)
    QApplication.clipboard().clear()
    right_click(page)
    assert menus[-1] == ["Copy Value"]
    assert QApplication.clipboard().text() == "1234.5678901234"


# ------------------------------------------------------------ a maximized table

def test_a_maximized_table_is_the_one_on_the_tile(window, qtbot):
    look = {**style_payload({"format_rules": "sales > 100 => bold"}),
            "index": False}
    node = add(window, "flograph.viz.show_table", "Sales",
               {"table": FRAME, "style": look}, on_click="select many")
    add_page(window)
    item = add_tile(window, node)
    window.engine.node_succeeded.emit(node.id)
    page = show_page(window, qtbot)
    page.scene.toggle_fullscreen("t1")
    big = page.view.fullscreen_overlay.content
    small = item._table_view
    assert big.verticalHeader().isHidden() == small.verticalHeader().isHidden()
    assert big.pick_mode() == small.pick_mode()
    # and it still shows the table after a run
    window.engine.cache.set(
        node.id, {"table": pd.DataFrame({"new": [1]}), "style": look}, 0.1)
    window.engine.node_succeeded.emit(node.id)
    qtbot.waitUntil(lambda: not page.scene._stale_tiles, timeout=LONG)
    QApplication.sendPostedEvents(None, 52)         # DeferredDelete
    assert big.model() is small.model() is not None
    assert big.model().columnCount() == 1
