"""DashboardScene: a *view* of one Page's tiles, mirroring the modeling
scene's one-way data flow — tile interactions push QUndoCommands, graph
events come back and update the items.

Live updates are dispatched centrally: the scene subscribes once to the
engine and graph and routes to its tiles by node id, so tiles themselves
never hold event subscriptions. Core `Event.connect` keeps strong references
— whoever removes a page MUST call dispose() or the dead scene keeps
receiving events and touches deleted Qt objects."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRectF, Signal
from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import QGraphicsItem

from flograph.core import Graph, Tile

from .. import catch_up
from ..commands import (
    MoveResizeTileCommand, RemoveTileCommand, SetPageMaximizedTileCommand,
)
from ..canvas.scene import CanvasScene, ContentFittedSceneRect
from .tile_item import TileItem


class DashboardScene(CanvasScene, ContentFittedSceneRect):
    button_fired = Signal(str)  # node_id — an Action Button tile was clicked
    page_link_clicked = Signal(str)  # page_id from a Page Links tile, or a
                                     # Note tile's `page:` link text
    slicer_changed = Signal(str)  # node_id — a Slicer tile's selection changed
    sheet_edited = Signal(str)  # node_id — a Table tile's cells were edited
    control_changed = Signal(str)  # node_id — an input control was moved
    panel_setup_requested = Signal(str)  # node_id — an Input Panel's Set Up
    view_changed = Signal(str)     # node_id — an interactive web view wrote
                                   # one of its own params
    view_error = Signal(str, str)  # node_id, message — a web view asked for
                                   # something the node disallows

    def __init__(self, graph: Graph, engine, undo_stack: QUndoStack,
                 page_id: str, parent=None) -> None:
        super().__init__(parent)
        self.graph = graph
        self.engine = engine
        self.undo_stack = undo_stack
        self.page_id = page_id
        # the node library, for a Table tile's Insert Chart; the window
        # hands it over (None leaves the command off)
        self.registry = None
        self.tile_items: dict[str, TileItem] = {}
        # tiles whose refresh was put off while this page was out of sight;
        # ui.catch_up fills them, and while it does defer_tile lets it through
        self._stale_tiles: set[str] = set()
        self._catching_up = False
        catch_up.register(self)

        # Snap-to-grid view preference; the main window is the sole writer.
        from ..canvas.grid import DEFAULT_STEP
        self.snap_enabled = True
        self.grid_step = DEFAULT_STEP
        # Whether the background grid is drawn — independent of snapping, same
        # sole writer (MainWindow.set_grid_visible).
        self.grid_visible = True
        # Layout locked (view mode). Read by tiles built later, so a tile
        # added to a view-mode page arrives locked rather than movable.
        self.view_mode = False
        # Being drawn into a file, for which a tile leaves out its grip, its
        # maximize button and the mark of being selected (see draw_into).
        self.on_paper = False

        self._install_rect_fit()

        events = graph.events
        self._event_subs = [
            (events.tile_added, self._on_tile_added),
            (events.tile_removed, self._on_tile_removed),
            (events.tile_changed, self._on_tile_changed),
            (events.page_changed, self._on_page_changed),
            (events.node_added, self._on_node_presence_changed),
            (events.node_removed, self._on_node_presence_changed),
            (events.dirty_changed, self._on_dirty_changed),
            (events.status_changed, self._on_status_changed),
            (events.label_changed, self._on_label_changed),
            (events.param_changed, self._on_param_changed),
            (events.restacked, self._on_restacked),
        ]
        for event, callback in self._event_subs:
            event.connect(callback)
        engine.node_succeeded.connect(self._on_node_ran)
        engine.node_failed.connect(self._on_node_ran)
        engine.request_changed.connect(self._on_request_changed)
        engine.run_finished.connect(self._on_run_finished)

        page = graph.pages.get(page_id)
        if page is not None:
            for tile in page.tiles.values():
                self._on_tile_added(page_id, tile)

    def dispose(self) -> None:
        """Mandatory on page removal: core events hold strong refs and would
        keep calling into this scene after its Qt side is deleted."""
        for event, callback in self._event_subs:
            event.disconnect(callback)
        self._event_subs = []
        self.engine.node_succeeded.disconnect(self._on_node_ran)
        self.engine.node_failed.disconnect(self._on_node_ran)
        self.engine.request_changed.disconnect(self._on_request_changed)
        self.engine.run_finished.disconnect(self._on_run_finished)
        for item in self.tile_items.values():
            item.dispose()

    # ------------------------------------------------------- event mirrors

    def _on_tile_added(self, page_id: str, tile: Tile) -> None:
        if page_id != self.page_id:
            return
        item = TileItem(tile, self.graph, self.engine, fill=False)
        self.addItem(item)
        self.tile_items[tile.id] = item
        item.refresh_content()
        if self.view_mode:
            # undoing a delete on a view-mode page must bring the tile back
            # locked, not as the one movable thing on a locked page
            item.set_layout_locked(True)
        if any(getattr(view, "fullscreen_tile", None) is not None
               for view in self.views()):
            # a tile added (or undeleted) while another is maximized must not
            # pop up over it — it reappears when fullscreen is left
            item.setVisible(False)
        # undoing the delete of a maximized tile brings it back maximized
        self.sync_fullscreen()
        self.queue_view_fit()

    def _on_tile_removed(self, page_id: str, tile_id: str) -> None:
        if page_id != self.page_id:
            return
        item = self.tile_items.pop(tile_id, None)
        if item is not None:
            # leaves page.maximized_tile dangling rather than writing to the
            # graph outside a command — sync_fullscreen ignores an id with no
            # tile, and undoing the delete resolves it again
            self.sync_fullscreen()
            # stop anything still running before the item's widgets go: a
            # QMovie writing into a deleted document is a crash
            item.dispose()
            self.removeItem(item)
            # Destroyed by the event loop, on the main thread, and not left
            # to Python: a tile and its content widget reference each other
            # through signal connections, so only the cycle collector would
            # free them, on whatever thread it happened to run — a flow's
            # worker thread segfaults deleting a widget. Later rather than
            # now, because a removal can start inside the tile's own event
            # handling. See visual_preview.tile_pixmap.
            self.destroy(item)
            self.queue_view_fit()

    def set_animations_playing(self, playing: bool) -> None:
        """The page holding this scene was shown or hidden — an animation
        on a tab nobody has open should not be spending frames."""
        for item in self.tile_items.values():
            item.set_animations_playing(playing)

    def _on_page_changed(self, page) -> None:
        if page.id == self.page_id:
            # the page's format is half of every tile's look, and its
            # background is the view's — neither says when only it changed
            for item in self.tile_items.values():
                item.restyle()
            for view in self.views():
                view.viewport().update()
            self.sync_fullscreen()

    def _on_tile_changed(self, page_id: str, tile: Tile) -> None:
        if page_id != self.page_id:
            return
        item = self.tile_items.get(tile.id)
        if item is not None:
            item.restyle()
            item.sync_from_model()
            # a tile moved or resized changes what "the whole page" is
            self.queue_view_fit()

    def page_hidden(self) -> bool:
        """Is this page behind another one in a window that is showing?

        A window that isn't showing (tests, a window still being built)
        counts as looking at every page, which keeps those as eager as
        they always were."""
        views = [v for v in self.views() if v.window().isVisible()]
        return bool(views) and not any(v.isVisible() for v in views)

    def defer_tile(self, item) -> bool:
        """Put off refilling a tile on a page nobody is looking at. Every
        dashboard page is built up front and hears every run, so without
        this a hidden page re-rendered its charts and re-read its tables
        from the cache — from disk, on an open — for nobody, in the middle
        of the run. True means postponed: `ui.catch_up` fills it once
        things are quiet, or as soon as the page is shown."""
        if self._catching_up or not self.page_hidden():
            return False
        self._stale_tiles.add(item.tile.id)
        catch_up.stirred()
        catch_up.poke()
        return True

    def flush_stale(self) -> None:
        """The page came into sight: fill what was put off, a tile per turn
        of the event loop so the page itself appears at once."""
        self.resume_deferred()

    def resume_deferred(self) -> None:
        catch_up.poke()

    def catch_up_candidate(self):
        """The put-off tile most worth filling next (see ui.catch_up): on a
        page being looked at, at once and nearest the view first; on a
        hidden page, only once everything is quiet, and a web, report or
        slow one not at all."""
        self._stale_tiles &= self.tile_items.keys()
        if not self._stale_tiles:
            return None
        areas = [v.mapToScene(v.viewport().rect()).boundingRect()
                 for v in self.views()
                 if v.window().isVisible() and v.isVisible()]
        best = None
        for tile_id in self._stale_tiles:
            item = self.tile_items[tile_id]
            if areas:
                # the page is being looked at: this is the refill its
                # showing asked for, so it waits for nothing
                rect = item.sceneBoundingRect()
                away = min(catch_up.screens_away(rect, a) for a in areas)
                rank = (catch_up.NOW, away)
            elif item._kind() in ("plotly", "report") or catch_up.slow(item):
                # a Chromium renderer each, or seconds of layout: these
                # wait for the page to be shown, as they always did
                continue
            else:
                rank = (1, float("inf"))
            if best is None or rank < best[0]:
                best = (rank, tile_id)
        if best is None:
            return None
        (tier, away), tile_id = best
        item = self.tile_items[tile_id]
        return tier, away, lambda: self._catch_up(tile_id), item

    def catch_up_all(self) -> None:
        """Bring every tile up to date, also those out of sight: the whole page
        is about to be taken along."""
        for tile_id in list(self._stale_tiles):
            self._catch_up(tile_id)

    def draw_into(self, painter, target: QRectF, source: QRectF) -> None:
        """`render`, for a file rather than the screen."""
        # Qt keeps what an item with a cache looked like in the last file, and
        # an update since then does not reach that: it would put old figures
        # into this one.
        kept = [(item, item.cacheMode()) for item in self.items()
                if item.cacheMode() != QGraphicsItem.NoCache]
        self.on_paper = True
        try:
            for item, _ in kept:
                item.setCacheMode(QGraphicsItem.NoCache)
            self.render(painter, target, source)
        finally:
            for item, mode in kept:
                item.setCacheMode(mode)
            self.on_paper = False

    def _catch_up(self, tile_id: str) -> None:
        self._stale_tiles.discard(tile_id)
        item = self.tile_items.get(tile_id)
        if item is None:
            return
        self._catching_up = True
        try:
            item.refresh_content()
        finally:
            self._catching_up = False

    def _tiles_for(self, node_id: str) -> list[TileItem]:
        return [item for item in self.tile_items.values()
                if item.tile.node_id == node_id]

    def _on_node_ran(self, node_id: str, *args) -> None:
        self.refresh_node_tiles(node_id)

    def _on_run_finished(self, *_args) -> None:
        """A tile that waits for a step above its own hears here whether
        that one stopped, or works again."""
        for item in self.tile_items.values():
            item.refresh_reason()

    def refresh_node_tiles(self, node_id: str) -> None:
        """Re-read the cache for every tile bound to this node. The one
        entry point for late-arriving data: a run finishing and an entry
        coming back from disk (cache.became_resident) both land here."""
        for item in self._tiles_for(node_id):
            item.refresh_content()

    def _on_node_presence_changed(self, node_or_id) -> None:
        node_id = getattr(node_or_id, "id", node_or_id)
        node = self.graph.nodes.get(node_id)
        for item in self._tiles_for(node_id):
            if node is None or node is item.made_for:
                item.refresh_content()
                continue
            # An update of a component put another step under this id, or
            # undo took it away again. What a tile holds is built for one
            # step, so this one gets a tile of its own.
            self._on_tile_removed(self.page_id, item.tile.id)
            self._on_tile_added(self.page_id, item.tile)

    def _on_dirty_changed(self, node_id: str, dirty: bool) -> None:
        for item in self._tiles_for(node_id):
            item.refresh_freshness()

    def _on_status_changed(self, node_id: str, status, message: str) -> None:
        """Queued, running, done: what the tile paints its UPDATING badge
        and its fade from, so it has to hear about every hop."""
        for item in self._tiles_for(node_id):
            item.refresh_freshness()

    def _on_request_changed(self) -> None:
        """A re-run was queued or dequeued. Which nodes it covers is the
        engine's to answer, so every tile re-asks rather than being told."""
        for item in self.tile_items.values():
            item.refresh_freshness()

    def look_again(self) -> None:
        """What a tile says beside its result is different: that it is old, or
        why there is none."""
        for item in self.tile_items.values():
            item.refresh_freshness()
            item.refresh_reason()

    def _on_label_changed(self, node_id: str) -> None:
        for item in self._tiles_for(node_id):
            item.refresh_content()

    def _on_param_changed(self, node_id: str, name: str, value) -> None:
        # A report tile draws from nodes *upstream* of itself, so a param
        # change it should react to usually belongs to some other node —
        # and a cosmetic one never runs the flow to announce itself.
        for item in self.tile_items.values():
            if item._kind() == "report":
                item._render_report()
        for item in self._tiles_for(node_id):
            if item._kind() == "wiki":
                # cosmetic nav params (page / show_nav) never run the flow,
                # so on_param_changed alone would not re-point the tile
                item._render_wiki(name)
            item.on_param_changed()

    # ------------------------------------------------------------- helpers

    def tiles_rect(self) -> QRectF:
        """The whole page: what its tiles cover. Not `itemsBoundingRect`,
        which counts what nobody sees as well: what a chart has folded away
        may lie far outside its tile."""
        whole = QRectF()
        for item in self.tile_items.values():
            whole = whole.united(item.sceneBoundingRect())
        return whole

    def queue_view_fit(self) -> None:
        """Tell a page that scales itself that its contents moved. Not wired
        to the scene's `changed` signal on purpose: that fires for every
        repaint, and a refit changes the transform, which repaints."""
        for view in self.views():
            fit = getattr(view, "queue_fit", None)
            if callable(fit):
                fit()

    def selected_tile_items(self) -> list[TileItem]:
        return [i for i in self.selectedItems() if isinstance(i, TileItem)]

    def set_view_mode(self, view_mode: bool) -> None:
        """Lock or unlock every tile's furniture. Contents are untouched —
        see DashboardPage.set_view_mode for why that distinction is the
        whole point."""
        self.view_mode = bool(view_mode)
        if self.view_mode:
            self.clearSelection()   # a selection outline is editing chrome
        for item in self.tile_items.values():
            item.set_layout_locked(self.view_mode)

    def refresh_render_ratios(self) -> None:
        for item in self.tile_items.values():
            item.refresh_render_ratio()

    def remove_tile(self, tile_id: str) -> None:
        self.undo_stack.push(
            RemoveTileCommand(self.graph, self.page_id, tile_id))

    def delete_selected_tiles(self) -> None:
        items = self.selected_tile_items()
        if not items:
            return
        self.undo_stack.beginMacro("delete tiles")
        for item in items:
            self.remove_tile(item.tile.id)
        self.undo_stack.endMacro()

    def push_tile_rect(self, tile_id: str, old_rect: tuple,
                       new_rect: tuple) -> None:
        self.undo_stack.push(MoveResizeTileCommand(
            self.graph, self.page_id, tile_id, old_rect, new_rect))

    # -------------------------------------------------------------- layering

    def restack_selection(self, action: str) -> bool:
        """Bring the selected tiles to the front / forward / backward / to
        the back, in one undo step. Returns whether anything moved."""
        from flograph.core.layers import restack

        from ..canvas.stacking import LAYER_LABELS
        from ..commands import RestackCommand
        ids = {i.tile.id for i in self.selected_tile_items()}
        if not ids or self.page_id not in self.graph.pages:
            return False
        current = self.graph.stacking_order("tile", self.page_id)
        new = restack(current, ids, action)
        if new == current:
            return False
        self.undo_stack.push(RestackCommand(
            self.graph, "tile", new, self.page_id, LAYER_LABELS[action]))
        return True

    def _on_restacked(self, kind: str, page_id) -> None:
        if kind != "tile" or page_id != self.page_id:
            return
        for item in self.tile_items.values():
            item.apply_stacking()

    # ----------------------------------------------------------- fullscreen

    def _maximized_tile_id(self) -> Optional[str]:
        page = self.graph.pages.get(self.page_id)
        return page.maximized_tile if page is not None else None

    def toggle_fullscreen(self, tile_id: str) -> None:
        """A tile's maximize/restore button (or a title-bar double-click).
        Pushed rather than applied directly: which tile is maximized is saved
        with the project, so it is a graph edit like any other."""
        if self.page_id not in self.graph.pages:
            return
        target = None if self._maximized_tile_id() == tile_id else tile_id
        self.undo_stack.push(SetPageMaximizedTileCommand(
            self.graph, self.page_id, target))

    def exit_fullscreen(self) -> None:
        """Esc, and anything else that means "give me the page back"."""
        if self._maximized_tile_id():
            self.undo_stack.push(SetPageMaximizedTileCommand(
                self.graph, self.page_id, None))

    def sync_fullscreen(self) -> None:
        """Point the views at whatever the model says is maximized. The one
        place the view's fullscreen is turned on or off — everything else
        edits the model and lands back here."""
        tile_id = self._maximized_tile_id()
        item = self.tile_items.get(tile_id) if tile_id else None
        for view in self.views():
            if not hasattr(view, "fullscreen_tile"):
                continue  # a plain QGraphicsView attached for a screenshot
            if item is None:
                view.exit_fullscreen()
            elif view.fullscreen_tile is not item:
                view.enter_fullscreen(item)
