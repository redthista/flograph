"""App view: dashboard page tabs under the canvas, live tiles, and the
add-tile paths (drop + context-menu helpers).

Settings kept off the real store (avoid polluting the developer's actual
flograph.conf) -- see test_lod_settings.py's fixture of the same name."""
import pandas as pd
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QGraphicsItem, QToolButton, QVBoxLayout,
)

from flograph.core import NodeRegistry, Page, Tile
from flograph.ui import mainwindow as mod
from flograph.ui.commands import AddPageCommand, AddTileCommand
from flograph.ui.dashboard.tile_item import MISSING_NODE, RUN_PROMPT, TITLE_H
from flograph.ui.dashboard.visuals_list import TILE_NODE_MIME
from flograph.ui.mainwindow import MainWindow


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path, monkeypatch):
    ini_path = str(tmp_path / "test_settings.ini")
    monkeypatch.setattr(
        mod, "QSettings",
        lambda *a, **k: QSettings(ini_path, QSettings.IniFormat))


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


def add_page(window, page_id="p1", title="Board"):
    window.undo_stack.push(
        AddPageCommand(window.graph, Page(id=page_id, title=title)))
    return window.graph.pages[page_id]


def add_show_table(window, pos=(0, 0)):
    node = window.registry.instantiate("flograph.viz.show_table", pos=pos)
    window.graph.add_node(node)
    return node


def add_tile(window, node, page_id="p1", tile_id="t1", port="table",
             rect=None):
    tile = Tile(id=tile_id, node_id=node.id, port=port,
                **({"rect": rect} if rect else {}))
    window.undo_stack.push(AddTileCommand(window.graph, page_id, tile))
    return window._dashboard_pages[page_id].scene.tile_items[tile_id]


@pytest.fixture
def shown_page(window, qtbot):
    """Builds a real, mapped DashboardPage on the window's graph. QTest mouse
    events need a widget that is actually laid out, and the MainWindow itself
    is never shown in these tests (see TestLibraryDockMinimumWidth for why
    that is kept rare). Disposed on teardown -- core events hold strong refs
    to the scene."""
    from flograph.ui.dashboard import DashboardPage
    built = []

    def build(page_id="p1", size=(1000, 620)):
        page = DashboardPage(window.graph, window.engine, window.undo_stack,
                             page_id)
        qtbot.addWidget(page)
        page.resize(*size)
        page.show()
        qtbot.waitExposed(page)
        built.append(page)
        return page

    yield build
    for page in built:
        page.dispose()


class TestPageTabs:
    def test_add_page_creates_tab_and_dashboard(self, window):
        window._add_page()
        assert len(window.graph.pages) == 1
        page_id = next(iter(window.graph.pages))
        assert window.graph.pages[page_id].title == "Page 1"
        # Model + page + "+"
        assert window.page_bar.count() == 3
        assert window.page_bar.tabText(1) == "Page 1"
        assert page_id in window._dashboard_pages
        # _add_page selects the new page
        assert (window._canvas_stack.currentWidget()
                is window._dashboard_pages[page_id])

        window.undo_stack.undo()
        assert not window.graph.pages
        assert window.page_bar.count() == 2
        assert window._canvas_stack.currentWidget() is window.view

    def test_rename_updates_tab_and_graph(self, window):
        page = add_page(window)
        window._rename_page(page.id, "Revenue")
        assert window.graph.pages[page.id].title == "Revenue"
        assert window.page_bar.tabText(1) == "Revenue"
        window.undo_stack.undo()
        assert window.page_bar.tabText(1) == "Board"

    def test_delete_page_without_tiles_needs_no_confirm(self, window):
        page = add_page(window)
        window._delete_page(page.id)
        assert not window.graph.pages
        assert window.page_bar.count() == 2

    def test_select_page_switches_stack(self, window):
        page = add_page(window)
        window.page_bar.select_page(page.id)
        assert (window._canvas_stack.currentWidget()
                is window._dashboard_pages[page.id])
        window.page_bar.select_page(None)
        assert window._canvas_stack.currentWidget() is window.view

    def test_dashboard_page_hides_model_only_docks(self, window):
        docks = [window.library_dock, window.properties_dock,
                 window.editor_dock, window.inspector_dock, window.log_dock]
        page = add_page(window)
        assert all(dock.isVisibleTo(window) for dock in docks)

        window.page_bar.select_page(page.id)
        assert not any(dock.isVisibleTo(window) for dock in docks)
        # the page bar itself is the page switcher -- it must stay put
        assert window.page_bar.isVisibleTo(window)

        window.page_bar.select_page(None)
        assert all(dock.isVisibleTo(window) for dock in docks)

    def test_page_bar_position_default_is_top(self, window):
        layout = window.centralWidget().layout()
        assert isinstance(layout, QVBoxLayout)
        assert layout.itemAt(0).widget() is window.page_bar_host
        assert layout.itemAt(1).widget() is window._dock_host
        assert window.log_dock in window._dock_host.tabifiedDockWidgets(
            window.properties_dock)

    def test_set_page_bar_position_moves_it_and_preserves_tab_groups(self, window):
        window.set_page_bar_position("bottom")
        layout = window.centralWidget().layout()
        assert isinstance(layout, QVBoxLayout)
        assert layout.itemAt(0).widget() is window._dock_host
        assert layout.itemAt(1).widget() is window.page_bar_host

        window.set_page_bar_position("top")
        layout = window.centralWidget().layout()
        assert isinstance(layout, QVBoxLayout)
        assert layout.itemAt(0).widget() is window.page_bar_host
        assert layout.itemAt(1).widget() is window._dock_host

        window.set_page_bar_position("bottom")
        layout = window.centralWidget().layout()
        assert isinstance(layout, QVBoxLayout)
        assert layout.itemAt(0).widget() is window._dock_host
        assert layout.itemAt(1).widget() is window.page_bar_host

        # switching around never disturbed the pre-existing tab group
        group = window._dock_host.tabifiedDockWidgets(window.properties_dock)
        assert window.editor_dock in group
        assert window.log_dock in group

    def test_page_bar_position_persists_to_settings(self, window):
        window.set_page_bar_position("bottom")
        assert window.settings.value("canvas/page_bar_position") == "bottom"


class TestLibraryDockMinimumWidth:
    """The Node Library dock had no floor, so a saved dock_state that ever
    pinned it thin (e.g. from before this floor existed) stayed thin forever
    -- restoreState() can only shrink a dock down to its widget's minimum."""

    def test_library_panel_has_a_minimum_width(self, window):
        assert window.library_panel.minimumWidth() >= 180

    def test_restoring_a_thin_saved_layout_gets_clamped_up(
            self, qtbot, registry):
        first = mod.MainWindow(registry)
        first.confirm_close = False
        qtbot.addWidget(first)
        first.resize(1400, 900)
        first.show()
        qtbot.wait(10)
        first._dock_host.resizeDocks([first.library_dock], [70], Qt.Horizontal)
        qtbot.wait(10)
        first._save_window_state()
        first.close()

        second = mod.MainWindow(registry)
        second.confirm_close = False
        qtbot.addWidget(second)
        second.resize(1400, 900)
        second.show()
        qtbot.wait(10)
        assert second.library_dock.width() >= 180


