"""ZoomPanGraphicsView: the infinite-feeling canvas behavior shared by the
modeling canvas and dashboard pages — zoom-to-cursor, middle/space pan,
adaptive grid, and a settle timer that re-renders figure widgets crisp once
zooming pauses."""
from __future__ import annotations

import math
import time
from collections import deque

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSizeF, Qt, QTimer, Signal
from PySide6.QtGui import (QKeyEvent, QMouseEvent, QPainter, QPainterPath,
                           QPen, QWheelEvent)
from PySide6.QtWidgets import (QAbstractScrollArea, QGraphicsProxyWidget,
                               QGraphicsView, QScrollBar, QWidget)

try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
except ImportError:  # trimmed PySide6 installs ship without QtWebEngine
    QWebEngineView = None

from .. import catch_up, theme
from ..proxy_cache import fit_caches


# How many recent frames the paint timer averages over. A couple of seconds
# of continuous redraw, so a figure reflects what the canvas is doing now
# rather than what it did during the last big pan.
PAINT_WINDOW = 120

ZOOM_MIN = 0.1
ZOOM_MAX = 4.0
GRID_FINE = 20.0
GRID_COARSE = 100.0
FINE_GRID_LOD = 0.4

# Edge-scroll: how close to the viewport border something must be held
# before the canvas starts gliding that way, how fast it moves at the very
# edge, and how often it moves. ~470 viewport px/s at full tilt.
EDGE_SCROLL_MARGIN = 44
EDGE_SCROLL_SPEED = 14
EDGE_SCROLL_TICK_MS = 30

# What a drag-select has to do to an item to catch it.
#
# "touch" is Qt's own default (IntersectsItemShape): the band only has to
# graze an item. "contain" is Qt's ContainsItemShape: only what the band
# swallows whole. "frames" is the middle one and the default — nodes on a
# graze, frames only when the band goes right round them.
#
# The middle one exists because the two rules want different things. Sweeping
# a row of nodes wants a band that catches what it brushes; a band drawn
# inside a frame to pick up the nodes in it does not want the frame as well,
# since a selected frame drags its whole block along. Frames are the only
# items big enough for a band to be drawn *inside*, so they are the only ones
# that need the stricter rule.
RUBBER_BAND_MODES = ("touch", "frames", "contain")
DEFAULT_RUBBER_BAND_MODE = "frames"

#: Modifiers that can be held to get the *other* mode for the length of one
#: drag, keyed by the name the setting stores.
#:
#: Ctrl is the default: from the default mode it gives back the band that
#: catches everything it crosses, which is the behaviour anyone who has used
#: the canvas already has in their hands. It comes with a rider — Qt reads
#: Ctrl during a band as "add to the existing selection" too, so a Ctrl-drag
#: does both at once. That reads as one gesture rather than two ("add
#: everything I brush"), which is why it can carry both. Alt is the one
#: modifier with no other job here, for anyone who wants them separate.
RUBBER_BAND_INVERT_KEYS = {
    "ctrl": Qt.ControlModifier,
    "alt": Qt.AltModifier,
    "shift": Qt.ShiftModifier,
    "none": Qt.NoModifier,
}
DEFAULT_RUBBER_BAND_INVERT_KEY = "ctrl"

#: What a left-drag on empty canvas does.
#:
#: "band" is the canvas as it has always been: the drag draws a rubber band
#: and panning is middle-drag or Space. "pan" is the other tradition — the
#: one a map, a PDF reader and most whiteboards use — where dragging the
#: surface moves the surface, and the band moves to Ctrl (or Shift) held as
#: the drag starts. Either way a press that lands *on* something still
#: belongs to that thing: nodes, tiles, wires and frame title bars drag as
#: they did, and only the canvas between them pans.
LEFT_DRAG_MODES = ("band", "pan")
DEFAULT_LEFT_DRAG_MODE = "band"

#: Modifiers that get the rubber band back for one drag while left-drag
#: pans. Ctrl and Shift, because those are already Qt's "add to the
#: selection" keys during a band — the gesture and the modifier agree.
#: Alt is deliberately not among them: on KDE and GNOME an Alt-drag is the
#: window manager's own move-the-window gesture and never reaches us.
PAN_BAND_MODIFIERS = Qt.ControlModifier | Qt.ShiftModifier

#: How far a left-drag pan may travel and still count as a click. A click on
#: empty canvas clears the selection, which is the one thing the swallowed
#: press would otherwise take away.
PAN_CLICK_SLOP = 4.0

#: What the wheel does with nothing held.
#:
#: "zoom" is the canvas's own default — a notch zooms about the cursor, the
#: way a node editor behaves. "scroll" is the document reading: the wheel
#: walks the canvas up and down, Shift walks it sideways, and zoom moves to
#: Ctrl+wheel. Ctrl+wheel zooms under both, so a flow built by someone on
#: one setting still zooms for someone on the other.
WHEEL_ACTIONS = ("zoom", "scroll")
DEFAULT_WHEEL_ACTION = "zoom"

