"""Find on the canvas (Ctrl+F): the list, and where a result takes you. What
is looked in and in what order is in test_find."""
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QKeySequence, QTextCursor, QUndoStack, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QGraphicsProxyWidget, QLineEdit, QWidget)

from flograph import secrets
from flograph.core import (
    Frame, Graph, NodeRegistry, NodeStatus, Page, search)
from flograph.core.graph import Shape
from flograph.engine.cache import OutputCache
from flograph.ui import edit_commands, theme
from flograph.ui.canvas import NodeGraphScene, node_search
from flograph.ui.canvas.node_search import MAX_ROWS
from flograph.ui.canvas.view import NodeGraphView
from flograph.ui.mainwindow import MainWindow
from flograph.ui.spreadsheet import SpreadsheetView
from flograph.ui.spreadsheet.tools import FormulaBar

OWN_CODE = '''NODE = {"label": "Tidy", "category": "Scripting", "version": "1.0",
        "inputs": [("table", "dataframe")],
        "outputs": [("table", "dataframe")]}
PARAMS = []


def run(ctx, table):
    # Unit price first
    return {"table": table.assign(net=table["unit price"] * 0.8)}
'''


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def env(qtbot, registry):
    graph = Graph()
    scene = NodeGraphScene(graph, QUndoStack(), registry=registry)
    view = NodeGraphView(scene)
    view.resize(800, 600)
    qtbot.addWidget(view)
    view.show()
    return graph, scene, view


@pytest.fixture
def win(qtbot, registry):
    window = MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    window.resize(1400, 900)
    window.show()
    qtbot.waitUntil(window.isActiveWindow)
    return window


def step(graph, registry, kind="transform.filter_rows", label=None,
         pos=(0.0, 0.0), **params):
    node = registry.instantiate(f"flograph.{kind}", pos=pos)
    assert set(params) <= {spec.name for spec in node.spec.params}
    node.params.update(params)
    node.label_override = label
    return graph.add_node(node)


def look_for(view, text):
    """Ctrl+F, the text, and everything read; the canvas is yet to follow."""
    view.open_search()
    bar = view.search_bar
    bar._edit.setText(text)
    bar.finish_reading()
    return bar


def click_row(bar, row):
    where = bar._list.visualRect(bar._rows.index(row, 0)).center()
    QTest.mouseClick(bar._list.viewport(), Qt.LeftButton, pos=where)


def folded_twice(graph, scene, *held, at=(2000.0, 0.0)):
    """`held` in Inner, folded, in Outer, folded."""
    x, y = at
    graph.add_frame(Frame(id="outer", title="Outer",
                          rect=(x, y, 900.0, 700.0)))
    graph.add_frame(Frame(id="inner", title="Inner",
                          rect=(x + 100, y + 100, 500.0, 400.0)))
    for node in held:
        graph.move_node(node.id, (x + 200, y + 200))
    scene.frame_items["inner"].toggle_collapsed()
    scene.frame_items["outer"].toggle_collapsed()
    assert "inner" in scene._hidden_frames          # setup