class TestVisualsPanelToggle:
    def test_defaults_to_collapsed(self, window):
        """A dashboard is for looking at: the page opens as canvas."""
        page = add_page(window)
        widget = window._dashboard_pages[page.id]
        assert not widget._side.isVisibleTo(widget)
        assert widget._toggle_btn.arrowType() == Qt.ArrowType.RightArrow

    def test_toggle_button_restores_and_hides_the_panel(self, window):
        page = add_page(window)
        widget = window._dashboard_pages[page.id]

        widget._toggle_btn.click()
        assert widget._side.isVisibleTo(widget)

        widget._toggle_btn.click()
        assert not widget._side.isVisibleTo(widget)

    def test_set_visuals_visible_updates_arrow_direction(self, window):
        page = add_page(window)
        widget = window._dashboard_pages[page.id]

        widget.set_visuals_visible(False)
        assert widget._toggle_btn.arrowType() == Qt.ArrowType.RightArrow

        widget.set_visuals_visible(True)
        assert widget._toggle_btn.arrowType() == Qt.ArrowType.LeftArrow

    def test_reopening_restores_the_panel_width(self, window, qtbot):
        """Hidden from the start, the splitter must still know how wide the
        panel is -- otherwise it comes back as an unusable sliver."""
        page = add_page(window)
        widget = window._dashboard_pages[page.id]
        widget.resize(1000, 600)
        widget.set_visuals_visible(True)
        qtbot.wait(10)
        assert widget._splitter.sizes()[0] >= 100

    def test_the_toggle_is_per_page(self, window):
        """Opening the panel on one page does not open it on another."""
        first = window._dashboard_pages[add_page(window, "p1").id]
        second = window._dashboard_pages[add_page(window, "p2", "Two").id]
        first.set_visuals_visible(True)
        assert not second._side.isVisibleTo(second)


class TestVisualsPanelDefaultIsRemembered:
    def test_a_new_page_follows_the_last_toggle(self, window):
        first = window._dashboard_pages[add_page(window, "p1").id]
        first.set_visuals_visible(True)
        second = window._dashboard_pages[add_page(window, "p2", "Two").id]
        assert second._side.isVisibleTo(second)

    def test_the_window_records_it(self, window):
        assert window.visuals_visible is False
        window._dashboard_pages[add_page(window).id].set_visuals_visible(True)
        assert window.visuals_visible is True

    def test_construction_does_not_overwrite_the_stored_default(self, window):
        """Applying the start state must not look like a user toggle."""
        window.visuals_visible = True
        window._dashboard_pages[add_page(window).id]
        assert window.visuals_visible is True

    def test_it_survives_a_restart(self, window, registry, qtbot):
        window._dashboard_pages[add_page(window).id].set_visuals_visible(True)
        reopened = MainWindow(registry)
        reopened.confirm_close = False
        qtbot.addWidget(reopened)
        assert reopened.visuals_visible is True
        assert reopened._dashboard_pages[
            add_page(reopened, "p2", "Two").id]._side.isVisibleTo(
                reopened._dashboard_pages["p2"])


class TestTiles:
    def test_tile_lifecycle_and_live_update(self, window):
        add_page(window)
        node = add_show_table(window)
        item = add_tile(window, node)
        assert item._placeholder.text() == RUN_PROMPT

        df = pd.DataFrame({"a": [1, 2], "b": [3.0, 4.0]})
        window.engine.cache.set(node.id, {"table": df}, 0.01)
        window.graph.mark_clean(node.id)
        window.engine.node_succeeded.emit(node.id)
        assert item._table_view.model() is not None
        assert item._table_view.model()._df is df
        assert not item._is_stale()

        window.undo_stack.undo()  # remove the tile
        assert not window._dashboard_pages["p1"].scene.tile_items
        window.undo_stack.redo()
        item = window._dashboard_pages["p1"].scene.tile_items["t1"]
        assert item._table_view.model() is not None  # content restored

        window.graph.mark_dirty(node.id)  # evicts cache, content stays shown
        assert item._is_stale()

    def test_deleted_node_leaves_revivable_placeholder(self, window):
        from flograph.ui.commands import RemoveSelectionCommand
        add_page(window)
        node = add_show_table(window)
        item = add_tile(window, node)

        window.undo_stack.push(
            RemoveSelectionCommand(window.graph, [node.id]))
        assert item._placeholder.text() == MISSING_NODE
        assert item._placeholder.isVisibleTo(item._placeholder.parentWidget())

        window.undo_stack.undo()  # node back (cache was evicted on delete)
        assert item._placeholder.text() == RUN_PROMPT
        window.engine.cache.set(
            node.id, {"table": pd.DataFrame({"a": [1]})}, 0.01)
        window.engine.node_succeeded.emit(node.id)
        assert item._table_view.model() is not None

    def test_figure_tile_shows_figure(self, window):
        from matplotlib.figure import Figure
        add_page(window)
        node = window.registry.instantiate("flograph.viz.show_plot", pos=(0, 0))
        window.graph.add_node(node)
        item = add_tile(window, node, port="figure")

        fig = Figure()
        fig.add_subplot(111).plot([1, 2], [3, 4])
        window.engine.cache.set(node.id, {"figure": fig}, 0.01)
        window.engine.node_succeeded.emit(node.id)
        assert item._figure_view is not None
        assert item._figure_view._canvas is not None  # a live FigureCanvas

    def test_button_tile_is_the_bare_button_and_fires(self, qtbot, window,
                                                      monkeypatch):
        """A button tile IS the button — canvas size, painted face, no card
        chrome — and clicks fire only while unselected, like on the canvas."""
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtTest import QTest

        from flograph.ui.dashboard.dashboard_view import DashboardView

        add_page(window)
        node = window.registry.instantiate("flograph.util.action_button",
                                           pos=(0, 0))
        window.graph.add_node(node)
        window.graph.set_param(node.id, "action", "Run whole flow")
        window.graph.set_param(node.id, "clear_cache", False)
        other = add_show_table(window)  # something for the flow to run

        # the drop path sizes button tiles like the canvas node (150x50)
        page = window._dashboard_pages["p1"]
        page.view.tile_dropped.emit(node.id, QPointF(0, 0))
        tile = next(t for t in window.graph.pages["p1"].tiles.values()
                    if t.node_id == node.id)
        assert tile.rect[2:] == (150.0, 50.0)
        item = page.scene.tile_items[tile.id]
        assert not item._proxy.isVisible()  # no mini-window around it

        ran = []
        monkeypatch.setattr(
            window.engine, "run_targets",
            lambda targets, asked=None: ran.append(sorted(targets)))

        view = DashboardView(page.scene)
        qtbot.addWidget(view)
        view.resize(800, 600)
        view.show()
        center = view.mapFromScene(
            item.mapToScene(item.boundingRect().center()))
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, center)
        assert ran == [sorted([node.id, other.id])]

        # selected — by a drag-select, Select All — it still fires: a
        # button on a dashboard is for clicking (Dan, testing AB)
        item.setSelected(True)
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, center)
        assert len(ran) == 2

        # right-click is edit mode: a click then moves it, never fires...
        QTest.mouseClick(view.viewport(), Qt.RightButton, Qt.NoModifier, center)
        assert item._edit and item.isSelected()
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, center)
        assert len(ran) == 2
        # ...until it is deselected, by a click anywhere else
        item.setSelected(False)
        assert not item._edit

    def test_drop_path_creates_tile_with_default_port(self, window):
        add_page(window)
        node = add_show_table(window)
        view = window._dashboard_pages["p1"].view
        from PySide6.QtCore import QPointF
        view.tile_dropped.emit(node.id, QPointF(30, 40))
        tiles = window.graph.pages["p1"].tiles
        assert len(tiles) == 1
        tile = next(iter(tiles.values()))
        assert tile.node_id == node.id
        assert tile.port == "table"
        assert tile.rect[:2] == (30.0, 40.0)

    def test_add_to_new_page_is_one_undo_step(self, window):
        node = add_show_table(window)
        window._add_tile_on_new_page(node.id)
        assert len(window.graph.pages) == 1
        page = next(iter(window.graph.pages.values()))
        assert len(page.tiles) == 1
        window.undo_stack.undo()
        assert not window.graph.pages

    def test_table_input_node_can_be_dropped_and_shows_its_cells(
            self, window):
        """The Table node (IO folder, card='grid') is a data source, not a
        Show* visual, but it drops like any other tile-able node — and the
        tile is the node's own spreadsheet, live without a run."""
        add_page(window)
        node = window.registry.instantiate("flograph.io.table", pos=(0, 0))
        window.graph.add_node(node)
        view = window._dashboard_pages["p1"].view
        from PySide6.QtCore import QPointF
        view.tile_dropped.emit(node.id, QPointF(0, 0))

        tiles = window.graph.pages["p1"].tiles
        assert len(tiles) == 1
        tile = next(iter(tiles.values()))
        assert tile.port == "table"

        item = window._dashboard_pages["p1"].scene.tile_items[tile.id]
        assert item._table_view is None      # not the read-only viewer
        assert item._sheet_view is not None  # the editable grid
        # the default sheet is 2x2 and needs no run to show
        assert item._sheet_model.rowCount() == 2
        assert item._sheet_model.columnCount() == 2

    def test_a_table_is_stale_only_when_a_wire_feeds_it(self, window):
        """What was typed cannot be out of date. What came down a wire can."""
        add_page(window)
        above, node = (window.graph.add_node(window.registry.instantiate(
            "flograph.io.table")) for _ in range(2))
        item = add_tile(window, node)
        assert node.dirty and not item._is_stale()
        window.graph.connect(above.id, "table", node.id, "table")
        assert item._is_stale()
        window.graph.mark_clean(node.id)
        assert not item._is_stale()


