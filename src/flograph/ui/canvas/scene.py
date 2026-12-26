"""NodeGraphScene: a *view* of core.Graph.

One-way data flow: item interactions never mutate the graph directly — they
push QUndoCommands; command.redo() mutates the graph; graph events come back
here and update the items. Undo/redo, project load, and palette insertion all
travel the same path.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Optional

from PySide6.QtCore import (
    QPointF, QRectF, QSizeF, Qt, QThread, QTimer, Signal,
)
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QUndoStack
from PySide6.QtWidgets import (
    QGraphicsItem, QGraphicsPathItem, QGraphicsScene,
)

from flograph.core import (
    Connection, Frame, Graph, NodeInstance, NodeRegistry, PortSpec, Shape,
    can_connect,
)
from flograph.core.boxes import contents as box_contents
from flograph.core.headings import find_all, join, reads, split
from flograph.core.node import NodeStatus
from flograph.core.ports import is_flow
from flograph.core.usage import uses_of

from ..commands import (
    AddNodeCommand, ConnectCommand, DisconnectCommand, MoveNodesCommand,
    RemoveSelectionCommand, SetCompactViewCommand, SetLabelCommand,
    SetFrameCanvasCommand, SetNodeColorCommand, SetNodeMarkCommand,
    SetParamCommand, UpdateFrameCommand, UpdateShapeCommand,
    HoldSweepsCommand,
)
from .base_view import SCENE_MARGIN
from .connection_item import ConnectionItem, PendingConnectionItem
from .frame_item import FrameItem
from .grid import snap_point
from .running_lights import RunningLights
from .shape_item import ShapeItem
from .node_item import (
    COMPACT_MIN_H, COMPACT_W, DEFAULT_LOD_THRESHOLD, HEADER_H, NODE_WIDTH,
    ROW_H, NodeItem, PortItem, card_kind, compact_on,
)
from .stacking import LAYER_LABELS
from .. import catch_up, theme

#: The half-extent of the world-sized span used whenever the scroll bars are
#: hidden. Large enough that a drag pan never reaches an edge, so the canvas
#: feels infinite — which is the point of it when there are no bars to give
#: the span a visible meaning.
SCENE_EXTENT = 1_000_000.0
_WORLD_RECT = QRectF(-SCENE_EXTENT, -SCENE_EXTENT,
                     2 * SCENE_EXTENT, 2 * SCENE_EXTENT)

REROUTE_TYPE = "flograph.util.reroute"
#: Breathing room left inside a frame that had to stretch to hold a nested
#: one reopening (see grow_enclosing) — flush against the parent's edge
#: reads as overflowing it.
_ENCLOSE_PAD = 16.0


class ContentFittedSceneRect:
    """Keeps `sceneRect` fitted to the content plus a margin, on a debounce —
    but only while the scroll bars are shown.

    The scroll bars map the whole span onto their length, so a world-sized
    rect makes them hair-triggered: one pixel of bar is thousands of canvas
    pixels, and the smallest drag sends everything past like a bullet.
    Fitted to the flow, a bar pixel moves at canvas speed — and the span
    grows (after a beat) as the flow does.

    With the bars hidden there is nothing to keep honest, and a fitted span
    only gets in the way: the view cannot scroll outside its `sceneRect`, so
    fitting it walls a drag pan in at the edge of the flow. So the span goes
    back to world-sized and the canvas feels infinite again. The scroll-bar
    setting drives the switch — see `set_rect_fitted`, called from
    `ZoomPanGraphicsView._apply_scrollbar_policy`.
    """

    def _install_rect_fit(self) -> None:
        self._rect_fitted = False
        self._rect_timer = QTimer(self)
        self._rect_timer.setSingleShot(True)
        self._rect_timer.setInterval(250)
        self._rect_timer.timeout.connect(self._fit_scene_rect)
        # The flow's own extent at the last fit, before margin and view
        # centres: a change wholly inside it cannot move it (see
        # _queue_rect_fit). Null until the first fit.
        self._rect_content = QRectF()
        # `changed` is connected only once the span is first fitted, never
        # here. Anything on `changed` makes Qt route every view's repaints
        # through it, for good — a disconnect does not undo it — so a canvas
        # with its bars off must never have been connected at all.
        self._rect_listening = False
        self.setSceneRect(_WORLD_RECT)

    def set_rect_fitted(self, fitted: bool) -> None:
        """Fit the span to the flow (so the scroll bars stay proportional) or
        let it be world-sized (so a pan is never walled in). Driven by the
        scroll-bar setting: bars on → fitted, bars off → world."""
        fitted = bool(fitted)
        if fitted == self._rect_fitted:
            return
        self._rect_fitted = fitted
        if fitted:
            if not self._rect_listening:
                self._rect_listening = True
                self.changed.connect(self._queue_rect_fit)
            self._fit_scene_rect()
        else:
            self._rect_timer.stop()
            self.setSceneRect(_WORLD_RECT)

    def _queue_rect_fit(self, regions=None) -> None:
        """Refit after a beat — unless every redrawn region lies strictly
        inside the flow's extent at the last fit.

        Measuring the span asks every item for its bounds, and `changed`
        fires for any repaint at all: a selection, a status light, a
        progress ring. Refitting on each made every edit and every 250 ms of
        a run cost a walk of the whole flow. A region inside the extent
        cannot move its edge: an item touching the edge dirties a rect that
        touches it too, and a geometry change dirties the item's whole old
        and new rect, so growing, shrinking and leaving all show up at the
        border. A direct call (no regions) or an empty list always refits.
        """
        if not self._rect_fitted or self._rect_timer.isActive():
            return
        if regions and not self._rect_content.isNull():
            inner = self._rect_content.adjusted(1, 1, -1, -1)
            if all(inner.contains(r) for r in regions):
                return
        self._rect_timer.start()

    def flush_rect_fit(self) -> None:
        """Refit right now instead of after the debounce. Navigation that
        centres on a point must do this first: the view cannot scroll
        outside the span, so a jump to a node the stale span doesn't cover
        would land short of centre. A no-op while the span is world-sized —
        it already covers everywhere."""
        if not self._rect_fitted:
            return
        if self._rect_timer.isActive():
            self._rect_timer.stop()
        self._fit_scene_rect()

    def reach_rect(self, rect: QRectF) -> None:
        """Stretch the span to cover `rect` right now — a pan is about to
        look there and the view cannot scroll outside the span. A no-op
        while the span is world-sized. The next refit keeps it, through the
        view's parked_rect (flograph issue #111)."""
        if not self._rect_fitted or rect.isNull():
            return
        span = self.sceneRect()
        if not span.contains(rect):
            self.setSceneRect(span.united(rect))

    def _shown_bounds(self) -> QRectF:
        """What the canvas covers. Every item normally; on a project with
        more than one canvas (G12) only what the showing one draws, or the
        span would reach out over another canvas's corner of the scene."""
        if not getattr(self, "_canvas_split", False):
            return self.itemsBoundingRect()
        bounds = QRectF()
        for item in self.items():
            if item.isVisible() and item.parentItem() is None:
                bounds = bounds.united(item.sceneBoundingRect())
        return bounds

    def _fit_scene_rect(self) -> None:
        """Fit the span to the flow, and to wherever the views are parked.

        **Never to what a view can see.** That is the trap, and it is an
        old one: unioning the visible rect made the span follow the
        viewport, so at a zoom where the flow is smaller than the window
        the span came out as the visible rect exactly. The scroll range
        then goes to zero, Qt centres the scene in the viewport a few
        pixels over, the next refit measures *that* and matches it, and the
        canvas slides off on its own with nobody touching it. Measured at
        zoom 0.13: 930 scene units over forty idle refits, and 1246 before
        0.1.15 went near any of this, so it is not a new fault. Padding the
        span does not save it either — with the range at zero there is
        nowhere to put the view back to.

        So the span is worked out from the **flow** and from each view's
        *centre* — a point, which a zoom does not change. Ask twice and the
        answer is the same, which is the only property that matters here.

        The cost, and it is a real one: zoom out far enough that the whole
        flow plus its margin fits inside the window, and the span is
        smaller than the viewport, so Qt centres it and the canvas settles
        there instead of following the cursor. It settles *once* and stays
        put, rather than creeping, and at that zoom the whole flow is on
        screen and there is nothing to pan to.
        """
        content = self._shown_bounds()
        self._rect_content = content
        target = content.adjusted(
            -SCENE_MARGIN, -SCENE_MARGIN, SCENE_MARGIN, SCENE_MARGIN)
        # wherever a view is parked stays reachable: Esc-restore, a minimap
        # click into empty margin, a jump to the far side — none may be
        # clamped back by the refit that follows them
        for view in self.views():
            if not hasattr(view, "viewport_centre"):
                continue
            centre = view.viewport_centre()
            target = target.united(QRectF(centre, centre))
            # and wherever a pan took it — the whole view, not just its
            # centre, or a pan past the margin is clamped back by half a
            # viewport (flograph issue #111). A recorded rect, never the
            # live one: see parked_rect.
            parked = getattr(view, "parked_rect", None)
            if callable(parked) and not parked().isNull():
                target = target.united(parked())
        if target != self.sceneRect():
            # setSceneRect itself emits changed for the redrawn regions;
            # the equality check above is what stops that re-queueing us
            # forever, so nothing here may be blocked — the views still
            # need sceneRectChanged to retune their scroll ranges
            self.setSceneRect(target)


class CanvasScene(QGraphicsScene):
    """A scene whose items are measured from the model."""

    def removeItem(self, item: QGraphicsItem) -> None:
        """Take an item out, and make sure nothing is left of it.

        Qt keeps an index of where each item is and, when one goes, looks it
        up by the bounds it gives at that moment. Ours follow the model, so
        a frame that was folded or renamed, or a note made shorter, has other
        bounds before Qt hears of it. What Qt then doesn't find stays in the
        index and points at memory that is gone: the next paint crashes the
        window. So Qt is made to forget the index, and builds a new one when
        it is next asked where something is. A wire is spared that: its
        bounds are its path's, which Qt keeps itself.
        """
        if not isinstance(item, QGraphicsPathItem):
            # 0 is "as deep as it needs to be", and Qt puts the number there
            # once it has built the index. So this does nothing for the
            # second of many that go together.
            self.setBspTreeDepth(0)
        super().removeItem(item)

    _under_way = 0      # clicks and keys on their way through the items

    def event(self, event) -> bool:
        self._under_way += 1
        try:
            return super().event(event)
        finally:
            self._under_way -= 1

    def destroy(self, item: QGraphicsItem) -> None:
        """Have the event loop destroy an item that was taken out. Not while
        a dialog or menu that a card opened is up: the click that opened it
        is still on its way through that card, and Qt would go on with a
        card that is gone. Windows' own file dialog runs no loop of Qt's."""
        if self._under_way or QThread.currentThread().loopLevel() > 1:
            QTimer.singleShot(200, lambda: self.destroy(item))
        else:
            item.deleteLater()