#: Viewport pixels one notch of the wheel walks in "scroll". A trackpad
#: sends pixels of its own and is passed through untouched.
WHEEL_SCROLL_STEP = 60.0

#: The key that carries each modifier, so a press or release *during* a drag
#: can be read as the modifier going down or coming up. A key event's own
#: modifiers() is no help for the key being pressed — whether it already
#: counts itself varies — so the key is what says which way this went.
_MODIFIER_KEYS = {
    Qt.Key_Control: Qt.ControlModifier,
    Qt.Key_Alt: Qt.AltModifier,
    Qt.Key_Shift: Qt.ShiftModifier,
}

# How far past the outermost item the scrollable span reaches, per side.
# The scroll bars map the whole span onto their length, so this — not a
# world-sized rect — is what decides how fast they scroll: fitted to the
# flow, one pixel of bar is one pixel of canvas. (Kept here rather than in
# scene.py because center_on_scene needs it and scene.py imports this
# module's neighbours.)
SCENE_MARGIN = 1200.0


def edge_scroll_delta(rect: QRect, pos: QPoint,
                      margin: float = EDGE_SCROLL_MARGIN,
                      speed: float = EDGE_SCROLL_SPEED) -> QPointF:
    """The pan to apply because `pos` sits in an edge band of `rect`, or a
    null point from the middle.

    The result is in viewport pixels, ready for scroll_by — the direction
    the *canvas content* slides, so holding at the left border yields a
    positive dx (what lay off-screen to the left comes into view). Each axis
    is decided on its own, so a corner scrolls both ways; deeper into a band
    scrolls faster, so slowing down is how you stop.
    """
    def push(depth: float) -> float:
        return speed * max(0.0, 1.0 - depth / margin)

    dx = dy = 0.0
    if pos.x() < margin:
        dx = push(pos.x())
    elif rect.width() - pos.x() < margin:
        dx = -push(rect.width() - pos.x())
    if pos.y() < margin:
        dy = push(pos.y())
    elif rect.height() - pos.y() < margin:
        dy = -push(rect.height() - pos.y())
    return QPointF(dx, dy)


class PaintStats:
    """How long this view is taking to draw itself.

    A ring of recent frame times, filled by paintEvent. The measurement costs
    two clock reads per frame, which is why it is always on rather than
    something the stats window switches: a diagnostic you have to enable
    before reproducing the problem is one you never have when you need it.

    Frames are only produced when something asks for a repaint, so a still
    canvas records nothing and `fps` is "how fast it redraws while it is
    redrawing", not a running frame rate.
    """

    def __init__(self, window: int = PAINT_WINDOW) -> None:
        self._frames: deque = deque(maxlen=window)
        self.total = 0            # frames drawn since the view opened

    def record(self, seconds: float) -> None:
        self._frames.append(seconds)
        self.total += 1

    def reset(self) -> None:
        self._frames.clear()

    def recent(self) -> list:
        """The window itself, oldest first — for anything that wants the
        shape rather than the average."""
        return list(self._frames)

    @property
    def samples(self) -> int:
        return len(self._frames)

    @property
    def avg_ms(self) -> float:
        return 1000 * sum(self._frames) / len(self._frames) if self._frames else 0.0

    @property
    def worst_ms(self) -> float:
        return 1000 * max(self._frames) if self._frames else 0.0

    @property
    def fps(self) -> float:
        """Frames a second the view could sustain at this cost — a ceiling,
        not an observed rate."""
        avg = self.avg_ms
        return 1000.0 / avg if avg > 0 else 0.0