class TestVisualsList:
    def test_lists_only_tile_able_nodes_and_packs_node_id(self, window):
        add_page(window)
        shown = add_show_table(window)
        plain = window.registry.instantiate("flograph.util.constant", pos=(0, 0))
        window.graph.add_node(plain)

        visuals = window._dashboard_pages["p1"].visuals
        labels = [visuals.item(i).text() for i in range(visuals.count())]
        assert any(shown.label in text for text in labels)
        assert not any(plain.label in text for text in labels)

        mime = visuals.mimeData([visuals.item(0)])
        assert bytes(mime.data(TILE_NODE_MIME)).decode() == shown.id

    def add_visual(self, window, type_id, label):
        node = window.registry.instantiate(type_id, pos=(0, 0))
        node.label_override = label
        window.graph.add_node(node)
        return node

    def test_sorted_by_name_alone_not_by_kind_or_creation_order(self, window):
        add_page(window)
        for type_id, label in [("flograph.viz.show_table", "Zebra table"),
                               ("flograph.viz.card", "alpha kpi"),
                               ("flograph.viz.show_plot", "Beta chart"),
                               ("flograph.viz.show_table", "apple table"),
                               ("flograph.viz.show_plot", "aardvark chart")]:
            self.add_visual(window, type_id, label)

        visuals = window._dashboard_pages["p1"].visuals
        labels = [visuals.item(i).text() for i in range(visuals.count())]
        # one flat case-blind run: the kinds interleave, which is the point
        assert [text.split(" ", 1)[1] for text in labels] == [
            "aardvark chart", "alpha kpi", "apple table", "Beta chart",
            "Zebra table"]

    def test_rename_re_sorts_the_list(self, window):
        add_page(window)
        first = self.add_visual(window, "flograph.viz.show_table", "aaa")
        self.add_visual(window, "flograph.viz.show_table", "bbb")
        visuals = window._dashboard_pages["p1"].visuals

        window.graph.set_label(first.id, "zzz")
        labels = [visuals.item(i).text() for i in range(visuals.count())]
        assert [text.split(" ", 1)[1] for text in labels] == ["bbb", "zzz"]


class TestVisualGlyphs:
    """The kind marks in front of each row have to actually paint.

    The emoji this list started with (📈 📊 🔢) are outside the BMP, and on
    a machine whose UI font has no emoji coverage they drew nothing at all
    — a row indented by an invisible character. QFontMetrics.inFont() is no
    guard: it answers True for every one of them. Painting is the only
    honest test."""

    def test_every_glyph_is_bmp(self):
        from flograph.ui.dashboard.visuals_list import _KIND_GLYPHS
        for kind, glyph in _KIND_GLYPHS.items():
            assert len(glyph) == 1, kind      # no surrogate pairs
            assert ord(glyph) < 0x10000, f"{kind}: {glyph!r} needs an emoji font"

    def test_every_glyph_paints_ink(self, qapp):
        from PySide6.QtGui import QPainter, QPixmap
        from flograph.ui.dashboard.visuals_list import _KIND_GLYPHS
        for kind, glyph in _KIND_GLYPHS.items():
            pixmap = QPixmap(32, 32)
            pixmap.fill(Qt.white)
            painter = QPainter(pixmap)
            painter.setFont(qapp.font())
            painter.setPen(Qt.black)
            painter.drawText(pixmap.rect(), Qt.AlignCenter, glyph)
            painter.end()
            image = pixmap.toImage()
            ink = sum(1 for x in range(32) for y in range(32)
                      if image.pixel(x, y) != 0xFFFFFFFF)
            assert ink > 0, f"{kind}: {glyph!r} painted nothing"


class TestVisualPreview:
    """Hovering a row in the visuals list shows what dropping it produces.

    The preview is a real TileItem rendered offscreen, so these assert on
    the picture existing and on the fallbacks — a preview must never raise
    or hang the list it is decorating."""

    def hover(self, visuals, row):
        visuals._on_item_entered(visuals.item(row))
        visuals._show_preview()
        return visuals._popup

    def test_hover_shows_a_picture_of_the_tile(self, window, monkeypatch):
        add_page(window)
        node = add_show_table(window)
        window.engine.cache.set(
            node.id, {"table": pd.DataFrame({"a": [1, 2]})}, 0.01)
        visuals = window._dashboard_pages["p1"].visuals
        monkeypatch.setattr(type(visuals), "isVisible", lambda self: True)

        popup = self.hover(visuals, 0)
        assert popup is not None and not popup._label.pixmap().isNull()
        # scaled down to the preview box, never up
        assert popup._label.pixmap().width() <= 300
        visuals._hide_preview()
        assert not popup.isVisible()

    def test_unrun_node_previews_its_run_prompt(self, window, monkeypatch):
        add_page(window)
        add_show_table(window)              # never run: no cache entry
        visuals = window._dashboard_pages["p1"].visuals
        monkeypatch.setattr(type(visuals), "isVisible", lambda self: True)

        popup = self.hover(visuals, 0)
        # still a picture — of the tile saying it needs a run
        assert not popup._label.pixmap().isNull()

    def add_plotly(self, window):
        node = window.registry.instantiate("flograph.viz.show_plotly",
                                           pos=(0, 0))
        window.graph.add_node(node)
        return node

    def test_plotly_chart_is_previewed_by_snapshot(self, window, monkeypatch):
        """The same picture the report pages take, in the popup."""
        px = pytest.importorskip("plotly.express")
        node = self.add_plotly(window)
        add_page(window)
        figure = px.line(pd.DataFrame({"x": [1, 2, 3], "y": [3, 1, 2]}),
                         x="x", y="y")
        window.engine.cache.set(node.id, {"figure": figure}, 0.01)
        visuals = window._dashboard_pages["p1"].visuals
        monkeypatch.setattr(type(visuals), "isVisible", lambda self: True)

        popup = self.hover(visuals, 0)
        if popup._label.pixmap().isNull():
            pytest.skip("Qt WebEngine could not render here")
        assert popup._label.pixmap().width() <= 300

    def test_plotly_says_when_the_snapshot_cannot_be_taken(self, window,
                                                           monkeypatch):
        px = pytest.importorskip("plotly.express")
        from flograph.ui.report import plotly_snapshot
        node = self.add_plotly(window)
        add_page(window)
        figure = px.line(pd.DataFrame({"x": [1, 2], "y": [1, 2]}),
                         x="x", y="y")
        window.engine.cache.set(node.id, {"figure": figure}, 0.01)
        monkeypatch.setattr(plotly_snapshot, "snapshot", lambda *a, **k: None)
        monkeypatch.setattr(type(figure), "to_image",
                            lambda *a, **k: (_ for _ in ()).throw(
                                RuntimeError("no kaleido")))
        visuals = window._dashboard_pages["p1"].visuals
        monkeypatch.setattr(type(visuals), "isVisible", lambda self: True)

        popup = self.hover(visuals, 0)
        assert popup._label.pixmap().isNull()
        assert "could not be drawn" in popup._label.text()

    def test_unrun_plotly_asks_for_a_run(self, window, monkeypatch):
        self.add_plotly(window)              # nothing cached
        add_page(window)
        visuals = window._dashboard_pages["p1"].visuals
        monkeypatch.setattr(type(visuals), "isVisible", lambda self: True)

        popup = self.hover(visuals, 0)
        assert popup._label.pixmap().isNull()
        assert "Run the flow" in popup._label.text()

    def test_a_web_view_is_previewed_as_the_page_it_draws(self, window,
                                                          monkeypatch):
        """A web view used to say "drag it onto the page to see it" — the
        preview could not photograph one. It goes through the report's HTML
        snapshot now, the same picture a report page places."""
        node = window.registry.instantiate("flograph.viz.show_web", pos=(0, 0))
        window.graph.add_node(node)
        add_page(window)
        window.engine.cache.set(node.id, {"view": "<p>hello</p>"}, 0.01)
        visuals = window._dashboard_pages["p1"].visuals
        monkeypatch.setattr(type(visuals), "isVisible", lambda self: True)

        popup = self.hover(visuals, 0)
        if popup._label.pixmap().isNull():
            # No Qt WebEngine here: it must still say why, not draw nothing
            assert popup._label.text()
        else:
            assert not popup._label.text()

    def test_a_web_view_that_cannot_be_drawn_says_so(self, window,
                                                     monkeypatch):
        from flograph.ui.report import html_snapshot
        monkeypatch.setattr(html_snapshot, "snapshot", lambda *a, **k: None)
        node = window.registry.instantiate("flograph.viz.show_web", pos=(0, 0))
        window.graph.add_node(node)
        add_page(window)
        window.engine.cache.set(node.id, {"view": "<p>hello</p>"}, 0.01)
        visuals = window._dashboard_pages["p1"].visuals
        monkeypatch.setattr(type(visuals), "isVisible", lambda self: True)

        popup = self.hover(visuals, 0)
        assert popup._label.pixmap().isNull()
        assert "drag it onto the page" in popup._label.text()

    def test_preview_waits_for_the_cursor_to_settle(self, window):
        add_page(window)
        add_show_table(window)
        visuals = window._dashboard_pages["p1"].visuals

        visuals._on_item_entered(visuals.item(0))
        assert visuals._hover_timer.isActive()
        assert visuals._popup is None      # nothing built yet
        visuals.leaveEvent(QEvent(QEvent.Leave))
        assert not visuals._hover_timer.isActive()

    def test_deleted_node_previews_nothing(self, window):
        add_page(window)
        node = add_show_table(window)
        visuals = window._dashboard_pages["p1"].visuals
        item = visuals.item(0)
        visuals._on_item_entered(item)
        window.graph.remove_node(node.id)   # rebuilds the list under the row

        visuals._show_preview()             # must not raise
        assert visuals._popup is None