class TestTheList:
    def test_opening_moves_nothing(self, env, registry):
        graph, scene, view = env
        step(graph, registry, pos=(4000.0, 3000.0))
        here = view.viewport_centre()
        view.open_search()
        view.search_bar.follow_now()
        assert view.viewport_centre() == here
        assert not scene.selectedItems()

    def test_the_canvas_follows_once_when_the_typing_stops(
            self, env, registry, qtbot):
        graph, _, view = env
        node = step(graph, registry, column="unit price")
        view.open_search()
        bar = view.search_bar
        went = []
        bar.go_requested.connect(lambda hit, keep: went.append(
            (hit.place[1], keep)))
        QTest.keyClicks(bar._edit, "unit price")
        bar.finish_reading()    # a slow PC needs more than one turn
        assert bar.matches() == [node.id]
        assert went == []
        qtbot.waitUntil(lambda: bool(went))
        qtbot.wait(node_search.FOLLOW_MS + 50)
        assert went == [(node.id, False)]

    def test_it_stays_put_while_there_is_more_to_read(
            self, env, registry, monkeypatch):
        """Names are listed before the rest is read, and the best row may be
        among the rest."""
        graph, _, view = env
        monkeypatch.setattr(node_search, "SLICE_S", 0)
        by_letters = step(graph, registry, "transform.convert_types")
        real = step(graph, registry, "transform.sort", by="net")
        view.open_search()
        bar = view.search_bar
        went = []
        bar.go_requested.connect(lambda hit, keep: went.append(hit.place[1]))
        bar._edit.setText("net")
        bar._follow()       # the time is up
        assert bar.matches() == [by_letters.id] and went == []
        bar.finish_reading()
        assert bar.matches() == [real.id, by_letters.id]
        assert went == [real.id]

    def test_enter_before_all_is_read_still_goes_there(
            self, env, registry, monkeypatch):
        graph, scene, view = env
        monkeypatch.setattr(node_search, "SLICE_S", 0)
        node = step(graph, registry, column="unit price")
        view.open_search()
        QTest.keyClicks(view.search_bar._edit, "unit price")
        QTest.keyClick(view.search_bar._edit, Qt.Key_Return)
        assert view.search_bar.isHidden()
        assert scene.node_items[node.id].isSelected()

    def test_a_row_says_what_matched_and_where(self, env, registry):
        graph, scene, view = env
        graph.add_frame(Frame(id="f", title="Month end",
                              rect=(-50.0, -50.0, 600.0, 400.0)))
        step(graph, registry, label="Drop old", pos=(100.0, 100.0),
             conditions="qty > 1\n  `unit price` > 10", column="unit price",
             match="is blank", value="not for unit price")
        bar = look_for(view, "unit price")
        hit, = bar._rows.hits
        assert bar.describe(hit) == node_search.RowText(
            "Drop old", "Month end", "Column: ", "unit price", 0, 10, 2)
        assert bar.tooltip(hit).split("<br>") == [
            "<b>Drop old</b>  Month end", "Column: unit price",
            "Conditions, line 2: `unit price` &gt; 10",
            "Value (not showing in Properties): not for unit price"]
        row = bar.describe(look_for(view, "price` >")._rows.hits[0])
        assert row.line[row.at:row.end] == "price` >"
        # A name has its type and its settings, to tell it from the next
        row = bar.describe(look_for(view, "drop old")._rows.hits[0])
        assert row.line.startswith("Filter Rows  ·  Column: unit price  ·  ")
        assert row.at == row.end == 0

    def test_of_a_long_line_only_the_part_round_the_match(self, env,
                                                          registry):
        """A setting can hold a megabyte of JSON on one line, and a row is
        drawn over and over."""
        graph, _, view = env
        step(graph, registry, conditions="x" * 90_000 + " qty " + "y" * 9_000)
        bar = look_for(view, "qty")
        hit, = bar._rows.hits
        row = bar.describe(hit)
        assert len(row.line) < 500
        assert row.line[row.at:row.end] == "qty" and row.line[0] == "…"
        assert " qty " in bar.tooltip(hit) and len(bar.tooltip(hit)) < 400
        hit, = look_for(view, "filter rows")._rows.hits
        assert len(bar.describe(hit).line) < 500

    def test_the_frames_round_a_step_go_from_the_outside_in(self, env,
                                                            registry):
        graph, scene, view = env
        node = step(graph, registry, pos=(300.0, 300.0))
        for name, rect in (("small", (250, 250, 300, 300)),
                           ("large", (0, 0, 900, 900)),
                           ("middle", (150, 150, 500, 500)),
                           ("beside", (900, 0, 300, 300))):
            graph.add_frame(Frame(id=name, title=name,
                                  rect=tuple(map(float, rect))))

        def names(kind, item_id):
            return [frame.id for frame in scene.frames_round(kind, item_id)]

        assert names("node", node.id) == ["large", "middle", "small"]
        assert names("frame", "small") == ["large", "middle"]
        # Folded, one keeps what was in it, and a frame open inside it too
        scene.frame_items["middle"].toggle_collapsed()
        assert names("node", node.id) == ["large", "middle", "small"]
        scene.frame_items["large"].toggle_collapsed()
        assert names("node", node.id) == ["large", "middle", "small"]
        assert names("frame", "large") == names("frame", "beside") == []

    def test_where_a_row_is(self, env, registry):
        graph, scene, view = env
        node = step(graph, registry, column="qty")
        folded_twice(graph, scene, node)
        loose = step(graph, registry, column="qty", pos=(2700.0, 600.0))
        graph.add_page(Page(id="c1", title="Finance", kind="canvas"))
        graph.set_item_canvas("node", loose.id, "c1")
        graph.add_shape(Shape(id="s1", text="qty", rect=(0, 0, 50, 50)))
        graph.add_shape(Shape(id="s2", text="qty", hidden=True))
        graph.add_page(Page(id="p1", title="Orders", kind="report",
                            body="qty"))
        bar = look_for(view, "qty")
        rows = {hit.place[1]: bar.describe(hit) for hit in bar._rows.hits}
        assert rows[node.id].where == "Outer (folded) ▸ Inner (folded)"
        assert rows[loose.id].where == "Finance"
        assert rows["s1"][:2] == ("Shape", "")
        assert rows["s2"].title == "Shape (hidden)"
        assert rows["p1"][:2] == ("Orders", "Report page")

    def test_the_kinds_are_counted_and_can_be_chosen(self, env, registry):
        graph, _, view = env
        by_name = step(graph, registry, label="Price list", column="price")
        note = step(graph, registry, "util.note", text="the price")
        bar = look_for(view, "price")
        assert "All\N{NO-BREAK SPACE}2" in bar._kinds.text()
        assert "Code" not in bar._kinds.text()
        assert bar.matches() == [by_name.id, note.id]
        bar._kinds.linkActivated.emit(str(search.TEXT))
        assert bar.matches() == [note.id]
        assert bar._count.text() == "1 of 1"
        bar._edit.setText("the price")
        bar._edit.setText("price")          # another search, everything again
        assert bar.matches() == [by_name.id, note.id]

    def test_what_is_not_known_is_said_when_it_matters(self, env, registry):
        graph, _, view = env
        step(graph, registry, column="qty")
        view.search_bar.results = OutputCache
        bar = look_for(view, "qty")
        assert bar._foot.isHidden()
        bar._edit.setText("margin")
        assert bar._foot.text() == (
            "Nothing found. Find looks in names, settings you have changed, "
            "columns, files, your own code, notes and pages. The columns of "
            "1 step aren't known, because it has no result yet.")
        assert node_search.not_known(1200).startswith(
            "The columns of 1,200 steps aren't known, because they have ")
        assert node_search.not_known(0) == ""

    def test_an_edit_shows_at_the_next_key_and_not_before(self, env,
                                                          registry):
        graph, _, view = env
        nodes = [step(graph, registry, column="qty") for _ in range(3)]
        bar = look_for(view, "qt")
        graph.set_param(nodes[0].id, "column", "price")
        graph.remove_node(nodes[1].id)
        assert len(bar.matches()) == 3
        assert bar.describe(bar._rows.hits[1]).where == "deleted"
        bar._step(1)
        assert bar.current_node_id() == nodes[2].id     # past the deleted one
        QTest.keyClicks(bar._edit, "y")
        bar.finish_reading()
        assert bar.matches() == [nodes[2].id]

    def test_reopened_it_is_on_the_same_row(self, env, registry):
        graph, _, view = env
        nodes = [step(graph, registry, column="qty") for _ in range(3)]
        bar = look_for(view, "qty")
        bar._step(1)
        bar.accept()
        assert bar._index is None and bar.matches() == []
        view.open_search()
        bar.finish_reading()
        assert bar._edit.text() == "qty"
        assert bar.current_node_id() == nodes[1].id

    def test_paging_stops_at_the_ends(self, env, registry):
        graph, _, view = env
        for _ in range(MAX_ROWS + 3):
            step(graph, registry, column="qty")
        bar = look_for(view, "qty")
        QTest.keyClick(bar._edit, Qt.Key_PageDown)
        assert bar._list.currentIndex().row() == MAX_ROWS
        QTest.keyClick(bar._edit, Qt.Key_PageDown)
        assert bar._list.currentIndex().row() == MAX_ROWS + 2
        QTest.keyClick(bar._edit, Qt.Key_PageUp)
        QTest.keyClick(bar._edit, Qt.Key_PageUp)
        assert bar._list.currentIndex().row() == 0
        QTest.keyClick(bar._edit, Qt.Key_Up)
        assert bar._list.currentIndex().row() == MAX_ROWS + 2

    def test_all_rows_deleted_leaves_the_keys_harmless(self, env, registry):
        graph, _, view = env
        nodes = [step(graph, registry, column="qty") for _ in range(3)]
        bar = look_for(view, "qty")
        for node in nodes:
            graph.remove_node(node.id)
        for key in (Qt.Key_Down, Qt.Key_PageDown, Qt.Key_PageUp, Qt.Key_Up):
            QTest.keyClick(bar._edit, key)
        assert len(bar.tooltip(bar._rows.hits[0])) > 0
        bar.follow_now()
        bar.accept()
        assert bar.isHidden()

    @pytest.mark.parametrize("name", ["light", "dark_slate"])
    def test_it_follows_a_change_of_theme(self, env, registry, qapp, name):
        graph, _, view = env
        for _ in range(3):
            step(graph, registry, column="qty")
        theme.apply_theme(qapp, "dark")
        try:
            bar = look_for(view, "qty")
            theme.apply_theme(qapp, name)
            QApplication.processEvents()
            rows = bar._list.viewport().grab().toImage()
            height = bar._list.sizeHintForRow(0)
            assert rows.pixelColor(2, 2) == theme.SELECTION_OUTLINE
            assert rows.pixelColor(2, height + 2) == theme.CANVAS_BG
            assert theme.NODE_TEXT.name() in bar._kinds.text()
        finally:
            theme.apply_theme(qapp, "dark")

    def test_the_wheel_over_the_list_is_not_for_the_canvas(self, env,
                                                           registry):
        graph, _, view = env
        for _ in range(20):
            step(graph, registry, column="qty")
        bar = look_for(view, "qty")
        zoom, here = view.zoom, view.viewport_centre()
        over = bar._list.viewport()
        at = QPointF(over.rect().center())
        for _ in range(60):         # and on, past the end of the list
            QApplication.sendEvent(over, QWheelEvent(
                at, over.mapToGlobal(at), QPoint(), QPoint(0, -120),
                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
        scroll = bar._list.verticalScrollBar()
        assert scroll.value() == scroll.maximum() > 0
        assert (view.zoom, view.viewport_centre()) == (zoom, here)

    def test_it_fits_a_small_view(self, env, registry):
        graph, _, view = env
        for _ in range(20):
            step(graph, registry, column="qty")
        view.resize(500, 260)
        bar = look_for(view, "qty")
        assert bar.width() == node_search.MIN_WIDTH
        assert bar.geometry().bottom() < view.height()
        view.resize(1600, 900)
        assert bar.width() == node_search.WIDTH
        assert bar._list.height() >= MAX_ROWS * bar._list.sizeHintForRow(0)


class TestChoosing:
    def test_a_click_goes_there_and_the_list_stays(self, env, registry):
        graph, scene, view = env
        nodes = [step(graph, registry, column="qty", pos=(n * 3000.0, 0.0))
                 for n in range(3)]
        bar = look_for(view, "qty")
        click_row(bar, 2)
        assert bar.isVisible() and bar._edit.hasFocus()
        assert scene.node_items[nodes[2].id].isSelected()
        QTest.keyClick(bar._edit, Qt.Key_Up)        # and on from there
        assert scene.node_items[nodes[1].id].isSelected()
        there = view.viewport_centre()
        QTest.keyClick(bar._edit, Qt.Key_Escape)
        assert bar.isHidden()
        assert view.viewport_centre() == there

    def test_esc_goes_back_again_after_the_next_ctrl_f(self, env, registry):
        """A click says "here" for one search, not for the next."""
        graph, _, view = env
        for n in range(3):
            step(graph, registry, column="qty", pos=(n * 3000.0, 0.0))
        bar = look_for(view, "qty")
        click_row(bar, 1)
        here = view.viewport_centre()
        view.open_search()
        bar._step(1)
        assert view.viewport_centre() != here
        QTest.keyClick(bar._edit, Qt.Key_Escape)
        back = view.viewport_centre() - here
        assert back.manhattanLength() < 4 / view.zoom

    def test_enter_unfolds_what_is_in_the_way_in_one_undo_step(
            self, win, registry):
        node = step(win.graph, registry, column="unit price")
        folded_twice(win.graph, win.scene, node)
        count = win.undo_stack.count()
        bar = look_for(win.view, "unit price")
        QTest.keyClick(bar._edit, Qt.Key_Return)
        assert bar.isHidden()
        assert not win.scene._hidden
        assert win.scene.node_items[node.id].isSelected()
        assert win._status_label.text() == (
            f"Unfolded Outer and Inner to show Filter Rows. "
            f"{undo_key()} folds them again.")
        assert win.undo_stack.count() == count + 1
        win.undo_stack.undo()
        assert all(frame.collapsed for frame in win.graph.frames.values())
        assert not win.scene.node_items[node.id].isVisible()
        win.undo_stack.redo()
        assert win.scene.node_items[node.id].isVisible()

    def test_a_value_just_typed_is_a_step_of_its_own_to_undo(
            self, win, registry):
        """It is still held back as the click unfolds a frame, and Ctrl+Z is
        to fold the frame again, not take the value back."""
        node = step(win.graph, registry, column="unit price")
        folded_twice(win.graph, win.scene, node)
        other = step(win.graph, registry, "transform.sort")
        win.view.go_to_node(other.id)
        bar = look_for(win.view, "unit price")
        win.params_panel._commit_typed("by", "qty")
        click_row(bar, 0)
        assert win.scene.node_items[node.id].isVisible()
        win.undo_stack.undo()
        assert not win.scene.node_items[node.id].isVisible()
        assert other.params["by"] == "qty"

    def test_ctrl_z_in_the_box_folds_it_again(self, win, registry):
        """The keyboard is still in the box after a click, and the status
        line has just said that Ctrl+Z folds it again."""
        node = step(win.graph, registry, column="unit price")
        folded_twice(win.graph, win.scene, node)
        bar = look_for(win.view, "")
        QTest.keyClicks(bar._edit, "unit price")
        bar.finish_reading()
        click_row(bar, 0)
        assert not win.scene._hidden
        QTest.keySequence(bar._edit, QKeySequence(QKeySequence.Undo))
        assert not win.scene.node_items[node.id].isVisible()
        assert bar._edit.text() == "unit price"
        # Once something is typed, it is about the text again
        QTest.keyClicks(bar._edit, "s")
        index = win.undo_stack.index()
        QTest.keySequence(bar._edit, QKeySequence(QKeySequence.Undo))
        assert win.undo_stack.index() == index
        assert bar._edit.text() != "unit prices"

    def test_ctrl_z_in_the_box_leaves_all_else_alone(self, win, registry):
        """It takes back what the click did, once, and Ctrl+Y does it again.
        What was changed before that may be far out of sight."""
        far = step(win.graph, registry, "transform.sort", pos=(9000.0, 0.0))
        node = step(win.graph, registry, column="unit price")
        folded_twice(win.graph, win.scene, node)
        plain = step(win.graph, registry, column="unit price")
        win.view.go_to_node(far.id)
        win.params_panel._commit_typed("by", "qty")
        bar = look_for(win.view, "unit price")
        before = win.undo_stack.index()

        def press(key):
            QTest.keySequence(bar._edit, QKeySequence(key))
            return win.undo_stack.index()
        click_row(bar, bar.matches().index(plain.id))   # nothing in the way
        changed = win.undo_stack.index()                # the typed value
        assert changed == before + 1 and far.params["by"] == "qty"
        assert press(QKeySequence.Undo) == changed
        assert press(QKeySequence.Redo) == changed

        click_row(bar, bar.matches().index(node.id))
        assert win.undo_stack.index() == changed + 1
        assert "folds them again" in win._status_label.text()
        assert press(QKeySequence.Undo) == changed
        # which is what the line said, and it isn't true any longer
        assert "folds them again" not in win._status_label.text()
        assert press(QKeySequence.Undo) == changed
        assert press(QKeySequence.Redo) == changed + 1
        assert press(QKeySequence.Redo) == changed + 1
        assert far.params["by"] == "qty"

    def test_ctrl_z_in_the_box_is_not_for_what_was_done_since(
            self, win, registry):
        node = step(win.graph, registry, column="unit price")
        folded_twice(win.graph, win.scene, node)
        bar = look_for(win.view, "unit price")
        click_row(bar, 0)
        win.scene.delete_selection()
        assert node.id not in win.graph.nodes

        def nothing_comes_of_it():
            index = win.undo_stack.index()
            for key in (QKeySequence.Undo, QKeySequence.Redo):
                QTest.keySequence(bar._edit, QKeySequence(key))
                assert win.undo_stack.index() == index
        nothing_comes_of_it()
        win.undo_stack.undo()       # from the menu, or on the canvas
        nothing_comes_of_it()

    def test_ctrl_c_after_a_click_copies_the_step(self, win, registry):
        node = step(win.graph, registry, column="unit price")
        bar = look_for(win.view, "unit price")
        clipboard = QApplication.clipboard()
        copy = QKeySequence(QKeySequence.Copy)

        def copied():
            clipboard.setText("before")
            QTest.keySequence(bar._edit, copy)
            return clipboard.text()
        win.scene.clearSelection()
        assert copied() == "before"             # nothing gone to yet
        bar._edit.selectAll()
        assert copied() == "unit price"
        click_row(bar, 0)
        assert node.id in copied()
        bar._edit.selectAll()
        assert copied() == "unit price"         # text comes first
        QTest.keyClicks(bar._edit, "unit")
        assert copied() == "before"             # and typing ends it

    def test_the_canvas_keys_after_a_click(self, win, registry):
        node = step(win.graph, registry, column="unit price")
        bar = look_for(win.view, "unit price")
        click_row(bar, 0)

        def press(key):
            QTest.keySequence(win.windowHandle(), QKeySequence(key))
            assert bar._edit.hasFocus() and bar._edit.text() == "unit price"
            return len(win.graph.nodes)
        press(QKeySequence.Copy)
        assert press(QKeySequence.Paste) == 2
        assert press(QKeySequence.Undo) == 1
        assert press(QKeySequence.Redo) == 2
        assert press(QKeySequence.Undo) == 1
        bar._edit.home(False)
        click_row(bar, 0)
        assert press(QKeySequence.Delete) == 0
        assert press(QKeySequence.Undo) == 1
        click_row(bar, 0)
        QApplication.clipboard().clear()
        assert press(QKeySequence.Cut) == 0
        assert node.id in QApplication.clipboard().text()
        win.action_paste.trigger()              # from the Edit menu
        assert len(win.graph.nodes) == 1 and bar._edit.text() == "unit price"

    @pytest.mark.parametrize("row", ["a page", "a deleted step"])
    def test_they_are_for_the_row_that_is_marked(self, win, registry, row):
        """On these rows Delete and Ctrl+X took the step that was selected."""
        gone, other = (step(win.graph, registry, label="Orders", pos=pos)
                       for pos in ((0.0, 0.0), (400.0, 0.0)))
        win.graph.add_page(Page(id="p1", title="Orders today"))
        bar = look_for(win.view, "orders")
        if row == "a page":
            click_row(bar, bar.matches().index(other.id))
            while bar.current_hit().place != ("page", "p1"):
                QTest.keyClick(bar._edit, Qt.Key_Down)
        else:
            click_row(bar, bar.matches().index(gone.id))
            QTest.keyClick(bar._edit, Qt.Key_Delete)
            click_row(bar, bar.matches().index(other.id))
            click_row(bar, bar.matches().index(gone.id))
        assert win.scene.node_items[other.id].isSelected()      # setup
        clipboard = QApplication.clipboard()
        clipboard.setText("before")
        for key in (QKeySequence.Copy, QKeySequence.Cut, QKeySequence.Delete):
            QTest.keySequence(win.windowHandle(), QKeySequence(key))
            assert other.id in win.graph.nodes
            assert clipboard.text() == "before"

    def test_ctrl_z_after_them_goes_on_to_what_the_click_did(
            self, win, registry):
        node = step(win.graph, registry, column="unit price")
        folded_twice(win.graph, win.scene, node)
        bar = look_for(win.view, "unit price")
        click_row(bar, 0)
        QTest.keyClick(bar._edit, Qt.Key_Delete)
        assert node.id not in win.graph.nodes
        undo = QKeySequence(QKeySequence.Undo)
        QTest.keySequence(bar._edit, undo)
        assert win.scene.node_items[node.id].isVisible()
        QTest.keySequence(bar._edit, undo)
        assert not win.scene.node_items[node.id].isVisible()
        assert bar._edit.text() == "unit price"

    def test_they_are_the_texts_once_it_is_used(self, win, registry):
        step(win.graph, registry, column="unit price")
        bar = look_for(win.view, "unit price")
        clipboard = QApplication.clipboard()

        def after(*keys):
            """What the box says after a click on the row and these keys."""
            bar._edit.setText("unit price")
            bar.finish_reading()
            click_row(bar, 0)
            for key in keys:
                QTest.keySequence(bar._edit, QKeySequence(key))
            assert len(win.graph.nodes) == 1
            return bar._edit.text()
        assert after(Qt.Key_Backspace) == "unit pric"
        assert after(QKeySequence.SelectAll, QKeySequence.Cut) == ""
        assert clipboard.text() == "unit price"
        assert after(QKeySequence.SelectAll, QKeySequence.Delete) == ""
        assert after(Qt.Key_Left, QKeySequence.Delete) == "unit pric"
        assert after(Qt.Key_S, QKeySequence.Cut) == "unit prices"
        # Ctrl+F begins another search, also with the bar open
        assert after(QKeySequence.Find, Qt.Key_End,
                     QKeySequence.Delete) == "unit price"
        clipboard.setText(" net")               # a text to look for
        assert after(QKeySequence.Paste) == "unit price net"

    @pytest.mark.parametrize("still_reading", [False, True])
    def test_a_late_answer_does_not_take_over(self, win, registry,
                                              still_reading):
        """Somebody types and at once goes elsewhere, by F8 for instance."""
        other = step(win.graph, registry, "transform.sort", pos=(900.0, 0.0))
        step(win.graph, registry, column="unit price")
        win.view.open_search()
        bar = win.view.search_bar
        bar.finish_reading()
        if still_reading:
            bar._read_again()
        bar._edit.setText("unit price")
        assert bar._due and not win.scene.selectedItems()       # setup
        win._go_to_node(other.id)
        bar.follow_now()        # the time is up
        assert win.scene.node_items[other.id].isSelected()
        assert bar.isVisible()

    def test_esc_in_the_bar_does_not_stop_a_run(self, win, registry):
        """The same key is the window's Stop while one goes on."""
        step(win.graph, registry, column="unit price")
        stopped = []
        win.action_cancel.triggered.connect(lambda: stopped.append(1))
        win.action_cancel.setEnabled(True)
        bar = look_for(win.view, "unit price")
        QTest.keyClick(bar._edit, Qt.Key_Escape)
        assert bar.isHidden() and not stopped
        # Nor in the code editor's own
        win._reveal_dock(win.editor_dock)
        code = win.editor_panel.find_bar
        code.open_bar()
        QTest.keyClick(code._find_edit, Qt.Key_Escape)
        assert code.isHidden() and not stopped
        QTest.keyClick(win.view, Qt.Key_Escape)
        assert stopped

    @pytest.mark.parametrize("kind", ["dashboard", "report"])
    def test_esc_goes_back_to_the_page_it_was_opened_from(
            self, win, registry, kind):
        """Edit > Find Node… on a page: the page makes way for the canvas."""
        step(win.graph, registry, column="unit price", pos=(4000.0, 0.0))
        win.graph.add_page(Page(id="p1", title="Monthly", kind=kind))
        win.page_bar.select_page("p1")
        win.action_find_node.trigger()
        assert win.page_bar.current_page_id() is None
        bar = look_for(win.view, "unit price")      # Ctrl+F once more
        bar.follow_now()
        QTest.keyClick(bar._edit, Qt.Key_Escape)
        assert win.page_bar.current_page_id() == "p1"
        # but not from what was found and clicked, nor the next time
        win.action_find_node.trigger()
        bar.finish_reading()
        click_row(bar, 0)
        QTest.keyClick(bar._edit, Qt.Key_Escape)
        assert win.page_bar.current_page_id() is None
        look_for(win.view, "unit price")
        QTest.keyClick(bar._edit, Qt.Key_Escape)
        assert win.page_bar.current_page_id() is None

    def test_looking_through_the_list_changes_nothing(self, win, registry):
        """Not even with steps in folded frames and in a closed tab."""
        inside = step(win.graph, registry, column="unit price")
        folded_twice(win.graph, win.scene, inside)
        boxed = step(win.graph, registry, column="unit price",
                     pos=(100.0, 100.0))
        close_canvas_of_a_box(win, Frame(id="box", title="Tidy",
                                         rect=(0.0, 0.0, 800.0, 600.0)))
        assert boxed.canvas and boxed.canvas not in win.graph.pages  # setup
        win.undo_stack.setClean()
        bar = look_for(win.view, "unit price")
        assert set(bar.matches()) == {inside.id, boxed.id}
        for box, node in (("outer", inside), ("box", boxed)) * 2:
            while bar.current_node_id() != node.id:
                QTest.keyClick(bar._edit, Qt.Key_Down)
            bar.follow_now()
            assert win.scene.frame_items[box].isSelected()
            # and the step itself is in Properties
            assert win.params_panel._node_id == node.id
            assert "Column" in win.params_panel.tree.currentItem().text(0)
        assert win.undo_stack.isClean()

    def test_a_closed_tab_is_opened_again_and_said(self, win, registry):
        node = step(win.graph, registry, column="unit price",
                    pos=(100.0, 100.0))
        close_canvas_of_a_box(win, Frame(id="box", title="Tidy",
                                         rect=(0.0, 0.0, 800.0, 600.0)))
        look_for(win.view, "unit price").accept()
        assert win.scene.canvas_id == node.canvas
        assert win.scene.node_items[node.id].isSelected()
        assert win._status_label.text() == (
            f"Opened the tab Tidy to show Filter Rows. "
            f"{undo_key()} closes it again.")
        win.undo_stack.undo()
        assert node.canvas not in win.graph.pages

    def test_a_shape_in_a_closed_tab(self, win):
        win.graph.add_shape(Shape(id="s1", text="old plan",
                                  rect=(100.0, 100.0, 200.0, 80.0)))
        close_canvas_of_a_box(win, Frame(id="box", title="Tidy",
                                         rect=(0.0, 0.0, 800.0, 600.0)))
        look_for(win.view, "old plan").accept()
        shape = win.graph.shapes["s1"]
        assert shape.canvas and win.scene.canvas_id == shape.canvas
        assert win._status_label.text() == (
            f"Opened the tab Tidy to show it. {undo_key()} closes it again.")

    def test_a_password_in_a_name_is_not_passed_on(self, win, registry):
        """The list and the status line name the frames round a step."""
        secret = "Tr0ub4dor&3x"
        step(win.graph, registry, "connect.sql_query",
             url=f"postgresql://me:{secret}@db.example.test/sales",
             pos=(-900.0, 0.0))
        node = step(win.graph, registry, column="unit price")
        folded_twice(win.graph, win.scene, node)
        win.graph.update_frame("outer", title=f"Uses {secret}")
        bar = look_for(win.view, "unit price")
        assert bar._where("node", node.id).startswith("Uses <hidden ")
        bar.accept()
        assert "Uses <hidden " in win._status_label.text()

    def test_a_frame_folded_in_another(self, env):
        graph, scene, view = env
        folded_twice(graph, scene)
        assert view.go_to_frame("inner")
        assert scene.frame_items["outer"].isSelected()
        assert scene.unfold_to("frame", "inner") == ["Outer"]
        assert view.go_to_frame("inner")
        assert scene.frame_items["inner"].isSelected()
        assert scene.unfold_to("frame", "inner") == []

    def test_a_hidden_shape_says_how_to_see_it(self, win):
        win.graph.add_shape(Shape(id="s1", text="old plan", hidden=True))
        look_for(win.view, "old plan").accept()
        assert win._status_label.text() == (
            "This shape is hidden. The Selection panel shows it again.")


def marked(page):
    """What stands out in the source of a report."""
    return [mark.cursor.selectedText()
            for mark in page.editor.extraSelections()]


def card_box(win, node):
    """The text box on the card of a step."""
    return next(box for child in win.scene.node_items[node.id].childItems()
                if isinstance(child, QGraphicsProxyWidget)
                for box in child.widget().findChildren(QLineEdit))


def have_keyboard(win, widget):
    """As after a click in it."""
    proxy = widget.window().graphicsProxyWidget()
    if proxy is not None or widget is win.view:
        win.view.setFocus()
        win.scene.setFocusItem(proxy)
    widget.setFocus()
    assert edit_commands.keyboard_widget() is widget        # setup


def click_link(win, label, href):
    """The mouse on a link in the Inspector, wherever the fonts put it."""
    win._reveal_dock(win.inspector_dock)
    QApplication.processEvents()
    over = []
    label.linkHovered.connect(over.append)
    for y in range(3, label.height(), 5):
        for x in range(3, label.width(), 5):
            QTest.mouseMove(label, QPoint(x, y))
            if over and over[-1] == href:
                return click(label, QPoint(x, y))
    raise AssertionError(f"no link {href} to be seen in {label.text()}")


def click_log(win, words):
    """The mouse on these words in the Log."""
    win._reveal_dock(win.log_dock)
    QApplication.processEvents()
    text = win.log_console._text
    found = text.document().find(words)
    found.setPosition(found.selectionStart() + 2)
    text.setTextCursor(found)
    text.ensureCursorVisible()
    click(text.viewport(), text.cursorRect(found).center())


def click(widget: QWidget, at: QPoint):
    """By way of the window, which is what hands on the keyboard."""
    window = widget.window()
    QTest.mouseClick(window.windowHandle(), Qt.LeftButton,
                     pos=widget.mapTo(window, at))


def undo_key():
    return QKeySequence(QKeySequence.Undo).toString(QKeySequence.NativeText)


def close_canvas_of_a_box(win, frame):
    """Turn a frame into a canvas of its own and close the tab of it."""
    win.graph.add_frame(frame)
    win._frame_to_canvas(frame.id)
    canvas_id = win.graph.frames[frame.id].own_canvas
    win._delete_page(canvas_id)
    win.page_bar.select_page(None)


class TestWhatIsInUseAfterwards:
    """Ctrl+C, Ctrl+X and Delete are for what has the keyboard, so that has to
    be where the search went and not the table clicked before."""

    @pytest.fixture
    def grid(self, win, registry):
        """The cells of a Table on its card, clicked."""
        table = step(win.graph, registry, "io.table", label="Prices")
        card = win.scene.node_items[table.id]
        proxy, grid = next(
            (child, grid) for child in card.childItems()
            if isinstance(child, QGraphicsProxyWidget)
            for grid in child.widget().findChildren(SpreadsheetView))
        win.view.setFocus()
        proxy.setFocus()
        grid.setFocus()
        assert edit_commands.keyboard_widget() is grid      # setup
        return grid

    @pytest.fixture
    def places(self, win, registry):
        """One of each kind, all called Budget, by kind."""
        node = step(win.graph, registry, label="Budget", pos=(900.0, 0.0))
        win.graph.add_frame(Frame(id="f1", title="Budget",
                                  rect=(1500.0, 0.0, 300.0, 200.0)))
        win.graph.add_shape(Shape(id="s1", text="Budget",
                                  rect=(2000.0, 0.0, 100.0, 80.0)))
        return {"node": node.id, "frame": "f1", "shape": "s1"}

    @pytest.mark.parametrize("kind", ["node", "frame", "shape"])
    @pytest.mark.parametrize("how", ["enter", "click"])
    def test_a_table_clicked_before_is_let_go(self, win, grid, places, kind,
                                              how):
        bar = look_for(win.view, "budget")
        row = bar.matches().index(places[kind])
        bar._list.setCurrentIndex(bar._rows.index(row, 0))
        if how == "enter":
            bar.accept()
        else:
            click_row(bar, row)
            bar.cancel()
        assert edit_commands.keyboard_widget() is win.view
        # It doesn't come back with the keyboard, from a panel for instance
        win.params_panel.search.setFocus()
        win.view.setFocus()
        assert edit_commands.keyboard_widget() is win.view

    @pytest.fixture
    def text_card(self, win, registry):
        """A Text card on the canvas, with North in its box."""
        return step(win.graph, registry, "input.text", value="North",
                    pos=(0.0, -500.0))

    @pytest.mark.parametrize("way", ["F8", "the list", "the log"])
    def test_the_way_f8_and_the_links_go(self, win, registry, grid, places,
                                         text_card, way):
        """Whatever had the keyboard: what follows is for the step."""
        budget, other = places["node"], step(win.graph, registry, column="qty")
        win.graph.set_status(budget, NodeStatus.ERROR, "no such column")
        win.stopped_steps.look()
        win.log_console._on_lines(budget, [("no such column", "error")])
        box = card_box(win, text_card)

        def one_of_properties():
            """It goes away when another step is selected."""
            win.scene.node_items[other.id].setSelected(True)
            return next(box for box in win.params_panel.tree.findChildren(
                QLineEdit) if box.text() == "qty")

        def the_code():
            win._reveal_dock(win.editor_dock)
            win.scene.node_items[other.id].setSelected(True)
            return win.editor_panel.editor

        places_to_be = {
            "canvas": lambda: win.view, "table": lambda: grid,
            "text card": lambda: box, "library": lambda:
            win.library_panel.findChild(QLineEdit),
            "formula bar": lambda: grid.window().findChild(FormulaBar).edit}
        if way != "the list":       # that is there with nothing selected
            places_to_be |= {"Properties": one_of_properties,
                             "code": the_code}
        for name, place in places_to_be.items():
            win.scene.clearSelection()
            have_keyboard(win, place())
            if way == "F8":
                QTest.keyClick(win.windowHandle(), Qt.Key_F8)
            elif way == "the list":
                click_link(win, win.inspector_panel._idle.label,
                           f"node:{budget}")
            else:
                click_log(win, "[Budget]")
            assert edit_commands.keyboard_widget() is win.view, name
            assert [item.node.id for item in win.scene.selected_node_items()
                    ] == [budget], name
        QTest.keyClick(win.windowHandle(), Qt.Key_Delete)
        assert budget not in win.graph.nodes
        assert win.graph.nodes[text_card.id].params["value"] == "North"

    def test_f8_in_a_panel_that_floats(self, win, qtbot, places):
        """That is a window by itself."""
        budget, dock = places["node"], win.inspector_dock
        win.graph.set_status(budget, NodeStatus.ERROR, "no such column")
        win._reveal_dock(dock)
        dock.setFloating(True)
        try:
            dock.windowHandle().requestActivate()
            qtbot.waitUntil(dock.isActiveWindow)
            QTest.keyClick(dock.windowHandle(), Qt.Key_F8)
            qtbot.waitUntil(win.isActiveWindow)
            assert edit_commands.keyboard_widget() is win.view
            assert win.scene.node_items[budget].isSelected()
        finally:
            dock.setFloating(False)     # the next window opens as this closes

    def test_a_link_to_what_a_step_waits_for(self, win, places, text_card):
        waits = step(win.graph, win.registry, "transform.sort")
        budget = win.graph.nodes[places["node"]]
        win.graph.connect(budget.id, budget.spec.outputs[0].name, waits.id,
                          waits.spec.inputs[0].name)
        win.graph.set_status(budget.id, NodeStatus.ERROR, "no such column")
        win.view.go_to_node(waits.id)
        click_link(win, win.inspector_panel._notice._text.label,
                   f"node:{budget.id}")
        assert edit_commands.keyboard_widget() is win.view
        assert win.scene.node_items[budget.id].isSelected()

    def test_the_navigator_keeps_the_keyboard(self, win, places):
        """It is gone through with the arrow keys, which move steps on the
        canvas."""
        win.params_panel.search.setFocus()      # stands for its list
        win._navigate_to("node", places["node"])
        assert win.params_panel.search.hasFocus()


class TestWhatOpensBesideIt:
    def test_properties_shows_the_setting(self, win, registry):
        node = step(win.graph, registry, "viz.show_plotly",
                    legend_title="Month end")
        bar = look_for(win.view, "month end")
        hit = bar.current_hit()
        panel = win.params_panel
        header = None
        panel.set_node(node.id)
        header = panel._rows[hit.entries[0].param].parent()
        if header is not None:
            header.setExpanded(False)       # and remembered as folded
        panel.search.setText("colour")
        bar.follow_now()
        row = panel._rows[hit.entries[0].param]
        assert panel.tree.currentItem() is row
        assert not row.isHidden()
        assert row.parent() is None or row.parent().isExpanded()
        # Folded it was, and folded it is the next time round
        panel.set_node(None)
        panel.set_node(node.id)
        row = panel._rows[hit.entries[0].param]
        assert row.parent() is None or not row.parent().isExpanded()

    def test_the_code_panel_shows_the_line(self, win, registry):
        nodes = [step(win.graph, registry, "transform.sort")
                 for _ in range(2)]
        for node in nodes:
            win.graph.set_code(node.id, OWN_CODE)
        win.editor_dock.hide()
        bar = look_for(win.view, "UNIT PRICE")
        bar.follow_now()
        panel = win.editor_panel
        assert panel.find_bar.isHidden()        # it opens no panels
        win._reveal_dock(win.editor_dock)
        panel.find_bar._case_btn.setChecked(True)   # from another time
        for go in ("Down", "Down", "Down", "click"):
            if go == "click":
                click_row(bar, 1 - bar._list.currentIndex().row())
            else:
                QTest.keyClick(bar._edit, Qt.Key_Down)
            assert not panel.find_bar.isHidden()
            cursor = panel.editor.textCursor()
            assert cursor.selectedText() == "Unit price"
            assert cursor.blockNumber() == 7
            assert panel.find_bar._count.text() == "1 of 2"
            assert bar._edit.hasFocus()         # for the next Down

    def test_a_report_opens_at_the_text(self, win):
        body = ("# Sales 🎉🎉\n\npassword: Tr0ub4dor&3x\n\n"
                "Unit price went up.\n")
        win.graph.add_page(Page(id="r1", title="Monthly", kind="report",
                                body=body))
        bar = look_for(win.view, "unit price")
        assert bar.matches() == ["r1"]
        bar.follow_now()
        assert win.page_bar.current_page_id() is None   # not by looking
        QTest.keyClick(bar._edit, Qt.Key_Return)
        assert win.page_bar.current_page_id() == "r1"
        page = win._dashboard_pages["r1"]
        assert marked(page) == ["Unit price"]
        # It stays so while the text is checked, and goes with the cursor
        page.run_lint()
        assert marked(page) == ["Unit price"]
        page.editor.moveCursor(QTextCursor.End)
        assert marked(page) == []

    @pytest.mark.parametrize("how", ["enter", "click"])
    def test_a_key_too_many_leaves_the_report_as_it_was(self, win, how):
        """Enter twice, or held down, as for the next match elsewhere."""
        body = "Unit price went up.\n"
        win.graph.add_page(Page(id="r1", title="Monthly", kind="report",
                                body=body))
        bar = look_for(win.view, "unit price")
        if how == "enter":
            QTest.keyClick(bar._edit, Qt.Key_Return)
        else:
            click_row(bar, 0)
        page = win._dashboard_pages["r1"]
        assert marked(page) == ["Unit price"]
        assert not page.editor.textCursor().hasSelection()
        holds = QApplication.focusWidget()
        assert holds is not None and holds is not page.editor
        QTest.keyClick(holds, Qt.Key_Return)
        QTest.keyClicks(holds, "tax")
        assert page.editor.toPlainText() == body
        assert win.graph.pages["r1"].body == body

    def test_a_report_with_mistakes_in_it_shows_both(self, win):
        win.graph.add_page(Page(id="r1", title="Monthly", kind="report",
                                body="![[No such step]]\n\nUnit price up.\n"))
        page = win._dashboard_pages["r1"]
        page.run_lint()
        wrong = marked(page)
        assert wrong
        look_for(win.view, "unit price").accept()
        assert marked(page) == [*wrong, "Unit price"]
        page.editor.moveCursor(QTextCursor.End)
        assert marked(page) == wrong

    def test_a_locked_report_only_opens(self, win):
        win.graph.add_page(Page(id="r1", title="Monthly", kind="report",
                                body="Unit price went up.\n"))
        widget = win._dashboard_pages["r1"]
        widget.set_view_mode(True)
        look_for(win.view, "unit price").accept()
        assert win.page_bar.current_page_id() == "r1"
        assert marked(widget) == []

    def test_a_click_on_a_page_leaves_the_list_for_later(self, win, registry):
        win.graph.add_page(Page(id="p1", title="Orders today"))
        step(win.graph, registry, label="Orders")
        bar = look_for(win.view, "orders")
        click_row(bar, bar.matches().index("p1"))
        assert win.page_bar.current_page_id() == "p1"
        win.page_bar.select_page(None)
        assert bar.isVisible() and len(bar.matches()) == 2
        QTest.keyClick(bar._edit, Qt.Key_Escape)
        assert win.page_bar.current_page_id() is None

    def test_another_project_closes_it(self, win, registry):
        step(win.graph, registry, column="qty")
        bar = look_for(win.view, "qty")
        win._replace_graph(Graph())
        assert bar.isHidden() and bar.matches() == []

    def test_columns_come_from_the_windows_results(self, win, registry):
        import pandas as pd
        node = step(win.graph, registry)
        win.engine.cache.set(node.id, {
            node.spec.outputs[0].name: pd.DataFrame({"margin": [1]})}, 0.1)
        bar = look_for(win.view, "margin")
        assert bar.matches() == [node.id]


class TestTheWorkItIs:
    """Counted on a flow of many steps, not timed."""

    MANY = 700

    @pytest.fixture
    def many(self, env, registry):
        graph, scene, view = env
        for n in range(self.MANY):
            step(graph, registry, column=f"qty {n % 5}",
                 pos=(n % 30 * 400.0, n // 30 * 300.0))
        return env

    def test_a_key_scores_each_name_once_and_draws_what_is_seen(
            self, many, monkeypatch):
        _, _, view = many
        bar = look_for(view, "qt")
        # The canvas may take longer to draw than the pause it waits for
        bar._follower.stop()
        bar._follower.setInterval(600_000)
        QApplication.processEvents()
        scored, described = [], []
        score, describe = search.fuzzy_score, bar.describe
        monkeypatch.setattr(search, "fuzzy_score", lambda *a: (
            scored.append(a), score(*a))[1])
        monkeypatch.setattr(bar, "describe", lambda hit: (
            described.append(hit), describe(hit))[1])
        went = []
        bar.go_requested.connect(lambda *hit: went.append(hit))
        QTest.keyClicks(bar._edit, "y")
        QApplication.processEvents()
        assert len(bar.matches()) == self.MANY
        assert len(scored) == 1             # they are all called Filter Rows
        assert 0 < len(described) <= 3 * (MAX_ROWS + 1)
        assert went == []

    def test_opening_reads_a_little_and_lets_go(self, many, monkeypatch):
        """With no time to spend a turn reads one piece: the window gets its
        turn between any two."""
        _, _, view = many
        monkeypatch.setattr(node_search, "SLICE_S", 0)
        hide, asked = secrets.hide, []
        monkeypatch.setattr(secrets, "hide", lambda *a, **k: (
            asked.append(1), hide(*a, **k))[1])
        view.open_search()
        bar = view.search_bar
        assert bar._next is not None and not asked
        assert len(bar.matches()) == self.MANY      # the names are there
        turns = 0
        while bar._next is not None:
            asked.clear()
            bar._read_on()
            turns += 1
            assert len(asked) <= 1
        assert turns > self.MANY

    def test_closed_it_costs_nothing(self, many):
        graph, _, view = many
        bar = look_for(view, "qty")
        bar.cancel()
        assert not bar._reader.isActive() and not bar._follower.isActive()
        assert bar._index is bar._next is None
        assert not any(bar._mark_outdated in event._subscribers
                       for event in vars(graph.events).values())