class ZoomPanGraphicsView(QGraphicsView):
    zoom_changed = Signal(float)   # the new zoom factor (1.0 = 100%)

    def __init__(self, scene, parent=None) -> None:
        super().__init__(scene, parent)

        # The part of the scene on screen changed: a card that was skipped
        # while out of sight (scene.defer_refresh) may be in or near sight
        # now. First, because centerOn and resizes below already scroll.
        # Coalesced, so a pan asks once when it stops, not once per pixel;
        # ui.catch_up then waits for the view to stay still before it
        # rebuilds anything.
        self._area_settle = QTimer(self)
        self._area_settle.setSingleShot(True)
        self._area_settle.setInterval(60)
        self._area_settle.timeout.connect(self._on_area_settled)
        self._last_shown = None
        # SmoothPixmapTransform matters for the embedded figure/webview
        # cards: without it any zoomed raster is scaled nearest-neighbor
        # and reads as pixelated instead of merely soft
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing
                            | QPainter.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.setResizeAnchor(QGraphicsView.NoAnchor)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setViewportUpdateMode(QGraphicsView.BoundingRectViewportUpdate)
        self.paint_stats = PaintStats()
        # The view frozen where it stands — no zoom, no pan, no rubber band,
        # no scroll bars (a locked dashboard page sets this; see
        # set_navigation_locked). The scene underneath is untouched, so
        # everything embedded in it still takes input.
        self.navigation_locked = False
        self._scrollbars_enabled = False
        self._rubber_band_mode = DEFAULT_RUBBER_BAND_MODE
        self._rubber_band_invert_key = DEFAULT_RUBBER_BAND_INVERT_KEY
        # a drag running under the held-modifier override, so the release
        # knows to put the standing mode back
        self._rubber_band_inverted = False
        # the frames a band in progress found already selected (see
        # _drop_grazed_frames); empty between drags
        self._band_held_frames: frozenset = frozenset()
        self._apply_rubber_band_mode()
        self._left_drag_mode = DEFAULT_LEFT_DRAG_MODE
        self._wheel_action = DEFAULT_WHEEL_ACTION
        self._panning = False
        self._pan_last = QPointF()
        # which button started the pan, so its own release ends it, and how
        # far it has travelled, so a left-drag pan that never moved can still
        # be read as the click it was
        self._pan_button = Qt.MiddleButton
        self._pan_travel = 0.0
        self._space_held = False
        # Where a deliberate pan last took the view, in scene units — see
        # parked_rect. Null until the first pan.
        self._parked = QRectF()
        self.centerOn(0, 0)

        # figure cards re-render at the new resolution once zooming pauses —
        # not per wheel tick, which would redraw every figure continuously
        self._zoom_settle = QTimer(self)
        self._zoom_settle.setSingleShot(True)
        self._zoom_settle.setInterval(150)
        self._zoom_settle.timeout.connect(self._on_zoom_settled)

    def _on_area_settled(self) -> None:
        fit_caches(self)
        scene = self.scene()
        if scene is not None and hasattr(scene, "resume_deferred"):
            scene.resume_deferred()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        catch_up.stirred()
        self._area_settle.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._area_settle.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._area_settle.start()

    def _on_zoom_settled(self) -> None:
        self._area_settle.start()
        scene = self.scene()
        if scene is not None and hasattr(scene, "refresh_render_ratios"):
            scene.refresh_render_ratios()

    def _apply_lod(self) -> None:
        """Push the new zoom to the scene right away (not gated by the zoom
        settle timer) so nodes hide their ports/widgets and flatten as soon
        as they cross the scene's lod_threshold, keeping large graphs
        responsive mid-zoom (see NodeGraphScene.lod_enabled/lod_threshold,
        user-configurable via Settings > Canvas)."""
        scene = self.scene()
        if scene is not None and hasattr(scene, "set_lod"):
            scene.set_lod(self.zoom)

    # ----------------------------------------------------------------- zoom

    @property
    def zoom(self) -> float:
        return self.transform().m11()

    def viewport_centre(self) -> QPointF:
        """The scene point in the middle of the viewport.

        `QRect::center()` on the viewport **truncates** — the middle of a
        900px-wide widget comes back as 449, not 449.5 — so the point it
        maps to is half a pixel up and left of the real centre. Read once
        that is invisible. Fed back in it is not: `centerOn` is asked for a
        point half a pixel off, lands a whole scroll step away, and doing
        that on every save/open cycle walked a restored canvas 2.5 scene
        units to the left each time (0.1.15 #4). A float rect has the
        centre it actually has.
        """
        return self.mapToScene(
            self.viewport().rect()).boundingRect().center()

    def _zoom_updated(self) -> None:
        self._apply_lod()
        self._zoom_settle.start()
        self.zoom_changed.emit(self.zoom)

    def set_zoom(self, value: float) -> None:
        """Jump to an absolute zoom factor, keeping the view centre put."""
        if self.navigation_locked:
            return
        value = max(ZOOM_MIN, min(ZOOM_MAX, value))
        factor = value / self.zoom
        if math.isclose(factor, 1.0):
            return
        center = self.viewport_centre()
        self.scale(factor, factor)
        self.centerOn(center)
        self._zoom_updated()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._scrollable_widget_at(event.position().toPoint()) is not None:
            # a table/list card under the cursor can scroll — let the scene
            # deliver the wheel to its proxy widget instead of zooming. When
            # the widget is already at the end of its range it ignores the
            # tick and QGraphicsView falls back to scrolling the view's own
            # (hidden) scrollbars, panning the canvas out from under the
            # cursor; pin them so the card swallows the tick instead.
            hbar, vbar = self.horizontalScrollBar(), self.verticalScrollBar()
            h, v = hbar.value(), vbar.value()
            super().wheelEvent(event)
            hbar.setValue(h)
            vbar.setValue(v)
            event.accept()
            return
        if self.navigation_locked:
            # Swallowed rather than passed up: QGraphicsView's own handler
            # would scroll the view instead, which is the same accident by a
            # different route. Note the branch above it, which runs first —
            # a table or a web view under the cursor still gets its wheel,
            # because a locked page is one being *used*.
            event.accept()
            return
        if (self._wheel_action == "scroll"
                and not (event.modifiers() & Qt.ControlModifier)):
            self._wheel_scroll(event)
            return
        factor = 1.15 ** (event.angleDelta().y() / 120.0)
        new_zoom = max(ZOOM_MIN, min(ZOOM_MAX, self.zoom * factor))
        factor = new_zoom / self.zoom
        if math.isclose(factor, 1.0):
            return
        pos = event.position().toPoint()
        before = self.mapToScene(pos)
        self.scale(factor, factor)
        after = self.mapToScene(pos)
        delta = after - before
        self.translate(delta.x(), delta.y())
        self._zoom_updated()

    def _wheel_scroll(self, event: QWheelEvent) -> None:
        """Walk the canvas instead of zooming it — the "scroll" wheel action.

        A trackpad's pixelDelta is taken as it comes, so a two-finger glide
        moves the canvas the distance the fingers moved; a mouse's notches
        are worth WHEEL_SCROLL_STEP each. Shift swings a vertical wheel
        sideways, for the mouse that only has the one wheel — platforms that
        do that swing themselves send an x delta already, and it is left
        alone."""
        pixels = event.pixelDelta()
        if not pixels.isNull():
            dx, dy = float(pixels.x()), float(pixels.y())
        else:
            angle = event.angleDelta()
            dx = angle.x() / 120.0 * WHEEL_SCROLL_STEP
            dy = angle.y() / 120.0 * WHEEL_SCROLL_STEP
        if event.modifiers() & Qt.ShiftModifier and not dx:
            dx, dy = dy, 0.0
        if dx or dy:
            self.scroll_by(dx, dy)
        event.accept()

    def set_wheel_action(self, action: str) -> None:
        """What a plain wheel tick does: "zoom" about the cursor, or
        "scroll" the canvas up and down (Ctrl+wheel then zooms)."""
        self._wheel_action = (action if action in WHEEL_ACTIONS
                              else DEFAULT_WHEEL_ACTION)

    def set_left_drag_mode(self, mode: str) -> None:
        """What a left-drag on empty canvas does: draw a selection "band",
        or "pan" the canvas (Ctrl or Shift then draws the band)."""
        self._left_drag_mode = (mode if mode in LEFT_DRAG_MODES
                                else DEFAULT_LEFT_DRAG_MODE)

    def _scrollable_widget_at(self, pos) -> QWidget | None:
        """The embedded widget under the viewport point that could consume a
        wheel tick — a scroll area with actual scroll range, a scrollbar
        itself, or a web view (folium/Leaflet and friends handle their own
        wheel-zoom/pan internally, regardless of Qt scroll range). Painted
        cards and widgets whose content fits return None so the canvas keeps
        zoom-to-cursor."""
        scene_pos = self.mapToScene(pos)
        for item in self.items(pos):
            if not isinstance(item, QGraphicsProxyWidget):
                continue
            widget = item.widget()
            if widget is None:
                continue
            # proxy-local coordinates are widget coordinates; mapFromScene
            # already folds in any proxy.setScale card-fitting transform
            local = item.mapFromScene(scene_pos).toPoint()
            child = widget.childAt(local) or widget
            while child is not None:
                if isinstance(child, QScrollBar):
                    return child
                if (isinstance(child, QAbstractScrollArea)
                        and self._has_scroll_range(child)):
                    return child
                if QWebEngineView is not None and isinstance(
                        child, QWebEngineView):
                    return child
                child = child.parentWidget()
        return None

    @staticmethod
    def _has_scroll_range(area: QAbstractScrollArea) -> bool:
        return any(bar.maximum() > bar.minimum()
                   for bar in (area.verticalScrollBar(),
                               area.horizontalScrollBar())
                   if bar is not None)

    def fit_items(self, items) -> None:
        """Fit the given graphics items in view with a margin."""
        if not items or self.navigation_locked:
            return
        rect = QRectF()
        for item in items:
            rect = rect.united(item.sceneBoundingRect())
        rect.adjust(-60, -60, 60, 60)
        self._parked = QRectF()   # a fit replaces the last pan's spot
        self.fitInView(rect, Qt.KeepAspectRatio)
        if self.zoom > 1.5:  # don't over-zoom on a single item
            factor = 1.5 / self.zoom
            self.scale(factor, factor)
        self._zoom_updated()

    # ------------------------------------------------------------------ pan

    def _start_pan(self, event: QMouseEvent) -> None:
        self._panning = True
        self._pan_button = event.button()
        self._pan_last = event.position()
        self._pan_travel = 0.0
        self.setCursor(Qt.ClosedHandCursor)
        event.accept()

    def _left_drag_pans(self, event: QMouseEvent) -> bool:
        """Whether this left press should take hold of the canvas.

        Only in "pan" mode, only with neither band modifier held, only while
        the view is otherwise in its ordinary state (a space-pan or a locked
        page has its own answer), and only over canvas — a press on a node,
        a tile, a wire or a frame's title bar belongs to that item."""
        if (self._left_drag_mode != "pan" or self.navigation_locked
                or self.dragMode() != QGraphicsView.RubberBandDrag):
            return False
        if event.modifiers() & PAN_BAND_MODIFIERS:
            return False
        return self._press_lands_on_canvas(event.position().toPoint())

    def _press_lands_on_canvas(self, pos: QPoint) -> bool:
        """Nothing under this viewport point wants the press.

        A frame is the awkward one: its box covers half the screen but only
        its title bar is the frame — the body is the canvas inside it, and
        it says so by ignoring presses there (FrameItem.chrome_at). Asking
        the item the same question keeps a pan working in the middle of a
        frame, which is where most of a real flow's empty canvas is."""
        scene_pos = self.mapToScene(pos)
        for item in self.items(pos):
            chrome_at = getattr(item, "chrome_at", None)
            if callable(chrome_at) and not chrome_at(item.mapFromScene(scene_pos)):
                continue
            return False
        return True

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # what may start a pan or a card drag, and a card may have been added
        # or resized since the view last settled
        fit_caches(self, on_screen=True)
        if event.button() == Qt.MiddleButton and not self.navigation_locked:
            self._start_pan(event)
            return
        if (event.button() == Qt.LeftButton and self._space_held
                and self._press_lands_on_canvas(event.position().toPoint())):
            # Space-drag pans by hand rather than through Qt's
            # ScrollHandDrag, which moves the scroll bars and so stops at
            # the span's edge (flograph issue #111)
            self._start_pan(event)
            return
        if event.button() == Qt.LeftButton and self._left_drag_pans(event):
            self._start_pan(event)
            return
        banding = (event.button() == Qt.LeftButton
                   and self.dragMode() == QGraphicsView.RubberBandDrag)
        if banding:
            self._sync_rubber_band_override(
                self._invert_key_held(event.modifiers()))
        super().mousePressEvent(event)
        if banding:
            # *after* the press, which is where Qt drops the old selection
            # unless a modifier says to keep it — so this holds what the band
            # is adding to, and nothing it is replacing
            self._band_held_frames = frozenset(self._selected_frames())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._panning and not event.buttons() & self._pan_button:
            # the button came up somewhere else — a menu opened mid-pan
            # took its release — so no release handler will end this pan.
            # Left alone the canvas follows the bare pointer until the
            # button is clicked again.
            self.cancel_pan()
        if self._panning:
            delta = event.position() - self._pan_last
            self._pan_last = event.position()
            self._pan_travel += abs(delta.x()) + abs(delta.y())
            self._pan_view(delta.x(), delta.y())
            event.accept()
            return
        # before the base class: the mode has to be right for the selection
        # it is about to build, and the modifier may have moved since the
        # press or since the last move
        if self.dragMode() == QGraphicsView.RubberBandDrag:
            self._sync_rubber_band_override(
                self._invert_key_held(event.modifiers()))
        super().mouseMoveEvent(event)
        # after it: that is the call that (re)builds the band's selection,
        # and this drops the part of it the mode does not want
        if self.effective_rubber_band_mode() == "frames":
            self._drop_grazed_frames()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._panning and event.button() == self._pan_button:
            self._panning = False
            if self._space_held:
                self.setCursor(Qt.OpenHandCursor)
            else:
                self.unsetCursor()
            if (event.button() == Qt.LeftButton
                    and self._pan_travel <= PAN_CLICK_SLOP):
                # a click, not a pan. The press was swallowed before the base
                # class could drop the selection, and dropping it is what a
                # click on empty canvas is for.
                scene = self.scene()
                if scene is not None:
                    scene.clearSelection()
            event.accept()
            return
        super().mouseReleaseEvent(event)
        # after the base class, which is the call that turns the band into a
        # selection — restoring the standing mode first would decide the drag
        # by the setting rather than by the key that was held for it
        if event.button() == Qt.LeftButton:
            self._clear_rubber_band_override()
            self._band_held_frames = frozenset()

    def cancel_pan(self) -> None:
        """Drop a drag pan that never got its release — the graph
        being replaced under it, focus lost mid-drag — so the grab cursor
        doesn't stick. Safe to call when nothing is panning."""
        if self._panning:
            self._panning = False
            self.unsetCursor()

    def scroll_by(self, dx: float, dy: float) -> None:
        """Pan by viewport pixels — the same motion as a middle-drag pan,
        without needing a mouse move to carry it (edge-scroll ticks)."""
        self._pan_view(dx, dy)

    def parked_rect(self) -> QRectF:
        """Where the user last panned this view to, as a scene rect — null
        if they never have.

        The content-fitted span keeps it reachable (see
        ContentFittedSceneRect._fit_scene_rect). It is set only by a
        deliberate pan, never by reading the live viewport inside a refit,
        so it cannot feed back into the span the way the visible rect did
        (the creep that docstring describes)."""
        return QRectF(self._parked)

    def _pan_view(self, dx: float, dy: float) -> None:
        """Pan by viewport pixels, stretching the scrollable span first so
        the move is never clamped at the edge of the flow.

        flograph issue #111: with the scroll bars on, the span is fitted to
        the flow plus a margin and the view cannot scroll outside it, so a
        drag ran into a wall a margin past the last node. A pan is the user
        saying where to look, so the span follows the pan — the bars are
        the pan's servant, not its fence — and shrinks back as the view
        returns to the flow."""
        sx, sy = dx / self.zoom, dy / self.zoom
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        # translate(+x) slides the scene right, i.e. the view looks left
        self._parked = visible.translated(-sx, -sy)
        scene = self.scene()
        if hasattr(scene, "reach_rect"):
            scene.reach_rect(self._parked)
        self.translate(sx, sy)

    def center_on_scene(self, pos) -> None:
        """Centre the view on a point or an item (centreOn accepts both),
        first stretching the scrollable span to reach if it must — the view
        cannot scroll outside its sceneRect, so a jump aimed past it would
        land short of centre. The debounced refit keeps whatever the views
        are looking at inside the span, so this stretch holds."""
        scene = self.scene()
        if hasattr(scene, "flush_rect_fit"):
            rect_fn = getattr(pos, "sceneBoundingRect", None)
            if callable(rect_fn):
                target = rect_fn().center()
            else:
                target = QPointF(pos.x(), pos.y())
            span = scene.sceneRect()
            if not span.contains(target):
                # room to actually centre it — the target plus what the
                # viewport shows around it, plus a margin's slack so the
                # exact edge isn't sitting on an integer scroll step
                pad = SCENE_MARGIN + max(
                    self.viewport().width(),
                    self.viewport().height()) / (2 * self.zoom)
                grown = span.united(QRectF(
                    target.x() - pad, target.y() - pad, 2 * pad, 2 * pad))
                scene.setSceneRect(grown)
        # a jump replaces wherever the last pan parked the view
        self._parked = QRectF()
        self.centerOn(pos)
        # refit right away rather than after the debounce: the fit keeps
        # whatever the views are looking at, and we are looking somewhere
        # new — this makes the reach above permanent instead of something
        # a racing refit could clamp back mid-gesture
        if hasattr(scene, "flush_rect_fit"):
            scene.flush_rect_fit()

    def set_rubber_band_mode(self, mode: str) -> None:
        """What a drag-select has to do to an item to catch it — one of
        RUBBER_BAND_MODES. See the note there for what the three mean."""
        self._rubber_band_mode = (mode if mode in RUBBER_BAND_MODES
                                  else DEFAULT_RUBBER_BAND_MODE)
        self._apply_rubber_band_mode()

    def set_rubber_band_invert_key(self, name: str) -> None:
        """Which modifier, held as a drag-select starts, gives you the other
        mode for that one drag. "none" turns the override off."""
        self._rubber_band_invert_key = (
            name if name in RUBBER_BAND_INVERT_KEYS
            else DEFAULT_RUBBER_BAND_INVERT_KEY)

    def effective_rubber_band_mode(self) -> str:
        """The rule the band in progress is actually going by — the setting,
        or its opposite while the invert modifier is being held. Holding it
        means "everything I brush" from either of the two stricter modes, and
        "only what I go right round" from the loosest."""
        if not self._rubber_band_inverted:
            return self._rubber_band_mode
        return "contain" if self._rubber_band_mode == "touch" else "touch"

    def _apply_rubber_band_mode(self, inverted: bool = False) -> None:
        self._rubber_band_inverted = inverted
        # "frames" rides on Qt's touch rule and drops the frames the band
        # failed to swallow afterwards (see _drop_grazed_frames) — Qt itself
        # has no per-item-kind setting.
        self.setRubberBandSelectionMode(
            Qt.ContainsItemShape
            if self.effective_rubber_band_mode() == "contain"
            else Qt.IntersectsItemShape)

    def _selected_frames(self) -> list:
        scene = self.scene()
        if scene is None:
            return []
        from .frame_item import FrameItem

        return [item for item in scene.selectedItems()
                if isinstance(item, FrameItem)]

    def _drop_grazed_frames(self) -> None:
        """Take back the frames the band only grazed, leaving everything else
        Qt selected alone. Runs after each move of a band in "frames" mode:
        Qt rebuilds the whole selection on every move, so the last word is
        always this one's.

        Frames that were already selected when the band started are left
        alone — a Ctrl-drag adds to a selection, and taking back something
        the band never claimed would be a deselect nobody asked for."""
        band = self.rubberBandRect()
        if band.isNull():
            return
        scene = self.scene()
        if scene is None:
            return
        from .frame_item import FrameItem

        area = self.mapToScene(band).boundingRect()
        for item in scene.selectedItems():
            if (isinstance(item, FrameItem)
                    and item not in self._band_held_frames
                    and not area.contains(item.sceneBoundingRect())):
                item.setSelected(False)

    def _sync_rubber_band_override(self, held: bool) -> bool:
        """Point the band at the rule the modifier currently asks for, and
        say whether that changed anything.

        Tracked for as long as the band is being drawn rather than settled at
        the press: pressing the key half way through a drag is how you ask to
        see what the other rule would catch, and letting go is how you take it
        back, so the band has to answer while you hold it."""
        if held == self._rubber_band_inverted:
            return False
        self._apply_rubber_band_mode(inverted=held)
        return True

    def _invert_key_held(self, modifiers) -> bool:
        key = RUBBER_BAND_INVERT_KEYS.get(self._rubber_band_invert_key,
                                          Qt.NoModifier)
        return key != Qt.NoModifier and bool(modifiers & key)

    def _band_is_live(self) -> bool:
        return (self.dragMode() == QGraphicsView.RubberBandDrag
                and not self.rubberBandRect().isNull())

    def _rebuild_band_selection(self, modifiers) -> None:
        """Re-decide what the band currently covers, without waiting for the
        mouse to move.

        Qt only recomputes a rubber band's selection on a mouse move, so a
        key pressed while the pointer is held still would otherwise do
        nothing visible until you jiggled the mouse. This is the same call Qt
        makes from its own move handler — including its rule that Ctrl or
        Shift adds rather than replaces — so a band that is re-decided by the
        key and one that is re-decided by the next move agree."""
        band = self.rubberBandRect()
        scene = self.scene()
        if band.isNull() or scene is None:
            return
        path = QPainterPath()
        path.addPolygon(self.mapToScene(band))
        adding = bool(modifiers & (Qt.ControlModifier | Qt.ShiftModifier))
        scene.setSelectionArea(
            path,
            Qt.AddToSelection if adding else Qt.ReplaceSelection,
            self.rubberBandSelectionMode(),
            self.viewportTransform())
        if self.effective_rubber_band_mode() == "frames":
            self._drop_grazed_frames()

    def _modifier_changed_mid_band(self, event: QKeyEvent,
                                   pressed: bool) -> None:
        """A modifier went down or came up. If it is the invert key and a
        band is being drawn, flip the rule and re-decide there and then."""
        modifier = _MODIFIER_KEYS.get(event.key())
        if modifier is None or not self._band_is_live():
            return
        if not self._invert_key_held(modifier):
            return
        if self._sync_rubber_band_override(pressed):
            # the modifiers as they are *after* this key event, which is what
            # decides add-vs-replace on the rebuild
            modifiers = event.modifiers() | modifier if pressed \
                else event.modifiers() & ~modifier
            self._rebuild_band_selection(modifiers)

    def _clear_rubber_band_override(self) -> None:
        if self._rubber_band_inverted:
            self._apply_rubber_band_mode()

    def set_scrollbars_enabled(self, enabled: bool) -> None:
        """Show the horizontal and vertical scroll bars. The canvas pans
        freely by drag and wheel either way; the bars are a where-am-I and
        a drag handle for people who want one, not the mechanism."""
        self._scrollbars_enabled = bool(enabled)
        self._apply_scrollbar_policy()

    def _apply_scrollbar_policy(self) -> None:
        """The setting, minus anything the lock overrules — kept in one
        place because the two arrive independently: the window pushes the
        preference at every view whenever it changes, and would otherwise
        put the bars back on a page that has none to offer."""
        show = self._scrollbars_enabled and not self.navigation_locked
        bars = show and not self._scrollbars_overruled()
        policy = Qt.ScrollBarAsNeeded if bars else Qt.ScrollBarAlwaysOff
        self.setHorizontalScrollBarPolicy(policy)
        self.setVerticalScrollBarPolicy(policy)
        # The span only needs fitting when there are bars to keep proportional;
        # with them off it stays world-sized so a drag pan is never walled in
        # at the edge of the flow (see ContentFittedSceneRect.set_rect_fitted).
        scene = self.scene()
        if hasattr(scene, "set_rect_fitted"):
            scene.set_rect_fitted(show)

    def _scrollbars_overruled(self) -> bool:
        """Hide the bars for a while without touching the setting or the
        scene's span -- a subclass's moment (a maximized dashboard tile)
        rather than the user's preference."""
        return False

    def _restore_drag_mode(self) -> None:
        self.setDragMode(QGraphicsView.NoDrag if self.navigation_locked
                         else QGraphicsView.RubberBandDrag)

    def set_navigation_locked(self, locked: bool) -> None:
        """Freeze the view: no zoom, no pan, no rubber band, no scroll bars.

        Not a read-only mode — the *scene* is untouched, so every widget in
        it still takes input. This is only about the viewport: the surface
        stops behaving like an infinite canvas and starts behaving like a
        page, which is what a finished dashboard is. Everything a canvas
        offers here — zoom to cursor, middle-drag, space-drag, the rubber
        band, the bars — is a way of rearranging your view of something you
        are still building, and there is nothing left to build.
        """
        self.navigation_locked = bool(locked)
        if self.navigation_locked:
            self._space_held = False
            self._panning = False
            self.unsetCursor()
            # And take the viewport's cursor back, which is not the same
            # thing. An item with a cursor sets it *on the viewport*, and
            # the viewport only gets it back when the mouse moves off that
            # item — so locking a page from the tab menu, with the pointer
            # nowhere near it, leaves whatever the last tile asked for
            # painted on for good. That was a four-way move cursor over
            # every card of a locked dashboard, on every part of it that
            # had no widget of its own to say otherwise.
            self.viewport().setCursor(Qt.ArrowCursor)
        else:
            self.viewport().unsetCursor()
        self._restore_drag_mode()
        self._apply_scrollbar_policy()

    # ------------------------------------------------------------ keyboard

    def _proxy_widget_has_focus(self) -> bool:
        """True when an embedded widget (note editor, table cell) is focused
        and should receive keys instead of the canvas shortcuts.

        A click on a card's body makes its proxy the focus item even when
        nothing inside can take focus — a slicer or table that hasn't run
        shows only a placeholder label — and Delete then went to a widget
        that wasn't there. So a widget inside must actually hold focus."""
        item = self.scene().focusItem()
        if not isinstance(item, QGraphicsProxyWidget):
            return False
        widget = item.widget()
        return widget is not None and widget.focusWidget() is not None

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (not self._proxy_widget_has_focus()
                and not self.navigation_locked
                and event.key() == Qt.Key_Space and not event.isAutoRepeat()):
            self._space_held = True
            self.setDragMode(QGraphicsView.ScrollHandDrag)
            event.accept()
            return
        if not event.isAutoRepeat():
            self._modifier_changed_mid_band(event, pressed=True)
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key_Space and not event.isAutoRepeat():
            self._end_space_pan()
            event.accept()
            return
        if not event.isAutoRepeat():
            self._modifier_changed_mid_band(event, pressed=False)
        super().keyReleaseEvent(event)

    def _end_space_pan(self) -> None:
        """Leave space-pan and restore the normal cursor. Space's key-release
        can be swallowed when a popup steals focus or the window deactivates
        mid-pan; without this the open-hand ScrollHandDrag cursor sticks."""
        if not self._space_held:
            return
        self._space_held = False
        self._restore_drag_mode()
        self.unsetCursor()

    def focusOutEvent(self, event) -> None:
        self._end_space_pan()
        super().focusOutEvent(event)

    def leaveEvent(self, event) -> None:
        self._end_space_pan()
        super().leaveEvent(event)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.ActivationChange and not self.isActiveWindow():
            self._end_space_pan()
        super().changeEvent(event)

    # --------------------------------------------------------------- paint

    def paintEvent(self, event) -> None:
        started = time.perf_counter()
        super().paintEvent(event)
        self.paint_stats.record(time.perf_counter() - started)
        # Panning here is translate(), which no virtual reports, so the paint
        # is where a moved or zoomed view is noticed: a different transform
        # or viewport size than last time means a different part of the
        # scene is on screen (see _area_settle).
        shown = (self.viewportTransform(), self.viewport().size())
        if shown != self._last_shown:
            self._last_shown = shown
            catch_up.stirred()
            self._area_settle.start()

    # ------------------------------------------------------------------ bg

    def background_colour(self):
        """What the canvas is painted with under its grid. A dashboard page
        with a background of its own answers differently."""
        return theme.CANVAS_BG

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        painter.fillRect(rect, self.background_colour())
        from .grid import grid_step, grid_visible
        if not grid_visible(self.scene()):
            return  # grid hidden; snapping (a scene preference) is untouched
        fine = grid_step(self.scene())  # follows the chosen snap resolution
        fine_colour, coarse_colour = self.grid_colours()
        if self.zoom >= FINE_GRID_LOD:
            self._draw_grid(painter, rect, fine, fine_colour)
        self._draw_grid(painter, rect, GRID_COARSE, coarse_colour)

    def grid_colours(self) -> tuple:
        """(fine, coarse) grid line colours — the theme's, drawn for its
        dark canvas. A view with a background of its own answers to suit."""
        return theme.GRID_FINE, theme.GRID_COARSE

    @staticmethod
    def _draw_grid(painter: QPainter, rect: QRectF, step: float, color) -> None:
        painter.setPen(QPen(color, 0))
        x = math.floor(rect.left() / step) * step
        while x < rect.right():
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += step
        y = math.floor(rect.top() / step) * step
        while y < rect.bottom():
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += step