class TestEditableTableTile:
    """A Table node's tile is its spreadsheet, not a picture of its output:
    the point is dashboard pages you type into, with the visuals beside them
    following what you typed."""

    def add_table(self, window, page_id="p1", tile_id="t1"):
        node = window.registry.instantiate("flograph.io.table", pos=(0, 0))
        window.graph.add_node(node)
        item = add_tile(window, node, page_id=page_id, tile_id=tile_id)
        return node, item

    def cell(self, item, row, col):
        return item._sheet_model.index(row, col)

    def test_cells_are_editable(self, window):
        add_page(window)
        _node, item = self.add_table(window)
        flags = item._sheet_model.flags(self.cell(item, 0, 0))
        assert flags & Qt.ItemIsEditable

    def test_typing_a_cell_writes_it_to_the_node(self, window):
        add_page(window)
        node, item = self.add_table(window)
        item._sheet_model.setData(self.cell(item, 0, 0), "7", Qt.EditRole)

        import json
        assert json.loads(node.params["data"])["rows"][0][0] == "7"

    def test_an_edit_is_one_undo_step(self, window):
        add_page(window)
        node, item = self.add_table(window)
        before = node.params["data"]
        item._sheet_model.setData(self.cell(item, 0, 0), "7", Qt.EditRole)
        assert window.undo_stack.undoText() == "set data"

        window.undo_stack.undo()
        assert node.params["data"] == before
        # the grid follows the undo, it isn't left showing the reverted edit
        assert item._sheet_model.cell_source(0, 0) == ""

    def test_formulas_work_like_the_canvas_card(self, window):
        add_page(window)
        _node, item = self.add_table(window)
        model = item._sheet_model
        model.setData(self.cell(item, 0, 0), "2", Qt.EditRole)
        model.setData(self.cell(item, 1, 0), "3", Qt.EditRole)
        model.setData(self.cell(item, 0, 1), "=A1+A2", Qt.EditRole)
        assert model.data(self.cell(item, 0, 1), Qt.DisplayRole) == "5"

    def test_an_edit_elsewhere_syncs_into_the_tile(self, window):
        """The same node's canvas card, the properties panel, a redo -- all
        arrive as param_changed, and the tile must not go on showing stale
        cells."""
        add_page(window)
        node, item = self.add_table(window)
        import json
        from flograph.ui.commands import SetParamCommand
        data = json.dumps({"version": 2,
                           "columns": [{"name": "A", "type": "auto"}],
                           "rows": [["42"]]})
        window.undo_stack.push(
            SetParamCommand(window.graph, node.id, "data", data))
        assert item._sheet_model.cell_source(0, 0) == "42"

    def test_editing_reruns_the_node_and_what_it_feeds(self, window):
        """Typing a number and then hunting for the Run button would defeat
        the point of a dashboard -- an edit runs the subgraph, like a
        slicer's tick does. It goes through request_run, so a row's worth of
        typing is one run rather than one per cell."""
        add_page(window)
        node, item = self.add_table(window)
        asked = []
        window.engine.request_run = lambda targets: asked.append(list(targets))

        item._sheet_model.setData(self.cell(item, 0, 0), "7", Qt.EditRole)
        assert asked and asked[0][0] == node.id

    def test_a_burst_of_edits_is_one_run(self, qtbot, window):
        add_page(window)
        _node, item = self.add_table(window)
        runs = []
        window.engine.run_started.connect(lambda: runs.append(1))

        for row, value in enumerate(("7", "8")):
            item._sheet_model.setData(self.cell(item, row, 0), value,
                                      Qt.EditRole)
        assert runs == []                      # nothing has started yet
        with qtbot.waitSignal(window.engine.run_finished, timeout=5000):
            pass
        assert len(runs) == 1
        assert not window.engine.pending_request

    def test_no_rerun_when_the_edit_changes_nothing(self, window):
        add_page(window)
        _node, item = self.add_table(window)
        asked = []
        window.engine.request_run = lambda targets: asked.append(list(targets))

        # setting a cell to what it already holds
        item._sheet_model.setData(self.cell(item, 0, 0), "", Qt.EditRole)
        assert asked == []

    def test_toolbar_adds_a_row(self, window):
        add_page(window)
        node, item = self.add_table(window)
        before = item._sheet_model.rowCount()
        item._sheet_view.view.actions["row_below"].trigger()

        assert item._sheet_model.rowCount() == before + 1
        import json
        assert len(json.loads(node.params["data"])["rows"]) == before + 1

    def test_the_tile_has_the_pop_out_editor_s_tools(self, window):
        """A dashboard page is where data gets typed in, so the tile carries
        the same chrome as the pop-out rather than five buttons."""
        add_page(window)
        _node, item = self.add_table(window)
        from flograph.ui.spreadsheet import SheetRibbon
        assert isinstance(item._sheet_view.ribbon, SheetRibbon)
        names = set(item._sheet_view.view.actions.names())
        assert {"row_above", "row_below", "col_right", "fill_down",
                "sort_asc", "copy_headers", "freeze", "filter",
                "dropdown", "submit"} <= names
        assert item._sheet_view.formula_bar is not None

    def test_the_formula_bar_shows_the_source_not_the_value(self, window):
        add_page(window)
        _node, item = self.add_table(window)
        model = item._sheet_model
        model.setData(model.index(0, 0), "2")
        model.setData(model.index(0, 1), "=A1*3")
        view = item._sheet_view.view
        view.setCurrentIndex(model.index(0, 1))
        assert model.index(0, 1).data(Qt.DisplayRole) == "6"
        assert item._sheet_view.formula_bar.edit.text() == "=A1*3"
        assert item._sheet_view.formula_bar.cell_label.text() == "B1"

    def test_typing_in_the_formula_bar_commits_through_the_undo_stack(
            self, window):
        add_page(window)
        node, item = self.add_table(window)
        bar = item._sheet_view.formula_bar
        item._sheet_view.view.setCurrentIndex(item._sheet_model.index(0, 0))
        bar.edit.setText("=1+1")
        bar.commit()

        import json
        assert json.loads(node.params["data"])["rows"][0][0] == "=1+1"
        window.undo_stack.undo()
        assert json.loads(node.params["data"])["rows"][0][0] != "=1+1"

    def test_a_linked_table_shows_the_merged_upstream_sheet(self, window):
        """Linked mode on the canvas refreshes input-owned columns on every
        run; a tile of the same node must show the same thing."""
        add_page(window)
        node, item = self.add_table(window)
        src = window.registry.instantiate("flograph.util.constant", pos=(0, 0))
        window.graph.add_node(src)
        window.graph.connect(src.id, src.spec.outputs[0].name,
                             node.id, "table")
        window.engine.cache.set(
            src.id, {src.spec.outputs[0].name:
                     pd.DataFrame({"Price": [10, 20]})}, 0.01)
        window.engine.node_succeeded.emit(node.id)

        model = item._sheet_model
        assert model.sheet.column_names()[0] == "Price"
        assert model.data(model.index(0, 0), Qt.DisplayRole) == "10"

    def test_a_param_edit_does_not_revert_a_linked_tile(self, window):
        """Only the user's own columns are stored, so re-syncing the grid
        from params alone would blank a linked tile until the next run."""
        add_page(window)
        node, item = self.add_table(window)
        src = window.registry.instantiate("flograph.util.constant", pos=(0, 0))
        window.graph.add_node(src)
        window.graph.connect(src.id, src.spec.outputs[0].name,
                             node.id, "table")
        window.engine.cache.set(
            src.id, {src.spec.outputs[0].name:
                     pd.DataFrame({"Price": [10, 20]})}, 0.01)
        window.engine.node_succeeded.emit(node.id)

        window.graph.set_param(node.id, "width", 500)
        model = item._sheet_model
        assert model.sheet.column_names()[0] == "Price"
        assert model.data(model.index(0, 0), Qt.DisplayRole) == "10"

    def test_delete_in_a_focused_cell_does_not_delete_the_tile(self, window):
        """Delete clears the selected cells; the view only takes it as
        "remove this tile" when no embedded widget has the keyboard."""
        add_page(window)
        _node, item = self.add_table(window)
        page = window._dashboard_pages["p1"]
        item.setSelected(True)
        page.scene.setFocusItem(item._proxy)
        # a cell is focused, not merely the proxy: an empty proxy (a card
        # that hasn't run) must let Delete through to the tile
        from PySide6.QtWidgets import QAbstractItemView
        item._proxy.widget().findChild(QAbstractItemView).setFocus()

        QTest.keyClick(page.view, Qt.Key_Delete)
        assert "t1" in page.scene.tile_items

    def test_the_tile_is_never_marked_stale(self, window):
        """The grid shows the cells being typed, not a render of an output,
        so a STALE badge over it would be a lie."""
        add_page(window)
        node, item = self.add_table(window)
        item._sheet_model.setData(self.cell(item, 0, 0), "7", Qt.EditRole)
        assert node.dirty
        assert not item._is_stale()

    def test_a_spreadsheet_page_can_be_maximized(self, window):
        add_page(window)
        _node, item = self.add_table(window)
        assert item.can_fullscreen()
        window._dashboard_pages["p1"].scene.toggle_fullscreen("t1")
        assert item.is_fullscreen
        assert window.graph.pages["p1"].maximized_tile == "t1"

    def test_maximizing_a_sheet_uses_a_native_overlay(self, window):
        """A grid inside a QGraphicsProxyWidget cannot scroll by blitting,
        so a maximized spreadsheet is laid over the viewport as a real
        widget instead — bound to the tile's own model, so both views show
        the same cells with nothing syncing them."""
        add_page(window)
        _node, item = self.add_table(window)
        page = window._dashboard_pages["p1"]
        page.scene.toggle_fullscreen("t1")

        overlay = page.view.fullscreen_overlay
        assert overlay is not None
        assert overlay.content.model() is item._sheet_model
        assert not item.isVisible()          # the scene copy stands down
        # and the ribbon came with it
        assert overlay.content.ribbon is not None
        assert overlay.content.view.actions["fill_down"] is not None

        page.scene.exit_fullscreen()
        assert page.view.fullscreen_overlay is None
        assert item.isVisible()
        assert not item.is_fullscreen

    def test_the_overlay_chrome_paints_its_own_background(
            self, window, shown_page, qtbot):
        """Reported against rc11: the canvas showed straight through the
        title bar and the toolbar. A plain QWidget subclass paints no
        background, and a stylesheet does not give it one unless
        WA_StyledBackground says so — it only suppresses the autofill that
        would otherwise have covered it."""
        from flograph.ui import theme
        add_page(window)
        _node, _tile = self.add_table(window)
        page = shown_page("p1")
        page.scene.toggle_fullscreen("t1")
        qtbot.wait(50)

        overlay = page.view.fullscreen_overlay
        assert overlay is not None
        rect = overlay.geometry()
        image = page.view.grab().toImage()   # the page, overlay on top of it
        want = theme.NODE_BODY.name()
        # the title-bar strip, and the empty stretch of the ribbon's tab row
        # (the ribbon paints its own darker strip — anything but the canvas)
        assert image.pixelColor(rect.x() + rect.width() // 2,
                                rect.y() + 12).name() == want
        from flograph.ui.spreadsheet import ribbon
        assert image.pixelColor(rect.x() + rect.width() - 30,
                                rect.y() + 42).name() in (
            want, ribbon._BG, ribbon._TAB_BG)

    def test_the_overlay_dying_with_its_page_is_not_a_crash(self, window):
        """Reported against rc11: deleting a page while a tile was maximized
        raised "Internal C++ object already deleted" out of resizeEvent. The
        overlay hangs off the viewport, so tearing the page down destroys it
        through C++ without going through exit_fullscreen, leaving a Python
        wrapper that looks fine until something touches it."""
        import shiboken6
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QResizeEvent

        add_page(window)
        _node, _tile = self.add_table(window)
        page = window._dashboard_pages["p1"]
        page.scene.toggle_fullscreen("t1")
        view = page.view
        overlay = view.fullscreen_overlay
        assert overlay is not None

        shiboken6.delete(overlay)            # what the page teardown does
        assert view._fs_overlay is not None  # the wrapper is still here
        assert view.fullscreen_overlay is None   # ...but it reports honestly

        view.resizeEvent(QResizeEvent(QSize(900, 600), QSize(1000, 700)))
        view.exit_fullscreen()               # this raised too, unreported

    def test_swapping_the_viewport_does_not_take_the_overlay_with_it(
            self, window):
        """setViewport installs a brand new viewport widget and deletes the
        old one with every child it had. The overlay is therefore a *sibling*
        of the viewport, like the minimap — and has to be raised back over
        the replacement, or it is alive but hidden behind it."""
        from PySide6.QtWidgets import QWidget
        add_page(window)
        _node, _tile = self.add_table(window)
        page = window._dashboard_pages["p1"]
        page.scene.toggle_fullscreen("t1")
        overlay = page.view.fullscreen_overlay
        assert overlay is not None

        page.view.setViewport(QWidget())      # what the GPU setting does

        assert page.view.fullscreen_overlay is overlay   # survived
        assert overlay.parent() is page.view             # not the viewport
        assert overlay.geometry() == page.view.viewport().geometry()

    def test_reopening_a_project_with_a_maximized_table(self, window, tmp_path):
        """The regression that broke existing dashboards: a project saved
        with a Table tile maximized reopened onto a blank page. The tile is
        hidden while an overlay stands in for it, and the overlay was being
        destroyed on the way in by the startup viewport swap — so the page
        showed neither."""
        add_page(window)
        node, _tile = self.add_table(window)
        page = window._dashboard_pages["p1"]
        window._on_current_page_changed("p1")
        page.scene.toggle_fullscreen("t1")
        assert window.graph.pages["p1"].maximized_tile == "t1"
        model = page.scene.tile_items["t1"]._sheet_model
        model.setData(model.index(0, 0), "saved value")

        path = str(tmp_path / "board.flograph")
        window._project_path = path
        assert window._save()
        assert window.open_path(path, confirm=False)
        window._on_current_page_changed("p1")

        reopened = window._dashboard_pages["p1"]
        assert window.graph.pages["p1"].maximized_tile == "t1"
        overlay = reopened.view.fullscreen_overlay
        assert overlay is not None, "reopened onto a blank page"
        assert overlay.content.model().cell_source(0, 0) == "saved value"
        # and the page can be got back
        reopened.scene.exit_fullscreen()
        assert reopened.view.fullscreen_overlay is None
        assert reopened.scene.tile_items["t1"].isVisible()

    def test_deleting_a_maximized_page_leaves_nothing_behind(self, window):
        from flograph.ui.commands import RemovePageCommand
        add_page(window)
        _node, _tile = self.add_table(window)
        page = window._dashboard_pages["p1"]
        page.scene.toggle_fullscreen("t1")
        assert page.view.fullscreen_overlay is not None

        window.undo_stack.push(RemovePageCommand(window.graph, "p1"))
        assert "p1" not in window.graph.pages

    def test_switching_away_from_a_maximized_page_and_back(self, window):
        add_page(window)
        _node, _tile = self.add_table(window)
        page = window._dashboard_pages["p1"]
        window._on_current_page_changed("p1")
        page.scene.toggle_fullscreen("t1")
        assert page.view.fullscreen_overlay is not None

        window._on_current_page_changed(None)     # back to the model canvas
        window._on_current_page_changed("p1")     # and return
        assert page.view.fullscreen_overlay is not None

    def test_an_edit_in_the_overlay_reaches_the_node(self, window):
        add_page(window)
        node, item = self.add_table(window)
        page = window._dashboard_pages["p1"]
        page.scene.toggle_fullscreen("t1")
        overlay = page.view.fullscreen_overlay

        model = overlay.content.model()
        model.setData(model.index(0, 0), "typed here")

        import json
        assert json.loads(node.params["data"])["rows"][0][0] == "typed here"
        # the tile's own grid is looking at the same model, so it agrees
        assert item._sheet_model.cell_source(0, 0) == "typed here"

    def test_a_tile_with_nothing_to_show_maximizes_in_the_scene(self, window):
        """The overlay needs a model to bind to. A table tile whose node has
        not run has none, so it falls back to the in-scene path rather than
        maximizing an empty widget — and must still restore cleanly."""
        add_page(window)
        node = add_show_table(window)
        item = add_tile(window, node)
        page = window._dashboard_pages["p1"]
        page.scene.toggle_fullscreen(item.tile.id)

        assert page.view.fullscreen_overlay is None
        assert item.is_fullscreen
        assert item.isVisible()

        page.scene.exit_fullscreen()
        assert not item.is_fullscreen

    def test_a_populated_data_table_maximizes_into_the_overlay(self, window):
        """Once there is a frame to scroll, the read-only table tile takes
        the native path too — same PandasModel, second view."""
        add_page(window)
        node = add_show_table(window)
        item = add_tile(window, node)
        df = pd.DataFrame({"a": range(50), "b": range(50)})
        window.engine.cache.set(node.id, {"table": df}, 0.01)
        window.engine.node_succeeded.emit(node.id)

        page = window._dashboard_pages["p1"]
        page.scene.toggle_fullscreen(item.tile.id)
        overlay = page.view.fullscreen_overlay
        assert overlay is not None
        assert overlay.content.model() is item._table_view.model()

        page.scene.exit_fullscreen()
        assert page.view.fullscreen_overlay is None