class NodeGraphScene(CanvasScene, ContentFittedSceneRect):
    node_double_clicked = Signal(str)   # node_id
    node_window_requested = Signal(str)  # node_id — Ctrl+double-click
    node_rename_requested = Signal(str)  # node_id — header was double-clicked
    wire_dropped = Signal(object, QPointF)  # fixed PortItem, scene pos
    button_fired = Signal(str)          # node_id — an Action Button was clicked
    page_link_clicked = Signal(str)     # page_id from a Page Links button, or
                                        # a Note's `page:` link text
    slicer_changed = Signal(str)        # node_id — a Slicer's selection changed
    sheet_submitted = Signal(str)       # node_id — a Table's held edits went in
    helpers_run_requested = Signal(list)  # node_ids — a Table's helper tables
    control_changed = Signal(str)       # node_id — an input control was moved
    panel_setup_requested = Signal(str)  # node_id — an Input Panel's Set Up
    view_changed = Signal(str)          # node_id — an interactive web view
                                        # wrote one of its own params
    view_error = Signal(str, str)       # node_id, message — a web view asked
                                        # for something the node disallows
    frame_run_requested = Signal(str)   # frame_id — a frame's run glyph was clicked
    # frame_id — a frame that has become a model canvas (G13) was
    # double-clicked: show what is inside it, which is its own tab
    frame_canvas_requested = Signal(str)
    tables_kept = Signal(list)          # node_ids — Tables that kept their
                                        # contents as their input was cut
    canvas_drag_changed = Signal(bool)  # a wire or selection drag started / ended

    def __init__(self, graph: Graph, undo_stack: QUndoStack,
                 registry: Optional[NodeRegistry] = None, parent=None) -> None:
        super().__init__(parent)
        self.graph = graph
        self.undo_stack = undo_stack
        self.registry = registry
        # Which canvas is being shown (G12): "" the model canvas, else a
        # canvas tab's page id. Every canvas's items live in this one scene —
        # one undo stack, one selection, one engine — and the ones off the
        # showing canvas are hidden. `_canvas_split` stays False on the
        # overwhelmingly common project of one canvas, which is what keeps
        # the visibility rebuild an early return there. First of all the
        # fields, because the rebuild reads them and the loads below can
        # reach it.
        self.canvas_id = ""
        self._canvas_split = False
        # The box's declared ports drawn on the canvas they lead into (G13),
        # keyed (frame_id, port name). Chrome rebuilt with the rest of the
        # visibility pass, never part of the graph.
        self._edge_markers: dict = {}
        # The engine's OutputCache, injected by the main window once the
        # engine exists. Only used to freeze what a linked Table is showing
        # before its wire is cut (see _push_orphan_snapshots); None simply
        # means no snapshot, which is what a scene without an engine wants.
        self.output_cache = None
        # Why a failed node stopped, as its tooltip puts it
        # (MainWindow._why_stopped); without a window, what the node says.
        self.why_stopped = None
        # Nodes with a re-run queued but not yet started, injected by the
        # main window from the engine (see set_requested_nodes). Cards fade
        # their output previews from it, so a scene without an engine simply
        # never fades anything.
        self.requested_nodes: frozenset = frozenset()
        # For each step that stopped, and each that waits for one: which step
        # to look at and what is the matter with it, as in “Sales” stopped
        # (ui.stopped.StoppedSteps). Said by cards with nothing to show, and
        # by tooltips.
        self.stopped_above: dict[str, str] = {}
        self.node_items: dict[str, NodeItem] = {}
        self.running_lights = RunningLights(self)
        # put-off card refreshes are caught up by ui.catch_up; while it runs
        # one here, defer_refresh lets it through
        self._catching_up = False
        catch_up.register(self)
        self.connection_items: dict[str, ConnectionItem] = {}
        # Goto/From links that have asked to be drawn, keyed by link id. Not
        # a wire and not in graph.connections — see canvas.link_line.
        self.link_line_items: dict[str, "LinkLineItem"] = {}
        self.frame_items: dict[str, FrameItem] = {}
        self.shape_items: dict[str, ShapeItem] = {}
        # --- collapsed frames (see _refresh_collapsed_frames) --------------
        # Which nodes each collapsed frame is standing in for. Mirrors
        # Frame.members, which the frame wrote down when it folded — never
        # derived from geometry here, so undo gives back exactly the
        # membership it took and a folded box parked over other nodes cannot
        # adopt them.
        self._hidden: dict[str, list[str]] = {}
        self._hidden_frames: dict[str, list[str]] = {}
        # One pin per crossing wire end, keyed (conn_id, "src"|"dst").
        self._frame_pins: dict[tuple, "FramePortItem"] = {}
        # See hold_sweeps.
        self._sweeps_held = False
        # Asked before a collapsed frame takes its hidden contents with it.
        # The main window supplies a message box; left None (tests, headless)
        # the delete simply goes ahead.
        self.confirm_collapsed_delete = None
        # The same where one of them has a canvas of its own (G13). It is
        # handed the frames, since what to do instead is not the same.
        self.confirm_box_delete = None
        self._zoom = 1.0  # last zoom pushed by the view, see set_lod

        # Zoom-out node simplification preference; the main window is the
        # sole writer (see MainWindow.set_lod_enabled/set_lod_threshold).
        self.lod_enabled = True
        self.lod_threshold = DEFAULT_LOD_THRESHOLD

        # Snap-to-grid view preference; the main window is the sole writer.
        from .grid import DEFAULT_STEP
        self.snap_enabled = True
        self.grid_step = DEFAULT_STEP
        # Whether the background grid is drawn — independent of snapping, same
        # sole writer (MainWindow.set_grid_visible).
        self.grid_visible = True

        # Canvas-wide "float the port names beside the pins" preference; the
        # main window is the sole writer (MainWindow.set_port_labels_enabled).
        # A node that has been toggled on its own ignores this — see
        # node_item.port_labels_on.
        self.port_labels_enabled = False

        # Transient: the reveal key is held down, so every port shows its
        # name regardless of the setting above or any per-node override.
        # Not a preference and never saved — see NodeGraphView's key handling.
        # It reveals the flow pins too: the moment you want to know what
        # connects to what is the moment you want to see all of it.
        self.revealing_port_labels = False

        # Canvas-wide "show the flow pins" preference — the pins an order
        # edge is drawn between (core.ports). Off by default, unlike every
        # other pin, because most canvases never draw one; the main window is
        # the sole writer. See node_item.flow_pins_on.
        self.flow_pins_enabled = False

        # Transient: an order edge is being dragged right now, so every flow
        # pin shows itself for the duration — you cannot aim at a pin that
        # is not on screen. Set by begin_wire_drag, cleared by _cleanup_drag.
        self.drawing_order_edge = False
        # a wire is being dragged: pins a node has hidden come back so there
        # is something to drop it on (see NodeItem.connectors_hidden)
        self.drawing_wire = False

        # Canvas-wide "draw plain nodes as squares" preference; the main
        # window is the sole writer (MainWindow.set_compact_nodes). Card
        # kinds are unaffected — see NodeItem.apply_compact.
        self.compact_nodes = True

        self._install_rect_fit()

        self._pending: Optional[PendingConnectionItem] = None
        self._drag_detach: Optional[Connection] = None
        self._tinted_port: Optional[PortItem] = None
        # nesting depth of node/frame group drags (begin_group_drag /
        # commit_group_move), so the view can edge-scroll for them too
        self._group_drags = 0
        # {frame_id: [(node_item, offset)]} — the fixed nodes (action
        # buttons) an open frame in a group drag carries by hand, since Qt
        # moves only movable items (flograph issue #113)
        self._group_riders: dict = {}
        # what a node dragged from the library is currently hovering over,
        # as graphics items — see drop_target_at / set_drop_hint
        self._drop_hint_conn: Optional[ConnectionItem] = None
        # where a collapsed frame under the pointer would reopen to, drawn
        # in the foreground — see set_expand_preview
        self._expand_preview: Optional[QRectF] = None
        self._expand_preview_color = None
        self._drop_hint_node: Optional[NodeItem] = None

        events = graph.events
        events.node_added.connect(self._on_node_added)
        events.node_removed.connect(self._on_node_removed)
        events.connected.connect(self._on_connected)
        events.disconnected.connect(self._on_disconnected)
        events.node_moved.connect(self._on_node_moved)
        events.code_changed.connect(self._on_code_changed)
        events.param_changed.connect(self._on_param_changed)
        events.status_changed.connect(self._on_status_changed)
        events.progress_changed.connect(self._on_progress_changed)
        events.dirty_changed.connect(self._on_dirty_changed)
        events.label_changed.connect(self._on_label_changed)
        events.description_changed.connect(self._on_description_changed)
        events.active_changed.connect(self._on_active_changed)
        events.proposed_changed.connect(self._on_proposed_changed)
        events.locked_changed.connect(self._on_locked_changed)
        events.frozen_changed.connect(self._on_frozen_changed)
        events.manual_changed.connect(self._on_manual_changed)
        events.bypassed_changed.connect(self._on_bypassed_changed)
        events.drop_output_changed.connect(self._on_drop_output_changed)
        events.released_changed.connect(self._on_drop_output_changed)
        events.lost_changed.connect(self._on_lost_changed)
        events.preview_enabled_changed.connect(self._on_preview_enabled_changed)
        events.port_labels_changed.connect(self._on_port_labels_changed)
        events.flow_pins_changed.connect(self._on_flow_pins_changed)
        events.ports_collapsed_changed.connect(
            self._on_ports_collapsed_changed)
        events.color_changed.connect(self._on_color_changed)
        events.mark_changed.connect(self._on_mark_changed)
        events.compact_view_changed.connect(self._on_compact_view_changed)
        events.links_changed.connect(self._refresh_link_cards)
        events.links_changed.connect(self._refresh_port_connections)
        events.links_changed.connect(self._refresh_link_lines)
        events.temp_edit_changed.connect(self._on_temp_edit_changed)
        events.item_canvas_changed.connect(self._on_item_canvas_changed)
        events.frame_added.connect(self._on_frame_added)
        events.frame_removed.connect(self._on_frame_removed)
        events.frame_changed.connect(self._on_frame_changed)
        events.shape_added.connect(self._on_shape_added)
        events.shape_removed.connect(self._on_shape_removed)
        events.shape_changed.connect(self._on_shape_changed)
        events.restacked.connect(self._on_restacked)

        # mirror pre-existing graph content (e.g. a loaded project)
        for node in graph.nodes.values():
            self._on_node_added(node)
        for conn in graph.connections.values():
            self._on_connected(conn)
        for frame in graph.frames.values():
            self._on_frame_added(frame)
        for shape in graph.shapes.values():
            self._on_shape_added(shape)
        self._refresh_link_cards()
        self._refresh_link_lines()
        # frames were mirrored above, before any link line existed — fold
        # again now that they do, so a collapsed frame built straight over an
        # existing graph gets its link pins too
        self._refresh_collapsed_frames()
        # Goto/From pairs have no wire to trace, so selecting one end glows
        # the other -- the only on-canvas evidence that a link exists, short
        # of asking for the line itself (see _refresh_link_lines)
        self.selectionChanged.connect(self._highlight_link_partners)
        # the selected nodes whose wires come forward (connection_item.
        # wire_focus); one set, read by each wire as it paints
        self.focus_nodes: frozenset = frozenset()
        self.selectionChanged.connect(self._focus_wires)

    # ------------------------------------------------------- event mirrors

    # -------------------------------------------------------- canvases (G12)

    def on_canvas(self, obj) -> bool:
        """Whether a node, frame or shape belongs to the canvas being shown."""
        return obj is not None and getattr(obj, "canvas", "") == self.canvas_id

    def set_canvas(self, canvas_id: str) -> None:
        """Show one canvas: "" the model canvas, else a canvas tab's page id.

        What the others hold stays in the scene and in the flow — it runs,
        it answers a Goto, a report still embeds it — it is just not drawn
        here, and so cannot be clicked, banded, or taken in by a frame.
        """
        canvas_id = canvas_id or ""
        if canvas_id == self.canvas_id:
            return
        self.canvas_id = canvas_id
        self._canvas_split = True
        self._refresh_collapsed_frames()
        self.refresh_frame_holds()
        self._queue_rect_fit()
        # cards on the canvas now shown may have been skipped while hidden
        self.resume_deferred()
        # no graph event says "other items are drawn now": tell the maps
        for view in self.views():
            minimap = getattr(view, "minimap", None)
            if minimap is not None:
                minimap.mark_stale()

    def place_here(self, *objects):
        """Stamp new nodes, frames or shapes onto the canvas being shown, so
        whatever is added lands on the tab it was added from."""
        for obj in objects:
            obj.canvas = self.canvas_id
        if self.canvas_id:
            self._canvas_split = True
        return objects[0] if len(objects) == 1 else objects

    def _note_canvas(self, obj) -> None:
        """A loaded or pasted item from another canvas: from here on the
        scene has more than one to tell apart."""
        if getattr(obj, "canvas", ""):
            self._canvas_split = True

    def _on_item_canvas_changed(self, kind: str, item_id: str) -> None:
        """An item moved to another canvas: what this tab draws has changed,
        and so has what the frames on it hold."""
        self._canvas_split = True
        self._refresh_collapsed_frames()
        self.refresh_frame_holds()
        self._queue_rect_fit()

    def _on_node_added(self, node: NodeInstance) -> None:
        self._note_canvas(node)
        item = NodeItem(node)
        item.set_lod(self._flat_state())
        item.apply_compact(compact_on(node, self))
        item.apply_stacking()
        self.addItem(item)
        self.node_items[node.id] = item
        # After addItem, not before: whether the flow pins show is a question
        # about the *canvas*, and an item still outside the scene has no way
        # to ask it — it would answer "hidden" and stay that way.
        item._apply_port_visibility()
        item.refresh_link_card()  # its text needs the scene's graph to resolve
        if node.id in self.stopped_above:
            item.refresh_reason()
        # undoing a delete puts a collapsed frame's contents back; they have
        # to go straight back under the lid rather than appear on top of it
        self._refresh_collapsed_frames()
        # a node created inside a held frame is held from the start
        self.refresh_frame_holds()

    def _on_restacked(self, kind: str, page_id) -> None:
        """One kind's stacking order changed. Every item of that kind re-reads
        its own z rather than the event naming the movers: a restack
        renumbers the whole kind, so a partial update would leave stale
        z-values behind on the items that merely shifted along."""
        items = (self.node_items if kind == "node"
                 else self.frame_items if kind == "frame"
                 else self.shape_items if kind == "shape" else {})
        for item in items.values():
            item.apply_stacking()

    def _on_node_removed(self, node_id: str) -> None:
        item = self.node_items.pop(node_id, None)
        if item is not None:
            self._end_what_holds(item)
            # before removeItem: a QMovie still delivering frames into a
            # deleted item is a crash, not a leak
            item.teardown()
            self.removeItem(item)
            # Destroyed by the event loop, on the main thread, with all that
            # is on it, as a dashboard tile is. Python can't be left to do
            # it. PySide loses track of who frees a pin once the pin has been
            # asked for its scene, and it was freed twice. The collector may
            # run on the thread of a running step, where deleting a widget
            # crashes. And a card whose widgets know it was never freed.
            self.destroy(item)
        self._refresh_collapsed_frames()

    def _end_what_holds(self, item: NodeItem) -> None:
        """This step is about to go, by an undo in the middle of a drag, say:
        nothing under way may reach for it afterwards."""
        if self._pending is not None \
                and self._pending.fixed_port.node_id == item.node.id:
            self.cancel_wire_drag()
        if self._tinted_port is not None \
                and self._tinted_port.node_item is item:
            self._tint(None, None)
        if self._drop_hint_node is item:
            self.clear_drop_hint()
        if self._group_drags:       # what a dragged frame takes along
            for carried in (*self._group_riders.values(),
                            *(f._grabbed for f in self.frame_items.values())):
                carried[:] = [pair for pair in carried if pair[0] is not item]

    def _on_connected(self, conn: Connection) -> None:
        src = self.node_items[conn.src_node].port_item(conn.src_port, "output")
        dst = self.node_items[conn.dst_node].port_item(conn.dst_port, "input")
        item = ConnectionItem(conn, src, dst)
        self.addItem(item)
        self.connection_items[conn.id] = item
        dst.refresh_connected()  # input pin becomes filled
        self._refresh_hidden_connectors(conn)
        if item.is_order:
            # both ends: an order edge is what keeps an otherwise hidden flow
            # pin on screen, at the source as much as the destination
            self._refresh_order_pins(conn)
        dst_node_item = self.node_items.get(conn.dst_node)
        if dst_node_item is not None and dst_node_item.table:
            dst_node_item.refresh_table_link()
        # a wire made through a collapsed frame's pin needs a pin of its own
        self._refresh_collapsed_frames()

    def _on_disconnected(self, conn: Connection) -> None:
        item = self.connection_items.pop(conn.id, None)
        if item is not None:
            self.removeItem(item)
        if is_flow(conn.dst_port):
            self._refresh_order_pins(conn)   # they may go back into hiding
        dst_item = self.node_items.get(conn.dst_node)
        if dst_item is not None:
            port = dst_item.port_item(conn.dst_port, "input")
            if port is not None:
                # not necessarily hollow now: a Goto/From link can still be
                # feeding this port after the drawn wire goes
                port.refresh_connected()
            if dst_item.table:
                dst_item.refresh_table_link()
        # after the pin above has re-read itself: that is what it hides by
        self._refresh_hidden_connectors(conn)
        self._refresh_collapsed_frames()   # the orphaned pin must go

    def _on_node_moved(self, node_id: str, pos: tuple[float, float]) -> None:
        item = self.node_items.get(node_id)
        if item is not None and (item.pos().x(), item.pos().y()) != pos:
            item.setPos(*pos)
        # it may have just been dragged into — or out of — a frame that is
        # disabled or held back, which is the whole point of the flag living
        # on the frame rather than on the nodes
        self.refresh_frame_holds()

    def _on_code_changed(self, node_id: str) -> None:
        item = self.node_items.get(node_id)
        if item is None:
            return
        item.rebuild_ports()
        # reattach surviving wires to the freshly built port items — through
        # reattach(), so the drawn anchors follow when they were the real
        # pins and not a collapsed frame's stand-in
        for ci in self.connection_items.values():
            if ci.conn.src_node == node_id:
                src = item.port_item(ci.conn.src_port, "output")
            else:
                src = None
            if ci.conn.dst_node == node_id:
                dst = item.port_item(ci.conn.dst_port, "input")
            else:
                dst = None
            if src is not None or dst is not None:
                ci.reattach(
                    src if src is not None else ci.src_port,
                    dst if dst is not None else ci.dst_port)
        # a frame pin caches the spec it was built from, which has just been
        # replaced — drop them so the rebuild makes fresh ones rather than
        # leaving one pointing at a port that no longer exists
        self._drop_frame_pins_for(node_id)
        self._refresh_collapsed_frames()

    def _on_param_changed(self, node_id: str, name: str, value) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.on_params_changed(name)
        if item is not None and item.link_card:
            # a Goto's name is shown on every From reading it, not just here
            self._refresh_link_cards()
            # and the card just changed width, which is where a drawn line
            # starts — so this is also how the show_lines toggle takes effect
            self._refresh_link_lines()

    def _refresh_link_cards(self) -> None:
        for item in self.node_items.values():
            item.refresh_link_card()

    def _refresh_link_lines(self) -> None:
        """Draw the links whose ends asked for it, and only those.

        Rebuilt against the whole link set rather than patched, for the same
        reason the links themselves are (see core.links): a link is derived
        state, and there is no event that means "this one link changed" —
        adding a node, deleting one, repointing a From or ticking the toggle
        all arrive as different events with the same answer. The set is tiny
        (links a user has opted into drawing), so recomputing it is cheaper
        than being clever about it.
        """
        from flograph.core.links import link_label
        from .link_line import LinkLineItem, wants_lines
        wanted: dict[str, tuple] = {}
        for link_id, link in self.graph.links.items():
            src = self.node_items.get(link.src_node)
            dst = self.node_items.get(link.dst_node)
            if src is None or dst is None:
                continue
            # either end may ask: a From draws its own line back without
            # lighting up every other From reading the same Goto
            if wants_lines(src.node) or wants_lines(dst.node):
                wanted[link_id] = (src, dst)
        for link_id in list(self.link_line_items):
            item = self.link_line_items[link_id]
            if link_id not in wanted or wanted[link_id] != (item.src_item,
                                                            item.dst_item):
                self.removeItem(self.link_line_items.pop(link_id))
        for link_id, (src, dst) in wanted.items():
            existing = self.link_line_items.get(link_id)
            if existing is None:
                existing = LinkLineItem(link_id, src, dst,
                                        link_label(src.node))
                self.addItem(existing)
                self.link_line_items[link_id] = existing
            else:
                existing.setToolTip(f"Link: {link_label(src.node)}")
            existing.update_path()
        # a line that crosses a collapsed boundary terminates on a pin, and
        # the lines only exist as of this method, so re-derive after them
        self._refresh_collapsed_frames()

    # ------------------------------------------------------ collapsed frames

    def enclosing_frames(self, frame_id: str) -> set:
        """The visible frames this one sits inside.

        Containment by geometry, the same rule that decides what a frame
        carries when you drag it — so what the canvas shows you is what this
        agrees with, and a frame you have merely parked on top of another is
        not mistaken for one nested in it.
        """
        item = self.frame_items.get(frame_id)
        if item is None:
            return set()
        rect = item.scene_rect()
        return {other_id for other_id, other in self.frame_items.items()
                if other is not item and other.isVisible()
                and other.scene_rect().contains(rect)}

    def _free_to_hold(self, frame_id: str) -> tuple:
        """(node_ids, frame_ids) an open frame may hold directly, if they sit
        inside it: whatever no folded frame already stands for.

        The rule this exists to enforce: **a node belongs to one frame
        directly**. If a folded frame wrote it down, it is that frame's, and
        anything else reaches it only by containing that frame.

        Geometric membership has to be blind to visibility — a folded frame's
        own contents are hidden and must still travel with it — but blind
        also means a frame drawn anywhere near where those hidden nodes were
        left standing will happily claim them as well. Two frames then both
        record the same node, whichever one you open shows it while the other
        still believes it is holding it, and which of them owns it is decided
        by dictionary order. That is the "losing nodes" of nested frames.

        A frame folded away inside another is the other way round. Its own
        nodes are the ones the outer frame wrote down, so it may hold what
        was folded away with it, and nothing that has been put since where
        it used to stand. It is still asked, for the run flags it carries.
        """
        # a model canvas folds nothing: what it holds is on its own canvas
        folded = [frame for frame in self.graph.frames.values()
                  if frame.collapsed and not frame.own_canvas]
        around: set = set()
        stack = [frame_id]
        while stack:
            inner = stack.pop()
            for frame in folded:
                if inner in frame.member_frames and frame.id not in around:
                    around.add(frame.id)
                    stack.append(frame.id)
        # an outer frame writes down what its inner ones hold as well, so the
        # one with the fewest frames in it is the one directly around this
        lid = min((frame for frame in folded if frame_id in frame.member_frames),
                  key=lambda frame: len(frame.member_frames), default=None)
        nodes = set(self.node_items if lid is None else lid.members)
        frames = set(self.frame_items if lid is None else lid.member_frames)
        for frame in folded:
            if frame.id not in around:
                nodes.difference_update(frame.members)
                frames.difference_update(frame.member_frames)
        return (nodes, frames)

    def _frame_members(self, item) -> list:
        """Who a frame holds directly: what it wrote down if folded, whatever
        sits inside it if not. Not transitive — see frame_contents."""
        if item.is_canvas:
            return []       # its steps are elsewhere: it is only parked here
        if item.collapsed:
            # a step deleted since is still written down
            return [nid for nid in item.frame.members if nid in self.node_items]
        free, _frames = self._free_to_hold(item.frame.id)
        rect = item.scene_rect()
        # its own canvas only (G12): canvases share one coordinate space, so
        # without this a frame would hold nodes it has never been on a tab
        # with — and "Run frame" would run them
        canvas = getattr(item.frame, "canvas", "")
        return [nid for nid, node_item in self.node_items.items()
                if nid in free
                and getattr(self.graph.nodes.get(nid), "canvas", "") == canvas
                and rect.contains(node_item.sceneBoundingRect().center())]

    def _frame_member_frames(self, item) -> list:
        """The frames a frame holds directly. A frame already folded away
        inside another is that one's to carry, for the same reason."""
        if item.is_canvas:
            return []
        if item.collapsed:
            return list(item.frame.member_frames)
        _nodes, free = self._free_to_hold(item.frame.id)
        rect = item.scene_rect()
        canvas = getattr(item.frame, "canvas", "")     # its own canvas (G12)
        return [fid for fid, other in self.frame_items.items()
                if other is not item and fid in free
                and getattr(other.frame, "canvas", "") == canvas
                and rect.contains(other.scene_rect())]

    def frame_contents(self, item) -> tuple:
        """(node_ids, frame_ids) — everything this frame holds, including
        everything its nested frames hold.

        Transitive, and that is the whole point. Direct membership uses two
        different rules — a node counts by its centre, a frame by its whole
        rectangle — and at the edges they disagree: a frame can sit wholly
        inside this one while a node *it* holds hangs out past the edge. Take
        the frame without its contents and two things break, both reported.
        Dragging the box leaves those nodes behind, so the flow comes back
        scattered relative to its own frame. And a wire reaching one of them
        gets pinned to the nested frame, which is itself hidden — a visible
        wire drawn to a box that is not on the canvas, trailing off across
        the scene to nothing.

        If you carry the frame, you carry what is in it, wherever it reaches.

        That is an answer about the canvas the frame sits on. What a frame
        turned into a model canvas holds is on another one, where moving the
        box must not move it: see frame_reach for that.
        """
        # dict rather than set throughout: the member list is the order the
        # indicators light up in on the folded box, so it has to be stable
        nodes: dict = {nid: None for nid in self._frame_members(item)}
        frames: list = []
        seen: set = {item.frame.id}
        queue: list = list(self._frame_member_frames(item))
        while queue:
            frame_id = queue.pop(0)
            if frame_id in seen or frame_id not in self.frame_items:
                continue        # a frame cannot contain itself, but a stale
            seen.add(frame_id)  # member list could still say so
            frames.append(frame_id)
            nested = self.frame_items[frame_id]
            nodes.update({nid: None for nid in self._frame_members(nested)})
            queue.extend(self._frame_member_frames(nested))
        return (list(nodes), frames)

    def frame_reach(self, item) -> list:
        """The nodes this frame speaks for when it comes to running them.

        What a drag of it carries, except that a model canvas (G13) speaks
        for what is on its own canvas, and not for whatever its box happens
        to be parked over. That goes for a box inside this frame, too.
        """
        nodes: dict = {}
        seen: set = set()
        queue: list = [item]
        while queue:
            current = queue.pop(0)
            if current.frame.id in seen:
                continue
            seen.add(current.frame.id)
            canvas = current.frame.own_canvas
            if canvas:
                nodes.update({nid: None for nid, node in self.graph.nodes.items()
                              if node.canvas == canvas})
                inside = [fid for fid, frame in self.graph.frames.items()
                          if frame.canvas == canvas]
            else:
                held, inside = self.frame_contents(current)
                nodes.update({nid: None for nid in held})
            # an ordinary frame in there has had its say already
            queue.extend(self.frame_items[fid] for fid in inside
                         if fid in self.frame_items
                         and self.graph.frames[fid].own_canvas)
        return list(nodes)

    def frame_direct_members(self, frame_id: str) -> tuple:
        """(node_ids, frame_ids) this frame holds *directly* — one level, not
        transitive. Folded frames report what they wrote down; open ones report
        what sits inside them right now. The Navigator builds its tree from
        this, one frame at a time.
        """
        item = self.frame_items.get(frame_id)
        if item is None:
            return ([], [])
        return (list(self._frame_members(item)),
                list(self._frame_member_frames(item)))

    def canvas_outline(self) -> tuple:
        """(top_node_ids, top_frame_ids, {frame_id: (node_ids, frame_ids)}).

        The whole containment tree in one call: what sits on the bare canvas,
        and the direct membership of every frame. A node or frame that several
        open frames overlap is attributed to the smallest — the same frame the
        eye reads it as being in.
        """
        # the canvas being shown, which is the one the Navigator is a tree of
        direct: dict = {fid: self.frame_direct_members(fid)
                        for fid, item in self.frame_items.items()
                        if self.on_canvas(item.frame)}

        def area(fid: str) -> float:
            item = self.frame_items.get(fid)
            if item is None:
                return float("inf")
            r = item.scene_rect()
            return r.width() * r.height()

        node_owner: dict = {}
        frame_owner: dict = {}
        for fid, (nids, subs) in direct.items():
            for nid in nids:
                cur = node_owner.get(nid)
                if cur is None or area(fid) < area(cur):
                    node_owner[nid] = fid
            for sub in subs:
                cur = frame_owner.get(sub)
                if cur is None or area(fid) < area(cur):
                    frame_owner[sub] = fid

        tree: dict = {}
        for fid, (nids, subs) in direct.items():
            tree[fid] = ([nid for nid in nids if node_owner.get(nid) == fid],
                         [sub for sub in subs if frame_owner.get(sub) == fid])
        top_nodes = [nid for nid in self.node_items if nid not in node_owner
                     and self.on_canvas(self.graph.nodes.get(nid))]
        top_frames = [fid for fid, item in self.frame_items.items()
                      if fid not in frame_owner and self.on_canvas(item.frame)]
        return (top_nodes, top_frames, tree)

    def frames_round(self, kind: str, item_id: str) -> list[Frame]:
        """The frames a node, frame or shape is in, the outermost first.

        What `canvas_outline` says of a whole canvas, for one item: Find
        shows it on each row, and asks only for the rows it draws.
        """
        item = {"node": self.node_items, "frame": self.frame_items,
                "shape": self.shape_items}[kind].get(item_id)
        if item is None:
            return []
        canvas = getattr(self.graph, f"{kind}s")[item_id].canvas
        frames = [frame for frame in self.graph.frames.values()
                  if frame.canvas == canvas and not frame.own_canvas
                  and frame.id in self.frame_items]

        def lid(kind: str, item_id: str) -> Optional[Frame]:
            """The folded frame directly round something. One further out has
            written it down as well, but holds more frames."""
            held = "members" if kind == "node" else "member_frames"
            return min((frame for frame in frames if frame.collapsed
                        and item_id in getattr(frame, held)),
                       key=lambda frame: len(frame.member_frames),
                       default=None)

        around: list[Frame] = []
        while True:
            folded = lid(kind, item_id)
            spot = (item.scene_rect() if kind == "frame"
                    else item.sceneBoundingRect().center())
            sized = []
            for frame in frames:
                rect = self.frame_items[frame.id].scene_rect()
                if (not frame.collapsed and frame.id != item_id
                        and rect.contains(spot)
                        and lid("frame", frame.id) is folded):
                    sized.append((rect.width() * rect.height(), frame))
            sized.sort(key=lambda pair: pair[0])
            around += [frame for _, frame in sized]
            if folded is None or any(folded is frame for frame in around):
                return around[::-1]
            around.append(folded)
            kind, item_id = "frame", folded.id
            item = self.frame_items[item_id]

    def flagged_frame_members(self) -> dict:
        """`{frame_id: node_ids}` for the frames carrying a run flag.

        What the engine asks for when it builds a plan (see
        ExecutionEngine.frame_membership). Only flagged frames are walked:
        on a canvas where nobody has disabled or held anything — which is
        most of them — this is a scan of two booleans per frame and no
        containment work at all.
        """
        out: dict = {}
        for frame_id, frame in self.graph.frames.items():
            if frame.active and not frame.manual:
                continue
            item = self.frame_items.get(frame_id)
            if item is None:        # mirrored before the canvas caught up
                ids = list(frame.members)
            else:
                ids = self.frame_reach(item)
            out[frame_id] = [nid for nid in ids if nid in self.graph.nodes]
        return out

    def refresh_frame_holds(self) -> None:
        """Show which nodes the frames' flags currently reach — the play
        triangle on a held node, the fade on a disabled one.

        Display only. The run itself resolves this again at the moment a
        plan is built, so a badge that has not caught up yet is a cosmetic
        lag rather than a node that runs when it should not.
        """
        if self._sweeps_held:
            return
        held: set = set()
        off: set = set()
        for frame_id, node_ids in self.flagged_frame_members().items():
            frame = self.graph.frames[frame_id]
            if frame.manual:
                held.update(node_ids)
            if not frame.active:
                off.update(node_ids)
        for node_id, item in self.node_items.items():
            item.set_frame_flags(node_id in held, node_id in off)

    def grow_enclosing(self, frame_id: str, region: QRectF) -> dict:
        """`frame_rects` letting the frames around this one hold it.

        A frame reopening inside another can easily come back bigger than
        the room it is in. The parent is not in the way — it *is* the way —
        so it stretches to fit rather than being shoved aside, which is what
        makes an expand-in-place read as opening out rather than bursting.

        Only ever outwards, and only as far as it must. The region shares
        its top-left corner with the folded square, which is already inside
        the parent, so the union can only add width on the right and height
        at the bottom.

        This is now the whole of what reopening a frame does to anything
        but itself. It used to shove every neighbour at or beyond it to the
        right and write down how far, so that folding again could take the
        displacement back off — see the 0.1.15 changelog for why that went.
        A parent stretched to hold a child stays stretched when the child
        folds again: the stretch is one `UpdateFrameCommand` in the expand's
        own macro, so Ctrl+Z takes it back, and a frame's size is something
        you can see and drag. A position silently changing under you is not.
        """
        frame_rects: dict = {}
        for other_id in self.enclosing_frames(frame_id):
            x, y, w, h = self.graph.frames[other_id].rect
            rect = QRectF(x, y, w, h)
            grown = QRectF(rect).united(region)
            if grown != rect:
                grown = grown.adjusted(0, 0, _ENCLOSE_PAD, _ENCLOSE_PAD)
            if (grown.width(), grown.height()) == (w, h):
                continue
            frame_rects[other_id] = (x, y, grown.width(), grown.height())
        return frame_rects

    def placement_plan(self, placements: dict) -> tuple:
        """(moves, frame_rects) for putting these items at these positions.

        Keyed by the item, which may be a node or a frame. A frame takes what
        it holds along with it, exactly as dragging it does — moving a frame
        off its own contents is never what anyone meant, and for a collapsed
        one it would strand nodes nobody can see.

        A node that is both selected in its own right and inside a selected
        frame is placed where it was asked to go, not where its frame would
        have carried it. The explicit instruction wins.
        """
        moves: dict = {}
        frame_rects: dict = {}
        carried_nodes: dict = {}
        carried_frames: dict = {}
        for item, (x, y) in placements.items():
            old = (item.pos().x(), item.pos().y())
            if (x, y) == old:
                continue
            frame = getattr(item, "frame", None)
            if frame is None:
                moves[item.node.id] = (old, (x, y))
                continue
            frame_rects[frame.id] = (x, y, *item.display_size())
            dx, dy = x - old[0], y - old[1]
            nodes, frames = item.carried_items()
            for node_item, _offset in nodes:
                node = self.graph.nodes.get(node_item.node.id)
                if node is not None:
                    carried_nodes[node.id] = (node.pos, (node.pos[0] + dx,
                                                         node.pos[1] + dy))
            for other, _offset in frames:
                rect = self.graph.frames[other.frame.id].rect
                carried_frames[other.frame.id] = (rect[0] + dx, rect[1] + dy,
                                                  rect[2], rect[3])
        # folded in afterwards, never during: an item placed explicitly must
        # win over one merely carried, whichever order they came in
        for node_id, move in carried_nodes.items():
            moves.setdefault(node_id, move)
        for frame_id, rect in carried_frames.items():
            frame_rects.setdefault(frame_id, rect)
        return (moves, frame_rects)

    def apply_placement(self, moves: dict, frame_rects: dict) -> None:
        """Push a planned set of positions onto the stack, inside whatever
        macro the caller has open."""
        if moves:
            self.push_move_command(moves)
        for other_id, rect in frame_rects.items():
            self.undo_stack.push(UpdateFrameCommand(
                self.graph, other_id, rect=rect))

    def _buried_frames(self) -> set:
        """Collapsed frames that are themselves folded away inside another."""
        return {fid for ids in self._hidden_frames.values() for fid in ids}

    def _burier_of(self) -> dict:
        """frame_id -> the collapsed frame that has folded it away."""
        return {fid: owner for owner, ids in self._hidden_frames.items()
                for fid in ids}

    def _owner_of(self, node_id: str) -> Optional[str]:
        """The collapsed frame that stands in for this node on the canvas.

        The **outermost** one, found by climbing: whichever frame claims the
        node, then whatever has folded *that* away, until we reach one nobody
        has buried. That frame is the box actually on screen, and it is the
        only correct place to pin the node's wires — pinning them to a buried
        frame draws them to something invisible, which is a wire trailing off
        across the canvas to nowhere.

        Climbing rather than "the first unburied frame that claims it",
        because the two membership rules disagree at the edges (see
        frame_contents) and an outer frame's own list can miss a node that a
        frame it carries holds. Following the chain gets the right answer
        even then, and also for projects saved before this was fixed.

        Before that it returned whichever frame came first in the dictionary,
        which made it a coin toss decided by the order the frames happened to
        be created in — the same nesting drew correctly or not at all
        depending on which frame you had drawn first.
        """
        burier = self._burier_of()
        for frame_id, members in self._hidden.items():
            if node_id not in members:
                continue
            seen = {frame_id}
            while frame_id in burier:
                frame_id = burier[frame_id]
                if frame_id in seen:
                    break       # a cycle in stale membership; stop climbing
                seen.add(frame_id)
            return frame_id
        return None

    def box_over(self, kind: str, item_id: str) -> Optional[str]:
        """The folded frame on the canvas that a node or a frame is folded
        away in, None for one that isn't."""
        if kind != "frame":
            return self._owner_of(item_id)
        burier, seen = self._burier_of(), {item_id}
        while item_id in burier and burier[item_id] not in seen:
            item_id = burier[item_id]
            seen.add(item_id)
        return item_id if len(seen) > 1 else None

    def unfold_to(self, kind: str, item_id: str) -> list[str]:
        """Unfold the frames a node or a frame is folded away in, the
        outermost first, as one undo step. Returns their titles."""
        opened: dict[str, str] = {}
        try:
            while True:
                frame_id = self.box_over(kind, item_id)
                if (frame_id is None or frame_id in opened
                        or self.frame_items[frame_id].is_canvas):
                    return list(opened.values())
                if not opened:
                    self.undo_stack.beginMacro("expand frame")
                opened[frame_id] = self.graph.frames[frame_id].title
                self.frame_items[frame_id].toggle_collapsed()
        finally:
            if opened:
                self.undo_stack.endMacro()

    def wire_anchor(self, conn, side: str):
        """The item a wire's `side` end should be drawn from.

        The frame pin standing in for it when that end is folded away,
        otherwise the port's own pin. One rule, so every path that draws or
        drags a wire agrees on where its ends are — including the drag
        preview, which would otherwise spring from a hidden pin's stale
        position.
        """
        pin = self._frame_pins.get((conn.id, side))
        if pin is not None:
            return pin
        node_id, port = ((conn.src_node, conn.src_port) if side == "src"
                         else (conn.dst_node, conn.dst_port))
        item = self.node_items.get(node_id)
        if item is None:
            return None
        table = item.output_ports if side == "src" else item.input_ports
        return table.get(port)

    def hold_sweeps(self, held: bool) -> None:
        """Put off the two walks over the whole flow that nearly every change
        asks for, or let go and do each once. A paste of 300 nodes, or a
        load, would otherwise do them for every node and every wire."""
        self._sweeps_held = held
        if not held:
            self._refresh_collapsed_frames()
            self.refresh_frame_holds()

    @contextmanager
    def one_sweep(self):
        """Within a macro: one sweep for all that is pushed inside, and one
        when that is undone or redone. Nothing in there may ask what shows;
        a tab that comes or goes does, so it stays outside."""
        self.undo_stack.push(HoldSweepsCommand(self, first=True))
        try:
            yield
        finally:
            self.undo_stack.push(HoldSweepsCommand(self, first=False))

    def _refresh_collapsed_frames(self) -> None:
        """Re-derive everything collapse implies, from scratch.

        Rebuilt whole against current state rather than patched, for the same
        reason the link lines are (see _refresh_link_lines): folding, adding
        a wire through a pin, deleting a node inside and undoing any of it
        all arrive as different events with the same answer. Patching would
        mean each of those carrying its own correction, and the one a
        collapse-time snapshot cannot know about — a wire made *through* a
        pin, after the fold — is exactly the one that would leak.
        """
        if self._sweeps_held:
            return
        collapsed = [f for f in self.graph.frames.values() if f.collapsed]
        if (not collapsed and not self._hidden and not self._frame_pins
                and not self._canvas_split):
            return      # the overwhelmingly common canvas: nothing to do

        # 1. membership — read straight off the model, never recomputed here.
        #    The frame wrote down what it owned when it folded, so this is a
        #    pure function of the graph: undo restores exactly the membership
        #    it took away, and a folded frame parked over other nodes cannot
        #    quietly adopt them.
        self._hidden = {
            frame.id: [nid for nid in frame.members if nid in self.node_items]
            for frame in collapsed}
        self._hidden_frames = {
            frame.id: [fid for fid in frame.member_frames
                       if fid in self.frame_items]
            for frame in collapsed}

        hidden_nodes = {nid for ids in self._hidden.values() for nid in ids}
        hidden_frames = {fid for ids in self._hidden_frames.values()
                         for fid in ids}

        # 2. visibility: folded away inside a collapsed frame, or on a canvas
        #    this tab is not showing (G12) — an item belongs to one canvas,
        #    and only that canvas draws it.
        for node_id, item in self.node_items.items():
            item.setVisible(node_id not in hidden_nodes
                            and self.on_canvas(self.graph.nodes.get(node_id)))
        for frame_id, item in self.frame_items.items():
            item.setVisible(frame_id not in hidden_frames
                            and self.on_canvas(self.graph.frames.get(frame_id)))
            item.set_members(self._hidden.get(frame_id, [])
                             if item.collapsed else [])
        for shape_id, item in self.shape_items.items():
            shape = self.graph.shapes.get(shape_id)
            item.setVisible(shape is not None and not shape.hidden
                            and self.on_canvas(shape))

        # 3. the pins, reconciled by (conn_id, side) so a pin that survives a
        #    rebuild keeps its hover state and stays valid mid-drag.
        wanted: dict[tuple, tuple] = {}
        boxes = self._canvas_boxes()

        def stands_in_for(node_id: str) -> Optional[str]:
            """The box on this canvas that a node's wire should end on: the
            collapsed frame that folded it away, or the frame turned into a
            model canvas whose canvas it lives on (G13)."""
            owner = self._owner_of(node_id)
            if owner is not None:
                return owner
            node = self.graph.nodes.get(node_id)
            return (boxes.get(getattr(node, "canvas", ""))
                    if node is not None else None)

        for conn in self.graph.connections.values():
            src_owner = stands_in_for(conn.src_node)
            dst_owner = stands_in_for(conn.dst_node)
            if src_owner is not None and src_owner == dst_owner:
                continue            # wholly inside one frame: an internal wire
            if src_owner is not None:
                wanted[(conn.id, "src")] = (src_owner, conn, "src", False)
            if dst_owner is not None:
                wanted[(conn.id, "dst")] = (dst_owner, conn, "dst", False)
        wanted.update(self._wanted_link_pins())

        # A declared port with no wire yet still gets a pin (G13). Declaring
        # an interface is how you wire *into* a box before its inside is
        # connected to anything, so the pin has to exist before the wire
        # does — a pin that only appears once a wire has found it is no use
        # to the hand holding the wire.
        covered = set()
        for owner, conn, side, _link in wanted.values():
            node_id = conn.src_node if side == "src" else conn.dst_node
            port = conn.src_port if side == "src" else conn.dst_port
            covered.add((owner, node_id, port))
        for frame_id in boxes.values():
            frame = self.graph.frames.get(frame_id)
            for declared in getattr(frame, "ports", ()) or ():
                if (frame_id, declared.node_id, declared.port) in covered:
                    continue    # a wire already stands for this one
                wanted[("declared", frame_id, declared.name)] = (
                    frame_id, declared,
                    "dst" if declared.side == "input" else "src", False)

        self._drop_frame_pins(
            key for key, pin in self._frame_pins.items()
            if key not in wanted
            or wanted[key][0] != pin.frame_item.frame.id
            # its name was given, changed or taken away since
            or pin.declared != self.declared_port(
                wanted[key][0], pin.node_id, pin.spec.name))
        for key, (frame_id, conn, side, is_link) in wanted.items():
            if key in self._frame_pins:
                continue
            pin = self._build_frame_pin(frame_id, conn, side, is_link)
            if pin is not None:
                self._frame_pins[key] = pin

        # 4. lay the surviving pins out, and point the wires at them.
        self._refresh_edge_markers()
        self._layout_frame_pins()
        self._reanchor_wires(hidden_nodes)
        for pin in self._frame_pins.values():
            pin.refresh_connected()

    def _refresh_edge_markers(self) -> None:
        """Draw the box's declared ports on the canvas they lead into (G13).

        Inside a box's canvas the wires that leave it stop at a port with
        nothing beyond, and nothing says which of them is the block's
        "sales" input. A pill beside each declared port says it, on the side
        the data travels.
        """
        from .canvas_edge import GAP, CanvasEdgeMarker
        owner = next((frame for frame in self.graph.frames.values()
                      if frame.own_canvas and frame.own_canvas
                      == self.canvas_id), None)
        wanted = {}
        if owner is not None:
            for port in owner.ports or ():
                node_item = self.node_items.get(port.node_id)
                if node_item is None or not node_item.isVisible():
                    continue
                pin = node_item.port_item(
                    port.port, "input" if port.side == "input" else "output")
                if pin is None:
                    continue
                wanted[(owner.id, port.name)] = (port, pin)

        for key in [k for k in self._edge_markers if k not in wanted]:
            marker = self._edge_markers.pop(key)
            if marker.scene() is self:
                self.removeItem(marker)
        for key, (port, pin) in wanted.items():
            marker = self._edge_markers.get(key)
            if marker is None or marker.side != port.side:
                if marker is not None and marker.scene() is self:
                    self.removeItem(marker)
                marker = CanvasEdgeMarker(port.name, port.side,
                                          getattr(owner, "color", ""))
                self.addItem(marker)
                self._edge_markers[key] = marker
            at = pin.scenePos()
            offset = -GAP if port.side == "input" else GAP
            marker.setPos(at.x() + offset, at.y())

    def _canvas_boxes(self) -> dict:
        """`{canvas id: frame id}` for the frames on the canvas being shown
        that have become model canvases (G13).

        A wire reaching a node on one of those canvases is drawn to the box
        standing for it, exactly as a wire into a collapsed frame is drawn
        to that frame — same pins, same wiring, different reason for the
        node not being here.
        """
        return {frame.own_canvas: frame.id
                for frame in self.graph.frames.values()
                if frame.own_canvas and self.on_canvas(frame)}

    def declared_port(self, frame_id: str, node_id: str, port: str) -> str:
        """The name a box gives one of its inner ports, or "" if it has not
        declared this one — an undeclared crossing still gets a pin, named
        after the node it reaches, rather than a wire drawn to nothing."""
        frame = self.graph.frames.get(frame_id)
        for declared in getattr(frame, "ports", ()) or ():
            if declared.node_id == node_id and declared.port == port:
                return declared.name
        return ""

    def _drop_frame_pins(self, keys) -> None:
        """Take these pins off the box and out of the scene.

        The scene check is not defensive padding: a pin is a *child* of its
        frame, so removing the frame takes the pin out of the scene with it,
        and a second removeItem on the detached item is a dangling pointer
        that segfaults later. Every pin teardown goes through here.
        """
        for key in list(keys):
            pin = self._frame_pins.pop(key, None)
            if pin is None:
                continue
            if pin.scene() is self:
                pin.setParentItem(None)
                self.removeItem(pin)

    def _drop_frame_pins_for(self, node_id: str) -> None:
        self._drop_frame_pins([key for key, pin in self._frame_pins.items()
                               if pin.node_id == node_id])

    def _wanted_link_pins(self) -> dict:
        """Crossing Goto/From links that are already being drawn.

        A named link the user has not asked to see has no line on the canvas,
        so giving it a pin would invent a connection where the whole point of
        the link was to not draw one. Only the opted-in ones cross visibly.
        """
        from .link_line import wants_lines
        wanted: dict[tuple, tuple] = {}
        for link_id, link in self.graph.links.items():
            if link_id not in self.link_line_items:
                continue
            src = self.node_items.get(link.src_node)
            dst = self.node_items.get(link.dst_node)
            if src is None or dst is None:
                continue
            if not (wants_lines(src.node) or wants_lines(dst.node)):
                continue
            src_owner = self._owner_of(link.src_node)
            dst_owner = self._owner_of(link.dst_node)
            if src_owner is not None and src_owner == dst_owner:
                continue
            if src_owner is not None:
                wanted[(link_id, "src")] = (src_owner, link, "src", True)
            if dst_owner is not None:
                wanted[(link_id, "dst")] = (dst_owner, link, "dst", True)
        return wanted

    def _build_frame_pin(self, frame_id: str, conn, side: str, is_link: bool):
        from .frame_port import FramePortItem
        frame_item = self.frame_items.get(frame_id)
        if frame_item is None:
            return None
        from flograph.core import FramePort
        if isinstance(conn, FramePort):
            # a declared port standing on its own, with no wire yet (G13)
            node_id, port_name, conn_id = conn.node_id, conn.port, ""
            declared_name = conn.name
        else:
            node_id = conn.src_node if side == "src" else conn.dst_node
            port_name = conn.src_port if side == "src" else conn.dst_port
            conn_id = getattr(conn, "id", "")
            declared_name = self.declared_port(frame_id, node_id, port_name)
        node = self.graph.nodes.get(node_id)
        item = self.node_items.get(node_id)
        if node is None or item is None:
            return None
        port = item.port_item(port_name,
                              "output" if side == "src" else "input")
        if port is None:
            return None
        pin = FramePortItem(frame_item, node, port.spec, conn_id, side,
                            link=is_link, declared=declared_name)
        return pin

    def _layout_frame_pins(self) -> None:
        """Group the pins by their frame and stack them down its edges.

        Ordered by the wire's hidden end — the node's position, then the port
        — so the pins mirror how the flow was laid out inside, and stay put
        across rebuilds instead of shuffling whenever a wire is added.
        """
        by_frame: dict[str, list] = {}
        for pin in self._frame_pins.values():
            by_frame.setdefault(pin.frame_item.frame.id, []).append(pin)
        for frame_id, item in self.frame_items.items():
            pins = by_frame.get(frame_id, [])
            # A box's declared ports (G13) stack in the order they were
            # declared — that order is a decision someone made about the
            # block's interface, where a wire's position inside is not.
            declared_order = {
                port.name: index for index, port
                in enumerate(getattr(self.graph.frames.get(frame_id),
                                     "ports", ()) or ())}

            def order(pin, _declared=declared_order):
                index = _declared.get(pin.declared) if pin.declared else None
                if index is not None:
                    return (0, index, 0.0, "", "")
                node_item = self.node_items.get(pin.node_id)
                pos = node_item.pos() if node_item is not None else None
                return (1, 0, pos.y() if pos else 0.0,
                        f"{pos.x() if pos else 0.0:012.2f}",
                        f"{pin.spec.name}{pin.conn_id}")

            inputs = sorted((p for p in pins if p.side == "dst"), key=order)
            outputs = sorted((p for p in pins if p.side == "src"), key=order)
            item.layout_pins(inputs, outputs)

    def _reanchor_wires(self, hidden_nodes: set) -> None:
        """Point every wire and link line at wherever its ends now live, and
        hide the ones with neither end to draw from: both folded inside a
        collapsed frame, or an end on a canvas this tab is not showing
        (G12) — a line between two canvases is never drawn."""
        def reachable(node_id: str, pin) -> bool:
            if pin is not None:
                return True     # a frame pin stands in for the folded end
            item = self.node_items.get(node_id)
            return item is not None and item.isVisible()

        for conn_id, ci in self.connection_items.items():
            conn = ci.conn
            src_pin = self._frame_pins.get((conn_id, "src"))
            dst_pin = self._frame_pins.get((conn_id, "dst"))
            ci.setVisible(reachable(conn.src_node, src_pin)
                          and reachable(conn.dst_node, dst_pin))
            ci.set_anchors(src_pin, dst_pin)
        for link_id, line in self.link_line_items.items():
            src_pin = self._frame_pins.get((link_id, "src"))
            dst_pin = self._frame_pins.get((link_id, "dst"))
            link = self.graph.links.get(link_id)
            line.setVisible(link is not None
                            and reachable(link.src_node, src_pin)
                            and reachable(link.dst_node, dst_pin))
            line.set_anchors(src_pin, dst_pin)

    def frame_item_moved(self, frame_id: Optional[str] = None) -> None:
        """A collapsed frame moved, so the wires pinned to it must follow.
        node_item_moved cannot cover this: the wires' other ends are hidden
        nodes that did not themselves move relative to the box.

        `None` means every collapsed frame, for the drags that move several
        at once and cannot say which.

        Also where a group drag's riders follow their frame — see
        begin_group_drag.
        """
        if frame_id in self._group_riders:
            origin = self.frame_items[frame_id].pos()
            for item, offset in self._group_riders[frame_id]:
                item.setPos(origin + offset)
        for pin in self._frame_pins.values():
            if frame_id is not None and pin.frame_item.frame.id != frame_id:
                continue
            ci = self.connection_items.get(pin.conn_id)
            if ci is not None:
                ci.update_path()
            line = self.link_line_items.get(pin.conn_id)
            if line is not None:
                line.update_path()

    def _refresh_port_connections(self) -> None:
        """A derived Goto/From link feeds a port no drawn wire reaches, so
        every input pin is re-read when the link set moves. Rare enough to
        be blunt about — the alternative is working out which Froms changed,
        for an answer that is one dictionary lookup per pin."""
        for item in self.node_items.values():
            item.refresh_port_connections()
        # frame pins are in no node's port dict, so they are not covered by
        # the loop above — an input pin fed only by a link would draw hollow
        for pin in self._frame_pins.values():
            pin.refresh_connected()

    def _focus_wires(self) -> None:
        """Bring the selected nodes' wires forward and let the rest step
        back. Only when the set of selected nodes changes, and then one
        scene-wide repaint rather than a call per wire: the selection
        changes on every click, and the flow's size must not."""
        focus = frozenset(item.node.id for item in self.selected_node_items())
        if focus == self.focus_nodes:
            return
        self.focus_nodes = focus
        if self.connection_items:
            self.update()

    def _highlight_link_partners(self) -> None:
        """Light the cards linked to the selection, and put out the ones
        that no longer are. Only those two sets are touched — the selection
        changes on every click, and a walk of every node here made selecting
        cost the size of the flow."""
        partners: set[str] = set()
        if self.graph.links:
            selected = {item.node.id for item in self.selected_node_items()}
            for link in self.graph.links.values():
                if link.src_node in selected:
                    partners.add(link.dst_node)
                if link.dst_node in selected:
                    partners.add(link.src_node)
        lit = getattr(self, "_link_lit", set())
        for node_id in lit | partners:
            item = self.node_items.get(node_id)
            if item is not None:
                item.set_link_highlight(node_id in partners)
        self._link_lit = partners

    def select_items(self, items) -> None:
        """Select a batch of items and say so once.

        Qt announces `selectionChanged` per item, and each listener (the
        Properties panel, the link glow, the Selection and Navigator docks)
        reads the whole selection when it hears it — so selecting n items
        one at a time cost n times the selection: Ctrl+A on 400 nodes made
        a million calls. Adds to what is already selected; clear first for
        a fresh selection."""
        changed = False
        blocked = self.blockSignals(True)
        try:
            for item in items:
                if item is not None and not item.isSelected():
                    item.setSelected(True)
                    changed = changed or item.isSelected()
        finally:
            self.blockSignals(blocked)
        if changed and not blocked:
            self.selectionChanged.emit()

    def _on_status_changed(self, node_id: str, status: NodeStatus, message: str) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.on_status_changed()  # also refreshes the tooltip
        self._notify_owning_frame(node_id)

    def _notify_owning_frame(self, node_id: str) -> None:
        """A hidden node still shows through its frame's matrix and drives
        that frame's own LED, so the box has to hear about it even though
        the node item itself is invisible."""
        frame_id = self._owner_of(node_id)
        if frame_id is None:
            return
        item = self.frame_items.get(frame_id)
        if item is not None:
            item.refresh_status()

    # ---------------------------------------------- refreshes out of sight

    def defer_refresh(self, item, key: str, refresh) -> bool:
        """Put off a card's refresh while nobody can see the card.

        True means postponed: `refresh` is kept on the item under `key` (a
        later one for the same key replaces it) and `ui.catch_up` runs it
        later — soon after the card comes into or near view, or once
        everything has been quiet for a moment. False means go ahead now.

        Rebuilding a card nobody is looking at is where a busy flow's
        freezes came from: a report card below the fold re-rendered its
        charts after every run, and a table on a canvas behind a dashboard
        page re-evaluated every rule. The value is in the cache either way,
        so the card loses nothing by reading it later.
        """
        if self._catching_up or self.can_see(item):
            item.deferred_refreshes.pop(key, None)
            return False
        item.deferred_refreshes[key] = refresh
        # a run still finishing nodes is not a quiet moment
        catch_up.stirred()
        catch_up.poke()
        return True

    def can_see(self, item) -> bool:
        """Is any of this card on a screen right now?

        A window that isn't showing at all (tests, a window being built)
        counts as seeing everything, which keeps every refresh as eager as
        it always was there. Inside a showing window, the card must be on a
        visible view, inside its viewport, and drawn in detail."""
        if getattr(item, "_flat", False) or not item.isVisible():
            return False
        views = [v for v in self.views() if v.window().isVisible()]
        if not views:
            return True
        rect = item.sceneBoundingRect()
        return any(area.intersects(rect) for area in self._areas_in_sight())

    def _areas_in_sight(self) -> list:
        return [v.mapToScene(v.viewport().rect()).boundingRect()
                for v in self.views()
                if v.window().isVisible() and v.isVisible()]

    def resume_deferred(self) -> None:
        """What is on screen changed: put-off refreshes may be due."""
        catch_up.poke()

    def catch_up_candidate(self):
        """The put-off card most worth rebuilding next (see ui.catch_up):
        in or near view before far away, detail before flattened, nearest
        first; a web card only once it is near, and a slow one only once
        it is on screen. A card hidden in a collapsed frame or on another canvas tab
        waits until it is shown; a canvas nobody is looking at waits too."""
        pending = [item for item in self.node_items.values()
                   if item.deferred_refreshes and item.isVisible()]
        if not pending:
            return None
        areas = self._areas_in_sight()
        if not areas:
            return None
        best = None
        for item in pending:
            rect = item.sceneBoundingRect()
            away = min(catch_up.screens_away(rect, area) for area in areas)
            near = away <= catch_up.PREFETCH and not item._flat
            # a report card lays its tables out for seconds: done ahead of
            # time it is a freeze waiting for the user's next move, so it
            # and anything else that proved slow wait until they are seen
            if (item.report_card or catch_up.slow(item)) \
                    and (away > 0 or item._flat):
                continue
            # a web card wakes a Chromium renderer and holds its memory:
            # made ready when a pan could reach it, never just in case
            if not near and card_kind(item.node) == "webview":
                continue
            rank = (0 if near else 1, away)
            if best is None or rank < best[0]:
                best = (rank, item)
        if best is None:
            return None
        (tier, away), item = best
        return tier, away, lambda: self._catch_up(item), item

    def _catch_up(self, item) -> None:
        if item.scene() is not self:
            return
        self._catching_up = True
        try:
            item.flush_deferred()
        finally:
            self._catching_up = False

    def set_requested_nodes(self, node_ids) -> None:
        """Which nodes have a re-run queued. Only the cards whose answer
        changes are touched — on a large flow a queued run covers most of
        the graph, and every card repainting for it is the wrong cost to pay
        for a fade."""
        new = frozenset(node_ids)
        changed = new ^ self.requested_nodes
        self.requested_nodes = new
        for node_id in changed:
            item = self.node_items.get(node_id)
            if item is not None:
                item.refresh_updating()

    def set_stopped_above(self, said: dict[str, str]) -> None:
        """Which steps have no result because one stopped. As above, only the
        cards whose answer changes are touched."""
        was, self.stopped_above = self.stopped_above, said
        for node_id in was.keys() | said.keys():
            item = self.node_items.get(node_id)
            if item is not None and was.get(node_id) != said.get(node_id):
                item.refresh_reason()

    def _on_progress_changed(self, node_id: str, fraction: float) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            # a few times a second at most: ExecutionEngine._look_at_progress
            item.on_progress_changed()
        self._notify_owning_frame(node_id)

    def _on_dirty_changed(self, node_id: str, dirty: bool) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.update()

    def _on_label_changed(self, node_id: str) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.prepareGeometryChange()  # compact nodes resize their bounding rect for the label
            item.invalidate_label()
            item.update()

    def _on_description_changed(self, node_id: str) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item._refresh_tooltip()

    def _on_proposed_changed(self) -> None:
        """The Flo Assistant's pending proposal grew, or was kept or
        discarded: each node shows whether it is part of it, and a wire
        into a proposed new node is faded with it."""
        from .node_item import PROPOSED_OPACITY
        new = self.graph.proposed_new
        changed = self.graph.proposed_changed
        for node_id, item in self.node_items.items():
            item.set_proposed("new" if node_id in new else
                              "changed" if node_id in changed else None)
        for conn_id, item in self.connection_items.items():
            conn = self.graph.connections.get(conn_id)
            ghost = conn is not None and (conn.src_node in new
                                          or conn.dst_node in new)
            item.setOpacity(PROPOSED_OPACITY if ghost else 1.0)

    def _on_active_changed(self, node_id: str, active: bool) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.set_active(active)

    def _on_locked_changed(self, node_id: str, locked: bool) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.set_locked(locked)

    def _on_frozen_changed(self, node_id: str, frozen: bool) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.set_frozen(frozen)

    def _on_manual_changed(self, node_id: str, manual: bool) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.set_manual(manual)

    def _on_bypassed_changed(self, node_id: str, bypassed: bool) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.set_bypassed(bypassed)

    def _on_drop_output_changed(self, node_id: str, _value: bool) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.set_drop_output(item.node.drop_output, item.node.released)

    def _on_lost_changed(self, node_id: str, _lines: tuple) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.on_lost_changed()
        self._notify_owning_frame(node_id)

    def refresh_stale_pins(self, stale: set) -> None:
        """Amber the frozen nodes in `stale`, plain-grey the rest. Called
        after a run, when the answer can have changed."""
        for node_id, item in self.node_items.items():
            if item.node.frozen:
                item.set_frozen(True, node_id in stale)

    def _on_preview_enabled_changed(self, node_id: str, enabled: bool) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.set_preview_enabled(enabled)

    def _on_ports_collapsed_changed(self, node_id: str) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item._refresh_ports_collapsed()

    def _on_port_labels_changed(self, node_id: str) -> None:
        self._repaint_ports(self.node_items.get(node_id))

    def _on_flow_pins_changed(self, node_id: str) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item._apply_port_visibility()

    def set_flow_pins_enabled(self, enabled: bool) -> None:
        """Canvas-wide preference: show every node's flow pins, or leave them
        to the nodes that have an order edge on them. Nodes carrying their own
        override are unmoved by this, which is the point of the override."""
        if enabled == self.flow_pins_enabled:
            return
        self.flow_pins_enabled = enabled
        self._refresh_flow_pins()

    def set_drawing_order_edge(self, drawing: bool) -> None:
        """Reveal every flow pin for the length of an order-edge drag. A
        look, not a setting — nothing is written down, and it goes back the
        moment the drag ends."""
        if drawing == self.drawing_order_edge:
            return
        self.drawing_order_edge = drawing
        self._refresh_flow_pins()

    def set_drawing_wire(self, drawing: bool) -> None:
        if drawing == self.drawing_wire:
            return
        self.drawing_wire = drawing
        for item in self.node_items.values():
            if item.connectors_hidden():
                item._apply_port_visibility()

    def _refresh_hidden_connectors(self, conn: Connection) -> None:
        """A wire appeared or went: the pins at its ends may be hidden ones
        that it alone was keeping on screen."""
        for node_id in (conn.src_node, conn.dst_node):
            item = self.node_items.get(node_id)
            if item is not None and item.connectors_hidden():
                item._apply_port_visibility()

    def _refresh_flow_pins(self) -> None:
        for item in self.node_items.values():
            item._apply_port_visibility()

    def _refresh_order_pins(self, conn: Connection) -> None:
        """Re-read both ends of an order edge that has just appeared or gone.
        Their pins are drawn whenever a wire lands on them, so the answer
        changes with the wire."""
        for node_id in (conn.src_node, conn.dst_node):
            item = self.node_items.get(node_id)
            if item is not None:
                item.refresh_port_connections()

    def set_port_labels_enabled(self, enabled: bool) -> None:
        """Canvas-wide preference. Repaints every node, because a pill
        appearing changes each port's bounding rect — Qt would otherwise
        leave the old one smeared on the canvas until something else
        happened to redraw that region."""
        if enabled == self.port_labels_enabled:
            return
        self.port_labels_enabled = enabled
        for item in self.node_items.values():
            self._repaint_ports(item)

    def set_revealing_port_labels(self, revealing: bool) -> None:
        """Show every port's name while the reveal key is held, then put them
        all back. Repaints the pins for the same reason
        set_port_labels_enabled does: a pill appearing changes each pin's
        bounding rect, and Qt's index has to be told."""
        if revealing == self.revealing_port_labels:
            return
        self.revealing_port_labels = revealing
        for item in self.node_items.values():
            self._repaint_ports(item)
            item._apply_port_visibility()   # the flow pins come up too
        for pin in self._frame_pins.values():
            pin.prepareGeometryChange()   # the pill changes its bounds
            pin.update()

    def set_compact_nodes(self, enabled: bool) -> None:
        """Canvas-wide preference. Every plain node changes width, so its
        pins move and every wire on them has to be re-routed; apply_compact
        does that per item. Nodes carrying their own override are unmoved by
        this, which is the point of the override."""
        if enabled == self.compact_nodes:
            return
        self.compact_nodes = enabled
        for item in self.node_items.values():
            item.refresh_compact()

    def _on_compact_view_changed(self, node_id: str) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.refresh_compact()

    def _repaint_ports(self, item) -> None:
        if item is None:
            return
        for port in (*item.input_ports.values(), *item.output_ports.values()):
            # prepareGeometryChange, not update: the label pill lives outside
            # the pin's usual 20x20 box, so the item's bounding rect really
            # does change and Qt's index has to be told
            port.prepareGeometryChange()
            port.update()
        # The label-visibility flag has already flipped by the time we get
        # here, so boundingRect (and the update above) only ever sees the
        # post-flip extent — a pill that just *vanished* sits outside it and
        # smears until something else repaints that strip. Every caller is a
        # one-shot user toggle (a canvas preference, a per-node override, the
        # held reveal key), never a per-frame path, so damage the whole
        # scene; Qt coalesces the repeats into one repaint.
        self.update()

    def _on_color_changed(self, node_id: str) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.update()

    def _on_mark_changed(self, node_id: str) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.refresh_mark_image()

    def _on_temp_edit_changed(self, node_id: str, has_temp_edit: bool) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.update()

    def _on_frame_added(self, frame: Frame) -> None:
        self._note_canvas(frame)
        item = FrameItem(frame)
        item.run_requested.connect(self.frame_run_requested.emit)
        item.canvas_requested.connect(self.frame_canvas_requested.emit)
        self.addItem(item)
        self.frame_items[frame.id] = item
        item.apply_stacking()
        # A project loads nodes, then connections, then frames, so a frame
        # arriving already collapsed (from a file, a paste, or undo) finds
        # everything it needs to fold around right here.
        self._refresh_collapsed_frames()
        self.refresh_frame_holds()

    def _on_frame_removed(self, frame_id: str) -> None:
        item = self.frame_items.pop(frame_id, None)
        if item is None:
            return
        # Drop this frame's pins here, unconditionally, while the frame is
        # still in the scene — not inside the rebuild. The rebuild can be
        # suspended (a project load tears every frame down with it off), and
        # a pin left in _frame_pins after its parent frame has gone is a
        # dangling pointer the next rebuild would try to remove a second
        # time. That crashed the app on File > New with a frame collapsed.
        self._drop_frame_pins([key for key, pin in self._frame_pins.items()
                               if pin.frame_item is item])
        # The membership entry is left for the rebuild to prune, which is
        # what makes it show the contents again — clearing it here would
        # leave nothing to reconcile and the nodes would stay hidden.
        self._refresh_collapsed_frames()
        self.removeItem(item)
        self.refresh_frame_holds()   # whatever it held is free again

    def _on_frame_changed(self, frame: Frame) -> None:
        item = self.frame_items.get(frame.id)
        if item is not None:
            item.sync_from_model()
        # The captured membership is *not* dropped here: the rebuild prunes
        # frames that are no longer collapsed itself, and it has to see the
        # stale entry to know there is anything to undo. Clearing it first
        # leaves nothing to reconcile and the contents stay hidden.
        self._refresh_collapsed_frames()
        # The frame may have *moved*, and the wires pinned to it have their
        # other end on a hidden node that did not move relative to it, so
        # nothing else repaths them. Only a mouse drag used to do this, which
        # left every other way a frame can move — an undo, a paste,
        # a project load — drawing its wires from where the box used to be.
        self.frame_item_moved(frame.id)
        # its flags may have changed, and so may the region they apply to
        self.refresh_frame_holds()

    # -------------------------------------------------------------- shapes

    def _on_shape_added(self, shape: Shape) -> None:
        self._note_canvas(shape)
        item = ShapeItem(shape)
        self.addItem(item)
        self.shape_items[shape.id] = item
        item.setVisible(item.isVisible() and self.on_canvas(shape))

    def _on_shape_removed(self, shape_id: str) -> None:
        item = self.shape_items.pop(shape_id, None)
        if item is not None:
            self.removeItem(item)

    def _on_shape_changed(self, shape: Shape) -> None:
        item = self.shape_items.get(shape.id)
        if item is not None:
            item.sync_from_model()
            # it knows whether it is hidden, not which canvas is shown: an
            # undo can change one on another tab
            item.setVisible(item.isVisible() and self.on_canvas(shape))

    def selected_shape_items(self) -> list[ShapeItem]:
        return [i for i in self.selectedItems() if isinstance(i, ShapeItem)]

    def push_shape_rect(self, shape_id: str, pos, size, *,
                        flip: Optional[bool] = None) -> None:
        fields = {"rect": (pos.x(), pos.y(), size[0], size[1])}
        if flip is not None:
            fields["flip"] = flip
        self.undo_stack.push(UpdateShapeCommand(
            self.graph, shape_id, label="resize shape", **fields))

    def push_shape_text(self, shape_id: str, text: str) -> None:
        self.undo_stack.push(UpdateShapeCommand(
            self.graph, shape_id, label="edit shape text", text=text))

    def push_shape_style(self, shape_id: str, label: str = "style shape",
                         **fields) -> None:
        self.undo_stack.push(UpdateShapeCommand(
            self.graph, shape_id, label=label, **fields))

    # ------------------------------------------------------------- helpers

    def is_port_connected(self, node_id: str, spec: PortSpec) -> bool:
        if is_flow(spec.name) and spec.direction.value == "input":
            # The flow port takes any number of order edges and is kept out
            # of the by-input index because it receives no value, so the
            # lookup below would always answer "no".
            return bool(self.graph.order_sources(node_id))
        if spec.direction.value == "input":
            return self.graph.input_connection(node_id, spec.name) is not None
        # out_connections is indexed; scanning every wire in the graph here
        # made this quadratic in graph size for the output case alone
        return any(c.src_port == spec.name
                   for c in self.graph.out_connections(node_id))

    def _shown_bounds(self) -> QRectF:
        """The flow's extent for the scroll-bar span, from what each item
        already knows about itself rather than from Qt's itemsBoundingRect.

        That one asks every item in the scene — each pin, label and wire —
        for its bounds in Python: about 34k calls for 400 nodes, run after
        every edit and every 250 ms while anything repaints. A node's body is
        its position plus its width and height; nodes, frames and shapes
        enclose everything else on the canvas, and what hangs outside a body
        (pins, a square node's name, a wire's bow) is well inside
        SCENE_MARGIN. Hidden items count only on a split canvas (G12), as
        before."""
        split = getattr(self, "_canvas_split", False)
        bounds = QRectF()
        for item in self.node_items.values():
            if split and not item.isVisible():
                continue
            pos = item.pos()
            bounds = bounds.united(QRectF(pos.x(), pos.y(), item.width,
                                          item.body_height))
        for item in (*self.frame_items.values(), *self.shape_items.values()):
            if split and not item.isVisible():
                continue
            bounds = bounds.united(item.sceneBoundingRect())
        return bounds

    def selected_node_items(self) -> list[NodeItem]:
        return [i for i in self.selectedItems() if isinstance(i, NodeItem)]

    def selected_frame_items(self) -> list[FrameItem]:
        return [i for i in self.selectedItems() if isinstance(i, FrameItem)]

    def node_item_moved(self, node_id: str) -> None:
        for ci in self.connection_items.values():
            if node_id in (ci.conn.src_node, ci.conn.dst_node):
                ci.update_path()
        for line in self.link_line_items.values():
            if node_id in (line.src_item.node.id, line.dst_item.node.id):
                line.update_path()

    def _flat_state(self) -> bool:
        return self.lod_enabled and self._zoom < self.lod_threshold

    def _apply_lod(self) -> None:
        flat = self._flat_state()
        for item in self.node_items.values():
            item.set_lod(flat)
        # a collapsed frame's pins are the only ones left at that zoom, so
        # they have to flatten with everything else
        for item in self.frame_items.values():
            item.set_pins_visible(not flat)

    def set_lod(self, zoom: float) -> None:
        """Called by the view whenever its scale changes: push the decision
        (zoom vs. lod_threshold, gated by lod_enabled) to every node, so
        ports/embedded widgets hide and painting flattens — see
        node_item.NodeItem.set_lod."""
        self._zoom = zoom
        self._apply_lod()

    def refresh_lod_settings(self) -> None:
        """Re-applies the flat/full-detail decision using the last-known
        zoom — call after lod_enabled/lod_threshold change (e.g. from the
        Settings dialog) so the effect is immediate rather than waiting for
        the next zoom change."""
        self._apply_lod()
        # a settings change moves no view, so nothing else would notice
        # that the cards are drawn in detail again
        self.resume_deferred()

    def refresh_render_ratios(self) -> None:
        """Re-target figure cards' render resolution — called by the view
        once its zoom settles, so embedded figures stay crisp at any zoom."""
        for item in self.node_items.values():
            item.refresh_render_ratio()

    def push_move_command(self, moves: dict) -> None:
        self.undo_stack.push(MoveNodesCommand(self.graph, moves))

    # "a rubber band takes a frame only when it takes the whole frame" used
    # to live here as a setSelectionArea override. It never ran: the function
    # is not virtual in Qt, so the rubber band's call from QGraphicsView goes
    # straight to C++ and the Python override was only ever reached by Python
    # callers — which is to say by its own tests. The rule now lives in
    # ZoomPanGraphicsView (see _drop_grazed_frames), where the drag is, and
    # is one of the choices under Settings > Canvas > Drag-select.

    # ------------------------------------------------------- group drag/move

    def _selected_movables(self) -> list:
        """Selected items that participate in a drag: nodes, frames, shapes."""
        return [i for i in self.selectedItems()
                if isinstance(i, (NodeItem, FrameItem, ShapeItem))]

    def _bump_group_drags(self, delta: int) -> None:
        """Raise or lower the drag-nesting count, emitting canvas_drag_changed
        only on the 0<->1 crossings so the view starts and stops edge-scrolling
        once per gesture. Shared by begin_group_drag / commit_group_move (a full
        selection move) and begin_edge_scroll / end_edge_scroll (a lone frame,
        which commits its own move but still wants the border glide)."""
        was = self._group_drags > 0
        self._group_drags = max(0, self._group_drags + delta)
        now = self._group_drags > 0
        if now != was:
            self.canvas_drag_changed.emit(now)

    def begin_edge_scroll(self) -> None:
        """Edge-scroll for a drag that isn't a group move — a single frame
        carrying its contents. It commits its own move on release, so it wants
        the border glide without the selection snapshot begin_group_drag takes.
        Pair with end_edge_scroll."""
        self._bump_group_drags(1)

    def end_edge_scroll(self) -> None:
        self._bump_group_drags(-1)

    # ------------------------------------------- what an expand would cover

    def set_expand_preview(self, rect: Optional[QRectF] = None,
                           color=None) -> None:
        """Outline where a collapsed frame would reopen to, or clear it.

        Drawn by the *scene* rather than by the frame that asked for it:
        the region is many times the size of the little box, and growing a
        `boundingRect` to hold it would put a giant invisible rectangle
        into hit-testing and the minimap for as long as the pointer rested
        on a chevron (`NodeItem.boundingRect` has the story of the last
        time something did that).

        It matters more since 0.1.15: reopening no longer pushes the
        neighbours aside, so what the region lands on is what ends up
        inside the frame. This is how you see that before clicking rather
        than after.
        """
        if rect is None and self._expand_preview is None:
            return
        old = self._expand_preview
        self._expand_preview = None if rect is None else QRectF(rect)
        self._expand_preview_color = color
        for area in (old, self._expand_preview):
            if area is not None:
                # the pen straddles the edge, so redraw a little outside it
                self.invalidate(area.adjusted(-4, -4, 4, 4),
                                QGraphicsScene.ForegroundLayer)

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawForeground(painter, rect)
        area = self._expand_preview
        if area is None or not area.intersects(rect):
            return
        color = QColor(self._expand_preview_color or theme.SELECTION_OUTLINE)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        fill = QColor(color)
        fill.setAlphaF(0.10)
        painter.setBrush(QBrush(fill))
        pen = QPen(color, 1.5)
        pen.setStyle(Qt.DashLine)
        # in scene units, so the dashes stay the same length on screen at
        # any zoom rather than turning into a solid line when zoomed out
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawRoundedRect(area, 6, 6)
        painter.restore()

    def cancel_active_drags(self) -> None:
        """Drop every in-progress wire / group / frame drag without a commit.

        A drag that ends by something other than a mouse release — Open
        replacing the graph out from under it, a node deleted mid-move —
        otherwise leaves _group_drags pinned above zero and _dragging set on
        an item, and the view goes on edge-scrolling for a drag that is over,
        including during an ordinary middle-drag pan (the grab cursor sticks
        too). Called when the graph is replaced."""
        self.cancel_wire_drag()
        if self._group_drags:
            self._group_drags = 0
            self.canvas_drag_changed.emit(False)
        self._group_riders = {}
        for item in self.node_items.values():
            item._dragging = False
            item._group_starts = None
        for item in self.frame_items.values():
            item._dragging = False
            item._group_starts = None
            item._edge_scrolling = False
        for item in self.shape_items.values():
            item._dragging = False
            item._group_starts = None
            item._grab = None

    def end_stranded_drags(self) -> None:
        """Finish drags whose mouse release never arrived, found with no
        button held (the view's edge-scroll tick is what notices).

        The release goes astray when something takes the mouse mid-drag — a
        context menu or dialog opening, a canvas tab hiding the item holding
        it. Unlike cancel_active_drags, which is for a graph going away, the
        items are still here and sit where the user left them on screen, so
        what moved is committed rather than dropped. Qt's grab for the
        release that never came is let go as well, or the next press
        anywhere on the canvas would be delivered to that item."""
        for item in (*self.node_items.values(), *self.frame_items.values(),
                     *self.shape_items.values()):
            starts = getattr(item, "_group_starts", None)
            if starts is not None:
                item._group_starts = None
                self.commit_group_move(starts)
        for item in self.frame_items.values():
            if item._edge_scrolling:
                item.commit_carried_move(self)
        grabber = self.mouseGrabberItem()
        if grabber is not None:
            grabber.ungrabMouse()
        self.cancel_active_drags()

    def begin_group_drag(self) -> dict:
        """Arm every selected node/frame for a group drag: flag each as
        dragging so its own itemChange snaps (Qt moves the whole selection by
        one delta, but only the pressed item was flagged before), and snapshot
        their start positions for the release commit."""
        starts: dict = {"nodes": {}, "frames": {}, "carried": {}}
        self._bump_group_drags(1)
        for item in self._selected_movables():
            item._dragging = True
            if isinstance(item, FrameItem):
                starts["frames"][item.frame.id] = (
                    item.pos().x(), item.pos().y(), *item._size)
                # A collapsed frame's contents cannot themselves be selected
                # (Qt refuses to select an invisible item), so the skip-the-
                # content-grab rule above would leave them behind. They can
                # never be double-moved, by exactly that construction.
                for node_id in self._hidden.get(item.frame.id, ()):
                    node_item = self.node_items.get(node_id)
                    if node_item is not None:
                        starts["carried"][node_id] = (
                            node_item.pos().x(), node_item.pos().y())
            elif isinstance(item, ShapeItem):
                starts.setdefault("shapes", {})[item.shape_model.id] = (
                    item.pos().x(), item.pos().y())
            else:
                starts["nodes"][item.node.id] = (item.pos().x(), item.pos().y())
        self._arm_group_riders(starts)
        return starts

    def _arm_group_riders(self, starts: dict) -> None:
        """flograph issue #113: an action button is not movable (so a click
        fires it rather than nudging it, and a button merely caught in a
        selection stays put), so Qt leaves it behind when its frame moves in
        a multi-selection. A frame carries what is in it, so each open,
        selected frame takes the fixed nodes it holds along by hand.
        Collapsed frames are not included — their hidden contents already
        ride along through starts["carried"]."""
        self._group_riders = {}
        claimed: set = set()
        for frame_id in starts["frames"]:
            frame = self.frame_items.get(frame_id)
            if frame is None or frame.collapsed:
                continue
            riders = []
            node_ids, _frames = self.frame_contents(frame)
            for node_id in node_ids:
                item = self.node_items.get(node_id)
                if (item is None or node_id in claimed
                        or node_id in starts["carried"]
                        or item.flags() & QGraphicsItem.ItemIsMovable):
                    continue
                claimed.add(node_id)
                starts["carried"][node_id] = (item.pos().x(), item.pos().y())
                riders.append((item, item.pos() - frame.pos()))
            if riders:
                self._group_riders[frame_id] = riders

    def commit_group_move(self, starts: dict) -> None:
        """Clear the drag flags and push one undo macro for whatever actually
        moved — node positions and frame rects together, so a mixed-selection
        drag sticks (and undoes) as a single step."""
        # end the edge-scroll before anything else: a click that never moved
        # still ends the drag, and the early return below must not skip it
        self._bump_group_drags(-1)
        node_moves: dict = {}
        for node_id, old in starts.get("nodes", {}).items():
            item = self.node_items.get(node_id)
            if item is None:
                continue
            item._dragging = False
            new = (item.pos().x(), item.pos().y())
            if new != old:
                node_moves[node_id] = (old, new)
        frame_moves: dict = {}
        deltas: dict = {}
        for frame_id, old in starts.get("frames", {}).items():
            item = self.frame_items.get(frame_id)
            if item is None:
                continue
            item._dragging = False
            new = (item.pos().x(), item.pos().y(), *item._size)
            if new[:2] != old[:2]:
                frame_moves[frame_id] = new
                deltas[frame_id] = (new[0] - old[0], new[1] - old[1])
        # the riders are already where their frame took them; record it
        riders, self._group_riders = self._group_riders, {}
        for frame_id, carried in riders.items():
            if frame_id not in deltas:
                continue
            for item, _offset in carried:
                node_id = item.node.id
                old = starts["carried"][node_id]
                new = (item.pos().x(), item.pos().y())
                if new != old and node_id not in node_moves:
                    node_moves[node_id] = (old, new)
        # Qt moved the selection for us, but a collapsed frame's hidden
        # contents were never in it — shift them by their own frame's delta.
        for frame_id, (dx, dy) in deltas.items():
            for node_id in self._hidden.get(frame_id, ()):
                old = starts.get("carried", {}).get(node_id)
                item = self.node_items.get(node_id)
                if old is None or item is None or node_id in node_moves:
                    continue
                new = (old[0] + dx, old[1] + dy)
                item.setPos(*new)
                node_moves[node_id] = (old, new)
            # The frames folded away in there go too. Left behind, one would
            # open round an empty patch of canvas, and if it was switched off
            # its nodes would run.
            for inner in self._hidden_frames.get(frame_id, ()):
                if inner not in frame_moves:
                    x, y, *size = self.graph.frames[inner].rect
                    frame_moves[inner] = (x + dx, y + dy, *size)
        shape_moves: dict = {}
        for shape_id, old in starts.get("shapes", {}).items():
            item = self.shape_items.get(shape_id)
            if item is None:
                continue
            item._dragging = False
            new = (item.pos().x(), item.pos().y())
            if new != old:
                shape_moves[shape_id] = (item.pos().x(), item.pos().y(),
                                         item._w, item._h)
        if not (node_moves or frame_moves or shape_moves):
            return
        self.undo_stack.beginMacro("move selection")
        if node_moves:
            self.push_move_command(node_moves)
        for frame_id, rect in frame_moves.items():
            self.undo_stack.push(UpdateFrameCommand(
                self.graph, frame_id, rect=rect))
        for shape_id, rect in shape_moves.items():
            self.undo_stack.push(UpdateShapeCommand(
                self.graph, shape_id, label="move selection", rect=rect))
        self.undo_stack.endMacro()

    def delete_selection(self) -> None:
        node_ids = [i.node.id for i in self.selected_node_items()]
        conn_ids = [i.conn.id for i in self.selectedItems()
                    if isinstance(i, ConnectionItem)]
        frame_ids = [i.frame.id for i in self.selectedItems()
                     if isinstance(i, FrameItem)]
        shape_ids = [i.shape_model.id for i in self.selected_shape_items()]
        self.delete_items(node_ids, conn_ids, frame_ids, shape_ids)

    def delete_items(self, node_ids: list, conn_ids: list,
                     frame_ids: list, shape_ids: list = (), *,
                     confirm: bool = True) -> None:
        """Remove nodes, wires and frames in one undo step.

        A *collapsed* frame takes its contents with it. Expanded, deleting a
        frame has never touched the nodes inside and still doesn't — but
        collapsed, the box is the only thing on the canvas and its contents
        cannot be seen or selected, so removing it alone would silently
        strand nodes nobody can reach. A frame turned into a model canvas is
        such a box too: what is on its canvas goes with it, and its tab.

        `confirm=False` skips the are-you-sure. For a caller that is not
        really deleting anything — updating a component tears its contents
        down only to build them straight back — asking would be a question
        about something that isn't happening.
        """
        from ..commands import (RemoveFrameCommand, RemovePageCommand,
                                RemoveShapeCommand)
        if not (node_ids or conn_ids or frame_ids or shape_ids):
            return
        closed = [frame for frame in self.graph.frames.values()
                  if frame.id in frame_ids
                  and (frame.collapsed or frame.own_canvas)]
        members: list = []
        nested: list = []
        for frame in closed:
            members.extend(self._hidden.get(frame.id, ()))
            nested.extend(self._hidden_frames.get(frame.id, ()))
        # and behind each box, one folded away in there included
        nodes, frames, shapes = box_contents(self.graph,
                                             [*frame_ids, *nested])
        members.extend(node.id for node in nodes)
        nested.extend(frame.id for frame in frames)
        shape_ids = [*shape_ids, *(shape.id for shape in shapes)]
        if confirm and (members or frames or shapes):
            if any(frame.own_canvas for frame in closed):
                sure = (self.confirm_box_delete is None
                        or self.confirm_box_delete(closed, len(members)))
            else:
                sure = (self.confirm_collapsed_delete is None
                        or self.confirm_collapsed_delete(
                            [frame.title for frame in closed], len(members)))
            if not sure:
                return
        all_nodes = list(dict.fromkeys([*node_ids, *members]))
        all_frames = list(dict.fromkeys([*frame_ids, *nested]))
        tabs = [self.graph.frames[fid].own_canvas for fid in all_frames
                if fid in self.graph.frames]

        self.undo_stack.beginMacro("delete selection")
        if all_nodes or conn_ids:
            # first: it reads the wires that are about to go
            self._push_orphan_snapshots(conn_ids=conn_ids, node_ids=all_nodes)
        # Frames before nodes, because undo runs a macro backwards. The other
        # way round, undo re-adds a collapsed frame while none of its members
        # exist yet, it folds around nothing, and the nodes then come back
        # visible on top of the box.
        with self.one_sweep():
            for frame_id in all_frames:
                self.undo_stack.push(RemoveFrameCommand(self.graph, frame_id))
            for shape_id in shape_ids:
                if shape_id in self.graph.shapes:
                    self.undo_stack.push(
                        RemoveShapeCommand(self.graph, shape_id))
            if all_nodes or conn_ids:
                self.undo_stack.push(
                    RemoveSelectionCommand(self.graph, all_nodes, conn_ids))
        for page_id in tabs:
            if page_id in self.graph.pages:
                self.undo_stack.push(RemovePageCommand(self.graph, page_id))
        self.undo_stack.endMacro()

    # -------------------------------------------------------------- layering

    def restack_selection(self, action: str) -> bool:
        """Bring the selection to the front / forward / backward / to the
        back. Nodes and frames restack within their own kind — a frame can't
        be lifted over a node, so raising a mixed selection means raising
        each of them among its own peers, in one undo step.

        Returns whether anything actually moved, so a caller can leave the
        keystroke to another handler when it didn't.
        """
        from flograph.core.layers import restack

        from ..commands import RestackCommand
        moves = []
        for kind, ids in (("node", {i.node.id for i in self.selected_node_items()}),
                          ("frame", {i.frame.id for i in self.selectedItems()
                                     if isinstance(i, FrameItem)}),
                          ("shape", {i.shape_model.id
                                     for i in self.selected_shape_items()})):
            if not ids:
                continue
            current = self.graph.stacking_order(kind)
            new = restack(current, ids, action)
            if new != current:
                moves.append((kind, new))
        if not moves:
            return False
        label = LAYER_LABELS[action]
        self.undo_stack.beginMacro(label)
        for kind, order in moves:
            self.undo_stack.push(
                RestackCommand(self.graph, kind, order, text=label))
        self.undo_stack.endMacro()
        return True

    def _push_orphan_snapshots(self, *, conn_ids=(), node_ids=()) -> None:
        """Freeze what a linked Table is *showing* into its own sheet before
        the wire feeding it is cut, so disconnecting an input keeps the
        contents instead of collapsing the grid back to the user's own
        columns. Pushed inside the caller's macro, so one Ctrl+Z takes the
        wire and the snapshot back together.

        Must run before the removal command, while the connection is still
        there to follow upstream.
        """
        if self.output_cache is None:
            return
        from flograph.engine.introspect import orphaned_table_sheets

        from ..commands import SetParamCommand
        kept = []
        cut, doomed = set(conn_ids), set(node_ids)
        for node_id, data in orphaned_table_sheets(
                self.graph, self.output_cache,
                conn_ids=conn_ids, node_ids=node_ids):
            link = self.graph.input_connection(node_id, "table")
            self.undo_stack.push(SetParamCommand(
                self.graph, node_id, "data", data, merge=False))
            # only a cut link is news: a helper going only keeps the
            # dropdown values it fed (flograph issue #108)
            if link is not None and (link.id in cut
                                     or link.src_node in doomed):
                kept.append(node_id)
        if kept:
            # rewriting someone's sheet behind their back deserves saying so
            self.tables_kept.emit(kept)

    # ---------------------------------------------------------- frame edits

    def push_frame_rect(self, frame_id: str, pos, size) -> None:
        self.undo_stack.push(UpdateFrameCommand(
            self.graph, frame_id,
            rect=(pos.x(), pos.y(), size[0], size[1])))

    def push_frame_move(self, frame_id: str, pos, size, node_moves: dict,
                        nested: Optional[dict] = None) -> None:
        self.undo_stack.beginMacro("move frame")
        self.push_frame_rect(frame_id, pos, size)
        if node_moves:
            self.push_move_command(node_moves)
        # frames nested inside travel with it, in the same step: a nested
        # frame left behind is merely odd while both are open, and outright
        # corruption once the outer one has been folded over it
        for nested_id, rect in (nested or {}).items():
            self.undo_stack.push(UpdateFrameCommand(
                self.graph, nested_id, rect=rect))
        self.undo_stack.endMacro()

    def push_frame_title(self, frame_id: str, title: str) -> None:
        self.undo_stack.push(UpdateFrameCommand(self.graph, frame_id, title=title))

    def push_frame_color(self, frame_id: str, color: str) -> None:
        self.undo_stack.push(UpdateFrameCommand(self.graph, frame_id, color=color))

    def push_node_color(self, node_id: str, color: Optional[str]) -> None:
        self.undo_stack.push(SetNodeColorCommand(self.graph, node_id, color))

    def push_node_mark(self, node_id: str, mark: str, mark_text: str,
                       mark_image: str = "") -> None:
        self.undo_stack.push(SetNodeMarkCommand(
            self.graph, node_id, mark, mark_text, mark_image))

    def push_compact_view(self, node_id: str,
                          compact: Optional[bool]) -> None:
        self.undo_stack.push(
            SetCompactViewCommand(self.graph, node_id, compact))

    # -------------------------------------------------------------- reroute

    def insert_reroute(self, conn: Connection, scene_pos: QPointF) -> None:
        """Split a wire with a reroute dot at the given position."""
        if self.registry is None:
            return
        node = self.place_here(self.registry.instantiate(
            REROUTE_TYPE, pos=(scene_pos.x() - 14, scene_pos.y() - 12)))
        self.undo_stack.beginMacro("insert reroute")
        self.undo_stack.push(AddNodeCommand(self.graph, node))
        self.undo_stack.push(DisconnectCommand(self.graph, conn.id))
        self.undo_stack.push(ConnectCommand(
            self.graph, conn.src_node, conn.src_port, node.id, "value"))
        self.undo_stack.push(ConnectCommand(
            self.graph, node.id, "value", conn.dst_node, conn.dst_port))
        self.undo_stack.endMacro()

    # ------------------------------------------------- node drop targeting

    @staticmethod
    def _owning_node_item(item) -> Optional[NodeItem]:
        """The NodeItem an item belongs to: pins and embedded widgets are
        its children, and a drop on any of them is a drop on the node."""
        while item is not None:
            if isinstance(item, NodeItem):
                return item
            item = item.parentItem()
        return None

    def drop_target_at(self, type_id: str,
                       scene_pos: QPointF) -> Optional[tuple]:
        """What dropping a node of `type_id` at `scene_pos` would do.

        ("wire", ConnectionItem) splices the new node into that wire;
        ("node", NodeItem) replaces that node with it; None is an ordinary
        add. A target only ever comes back when the drop would fully
        succeed — the highlight the view shows from this answer must never
        promise something the command cannot deliver.

        Nodes stack above wires, so walking items() front to back answers
        "the thing you see under the cursor" first. A locked node is
        transparent here (it refuses replacement) and so is anything hidden
        inside a collapsed frame.
        """
        spec = self.registry.maybe_get(type_id) if self.registry else None
        if spec is None:
            return None
        for raw in self.items(scene_pos):
            node_item = self._owning_node_item(raw)
            if node_item is not None:
                if not node_item.isVisible() or node_item.node.locked:
                    continue
                return ("node", node_item)
            if not isinstance(raw, ConnectionItem):
                continue
            if raw.is_order or not raw.isVisible():
                continue
            conn = raw.conn
            src = self.graph.nodes.get(conn.src_node)
            dst = self.graph.nodes.get(conn.dst_node)
            if src is None or dst is None:
                continue
            out_spec = src.spec.output(conn.src_port)
            in_spec = dst.spec.input(conn.dst_port)
            if out_spec is None or in_spec is None:
                continue
            # both ends must land somewhere on the new node, or the splice
            # would cut the flow it was meant to join
            if not any(can_connect(out_spec.type, p.type) for p in spec.inputs):
                continue
            if not any(can_connect(p.type, in_spec.type) for p in spec.outputs):
                continue
            return ("wire", raw)
        return None

    def set_drop_hint(self, target: Optional[tuple]) -> None:
        """Show the drop affordance for `target` from drop_target_at, and
        take down whatever it showed before. None clears."""
        conn_item = target[1] if target and target[0] == "wire" else None
        node_item = target[1] if target and target[0] == "node" else None
        if conn_item is self._drop_hint_conn and node_item is self._drop_hint_node:
            return
        if self._drop_hint_conn is not None and self._drop_hint_conn is not conn_item:
            self._drop_hint_conn.set_drop_hint(False)
            self._drop_hint_conn = None
        if self._drop_hint_node is not None and self._drop_hint_node is not node_item:
            self._drop_hint_node.set_drop_hint(False)
            self._drop_hint_node = None
        if conn_item is not None:
            conn_item.set_drop_hint(True)
            self._drop_hint_conn = conn_item
        if node_item is not None:
            node_item.set_drop_hint(True)
            self._drop_hint_node = node_item

    def clear_drop_hint(self) -> None:
        self.set_drop_hint(None)

    # ----------------------------------------------------- splice / replace

    def _ports_in_wire(self, type_id: str, conn_id: str
                       ) -> Optional[tuple[PortSpec, PortSpec]]:
        """Where the two halves of wire `conn_id` would land on a node of
        `type_id` put into it, or None when one of them finds no port."""
        conn = self.graph.connections.get(conn_id)
        spec = self.registry.maybe_get(type_id) if self.registry else None
        if conn is None or spec is None:
            return None
        src = self.graph.nodes.get(conn.src_node)
        dst = self.graph.nodes.get(conn.dst_node)
        if src is None or dst is None:
            return None
        out_spec = src.spec.output(conn.src_port)
        in_spec = dst.spec.input(conn.dst_port)
        if out_spec is None or in_spec is None:
            return None
        port_in = next((p for p in spec.inputs
                        if can_connect(out_spec.type, p.type)), None)
        port_out = next((p for p in spec.outputs
                        if can_connect(p.type, in_spec.type)), None)
        if port_in is None or port_out is None:
            return None
        return port_in, port_out

    def splice_into_wire(self, type_id: str, conn_id: str,
                         scene_pos: QPointF,
                         params: Optional[dict] = None) -> bool:
        """Drop-splice: insert a new node of `type_id` into wire `conn_id`,
        between its source and destination, at `scene_pos`, with `params`
        set on it from the start.

        All-or-nothing by design: both ends must find a compatible port on
        the new node, or nothing happens and the caller falls back to a
        plain add — half a splice would silently cut the flow it was meant
        to join. Returns whether the splice happened.
        """
        ports = self._ports_in_wire(type_id, conn_id)
        if ports is None:
            return False
        port_in, port_out = ports
        conn = self.graph.connections[conn_id]
        node = self.place_here(self.registry.instantiate(
            type_id, pos=(scene_pos.x(), scene_pos.y())))
        node.params.update(params or {})
        self.undo_stack.beginMacro(f"splice in {node.spec.label}")
        self.undo_stack.push(AddNodeCommand(self.graph, node))
        # free the destination's input before the new wire claims it, so no
        # connection of the flow's is displaced by its own splice
        self.undo_stack.push(DisconnectCommand(self.graph, conn.id))
        self.undo_stack.push(ConnectCommand(
            self.graph, conn.src_node, conn.src_port, node.id, port_in.name))
        self.undo_stack.push(ConnectCommand(
            self.graph, node.id, port_out.name, conn.dst_node, conn.dst_port))
        self.undo_stack.endMacro()
        return True

    # A failed step's error can name the step that puts it right, and the
    # input it goes in front of: `NodeError.fix`, see engine.errors.

    def can_put_in_front(self, node_id: str, fix: dict) -> bool:
        """Whether `fix` has a place to go: a wire comes in where it belongs,
        and it is not there already."""
        conn = self.graph.input_connection(node_id, fix["port"])
        if (conn is None
                or self._ports_in_wire(fix["type_id"], conn.id) is None):
            return False
        there = self._set_like(conn, fix)
        if there is None:
            return True
        has = self._named_in(there) or split(there.params["columns"])
        return not (set(map(reads, split(fix["params"]["columns"])))
                    <= set(map(reads, has)))

    def put_in_front(self, node_id: str, fix: dict) -> str:
        """Put the step `fix` names in front of this one, as one undo step.
        Returns the id of the step that does it now, "" if there is none.

        A step of that kind with the same settings may be feeding the wire
        already: that one takes the column as well, rather than the flow
        getting a second one behind it. Not where anything else reads what it
        gives, and would change with it. A locked step is left as it is.
        """
        if (not self.can_put_in_front(node_id, fix)
                or self.graph.nodes[node_id].locked):
            return ""
        port = fix["port"]
        conn = self.graph.input_connection(node_id, port)
        before = self._set_like(conn, fix)
        if before is not None and not before.locked and not uses_of(
                self.graph, before.id) and not any(
                other.id != conn.id and not is_flow(other.src_port)
                for other in self.graph.out_connections(before.id)):
            named = self._named_in(before)
            if named:
                self.undo_stack.push(SetParamCommand(
                    self.graph, before.id, "columns",
                    join([*named, *split(fix["params"]["columns"])]),
                    merge=False))
                return before.id
        self.undo_stack.beginMacro(
            f"put {self.registry.get(fix['type_id']).label} in front")
        # Folded away, the new step would stand on the canvas where its
        # neighbours are not to be seen: open what they are folded into.
        for _ in range(len(self.graph.frames)):
            item = self.frame_items.get(self._owner_of(node_id))
            if item is None:
                break
            item.toggle_collapsed()
        self.splice_into_wire(fix["type_id"], conn.id,
                              self._spot_in_wire(conn, fix["type_id"]),
                              fix["params"])
        added = self.graph.input_connection(node_id, port).src_node
        self._move_pins(conn, added)
        self.undo_stack.endMacro()
        return added

    def _move_pins(self, conn: Connection, added: str) -> None:
        """Where a model canvas's box has an input for the end of `conn`,
        have it lead to `added`, the step that stands in front of there now
        and takes the wire from outside. The pin would be left empty beside a
        second one."""
        way_in, = (c.dst_port for c in self.graph.in_connections(added))
        outside = self.graph.nodes[conn.src_node].canvas
        for frame in list(self.graph.frames.values()):
            if frame.own_canvas in ("", outside):
                continue
            ports = tuple(
                replace(p, node_id=added, port=way_in)
                if (p.node_id, p.port, p.side)
                == (conn.dst_node, conn.dst_port, "input") else p
                for p in frame.ports)
            if ports != frame.ports:
                self.undo_stack.push(SetFrameCanvasCommand(
                    self.graph, frame.id, frame.own_canvas, ports=ports,
                    box_size=frame.rect[2:]))

    def _set_like(self, conn: Connection, fix: dict) -> Optional[NodeInstance]:
        """The step this wire comes from, if it is the one `fix` would put
        in, columns apart: the same kind, set the same. Not one that a run
        leaves out: there the column would change nothing."""
        node = self.graph.nodes[conn.src_node]
        if (node.type_id != fix["type_id"] or node.forked
                or node.frozen or node.bypassed or self._left_out(node.id)
                or not node.params.get("columns")
                or "columns" not in fix["params"]):
            return None
        want = {**node.spec.default_params(), **fix["params"]}
        same = all(node.params.get(p.name, p.default) == want.get(p.name)
                   for p in node.spec.params
                   if p.name != "columns" and p.visible_for(want))
        return node if same else None

    def _named_in(self, node: NodeInstance) -> Optional[list[str]]:
        """The columns this step is set to, as it reads them: Net, GBP is one
        column where the table has that heading. None if that can't be told."""
        if self.output_cache is None:
            return None
        from flograph.engine.introspect import upstream_columns
        table = SimpleNamespace(columns=upstream_columns(
            self.graph, self.output_cache, node.id))
        try:
            return [str(name) for name in find_all(
                table, node.params["columns"], each=True)]
        except ValueError:
            return None

    def _left_out(self, node_id: str) -> bool:
        """Whether Run passes this step by: switched off, or only run when
        asked, by itself or with the frame that holds it."""
        from flograph.engine.scheduler import RunFlags
        flags = RunFlags(self.graph, self.flagged_frame_members())
        return flags.manual(node_id) or not flags.active(node_id)

    def _spot_in_wire(self, conn: Connection, type_id: str) -> QPointF:
        """Where a new step goes on a wire: halfway along it and level with
        the step it leads to, or as near below or above that as it covers no
        other. Not in a frame that Run leaves out, unless the step is in one:
        there it would do nothing."""
        end = self.wire_anchor(conn, "dst").scenePos().x()
        start = self.wire_anchor(conn, "src")
        start = (start.scenePos().x()
                 if start is not None and start.isVisible() else end - 160)
        wide, high = ((COMPACT_W, COMPACT_MIN_H) if compact_on(
            self.registry.instantiate(type_id), self)
            else (NODE_WIDTH, HEADER_H + ROW_H))
        spot = QPointF((start + end - wide) / 2,
                       self.node_items[conn.dst_node].pos().y())
        shut = [] if self._left_out(conn.dst_node) else [
            self.frame_items[frame_id].scene_rect()
            for frame_id in self.flagged_frame_members()
            if frame_id in self.frame_items
            and self.on_canvas(self.graph.frames[frame_id])
            and not self.graph.frames[frame_id].own_canvas]
        spots = [spot]
        if any(rect.contains(QRectF(spot, QSizeF(wide, high)).center())
               for rect in shut):
            spots = [QPointF(end - wide - 40, spot.y()), *(
                QPointF(spot.x(), y) for rect in shut
                for y in (rect.bottom() + 48, rect.top() - high - 48)), spot]
        for spot in spots:
            if self.snap_enabled:
                spot = QPointF(*snap_point(spot.x(), spot.y(),
                                           self.grid_step))
            place = QRectF(spot, QSizeF(wide, high))
            # its name stands above it and its light below
            room = place.adjusted(-20, -24, 20, 24)
            for row in (0, 1, -1, 2, -2, 3, -3, 4, 5, 6):
                down = QPointF(0, row * 2 * COMPACT_MIN_H)
                if not any(rect.intersects(place.translated(down))
                           for rect in shut) and not any(
                        isinstance(item, FrameItem) and item.collapsed
                        or self._owning_node_item(item) is not None
                        for item in self.items(room.translated(down))):
                    return spot + down
        return spot

    def replace_node_with(self, type_id: str, node_id: str) -> bool:
        """Drop-replace: swap the node `node_id` for a new one of `type_id`
        at the same position, carrying across every wire whose end finds a
        home on the new node.

        Matching prefers the port of the same name, then any compatible
        unclaimed one. Wires that cannot be remapped are cut rather than
        forced; order edges always survive, since every node has the flow
        ports they run between. A locked node refuses. Returns whether the
        replacement happened.
        """
        old = self.graph.nodes.get(node_id)
        if old is None or old.locked:
            return False
        if self.registry is None:
            return False
        spec = self.registry.maybe_get(type_id)
        if spec is None:
            return False

        def source_out_type(conn):
            src = self.graph.nodes.get(conn.src_node)
            port = src.spec.output(conn.src_port) if src else None
            return port.type if port else None

        def dest_in_type(conn):
            dst = self.graph.nodes.get(conn.dst_node)
            port = dst.spec.input(conn.dst_port) if dst else None
            return port.type if port else None

        incoming = [c for c in self.graph.connections.values()
                    if c.dst_node == node_id]
        outgoing = [c for c in self.graph.connections.values()
                    if c.src_node == node_id]

        # Where each surviving wire reattaches, as connect() arguments with
        # the new node standing where the old one did. Order edges need no
        # matching at all — their ports are the implicit flow pair every
        # node carries, whatever else the script declares.
        remap: list[tuple[str, str, str, str]] = []
        dropped_ids: list[str] = []

        def match(conns, spec_ports, wire_port, forward: bool) -> dict:
            """Reattach each wire to a port of the new node.

            Two passes, so a fallback can never steal the port another wire
            is named for: exact name matches are reserved across every wire
            first, then whatever is left takes the first compatible port in
            declaration order. Inputs claim exclusively (one wire per input
            is the graph's own law); outputs share when they must — they fan
            out freely, so two old outputs may feed one new one rather than
            see their consumers cut. Returns {conn_id: PortSpec}, and
            appends the hopeless wires to dropped_ids.
            """
            free = list(spec_ports)
            chosen_by_id: dict[str, object] = {}
            unmatched: list = []
            for conn in conns:
                ptype = source_out_type(conn) if forward else dest_in_type(conn)
                port = next(
                    (p for p in free
                     if p.name == wire_port(conn) and ptype is not None
                     and (can_connect(ptype, p.type) if forward
                          else can_connect(p.type, ptype))),
                    None)
                if port is not None:
                    chosen_by_id[conn.id] = port
                    free.remove(port)
                else:
                    unmatched.append(conn)
            for conn in unmatched:
                ptype = source_out_type(conn) if forward else dest_in_type(conn)
                compat = [p for p in free
                          if ptype is not None and (
                              can_connect(ptype, p.type) if forward
                              else can_connect(p.type, ptype))]
                if compat:
                    port = compat[0]
                    free.remove(port)
                elif not forward:
                    # an input would silently displace, so nothing shared is
                    # on offer there; an output already taken still beats a cut
                    port = next(
                        (p for p in spec_ports
                         if ptype is not None and can_connect(p.type, ptype)),
                        None)
                else:
                    port = None
                if port is None:
                    dropped_ids.append(conn.id)
                else:
                    chosen_by_id[conn.id] = port
            return chosen_by_id

        data_in = [c for c in incoming if not is_flow(c.dst_port)]
        data_out = [c for c in outgoing if not is_flow(c.src_port)]
        in_choice = match(data_in, spec.inputs,
                          lambda c: c.dst_port, forward=True)
        out_choice = match(data_out, spec.outputs,
                           lambda c: c.src_port, forward=False)

        # order edges first, then the remapped data wires — both as plain
        # connect() arguments with the new node standing where the old was
        # order edges first, then the remapped data wires — both as plain
        # connect() arguments with the new node standing where the old was
        node = self.registry.instantiate(type_id, pos=old.pos)
        node.canvas = getattr(old, "canvas", "")   # where the old one stood
        new_id = node.id
        for conn in incoming:
            if is_flow(conn.dst_port):
                remap.append((conn.src_node, conn.src_port,
                              new_id, conn.dst_port))
        for conn in outgoing:
            if is_flow(conn.src_port):
                remap.append((new_id, conn.src_port,
                              conn.dst_node, conn.dst_port))
        for conn in data_in:
            if conn.id in in_choice:
                remap.append((conn.src_node, conn.src_port,
                              new_id, in_choice[conn.id].name))
        for conn in data_out:
            if conn.id in out_choice:
                remap.append((new_id, out_choice[conn.id].name,
                              conn.dst_node, conn.dst_port))

        kept_ids = [c.id for c in (*incoming, *outgoing)
                    if c.id not in set(dropped_ids)]
        self.undo_stack.beginMacro(f"replace {old.label}")
        # before anything moves: freezing what a linked Table shows needs
        # the wires still in place to walk upstream through them
        self._push_orphan_snapshots(conn_ids=dropped_ids)
        self.undo_stack.push(AddNodeCommand(self.graph, node))
        if old.label_override is not None:
            # constructed after the add, so undo sees the fresh node's own
            # (empty) override as the state to go back to
            self.undo_stack.push(SetLabelCommand(
                self.graph, node.id, old.label_override))
        for conn_id in kept_ids:
            self.undo_stack.push(DisconnectCommand(self.graph, conn_id))
        # removes the old node plus exactly the wires still on it — the
        # dropped ones, since the kept ones went above
        self.undo_stack.push(RemoveSelectionCommand(self.graph, [node_id]))
        for src_node, src_port, dst_node, dst_port in remap:
            self.undo_stack.push(ConnectCommand(
                self.graph, src_node, src_port, dst_node, dst_port))
        self.undo_stack.endMacro()
        return True

    # ------------------------------------------------------------ wire drag

    @property
    def wire_drag_active(self) -> bool:
        """A wire is being dragged right now — the view edge-scrolls while
        this holds, so the far port can be reached without letting go."""
        return self._pending is not None

    @property
    def group_drag_active(self) -> bool:
        """A node/frame selection is being dragged (see begin_group_drag)."""
        return self._group_drags > 0

    @property
    def canvas_drag_active(self) -> bool:
        """Anything the view should edge-scroll for."""
        return self.wire_drag_active or self.group_drag_active

    def begin_wire_drag(self, port: PortItem) -> None:
        self.cancel_wire_drag()
        fixed = port
        self._drag_detach = None
        if port.spec.direction.value == "input":
            existing = self.graph.input_connection(port.node_id, port.spec.name)
            if existing is not None:
                # grab the wire: drag continues from its source output —
                # or from the frame pin standing in for it, when that source
                # is folded away inside a collapsed frame. Reaching straight
                # for the hidden node's own pin would start the drag from a
                # point in the vacated region, nowhere near the wire.
                self._drag_detach = existing
                fixed = self.wire_anchor(existing, "src") or (
                    self.node_items[existing.src_node]
                    .output_ports[existing.src_port])
                item = self.connection_items.get(existing.id)
                if item is not None:
                    item.hide()
        if port.is_flow:
            # bring every other node's flow pins up, so there is something
            # to aim at
            self.set_drawing_order_edge(True)
        else:
            self.set_drawing_wire(True)
        self._pending = PendingConnectionItem(fixed)
        self.addItem(self._pending)
        self._pending.update_drag(port.scenePos(), None)
        self.canvas_drag_changed.emit(True)

    def update_wire_drag(self, scene_pos: QPointF) -> None:
        if self._pending is None:
            return
        target = self._port_at(scene_pos)
        valid = None
        if target is not None and target is not self._pending.fixed_port:
            valid = self._wire_valid(self._pending.fixed_port, target)
        self._tint(target if target is not None else None,
                   valid if target is not None else None)
        self._pending.update_drag(scene_pos, valid)

    def finish_wire_drag(self, scene_pos: QPointF) -> None:
        if self._pending is None:
            return
        fixed = self._pending.fixed_port
        target = self._port_at(scene_pos)
        detach = self._drag_detach
        self._cleanup_drag()

        if target is not None and self._wire_valid(fixed, target):
            src, dst = self._normalize(fixed, target)
            same_as_detached = (
                detach is not None
                and (detach.src_node, detach.src_port) == (src.node_id, src.spec.name)
                and (detach.dst_node, detach.dst_port) == (dst.node_id, dst.spec.name)
            )
            if same_as_detached:
                return  # dropped back where it was
            if detach is not None:
                self.undo_stack.beginMacro("move wire")
                self._push_orphan_snapshots(conn_ids=[detach.id])
                self.undo_stack.push(DisconnectCommand(self.graph, detach.id))
                self.undo_stack.push(ConnectCommand(
                    self.graph, src.node_id, src.spec.name,
                    dst.node_id, dst.spec.name))
                self.undo_stack.endMacro()
            else:
                self.undo_stack.push(ConnectCommand(
                    self.graph, src.node_id, src.spec.name,
                    dst.node_id, dst.spec.name))
        elif target is None and detach is not None:
            # dragged an existing wire off into empty space
            self.undo_stack.beginMacro("disconnect")
            self._push_orphan_snapshots(conn_ids=[detach.id])
            self.undo_stack.push(DisconnectCommand(self.graph, detach.id))
            self.undo_stack.endMacro()
        elif target is None:
            # dropped a fresh wire on the canvas: offer compatible nodes
            self.wire_dropped.emit(fixed, scene_pos)

    def cancel_wire_drag(self) -> None:
        self._cleanup_drag()

    def _cleanup_drag(self) -> None:
        had_pending = self._pending is not None
        self.set_drawing_order_edge(False)
        self.set_drawing_wire(False)
        if self._pending is not None:
            self.removeItem(self._pending)
            self._pending = None
        if self._drag_detach is not None:
            item = self.connection_items.get(self._drag_detach.id)
            if item is not None:
                item.show()
            self._drag_detach = None
        if had_pending:
            # only on a real end: cancel_wire_drag also runs at the top of
            # begin_wire_drag, when nothing is under way to end
            self.canvas_drag_changed.emit(False)
        self._tint(None, None)

    def _tint(self, port: Optional[PortItem], valid: Optional[bool]) -> None:
        if self._tinted_port is not None and self._tinted_port is not port:
            self._tinted_port.set_drag_tint(None)
            self._tinted_port = None
        if port is not None:
            port.set_drag_tint(valid)
            self._tinted_port = port

    def _port_at(self, scene_pos: QPointF) -> Optional[PortItem]:
        for item in self.items(scene_pos):
            if isinstance(item, PortItem):
                return item
        return None

    @staticmethod
    def _normalize(a: PortItem, b: PortItem) -> tuple[PortItem, PortItem]:
        """(output, input) regardless of drag direction."""
        return (a, b) if a.spec.direction.value == "output" else (b, a)

    def _wire_valid(self, a: PortItem, b: PortItem) -> bool:
        if a.spec.direction == b.spec.direction:
            return False
        src, dst = self._normalize(a, b)
        if src.node_id == dst.node_id:
            return False
        if not can_connect(src.spec.type, dst.spec.type):
            return False
        if is_flow(dst.spec.name) \
                and src.node_id in self.graph.order_sources(dst.node_id):
            return False            # those two are in that order already
        # ignore the wire being dragged when checking cycles: it is already
        # disconnected conceptually, and re-plugging it can't add a cycle it
        # didn't already have unless endpoints changed (checked normally).
        return not self.graph.would_cycle(src.node_id, dst.node_id)