class TestPersistence:
    def test_save_and_reopen_reproduces_pages(self, window, tmp_path):
        add_page(window)
        node = add_show_table(window)
        add_tile(window, node)
        path = str(tmp_path / "board.flograph")
        window._project_path = path
        assert window._save()

        from flograph.core import Graph
        window._replace_graph(Graph())
        assert not window.graph.pages
        assert not window._dashboard_pages

        assert window.open_path(path, confirm=False)
        assert list(window.graph.pages) == ["p1"]
        assert window.graph.pages["p1"].tiles["t1"].node_id == node.id
        assert "p1" in window._dashboard_pages
        assert "t1" in window._dashboard_pages["p1"].scene.tile_items
        assert window.page_bar.count() == 3


class TestTileFullscreen:
    """Maximizing one tile over the whole page: the tile is
    pinned to the viewport in scene coordinates, so it grows with the window
    and the embedded chart/table grows with it.

    Geometry assertions need a *shown* view -- a hidden QAbstractScrollArea
    never lays its viewport out, so a standalone DashboardView on the page's
    scene stands in for the (unshown) MainWindow, as elsewhere in this file."""

    def shown_view(self, window, qtbot, size=(900, 600)):
        from flograph.ui.dashboard.dashboard_view import DashboardView
        view = DashboardView(window._dashboard_pages["p1"].scene)
        qtbot.addWidget(view)
        view.resize(*size)
        view.show()
        qtbot.waitExposed(view)
        return view

    def viewport_rect(self, view):
        return view.mapToScene(view.viewport().rect()).boundingRect()

    def test_fills_the_viewport_and_hides_other_tiles(self, window, qtbot):
        add_page(window)
        node = add_show_table(window)
        item = add_tile(window, node)
        other = add_tile(window, node, tile_id="t2")
        rect_before = window.graph.pages["p1"].tiles["t1"].rect
        view = self.shown_view(window, qtbot)

        view.enter_fullscreen(item)
        assert item.is_fullscreen
        assert view.fullscreen_tile is item
        # flush, not inset: this route has to land where the native overlay
        # does, or maximizing a chart and maximizing a table look different
        rect = self.viewport_rect(view)
        assert item._size[0] == pytest.approx(rect.width())
        assert item._size[1] == pytest.approx(rect.height())
        assert item.pos().x() == pytest.approx(rect.left())
        assert item.pos().y() == pytest.approx(rect.top())
        assert not other.isVisible()
        # maximizing records which tile, never its rect
        assert window.graph.pages["p1"].tiles["t1"].rect == rect_before

        view.exit_fullscreen()
        assert not item.is_fullscreen
        assert view.fullscreen_tile is None

        assert other.isVisible()
        assert (item.pos().x(), item.pos().y(),
                *item._size) == pytest.approx(rect_before)

    def test_a_maximized_tile_drops_its_resize_footer(self, window, qtbot):
        """The grip isn't drawn while maximized — a tile sized by the
        viewport cannot be dragged smaller, and _edge_at already refuses —
        so the content runs to the bottom edge rather than stopping short
        of a strip reserved for furniture that isn't there."""
        add_page(window)
        item = add_tile(window, add_show_table(window))
        assert item._size[1] - item._content_rect().bottom() > 1.0

        view = self.shown_view(window, qtbot)
        view.enter_fullscreen(item)
        assert item._size[1] - item._content_rect().bottom() \
            == pytest.approx(1.0)
        assert item._edge_at(QPointF(*item._size)) is None

    def test_window_resize_grows_the_tile(self, window, qtbot):
        add_page(window)
        item = add_tile(window, add_show_table(window))
        view = self.shown_view(window, qtbot)
        view.enter_fullscreen(item)
        before = item._size

        view.resize(1400, 900)
        assert item._size[0] > before[0]
        assert item._size[1] > before[1]
        assert item._size[0] == pytest.approx(
            self.viewport_rect(view).width())
        # the content widget follows the item -- that is what makes an
        # embedded chart or table redraw at the new size
        assert item._proxy.geometry().width() == pytest.approx(
            item._size[0] - 2)

    def test_zoom_is_pinned_at_1_to_1_and_restored_on_exit(self, window, qtbot):
        add_page(window)
        item = add_tile(window, add_show_table(window))
        view = self.shown_view(window, qtbot)
        view.set_zoom(0.5)

        view.enter_fullscreen(item)
        assert view.zoom == pytest.approx(1.0)
        view.exit_fullscreen()
        assert view.zoom == pytest.approx(0.5)

    def test_escape_restores(self, window, shown_page):
        add_page(window)
        add_tile(window, add_show_table(window))
        page = shown_page()
        page.scene.toggle_fullscreen("t1")
        assert page.scene.tile_items["t1"].is_fullscreen

        QTest.keyClick(page.view, Qt.Key_Escape)
        assert not page.scene.tile_items["t1"].is_fullscreen
        # Esc is the same edit as the button, not a view-only escape hatch
        assert window.graph.pages["p1"].maximized_tile is None

    def test_wheel_does_not_zoom_while_maximized(self, window, qtbot):
        add_page(window)
        item = add_tile(window, add_show_table(window))
        view = self.shown_view(window, qtbot)
        view.enter_fullscreen(item)

        pos = view.viewport().rect().topLeft() + QPoint(4, 4)  # off the tile
        event = QWheelEvent(
            QPointF(pos), QPointF(view.viewport().mapToGlobal(pos)),
            QPoint(0, 0), QPoint(0, 120), Qt.NoButton, Qt.NoModifier,
            Qt.NoScrollPhase, False)
        QApplication.sendEvent(view.viewport(), event)
        assert view.zoom == pytest.approx(1.0)

    def test_page_scroll_bars_hide_while_a_tile_is_maximized(
            self, window, qtbot):
        """The tile is pinned to the viewport, so the page's bars could only
        slide it away -- and beside a table's own bars they made two sets."""
        add_page(window)
        item = add_tile(window, add_show_table(window))
        view = self.shown_view(window, qtbot)
        view.set_scrollbars_enabled(True)
        assert view.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded

        view.enter_fullscreen(item)
        assert view.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
        assert view.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
        # the preference arriving again mid-maximize must not put them back
        view.set_scrollbars_enabled(True)
        assert view.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff

        view.exit_fullscreen()
        assert view.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded
        assert view.horizontalScrollBarPolicy() == Qt.ScrollBarAsNeeded

    def test_maximized_tile_cannot_be_moved_or_resized(self, window, qtbot):
        add_page(window)
        item = add_tile(window, add_show_table(window))
        self.shown_view(window, qtbot).enter_fullscreen(item)

        assert not item.flags() & QGraphicsItem.ItemIsMovable
        assert item._edge_at(QPointF(*item._size)) is None
        # a model-driven re-sync (undo of someone else's move) is ignored
        window.graph.pages["p1"].tiles["t1"].rect = (5.0, 5.0, 50.0, 50.0)
        item.sync_from_model()
        assert item._size[0] > 50.0

    def pushed(self, window, since):
        """What landed on the undo stack, by command text -- these tests care
        that a toggle never sneaks a "move tile" in."""
        return [window.undo_stack.command(i).text()
                for i in range(since, window.undo_stack.count())]

    def click_glyph(self, page, item, drift=QPoint(3, 2)):
        """Click the maximize/restore button the way a hand does -- with a
        couple of pixels of drift between press and release."""
        viewport = page.view.viewport()
        pos = page.view.mapFromScene(
            item.mapToScene(item._fs_button_rect().center()))
        QTest.mousePress(viewport, Qt.LeftButton, Qt.NoModifier, pos)
        QTest.mouseMove(viewport, pos + drift)
        QTest.mouseRelease(viewport, Qt.LeftButton, Qt.NoModifier, pos + drift)

    def test_restoring_via_the_button_leaves_the_tile_exactly_put(
            self, window, shown_page):
        """Regression: the toggle resizes the tile out from under the cursor
        and re-enables ItemIsMovable, so the drift before the button came back
        up was read as a drag -- the tile shifted and the move was written to
        the model."""
        add_page(window)
        add_tile(window, add_show_table(window), rect=(140.0, 90.0, 420.0, 320.0))
        page = shown_page()
        item = page.scene.tile_items["t1"]
        before = window.graph.pages["p1"].tiles["t1"].rect
        undo_before = window.undo_stack.count()

        self.click_glyph(page, item)
        assert item.is_fullscreen
        self.click_glyph(page, item)

        assert not item.is_fullscreen
        assert window.graph.pages["p1"].tiles["t1"].rect == before
        assert (item.pos().x(), item.pos().y(),
                *item._size) == pytest.approx(before)
        assert self.pushed(window, undo_before) == ["maximize tile",
                                                    "restore tile"]

    def test_restoring_via_double_click_leaves_the_tile_exactly_put(
            self, window, shown_page):
        add_page(window)
        add_tile(window, add_show_table(window), rect=(140.0, 90.0, 420.0, 320.0))
        page = shown_page()
        item = page.scene.tile_items["t1"]
        before = window.graph.pages["p1"].tiles["t1"].rect
        undo_before = window.undo_stack.count()

        viewport = page.view.viewport()
        for _ in range(2):  # maximize, then restore
            pos = page.view.mapFromScene(
                item.mapToScene(QPointF(30.0, TITLE_H / 2)))
            # QTest.mouseDClick stops at the double-click event; a real one
            # ends with a release, which is the half that used to push a move
            QTest.mouseDClick(viewport, Qt.LeftButton, Qt.NoModifier, pos)
            QTest.mouseRelease(viewport, Qt.LeftButton, Qt.NoModifier, pos)

        assert not item.is_fullscreen
        assert window.graph.pages["p1"].tiles["t1"].rect == before
        assert self.pushed(window, undo_before) == ["maximize tile",
                                                    "restore tile"]

    def test_dragging_a_restored_tile_still_moves_it(self, window, shown_page):
        """The gesture guard must not outlive the click that toggled."""
        add_page(window)
        add_tile(window, add_show_table(window), rect=(140.0, 90.0, 420.0, 320.0))
        page = shown_page()
        item = page.scene.tile_items["t1"]
        self.click_glyph(page, item)
        self.click_glyph(page, item)

        viewport = page.view.viewport()
        start = page.view.mapFromScene(item.mapToScene(QPointF(30.0, 12.0)))
        QTest.mousePress(viewport, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(viewport, start + QPoint(40, 25))
        QTest.mouseRelease(viewport, Qt.LeftButton, Qt.NoModifier,
                           start + QPoint(40, 25))
        assert window.graph.pages["p1"].tiles["t1"].rect[0] > 140.0
        assert window.undo_stack.count() >= 1

    def test_page_signal_toggles_and_frees_the_page_chrome(self, window):
        add_page(window)
        add_tile(window, add_show_table(window))
        page = window._dashboard_pages["p1"]
        page.set_visuals_visible(True)  # pages open collapsed; open it first

        page.scene.toggle_fullscreen("t1")
        assert page.view.fullscreen_tile is page.scene.tile_items["t1"]
        assert not page._side.isVisibleTo(page)
        assert not page._toggle_strip.isVisibleTo(page)

        page.scene.toggle_fullscreen("t1")
        assert page.view.fullscreen_tile is None
        assert page._side.isVisibleTo(page)
        assert page._toggle_strip.isVisibleTo(page)

    def test_maximizing_leaves_a_collapsed_panel_collapsed(self, window):
        """Stepping aside is not the user asking for the panel: it must not
        reopen on exit, nor emit the toggle signal that would rewrite the
        state new pages open with."""
        add_page(window)
        add_tile(window, add_show_table(window))
        page = window._dashboard_pages["p1"]
        toggled = []
        page.visuals_visibility_changed.connect(toggled.append)

        page.scene.toggle_fullscreen("t1")
        page.view.exit_fullscreen()
        assert not page._side.isVisibleTo(page)
        assert page._toggle_strip.isVisibleTo(page)
        assert page._visuals_visible is False
        assert toggled == []

    def test_tile_added_while_maximized_stays_hidden_until_exit(self, window):
        add_page(window)
        node = add_show_table(window)
        add_tile(window, node)
        page = window._dashboard_pages["p1"]
        page.scene.toggle_fullscreen("t1")

        late = add_tile(window, node, tile_id="t2")
        assert not late.isVisible()
        page.view.exit_fullscreen()
        assert late.isVisible()

    def test_deleting_the_maximized_tile_leaves_fullscreen(self, window):
        add_page(window)
        add_tile(window, add_show_table(window))
        page = window._dashboard_pages["p1"]
        page.scene.toggle_fullscreen("t1")

        page.scene.remove_tile("t1")
        assert page.view.fullscreen_tile is None
        assert page._toggle_strip.isVisibleTo(page)

    def test_deleting_the_node_keeps_the_restore_affordance(self, window):
        from flograph.ui.commands import RemoveSelectionCommand
        add_page(window)
        node = add_show_table(window)
        item = add_tile(window, node)
        window._dashboard_pages["p1"].scene.toggle_fullscreen("t1")

        window.undo_stack.push(
            RemoveSelectionCommand(window.graph, [node.id]))
        assert item.is_fullscreen
        assert item.can_fullscreen()  # the restore glyph is still painted

    def test_title_bar_glyph_and_double_click_toggle(self, window, shown_page):
        add_page(window)
        add_tile(window, add_show_table(window))
        page = shown_page()
        item = page.scene.tile_items["t1"]
        maximized = lambda: window.graph.pages["p1"].maximized_tile

        glyph = page.view.mapFromScene(item.mapToScene(
            item._fs_button_rect().center()))
        QTest.mouseClick(page.view.viewport(), Qt.LeftButton, Qt.NoModifier,
                         glyph)
        assert maximized() == "t1"

        title = page.view.mapFromScene(item.mapToScene(QPointF(30.0, 12.0)))
        QTest.mouseDClick(page.view.viewport(), Qt.LeftButton, Qt.NoModifier,
                          title)
        assert maximized() is None

    def test_maximized_tile_is_saved_and_reopens_maximized(
            self, window, tmp_path):
        """A dashboard travels the way it was laid out -- send someone the
        file and the tile you maximized is maximized for them too."""
        add_page(window)
        add_tile(window, add_show_table(window))
        window._dashboard_pages["p1"].scene.toggle_fullscreen("t1")
        assert window.graph.pages["p1"].maximized_tile == "t1"

        path = str(tmp_path / "board.flograph")
        window._project_path = path
        assert window._save()

        from flograph.core import Graph
        window._replace_graph(Graph())
        assert window.open_path(path, confirm=False)

        assert window.graph.pages["p1"].maximized_tile == "t1"
        page = window._dashboard_pages["p1"]
        assert page.scene.tile_items["t1"].is_fullscreen
        assert page.view.fullscreen_tile is page.scene.tile_items["t1"]
        assert not page._toggle_strip.isVisibleTo(page)

    def test_files_written_before_the_feature_load_unmaximized(
            self, window, tmp_path):
        add_page(window)
        add_tile(window, add_show_table(window))
        path = tmp_path / "old.flograph"
        # write plain JSON directly so the fields can be edited by hand,
        # the way an older flograph wrote the file
        from flograph.core import serialization
        serialization.save(window.graph, path)

        import json
        payload = json.loads(path.read_text())
        for entry in payload["graph"]["pages"]:
            del entry["maximized_tile"]  # as an older flograph wrote it
        path.write_text(json.dumps(payload))

        from flograph.core import Graph
        window._replace_graph(Graph())
        assert window.open_path(str(path), confirm=False)
        assert window.graph.pages["p1"].maximized_tile is None
        assert not window._dashboard_pages["p1"].scene.tile_items["t1"] \
            .is_fullscreen

    def test_maximizing_is_undoable(self, window):
        add_page(window)
        item = add_tile(window, add_show_table(window))
        scene = window._dashboard_pages["p1"].scene

        scene.toggle_fullscreen("t1")
        assert item.is_fullscreen
        window.undo_stack.undo()
        assert not item.is_fullscreen
        assert window.graph.pages["p1"].maximized_tile is None
        window.undo_stack.redo()
        assert item.is_fullscreen

    def test_deleting_a_maximized_tile_and_undoing_restores_it_maximized(
            self, window):
        add_page(window)
        add_tile(window, add_show_table(window))
        page = window._dashboard_pages["p1"]
        page.scene.toggle_fullscreen("t1")

        page.scene.remove_tile("t1")
        assert page.view.fullscreen_tile is None
        window.undo_stack.undo()
        assert page.scene.tile_items["t1"].is_fullscreen

    def test_duplicating_a_page_carries_the_maximized_tile(self, window):
        add_page(window)
        add_tile(window, add_show_table(window))
        window._dashboard_pages["p1"].scene.toggle_fullscreen("t1")

        window._duplicate_page("p1")
        copy = window.graph.pages[window._last_duped_id]
        # tile ids are remapped by the copy, so the pointer must be too
        assert copy.maximized_tile in copy.tiles
        assert copy.maximized_tile != "t1"
        assert window._dashboard_pages[copy.id].scene.tile_items[
            copy.maximized_tile].is_fullscreen

    def test_button_tiles_do_not_maximize(self, window, qtbot):
        add_page(window)
        node = window.registry.instantiate("flograph.util.action_button",
                                           pos=(0, 0))
        window.graph.add_node(node)
        item = add_tile(window, node, port=None)

        assert not item.can_fullscreen()
        view = self.shown_view(window, qtbot)
        view.enter_fullscreen(item)
        assert view.fullscreen_tile is None


class TestStaleVersusUpdating:
    """A tile showing an old number and a tile whose new number is on its
    way look the same unless something says otherwise -- and on a flow slow
    enough to notice, the old numbers get read as the new ones."""

    def shown_tile(self, window):
        node = add_show_table(window)
        item = add_tile(window, node)
        df = pd.DataFrame({"a": [1, 2]})
        window.engine.cache.set(node.id, {"table": df}, 0.01)
        window.graph.mark_clean(node.id)
        window.engine.node_succeeded.emit(node.id)
        return node, item

    def test_dirty_with_nothing_coming_reads_stale_and_stays_legible(
            self, window):
        add_page(window)
        node, item = self.shown_tile(window)
        window.graph.mark_dirty(node.id)

        assert item._is_stale()
        assert not item._is_updating()
        # nothing is going to change it, so there is no reason to fade it
        assert item._proxy.opacity() == 1.0

    def test_a_queued_rerun_reads_updating_and_fades(self, window):
        add_page(window)
        node, item = self.shown_tile(window)
        window.graph.mark_dirty(node.id)
        window.engine.request_run([node.id])

        assert item._is_updating()
        assert item._proxy.opacity() < 1.0

    def test_a_running_node_reads_updating(self, window):
        from flograph.core import NodeStatus
        add_page(window)
        node, item = self.shown_tile(window)
        window.graph.mark_dirty(node.id)
        window.graph.set_status(node.id, NodeStatus.RUNNING)

        assert item._is_updating()
        assert item._proxy.opacity() < 1.0

    def test_the_fade_lifts_when_the_run_lands(self, qtbot, window):
        add_page(window)
        node, item = self.shown_tile(window)
        window.graph.mark_dirty(node.id)
        window.engine.request_run([node.id])
        assert item._proxy.opacity() < 1.0

        with qtbot.waitSignal(window.engine.run_finished, timeout=5000):
            pass
        assert not item._is_stale()
        assert item._proxy.opacity() == 1.0

    def test_cancelling_puts_it_back_to_plain_stale(self, window):
        """Cancel drops the queued run, so the tile stops promising one."""
        add_page(window)
        node, item = self.shown_tile(window)
        window.graph.mark_dirty(node.id)
        window.engine.request_run([node.id])
        assert item._is_updating()

        window.engine.clear_request()
        assert item._is_stale() and not item._is_updating()
        assert item._proxy.opacity() == 1.0

    def test_a_table_tile_is_never_faded(self, window):
        """You type into it -- fading your own input while the flow catches
        up would be backwards."""
        add_page(window)
        node = window.registry.instantiate("flograph.io.table", pos=(0, 0))
        window.graph.add_node(node)
        item = add_tile(window, node)
        window.engine.request_run([node.id])

        assert not item._is_stale()
        assert item._proxy.opacity() == 1.0
