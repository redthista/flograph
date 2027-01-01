"""TileItem: one visual element placed on a dashboard page — a live view of
a node's cached output (figure, table, plotly chart), an editable Table
node grid, or an Action Button.

The content widget is persistent: refresh_content() pushes new data into it
rather than rebuilding, so re-runs never recreate webviews or table views.
A tile whose node was deleted shows a placeholder instead of vanishing —
undoing the delete brings the content back."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QGraphicsItem, QGraphicsObject, QGraphicsProxyWidget, QHBoxLayout, QLabel,
    QTableView, QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)

from flograph import sources
from flograph.core import perf
from flograph.core import NodeStatus, Tile
from flograph.core.app_facts import state_for
from flograph.core.reportlinks import card_text
from flograph.core.tile_style import (CARD_LOOK, NOTE_LOOK, TRANSPARENT,
                                      resolve)

from .. import theme
from ..data_table import DataTableView
from ..proxy_cache import UNCACHED_KINDS, cache_proxy
from ..canvas.grid import (
    EDGE_MARGIN, grid_step, snap, snap_point, snapping_active,
)
from ..canvas.node_item import (
    BUTTON_H, BUTTON_W, card_kind, kpi_caption, kpi_text,
)
from ..canvas.popup_lift import stacked_z
from ..canvas.stacking import FULLSCREEN_TILE_Z, z_for
from ..slicer_list import SlicerPanel
from ..stopped import nothing_to_show, stopped_step
from flograph.ui import theme as _theme  # noqa: E402

# card kinds that can be placed on a dashboard page
TILE_ABLE_KINDS = frozenset({
    "webview", "figure", "table_viewer", "kpi", "slicer", "button", "grid",
    "control", "form", "report", "image", "pdf", "wiki", "note",
    "pagelinks"})


def is_tile_able(node) -> bool:
    """Whether a node can be placed on a dashboard page as a tile."""
    return card_kind(node) in TILE_ABLE_KINDS


def _stale_badge(updating: bool, stopped: bool) -> tuple[str, QColor]:
    """UPDATING in the theme's "running" blue, STALE in its "inputs moved"
    amber, and STOPPED in its "failed" red where another run ends the same
    way -- read at paint time, so a theme switch reaches them and a light
    theme gets an amber dark enough to read on a white tile."""
    if updating:
        return "UPDATING", theme.color("status", "running")
    if stopped:
        return "STOPPED", theme.color("status", "error")
    return "STALE", theme.color("canvas", "PIN_STALE")

class MaximizedReport(QTextBrowser):
    """A report tile blown up to fill the page.

    It exists as its own class only to own the animator driving its cloned
    document: the view throws this widget away when the tile is restored,
    and the movies have to be stopped *before* the document they write into
    goes with it. `dispose()` is the contract DashboardView calls on the way
    out; hiding — switching pages, say — just pauses.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._animator = None

    def set_animator(self, animator) -> None:
        self._animator = animator
        animator.set_playing(not self.isHidden())

    def dispose(self) -> None:
        if self._animator is not None:
            self._animator.dispose()
            self._animator = None

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._animator is not None:
            self._animator.set_playing(True)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if self._animator is not None:
            self._animator.set_playing(False)


TITLE_H = 24.0
HANDLE = 14.0
MIN_W, MIN_H = 160.0, 90.0
FS_BTN = 16.0  # the maximize/restore glyph box at the right of the title bar
# A tile formatted with no title bar still has to be moved while the page
# is being arranged: this strip along its top appears under the pointer and
# drags it (see TileItem.grip_live).
GRIP_H = 14.0
# Room outside the tile a drop shadow is drawn into.
SHADOW_PAD = 12.0
# Kinds that draw their own face and take no format: a button is the
# button, a strip of page links is its buttons.
STYLE_FREE_KINDS = frozenset({"button", "pagelinks"})

# Kinds with nothing to enlarge: an Action Button is a fixed-size trigger,
# a Note is a line of text beside something else, and a tile whose node was
# deleted only has the placeholder to show.
NO_FULLSCREEN_KINDS = frozenset({"button", "note", "pagelinks", "missing"})

# A Note has no title bar and no widget, so it can be as small as its text:
# a one-line heading is far shorter than the smallest card. Page Links is
# the same — a strip of buttons with nothing on top of it.
NOTE_MIN_W, NOTE_MIN_H = 80.0, 36.0
PAGE_LINKS_MIN_W, PAGE_LINKS_MIN_H = 80.0, 32.0

RUN_PROMPT = "Run the flow to populate this tile."
REFRESH_PROMPT = "Nothing to show here yet. Press Refresh."
MISSING_NODE = ("The node behind this tile was deleted.\n"
                "Select the tile and press Delete to remove it.")
NOTHING_TO_SHOW = "The node behind this tile has nothing to show here."


def default_tile_port(node) -> Optional[str]:
    """The output port a tile of this node renders — its first declared output
    ("figure"/"table"/"spec"/"value"/"view", per the node's own ports)."""
    if card_kind(node) in ("webview", "figure", "table_viewer", "kpi", "grid",
                          "report", "image", "pdf"):
        return node.spec.outputs[0].name if node.spec.outputs else None
    # action buttons have no ports; slicer tiles show upstream options, not
    # their own (already filtered) output; a control tile is the input itself
    return None


def has_nothing_to_show(tile: Tile, node) -> bool:
    """Whether no run can fill a tile: an update of a component may have put
    a plain step there, without the output that the tile showed."""
    return not (is_tile_able(node) or node.spec.broken
                or tile.port and node.spec.output(tile.port))


def default_tile_size(node) -> tuple[float, float]:
    """Buttons land at their canvas size; everything else gets a card."""
    kind = card_kind(node)
    if kind == "button":
        return (BUTTON_W, BUTTON_H)
    if kind == "note":
        # the card's own width and as tall as its text, so a heading lands
        # as a heading rather than as a box of empty card
        from ..canvas.node_item import NOTE_PAD, note_document
        width = max(NOTE_MIN_W, float(node.params.get("width", 280) or 280))
        height = float(node.params.get("height", 0) or 0) or (
            note_document(node.params.get("text", ""),
                          width - 2 * NOTE_PAD).size().height()
            + 2 * NOTE_PAD)
        return (width, max(NOTE_MIN_H, float(round(height))))
    if kind == "pagelinks":
        # the card's own size: a strip of links is a strip wherever it goes
        return (max(PAGE_LINKS_MIN_W, float(node.params.get("width", 480) or 480)),
                max(PAGE_LINKS_MIN_H, float(node.params.get("height", 44) or 44)))
    if kind == "kpi":
        return (220.0, 120.0)
    if kind == "slicer":
        # a dropdown slicer is one button, and dropping it onto a page as a
        # 260px-tall tile of empty card is most of the reason to reach for
        # the other two layouts
        if str(node.params.get("layout", "list") or "list") == "dropdown":
            return (240.0, 80.0)
        return (200.0, 260.0)
    if kind == "grid":
        # a spreadsheet is for typing in, so it lands wide enough to show
        # several columns without a horizontal scrollbar
        return (560.0, 360.0)
    if kind == "report":
        # a column of prose plus a chart or two — taller than wide, like
        # the page it stands in for
        return (480.0, 420.0)
    if kind == "wiki":
        # room for the nav tree beside the page
        return (620.0, 440.0)
    if kind in ("image", "pdf"):
        # the node's own card size, plus the tile's title bar, so a picture
        # or a page arrives on the page shaped the way it was on the canvas
        return (float(node.params.get("width", 320) or 320),
                float(node.params.get("height", 240 if kind == "image" else 420)
                      or 240) + TITLE_H)
    if kind in ("control", "form"):
        from ..controls import FORM_SIZE, control_size
        if kind == "form":
            width = float(node.params.get("width", FORM_SIZE[0]) or FORM_SIZE[0])
            height = float(node.params.get("height", FORM_SIZE[1]) or FORM_SIZE[1])
            return (width, height + TITLE_H)
        width, height = control_size(node.spec.control or "")
        return (width, height + TITLE_H)
    return (420.0, 320.0)


class TileItem(QGraphicsObject):
    def __init__(self, tile: Tile, graph, engine, fill: bool = True) -> None:
        super().__init__()
        self.tile = tile
        self._graph = graph
        self._engine = engine
        #: the step the widgets below are built for
        self.made_for = graph.nodes.get(tile.node_id)
        self.setFlags(QGraphicsItem.ItemIsMovable
                      | QGraphicsItem.ItemIsSelectable
                      | QGraphicsItem.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        # set before setPos — ItemSendsGeometryChanges makes setPos fire
        # itemChange, which reads _dragging
        self._resizing = False
        self._resize_edge = "corner"  # which edge/corner the drag grabbed
        self._dragging = False  # a title-bar move is in progress (snap gate)
        self._move_suppressed = False  # body press cleared ItemIsMovable
        # Maximized over the whole page: geometry comes from the view, not
        # from the model, and no move/resize is possible until it's cleared.
        self._fullscreen = False
        self._fs_hover = False  # cursor is over the maximize/restore glyph
        # A press that toggled fullscreen owns the rest of its gesture. The
        # toggle moves and resizes the tile out from under the cursor, so the
        # move/release that follow must not be read as a drag of it.
        self._fs_gesture = False
        # A PDF tile's page chevrons: (back, forward) in item coordinates,
        # set by the paint that drew them and None when there are none on
        # screen. See flograph.ui.canvas.pdf_card.paint_pager.
        self._pager = None
        self._pager_hover = 0    # -1 back, +1 forward
        x, y, w, h = tile.rect
        self.setPos(x, y)
        self._size = (w, h)
        self._press_scene_pos = QPointF()
        self._press_pos = QPointF()
        self._press_size = self._size

        # persistent content widgets — at most one of these exists, by kind
        # (button tiles have none: the button face is painted, like on the
        # modeling canvas)
        self._figure_view = None
        self._plotly_widget = None
        self._table_view = None
        self._sheet_view = None     # SheetWorkbench (Table node tiles)
        self._sheet_model = None    # SheetModel (Table node tiles)
        self._slicer_panel: Optional[SlicerPanel] = None
        self._control_widget = None  # ControlWidget (input control tiles)
        self._report_view = None     # QTextBrowser (report card tiles)
        # plays animated images inside a report tile, and the render they
        # came from — a maximized copy needs the same frames (see
        # fullscreen_widget). Both are replaced on every re-render.
        self._report_animator = None
        self._report_rendered = None
        self._wiki_view = None       # WikiView (Markdown Wiki card tiles)
        self._generic_host: Optional[QWidget] = None
        self._generic_child: Optional[QWidget] = None
        # a second view of the table, over the page while it is maximized
        self._big_table: Optional[DataTableView] = None
        self._kpi_value: object = None  # kpi tiles paint, they hold no widget
        self._kpi_has_value = False
        # image tiles paint too — see _card_image; built on first use so a
        # dashboard opened on another page decodes nothing
        self._image = None
        # and so do notes: the laid-out markdown, and where a press on one
        # of its links landed (the release opens it if it didn't travel)
        self._note_doc = None
        self._note_link_press: Optional[QPointF] = None
        # The press fired this tile — a button's action, a page link — so
        # its release is not a click to select it. See mouseReleaseEvent.
        self._fired = False
        # Edit mode for the kinds a left-click fires (buttons, page links):
        # entered by right-click, left by being deselected. Outside it a
        # left-click always fires, selected or not — a drag-select or a
        # Select All must not turn a page's buttons into things that move.
        self._edit = False
        # view mode: the tile can't be moved, resized or selected, but every
        # widget inside it still works. See set_layout_locked.
        self._layout_locked = False
        # the page's look over the tile's own, resolved once per change of
        # either (see look / restyle), and what the content host was last
        # filled with, so a restyle that changes nothing restyles nothing
        self._look_cache = None
        self._host_bg = theme.dark_hex('NODE_BODY')
        self._hovered = False
        #: the label that says why there is no content, while there is none
        self._waits = None
        #: what is on show goes back to a source file that is gone
        self._on_old_file = False
        self._built = False   # itemChange can arrive before __init__ is done

        self._build_host()
        self._built = True
        self.apply_stacking()
        # A dashboard scene fills its tiles itself once they are added, so a
        # page nobody is looking at can put it off (DashboardScene.defer_tile)
        if fill:
            self.refresh_content()

    # ------------------------------------------------------------- geometry

    def sync_from_model(self) -> None:
        if self._fullscreen:
            # the view owns the geometry while maximized; the stored rect is
            # picked back up on the way out
            return
        x, y, w, h = self.tile.rect
        self.prepareGeometryChange()
        if (self.pos().x(), self.pos().y()) != (x, y):
            self.setPos(x, y)
        self._size = (w, h)
        self._layout_proxy()
        self.update()

    def boundingRect(self) -> QRectF:
        margin = SHADOW_PAD if self._casts_shadow() else 1.0
        return QRectF(-margin, -margin, self._size[0] + 2 * margin,
                      self._size[1] + 2 * margin)

    def _handle_rect(self) -> QRectF:
        w, h = self._size
        return QRectF(w - HANDLE, h - HANDLE, HANDLE, HANDLE)

    def _fs_button_rect(self) -> QRectF:
        w, _ = self._size
        title_h = self._title_h()
        if not title_h:
            # no bar to sit in: the top corner, over the content
            return QRectF(w - FS_BTN - 6.0, 4.0, FS_BTN, FS_BTN)
        return QRectF(w - FS_BTN - 6.0, (title_h - FS_BTN) / 2.0,
                      FS_BTN, FS_BTN)

    def _content_rect(self) -> QRectF:
        w, h = self._size
        look = self.look()
        if self._fullscreen:
            # square and flush to the viewport — see paint
            side = 1.0 + look.padding
        else:
            # Clear of the frame, and of the corners: a proxied widget is
            # a rectangle, and 0.3 of the radius in from both edges is where
            # its corner meets the curve instead of poking through it.
            edge = look.frame_width if look.frame else 0.0
            side = max(1.0, edge, 0.3 * look.radius) + look.padding
        title_h = self._title_h()
        top = title_h + look.padding if title_h else side
        # the strip along the bottom is room for the resize grip, which a
        # maximized tile doesn't draw — there, the content runs to the edge
        foot = 1.0 if self._fullscreen else HANDLE / 2 + 1
        bottom = max(foot, side)
        return QRectF(side, top, max(0.0, w - 2 * side),
                      max(0.0, h - top - bottom))

    def _layout_proxy(self) -> None:
        if self._sheet_model is not None:
            # never wider than the tile on a locked page: Submit is at the
            # right edge
            least = 0 if self._layout_locked else -1
            self._proxy.setMinimumSize(least, least)
        self._proxy.setGeometry(self._content_rect())

    # ----------------------------------------------------------- fullscreen

    @property
    def is_fullscreen(self) -> bool:
        return self._fullscreen

    def can_fullscreen(self) -> bool:
        # already maximized always counts: deleting the node behind a
        # maximized tile — or hiding its button — must not strand it
        # without a way back
        if self._fullscreen:
            return True
        return (self._kind() not in NO_FULLSCREEN_KINDS
                and bool(self.look().maximize) and not self._on_paper())

    def apply_stacking(self) -> None:
        """Take the tile's place in the page's stacking order — except while
        maximized, when it owns the page and has to sit over tiles that are
        merely stacked above it.

        Through `stacked_z`, so a tile holding an open dropdown keeps its
        lift across a restack (see canvas.popup_lift)."""
        self.setZValue(stacked_z(self, FULLSCREEN_TILE_Z if self._fullscreen
                                 else z_for(0.0, self.tile.z)))

    def set_fullscreen_rect(self, rect: QRectF) -> None:
        """Pin the tile to an exact scene rect — the view calls this on the
        way into fullscreen and on every resize after, so the embedded chart
        or table grows with the window. Never touches the stored rect: this
        is view state, not something to save or undo."""
        self._fullscreen = True
        self.apply_stacking()
        self._move_suppressed = False
        self._dragging = False
        self.setFlag(QGraphicsItem.ItemIsMovable, False)
        self.prepareGeometryChange()
        self.setPos(rect.topLeft())
        self._size = (max(MIN_W, rect.width()), max(MIN_H, rect.height()))
        self._layout_proxy()
        self.refresh_render_ratio()
        self.update()

    def set_fullscreen_overlaid(self) -> None:
        """Maximized, but drawn by a native overlay rather than by this item
        (see DashboardView). The tile keeps its stored geometry — there is
        nothing to pin, because nothing is looking at it — but it is still
        the maximized tile, and `is_fullscreen` has to say so."""
        self._fullscreen = True
        self.apply_stacking()
        self._move_suppressed = False
        self._dragging = False
        self.setFlag(QGraphicsItem.ItemIsMovable, False)

    def clear_fullscreen(self) -> None:
        """Drop back to the geometry the model holds."""
        if not self._fullscreen:
            return
        self._fullscreen = False
        self.apply_stacking()
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.sync_from_model()
        self.refresh_render_ratio()

    # ----------------------------------------------------------------- look

    def styleable(self) -> bool:
        """Whether the page's format and the Format pane apply to this
        tile."""
        return self._kind() not in STYLE_FREE_KINDS

    def _page_style(self):
        scene = self.scene()
        page_id = getattr(scene, "page_id", None) if scene is not None else None
        page = self._graph.pages.get(page_id) if page_id else None
        return page.tile_style if page is not None else None

    def look(self):
        """How this tile is drawn: its own format over its page's over the
        card it always was (see core.tile_style)."""
        if self._look_cache is None:
            if not self.styleable():
                self._look_cache = _theme.card_look()
            else:
                base = _theme.card_look(note=self._kind() == "note")
                self._look_cache = resolve(self._page_style(),
                                           self.tile.style, base)
        return self._look_cache

    def restyle(self) -> None:
        """The page's format or the tile's own changed: draw it again, and
        lay the content out again, since a title or padding moves it."""
        self._look_cache = None
        self.prepareGeometryChange()
        self._apply_host_background()
        self._layout_proxy()
        self.update()

    def _apply_host_background(self) -> None:
        """Fill the widget the content sits in with the tile's colour, so a
        slicer or a control takes the tile's ground rather than a patch of
        the old one. A stylesheet cascades into the whole widget tree, so
        it is only set again when the colour really changed."""
        fill = self.look().background
        css = "transparent" if fill in (None, TRANSPARENT) else fill
        if css != self._host_bg:
            self._host_bg = css
            _theme.set_qss(self._proxy.widget(), f"background: {css};")

    def _casts_shadow(self) -> bool:
        """A shadow needs something to cast it: a transparent tile is text
        or a chart straight on the page, and a shadow under it draws as a
        dark slab with nothing on top. Nor does a maximized tile, which is
        flush to the edges of the page."""
        look = self.look()
        return (bool(look.shadow) and look.background != TRANSPARENT
                and not self._fullscreen)

    def _title_h(self) -> float:
        """How tall the title bar is: 0 for none, and taller than the
        default for a title made bigger than the bar was drawn for."""
        if self._kind() in ("button", "note", "pagelinks"):
            return 0.0
        look = self.look()
        if not look.title:
            return 0.0
        return max(TITLE_H, round(look.title_size * 96.0 / 72.0 * 1.5 + 6.0))

    def _grab_h(self) -> float:
        """How far down from the top a press moves the tile: the title bar,
        or the grip strip that stands in for one."""
        return self._title_h() or GRIP_H

    def has_title_bar(self) -> bool:
        return self._title_h() > 0

    def grip_active(self) -> bool:
        """Whether this tile draws its own grip, maximize glyph and STALE
        pill over its content — a formatted tile with no title bar to put
        them in. A Note moves by its body and has none of them."""
        return (self.styleable() and self._kind() != "note"
                and not self.has_title_bar())

    def grip_live(self) -> bool:
        """The grip strip moves the tile: only while the page is being
        arranged, and never while it is maximized."""
        return (self.grip_active() and not self._layout_locked
                and not self._fullscreen)

    def _on_paper(self) -> bool:
        """Being drawn into a file, where nothing is there for the mouse."""
        return getattr(self.scene(), "on_paper", False)

    def _shows_handle(self) -> bool:
        return not self._layout_locked and not self._on_paper()

    def _looks_selected(self) -> bool:
        return self.isSelected() and not self._on_paper()

    def _grip_rect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._size[0], GRIP_H)

    def shape(self) -> QPainterPath:
        """What a press, a hover or a rubber band finds of this tile.

        The whole tile, except where its content widget is showing. The
        proxy stacks *behind* the tile (see _build_host), so a tile shaped
        like its rectangle would take every click, wheel and hover a chart
        or a table is owed; over the content the pointer has to find the
        content instead. The grip strip and the maximize glyph of a tile
        with no title bar are put back, since those are the tile's to
        answer.

        A rubber band is tested against this shape too, which changes
        nothing in practice: a band dragged from empty page crosses a
        tile's edge, and the edge is always in it.
        """
        w, h = self._size
        path = QPainterPath()
        # the pieces overlap, and WindingFill unites them where OddEven
        # would punch holes at every overlap
        path.setFillRule(Qt.WindingFill)
        if not self._proxy.isVisible():
            path.addRect(QRectF(0.0, 0.0, w, h))
            return path
        c = self._content_rect()
        path.addRect(QRectF(0.0, 0.0, w, c.top()))
        path.addRect(QRectF(0.0, c.bottom(), w, h - c.bottom()))
        path.addRect(QRectF(0.0, c.top(), c.left(), c.height()))
        path.addRect(QRectF(c.right(), c.top(), w - c.right(), c.height()))
        if self.grip_live():
            path.addRect(self._grip_rect())
        if self.grip_active() and self.can_fullscreen():
            path.addRect(self._fs_button_rect())
        return path

    def _fill_path(self, outline: QPainterPath) -> QPainterPath:
        """Where the tile paints its fill. The proxy stacks behind the tile,
        so a fill across the content would cover it: the content's host is
        filled with the same colour (_apply_host_background), and the tile
        fills only the ring around it — reaching a pixel over the host, so
        no line of page shows where the two meet."""
        if not self._proxy.isVisible():
            return outline
        hole = QPainterPath()
        hole.addRect(self._content_rect().adjusted(1.0, 1.0, -1.0, -1.0))
        return outline.subtracted(hole)

    def _set_hovered(self, hovered: bool) -> None:
        if hovered == self._hovered:
            return
        self._hovered = hovered
        # the grip, and a frameless tile's edge, are drawn only under the
        # pointer
        if self.grip_active() or not self.look().frame:
            self.update()

    def hoverEnterEvent(self, event) -> None:
        # Enter and leave arrive for the proxied content too — an item's
        # parents are hovered with it — which is what lets a title-less
        # tile show its grip whichever part of it the pointer is over.
        self._set_hovered(True)
        super().hoverEnterEvent(event)

    def _request_fullscreen(self) -> None:
        scene = self.scene()
        if scene is not None and self.can_fullscreen():
            scene.toggle_fullscreen(self.tile.id)

    def fullscreen_widget(self) -> Optional[QWidget]:
        """A native widget for the view to lay over the page, or None to be
        maximized inside the scene the old way.

        Why a second widget rather than moving this tile's own: a widget
        inside a QGraphicsProxyWidget cannot scroll by blitting, so every
        notch re-renders the whole grid. Measured on a 1440p page that was
        26 ms a scroll against 2.4 ms for the same grid as a plain widget,
        and the gap grows with the window — which is the wrong direction for
        a page whose job is data entry. Qt models are made to carry several
        views, so the new one binds to the *same* model as the tile: type in
        either and both show it, with no syncing code in between.

        Only the scrolling kinds bother. A KPI is painted, a figure has its
        own resolution handling in the proxy, and a Plotly view is a web
        engine that does not enjoy being re-parented — those keep today's
        behaviour, which for them is already fine.
        """
        kind = self._kind()
        if kind == "sheet" and self._sheet_model is not None:
            from ..spreadsheet import SheetWorkbench
            workbench = SheetWorkbench(self._sheet_model,
                                       host=self._sheet_host())
            workbench.view.verticalHeader().setFixedWidth(28)
            return workbench
        if kind == "table" and self._table_view is not None:
            model = self._table_view.model()
            if model is None:
                return None
            view = self._big_table = DataTableView()
            theme.style_scroll_area(view, theme.grid_stylesheet())
            view.picks_committed.connect(self._commit_table_picks)
            view.setModel(model)
            view.verticalHeader().setVisible(
                not self._table_view.verticalHeader().isHidden())
            self._sync_table_picks()
            return view
        if kind == "report" and self._report_view is not None:
            view = MaximizedReport()
            view.setOpenExternalLinks(True)
            _theme.set_qss(view, 
                f"QTextBrowser {{ background: {theme.dark_hex('NODE_BODY')};"
                f" color: {theme.dark_hex('NODE_TEXT')}; border: none;"
                f" padding: 12px; }}")
            clone = self._report_view.document().clone(view)
            view.setDocument(clone)
            # A clone is a *different* document, so the tile's animator —
            # which writes frames into the original — cannot drive it, and
            # a maximized gif would sit on whichever frame it was cloned
            # mid-loop. The copy gets its own, over the same frames.
            rendered = self._report_rendered
            if rendered is not None and rendered.animations:
                from ..report.animate import ReportAnimator
                view.set_animator(ReportAnimator(
                    clone, rendered.animations, rendered.image_widths,
                    on_frame=view.viewport().update, parent=view))
            return view
        if kind == "wiki" and self._wiki_view is not None:
            from ..wiki import WikiView
            return WikiView(
                ask=self._wiki_folder, page=self._wiki_view.current_slug() or "",
                show_nav=True, editable=True)  # a full screen has room for the tree
        return None

    def fullscreen_title(self) -> str:
        node = self._node()
        return self._title() if node is not None else "Tile"

    # -------------------------------------------------------------- content

    def _node(self):
        return self._graph.nodes.get(self.tile.node_id)

    def _kind(self) -> str:
        node = self._node()
        if node is None or has_nothing_to_show(self.tile, node):
            return "missing"
        # map the node's card kind to this tile's internal widget names
        return {
            "webview": "plotly",
            "figure": "figure",
            "table_viewer": "table",
            "grid": "sheet",
            "report": "report",
            "wiki": "wiki",
            "button": "button",
            "kpi": "kpi",
            "slicer": "slicer",
            "control": "control",
            "form": "control",
            "image": "image",
            "pdf": "pdf",
            "note": "note",
            "pagelinks": "pagelinks",
        }.get(card_kind(node), "generic")

    def _build_host(self) -> None:
        host = QWidget()
        _theme.set_qss(host, f"background: {theme.dark_hex('NODE_BODY')};")
        layout = QVBoxLayout(host)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(0)

        placeholder = QLabel(RUN_PROMPT)
        placeholder.setAlignment(Qt.AlignCenter)
        placeholder.setWordWrap(True)
        _theme.set_qss(placeholder, "color: #6b7280;")
        layout.addWidget(placeholder, 1)
        self._placeholder = placeholder
        self._host_layout = layout

        self._proxy = QGraphicsProxyWidget(self)
        # Behind the tile's own painting rather than above it, so a tile with
        # no title bar can draw its grip, maximize glyph and STALE pill over
        # its content from paint(). Those were a Python child item of their
        # own, stacked above the proxy, and painting that item through a
        # wrapper PySide had already let go of crashed the app. A tile now
        # has no child item but this stock one. shape() is what keeps the
        # content's clicks going to the content.
        self._proxy.setFlag(QGraphicsItem.ItemStacksBehindParent, True)
        self._proxy.setWidget(host)
        self._layout_proxy()

    def _content_widget(self) -> Optional[QWidget]:
        for widget in (self._figure_view, self._plotly_widget,
                       self._table_view, self._sheet_view, self._slicer_panel,
                       self._control_widget, self._report_view, self._wiki_view,
                       self._generic_host):
            if widget is not None:
                return widget
        return None

    def _ensure_content_widget(self, kind: str) -> Optional[QWidget]:
        existing = self._content_widget()
        if existing is not None:
            return existing
        if kind == "figure":
            from ..inspector.figure_view import FigureView
            widget = FigureView(dialog_parent=self._dialog_parent_widget)
            self._figure_view = widget
        elif kind == "plotly":
            from ..inspector.plotly_view import PlotlyView
            from flograph.core import bridge as core_bridge
            widget = PlotlyView()
            # A tile is where an interactive visual earns its keep: this is
            # the page someone who never opens the canvas actually uses.
            node = self._node()
            if node is not None and core_bridge.is_interactive(node.spec):
                widget.set_interactive(True)
                widget.param_written.connect(self._on_view_param_written)
                widget.write_refused.connect(self._on_view_write_refused)
            self._plotly_widget = widget
        elif kind == "table":
            widget = DataTableView()
            theme.style_scroll_area(widget, theme.grid_stylesheet())
            widget.picks_committed.connect(self._commit_table_picks)
            self._table_view = widget
        elif kind == "report":
            from PySide6.QtWidgets import QTextBrowser
            widget = QTextBrowser()
            widget.setOpenExternalLinks(True)
            _theme.set_qss(widget, 
                f"QTextBrowser {{ background: {theme.dark_hex('NODE_BODY')};"
                f" color: {theme.dark_hex('NODE_TEXT')}; border: none;"
                f" padding: 6px; }}")
            self._report_view = widget
        elif kind == "wiki":
            from ..wiki import WikiView
            node = self._node()
            widget = WikiView(
                ask=self._wiki_folder,
                page=str((node.params.get("page", "") if node else "") or ""),
                show_nav=bool(node.params.get("show_nav", True)) if node else True,
                editable=True)
            widget.page_changed.connect(self._wiki_page_changed)
            widget.nav_visibility_changed.connect(self._wiki_nav_changed)
            self._wiki_view = widget
        elif kind == "sheet":
            widget = self._build_sheet_widget()
        elif kind == "slicer":
            widget = SlicerPanel()
            widget.selection_committed.connect(self._commit_slicer_selection)
            self._slicer_panel = widget
        elif kind == "control":
            widget = self._build_control_widget()
            if widget is None:
                return None
        elif kind == "generic":
            widget = QWidget()
            QVBoxLayout(widget).setContentsMargins(0, 0, 0, 0)
            self._generic_host = widget
        else:
            return None
        widget.hide()
        self._host_layout.addWidget(widget, 1)
        # one content widget per tile, for good: what it is decides whether
        # the tile pans and drags from a picture (see ui/proxy_cache.py)
        cache_proxy(self._proxy, kind not in UNCACHED_KINDS)
        return widget

    # ------------------------------------------------------- input controls

    def _build_control_widget(self):
        """The node's own control widget, live on the dashboard — the same
        one the canvas card builds, so a slider behaves identically in both
        places and neither host knows what a slider is. None for a shape
        this build doesn't know, which leaves the tile on its placeholder
        rather than refusing to open the project."""
        from ..controls import connect_control, host_control

        node = self._node()
        widget = host_control(node) if node else None
        if widget is None:
            return None
        connect_control(
            widget,
            lambda: self._graph if self.scene() is not None else None,
            lambda: getattr(self.scene(), "undo_stack", None),
            lambda: getattr(self._node(), "id", None),
            self._on_control_changed,
            setup=lambda node_id: self.scene() is not None
            and self.scene().panel_setup_requested.emit(node_id))
        widget.set_on_locked_page(self._layout_locked)
        self._control_widget = widget
        return widget

    def _on_control_changed(self, node_id: str) -> None:
        """The value reached the flow: re-run so the visuals beside the
        control catch up. A dashboard where you move a slider and then go
        hunting for a Run button is not a dashboard. A held change never
        gets here — it waits for Apply (ui.control_binding)."""
        scene = self.scene()
        if scene is not None:
            scene.control_changed.emit(node_id)

    def _on_view_param_written(self, name: str, payload: str) -> None:
        """A page on this tile called flograph.set(...). Same verdict and
        same consequences as on the canvas card — one shared function, so a
        dashboard and the canvas can't drift on what a click means."""
        from ..web_bridge import apply_write

        scene = self.scene()
        node = self._node()
        if scene is not None and node is not None:
            apply_write(scene, self._graph, node, name, payload)

    def _on_view_write_refused(self, name: str, payload: str) -> None:
        from ..web_bridge import refuse_write

        scene = self.scene()
        node = self._node()
        if scene is not None and node is not None:
            refuse_write(scene, node, name, payload)

    # ------------------------------------------------------- editable sheet

    def _build_sheet_widget(self) -> QWidget:
        """The Table node's own spreadsheet, live on the dashboard, with the
        full editing chrome the pop-out editor has: toolbar, formula bar,
        header menus, formulas, column types and Excel paste.

        Dashboard pages are where data actually gets typed in, so the five
        buttons this used to have were the wrong tool — a sheet you can only
        add rows to is a sheet you cannot audit. Edits commit through the
        app's undo stack exactly as they do on the card, so one Ctrl+Z on
        the page undoes one cell.
        """
        from ..spreadsheet import SheetModel, SheetWorkbench

        # the model is parented to the workbench so C++ destruction stays
        # ordered, and is held here so a maximized page can put a second
        # view on the very same model (see fullscreen_widget)
        model = SheetModel(self._sheet_source())
        node = self._node()
        model.set_rules(node.params.get("rules", "") if node else "")
        model.set_values_only(self._layout_locked)
        workbench = SheetWorkbench(model, host=self._sheet_host())
        model.setParent(workbench)
        workbench.view.verticalHeader().setFixedWidth(28)
        model.sheet_edited.connect(self._commit_sheet_data)

        self._sheet_view = workbench
        self._sheet_model = model
        return workbench

    def _render_report(self) -> None:
        """Draw a Report card's markdown with its wired inputs placed into
        it — the same renderer the canvas card and a report page use, so a
        report reads identically wherever it is shown."""
        node = self._node()
        if self._report_view is None or node is None:
            return
        from ..report.plotly_snapshot import deferred
        from ..report.render import render_card
        # the tile is dark like the card, header row included — see
        # render.PAPER_HEADER. A chart not drawn yet is a placeholder until
        # it is, and then the tile renders again (AE4).
        with deferred(self._report_pictures_ready):
            rendered = render_card(str(node.params.get("text", "") or ""),
                                   self._graph, self._engine.cache, node.id,
                                   width=int(self._size[0]) - 48,
                                   header_fill=theme.dark_hex('NODE_HEADER'))
        document = rendered.document
        document.setDefaultStyleSheet(
            document.defaultStyleSheet()
            + f"\nbody {{ color: {theme.dark_hex('NODE_TEXT')}; }}")
        # before the old document goes: a QMovie still writing frames into a
        # deleted document is a crash, not a stale picture
        self._stop_report_animations()
        from ..report.render import show_in
        show_in(self._report_view, document)
        self._report_rendered = rendered
        self._start_report_animations(rendered, self._report_view)

    def _report_pictures_ready(self) -> None:
        import shiboken6
        if shiboken6.isValid(self) and self._report_view is not None:
            self._render_report()

    def _wiki_folder(self):
        from flograph.core.docpages import WikiFolder
        from flograph.engine.introspect import wiki_folder
        node = self._node()
        return (wiki_folder(self._graph, self._engine.cache, node)
                ._replace(place=self._place())
                if node is not None else WikiFolder())

    def _render_wiki(self, name: str | None = None) -> None:
        """A setting has changed; or, with no `name`, the flow has run or a
        wire came or went. As on the card (NodeItem.refresh_wiki)."""
        view, node = self._wiki_view, self._node()
        if view is None or node is None:
            return
        if name is None:
            view.look_again()
        if name == "folder":
            view.set_folder(self._wiki_folder())
        if name == "show_nav":
            view.set_nav_visible(bool(node.params.get("show_nav", True)))
        if name == "page":
            page = str(node.params.get("page", "") or "")
            if page:
                view.show_page(page)

    def _wiki_page_changed(self, slug: str) -> None:
        scene, node = self.scene(), self._node()
        if scene is None or node is None:
            return
        if slug == str(node.params.get("page", "") or ""):
            return
        from ..commands import SetParamCommand
        scene.undo_stack.push(
            SetParamCommand(self._graph, node.id, "page", slug))

    def _wiki_nav_changed(self, visible: bool) -> None:
        scene, node = self.scene(), self._node()
        if scene is None or node is None:
            return
        if bool(visible) == bool(node.params.get("show_nav", True)):
            return
        from ..commands import SetParamCommand
        scene.undo_stack.push(
            SetParamCommand(self._graph, node.id, "show_nav", bool(visible)))

    def _start_report_animations(self, rendered, view) -> None:
        """Play any animated images the report embeds.

        A report tile is the same rendered document the canvas card and the
        report page show, so it animates on the same terms — the alternative
        was a gif that moved everywhere except on the dashboard, which is the
        one place a report is put up to be watched.
        """
        if not rendered.animations:
            return
        from ..report.animate import ReportAnimator
        self._report_animator = ReportAnimator(
            rendered.document, rendered.animations, rendered.image_widths,
            on_frame=view.viewport().update)
        self._report_animator.set_playing(self.isVisible())

    def _stop_report_animations(self) -> None:
        if self._report_animator is not None:
            self._report_animator.dispose()
            self._report_animator = None

    def set_animations_playing(self, playing: bool) -> None:
        """Pause everything moving on this tile because the *page* is not
        being shown.

        Item visibility cannot answer this on its own: a tile on a dashboard
        tab nobody has open is still a perfectly visible item in its own
        scene. So the page tells the tiles, and the tile still defers to its
        own visibility — a tile hidden by another one being maximized stays
        paused either way.
        """
        playing = bool(playing) and self.isVisible()
        if self._image is not None:
            self._image.set_playing(playing)
        if self._report_animator is not None:
            self._report_animator.set_playing(playing)

    def dispose(self) -> None:
        """Called when the tile is removed from the page. Only has to stop
        the things that keep running on a timer — a QMovie still delivering
        frames to a deleted document or item is a crash, not a stale
        picture. Everything else goes with the item."""
        self._stop_report_animations()
        if self._image is not None:
            self._image.set_playing(False)

    def _sheet_source(self) -> object:
        """What the grid should show: edits held until Submit when there are
        any, else the merged result of a linked run (upstream columns
        refreshed, the user's own carried over), else the stored cells."""
        from ..spreadsheet.binding import shown_sheet
        node = self._node()
        if node is None:
            return None
        return shown_sheet(self._graph, self._engine.cache, node.id)

    def _sheet_host(self):
        """The Submit / auto-apply / undo plumbing the ribbon talks to."""
        from ..spreadsheet.binding import NodeSheetHost
        node_id = self.tile.node_id

        def stack():
            scene = self.scene()
            return getattr(scene, "undo_stack", None)

        def submitted():
            scene = self.scene()
            if scene is not None:
                scene.sheet_edited.emit(node_id)

        def registry():
            # Insert Chart and PivotTable would add a tile to the page
            return (None if self._layout_locked
                    else getattr(self.scene(), "registry", None))

        def tile_place():
            # Insert Chart puts the chart's tile beside this one
            page_id = getattr(self.scene(), "page_id", None)
            page = self._graph.pages.get(page_id)
            others = [t.rect for t in (page.tiles.values() if page else ())
                      if t.id != self.tile.id]
            return page_id, self.tile.rect, others

        return NodeSheetHost(self._graph, stack, node_id,
                             on_submitted=submitted, registry_fn=registry,
                             tile_fn=tile_place,
                             cache_fn=lambda: self._engine.cache,
                             run_fn=self._engine.run_targets)

    def _commit_sheet_data(self, data: dict) -> None:
        """One undo step per edit, then re-run so the visuals beside the
        spreadsheet catch up — a dashboard is for reading, so typing a
        number and waiting for a manual run would defeat the point. Mirrors
        how a slicer tile commits and re-runs."""
        import json
        scene = self.scene()
        node = self._node()
        if scene is None or node is None:
            return
        from ..spreadsheet.binding import commit_edit
        # one Ctrl+Z undoes one cell edit, not the session; held until
        # Submit when the node says so, and then nothing re-runs yet
        if commit_edit(self._graph, scene.undo_stack, node.id, data):
            scene.sheet_edited.emit(node.id)

    def _dialog_parent_widget(self) -> Optional[QWidget]:
        scene = self.scene()
        views = scene.views() if scene is not None else []
        return views[0].window() if views else None

    def _fire_button(self) -> None:
        scene = self.scene()
        if scene is not None:
            scene.button_fired.emit(self.tile.node_id)

    def _commit_slicer_selection(self, new_value: str) -> None:
        """A tick changed on a slicer tile: commit the selection (dirties
        the subgraph) and ask the window to re-run the visuals downstream —
        same flow as the slicer's canvas card."""
        scene = self.scene()
        node = self._node()
        if scene is None or node is None:
            return
        if new_value != node.params.get("selected", ""):
            from ..commands import SetParamCommand
            scene.undo_stack.push(SetParamCommand(
                self._graph, node.id, "selected", new_value))
        scene.slicer_changed.emit(node.id)

    def _nothing_yet(self, label: Optional[QLabel] = None) -> None:
        """Say in the content's place why there is none: `label` is the
        content's own, where it has one."""
        self._waits = label or self._placeholder
        self.refresh_reason()
        self._waits.show()

    def refresh_reason(self) -> None:
        """Ask for a run, or name the step that stopped. That may be one
        above this one, of which no other word gets here."""
        if self._waits:
            step = stopped_step(self._graph, self._node())
            self._waits.setText(
                nothing_to_show(self._graph, step) if step is not None else
                RUN_PROMPT if state_for(self._graph).model_tab else
                REFRESH_PROMPT)

    @perf.timed('tile')
    def refresh_content(self) -> None:
        """Pull the node's cached output into the content widget — called on
        build, on node success/failure, and when the node is (un)deleted."""
        scene = self.scene()
        if scene is not None and hasattr(scene, "defer_tile") \
                and scene.defer_tile(self):
            return
        # a node deleted or restored changes kind, and a kind is what says
        # whether the tile has a title bar, and takes a format, at all
        self._look_cache = None
        self._layout_proxy()
        self._waits = None
        self._on_old_file = self.tile.node_id in state_for(self._graph).old()
        kind = self._kind()
        node = self._node()
        if kind == "missing":
            widget = self._content_widget()
            if widget is not None:
                widget.hide()
            self._proxy.show()  # a deleted button tile needs its placeholder
            self._placeholder.setText(MISSING_NODE if node is None
                                      else NOTHING_TO_SHOW)
            self._placeholder.show()
            self.update()
            return

        if kind == "button":
            # no widget at all: the button face is painted in paint(), and
            # clicks fire in mousePressEvent — exactly like the canvas node
            self._proxy.hide()
            self.setToolTip(f"{self._button_does()} · right-click to move "
                            "it (then drag) or press Delete to remove it")
            self.update()
            return

        if kind == "note":
            # painted too, from the same document the canvas card draws —
            # the text is the node's own param, so there is no run to wait on
            self._proxy.hide()
            self._note_doc = None
            self.update()
            return

        if kind == "pagelinks":
            # painted from the page list as it is when drawn — nothing held
            self._proxy.hide()
            self.setToolTip("Click a page to go to it · drag it by the gaps, "
                            "or right-click to move or resize it · Delete "
                            "removes it")
            self.update()
            return

        if kind == "kpi":
            # painted like the button face: crisp vector text, no widget
            entry = self._engine.cache.get(self.tile.node_id)
            self._kpi_has_value = entry is not None
            # outputs_for: a dashboard is a page the user chose to look at,
            # and its tiles are a set they curated, so loading them back off
            # disk is the right moment to spend the memory. The canvas, where
            # the node count is unbounded, deliberately does not do this.
            self._kpi_value = (self._engine.cache.outputs_for(
                self.tile.node_id).get("value") if entry else None)
            if self._kpi_has_value:
                self._proxy.hide()
            else:
                self._proxy.show()
                self._nothing_yet()
            self.update()
            return

        if kind in ("image", "pdf"):
            # Painted, not widget-backed, exactly like the canvas card — and
            # like it, drawn from the node's own source, so a picture or a
            # page is on the dashboard whether or not the flow has been run.
            self._sync_image()
            image = self._card_image()
            if image.has_content():
                self._proxy.hide()
            else:
                self._proxy.show()
                what = "an image" if kind == "image" else "a PDF"
                self._placeholder.setText(
                    image.error or f"Set {what} on this node to show it here.")
                self._placeholder.show()
            self.update()
            return

        self._proxy.show()
        widget = self._ensure_content_widget(kind)

        entry = self._engine.cache.get(self.tile.node_id)
        value = None
        if entry is not None and self.tile.port:
            value = self._engine.cache.outputs_for(
                self.tile.node_id).get(self.tile.port)

        if kind == "figure":
            if value is None:
                self._figure_view.clear()
                widget.hide()
                self._nothing_yet()
            else:
                self._placeholder.hide()
                self.refresh_render_ratio()
                from flograph.core.chart_grid import grid_settings
                self._figure_view.set_grid(*grid_settings(node.params))
                self._figure_view.set_figure(value)
                widget.show()
        elif kind == "plotly":
            self._placeholder.hide()
            widget.show()
            from flograph.core.chart_grid import grid_settings
            self._plotly_widget.set_grid(*grid_settings(node.params))
            self._plotly_widget.set_figure(value)
            if value is None:
                self._nothing_yet(self._plotly_widget.placeholder)
        elif kind == "slicer":
            from flograph.engine.introspect import slicer_options
            options = slicer_options(self._graph, self._engine.cache,
                                     self.tile.node_id)
            self._slicer_panel.set_options(options, node.params)
            if options is None:
                widget.hide()
                self._nothing_yet()
            else:
                self._placeholder.hide()
                widget.show()
        elif kind == "control":
            # a control holds its own value, so like a Table tile there is
            # nothing to wait for — it's live the moment it's placed. A run
            # only ever refreshes the options a Choice offers.
            from flograph.engine.introspect import control_upstream, form_upstream
            self._placeholder.hide()
            self._control_widget.sync(node.params)
            upstream = (form_upstream(self._graph, self._engine.cache,
                                      self.tile.node_id)
                        if node.spec.card == "form" else
                        control_upstream(self._graph, self._engine.cache,
                                         self.tile.node_id))
            self._control_widget.set_upstream(upstream)
            widget.show()
        elif kind == "report":
            # like a Table tile there is nothing to wait for: the text is a
            # param. Its *embeds* come from upstream, which is why this
            # re-renders on every refresh rather than only on a text edit.
            self._placeholder.hide()
            self._render_report()
            widget.show()
        elif kind == "wiki":
            # nothing to wait for — the card reads its folder itself
            self._placeholder.hide()
            self._render_wiki()
            widget.show()
        elif kind == "sheet":
            # a Table node holds its own data, so there is nothing to wait
            # for: the grid is live from the moment the tile is placed
            self._placeholder.hide()
            self._sheet_model.set_sheet(self._sheet_source())
            widget.show()
        elif kind == "table":
            import sys
            pd = sys.modules.get("pandas")
            previous = self._table_view.model()
            if value is None or pd is None or not isinstance(value, pd.DataFrame):
                for view in self._table_views():
                    view.setModel(None)
                widget.hide()
                self._nothing_yet()
            else:
                from ..inspector.pandas_model import keeps_table, styled_model
                from flograph.core.table_format import index_shown
                style = self._engine.cache.outputs_for(
                    self.tile.node_id).get("style")
                self._sync_table_picks()
                if (previous is not None
                        and self._table_view.pick_mode() != "nothing"
                        and keeps_table(previous, value, style)):
                    # the run a pick asked for — see node_item.set_table_data
                    self._placeholder.hide()
                    widget.show()
                    self.update()          # the stale look comes off
                    return
                model = styled_model(value, style, parent=self._table_view)
                # a re-run keeps the groups the reader had folded
                model.carry_folds(previous)
                for view in self._table_views():
                    view.setModel(model)
                    view.verticalHeader().setVisible(index_shown(style))
                self._placeholder.hide()
                widget.show()
            if previous is not None:
                # setModel does not delete the model it replaces; a tile fed
                # on every run would otherwise keep every table it had ever
                # shown alive. (See node_item.set_table_data.)
                previous.deleteLater()
        else:  # generic: rebuild via the inspector's dispatcher
            if self._generic_child is not None:
                self._generic_child.setParent(None)
                self._generic_child.deleteLater()
                self._generic_child = None
            if entry is None:
                widget.hide()
                self._nothing_yet()
            else:
                from ..inspector.view_for import view_for
                child = view_for(value)
                self._generic_host.layout().addWidget(child)
                self._generic_child = child
                self._placeholder.hide()
                widget.show()
        self.update()

    # ----------------------------------------------------------- view mode

    def set_layout_locked(self, locked: bool) -> None:
        """Stop this tile being moved, resized or selected — and nothing else.

        The contents are a proxied widget and are untouched on purpose: a
        dashboard in view mode is still meant to be *driven*, so slicers,
        sliders, spreadsheets, web views and buttons all keep working. What
        goes away is the furniture — the drag, the resize grip, the
        selection outline — because on a page being read those are only
        ways to break the layout by accident. A spreadsheet goes on taking
        figures, and nothing else of it can be changed.
        """
        self._layout_locked = bool(locked)
        if self._layout_locked:
            self._edit = False
        # exactly the flags __init__ sets, put back on unlock — every tile
        # kind is movable on a dashboard, buttons included (their press
        # handler is what makes a click fire rather than drag)
        self.setFlag(QGraphicsItem.ItemIsMovable, not self._layout_locked)
        self.setFlag(QGraphicsItem.ItemIsSelectable, not self._layout_locked)
        if self._layout_locked:
            self.setSelected(False)
            self._resizing = False
            self._dragging = False
            self.unsetCursor()
        if self._control_widget is not None:
            self._control_widget.set_on_locked_page(self._layout_locked)
        if self._sheet_model is not None:
            self._sheet_model.set_values_only(self._layout_locked)
            self._layout_proxy()
        self.update()

    def layout_locked(self) -> bool:
        return self._layout_locked

    # ---------------------------------------------------------- image tile

    def _card_image(self):
        """The tile's artwork, built on first use. Same CardImage the canvas
        card uses, so both decode at display size, pause animations when
        nothing can see them, and agree on what a source string means."""
        if self._image is None:
            if self._kind() == "pdf":
                from ..canvas.pdf_card import CardPdf
                self._image = CardPdf(self.update)
            else:
                from ..canvas.image_card import CardImage
                self._image = CardImage(self.update)
        return self._image

    def _sync_image(self) -> None:
        """Re-point the artwork at the node's current source and settings."""
        node = self._node()
        if node is None:
            return
        entry = self._engine.cache.get(self.tile.node_id)
        payload = (self._engine.cache.outputs_for(self.tile.node_id).get(self.tile.port)
                   if entry is not None and self.tile.port else None)
        image = self._card_image()
        fit = str(node.params.get("fit", "Fit") or "Fit")
        if self._kind() == "pdf":
            from ..canvas.pdf_card import pdf_source
            image.set_source(
                pdf_source(node, payload), fit, self._image_scale(node),
                int(node.params.get("page", 1) or 1),
                str(node.params.get("password", "") or ""), self._place(),
            )
            return
        from ..canvas.image_card import image_source
        image.set_source(
            image_source(node, payload), fit,
            bool(node.params.get("animate", True)),
            self._image_scale(node), self._place(),
        )
        image.set_playing(self.isVisible())

    def _place(self):
        """As `NodeItem._place`."""
        return sources.as_read(self._graph.place, self._engine.cache.reads.get(
            self.tile.node_id))

    def copyable_picture(self):
        """What Copy Image takes from this tile — ("source", str) for an
        Image tile showing something, ("figure", value) for a matplotlib
        tile that has drawn — or None."""
        node = self._node()
        if node is None:
            return None
        if self._kind() == "image":
            from ..canvas.image_card import image_source
            entry = self._engine.cache.get(self.tile.node_id)
            payload = (entry.outputs.get(self.tile.port)
                       if entry is not None and self.tile.port else None)
            source = (self._image.picture if self._image is not None else ""
                      ) or image_source(node, payload)
            return ("source", source) if source.strip() else None
        if self._kind() == "figure" and self._figure_view is not None:
            figures = self._figure_view.shown_figures()
            return ("figure", figures) if figures is not None else None
        return None

    def copyable_table(self):
        """The table view Copy Table copies, or None for any other tile."""
        view = self._table_view if self._kind() == "table" \
            else self._generic_child
        return view if isinstance(view, DataTableView) \
            and view.model() is not None else None

    def table_view(self):
        """The view of the table on this tile, a Table's sheet as well, or
        None."""
        return self._sheet_view.view if self._sheet_view is not None \
            else self._table_view or self.copyable_table()

    def web_view(self):
        """What shows a web page on this tile, or None."""
        return self._plotly_widget

    def shown_value(self):
        """The number or text on a card, or None for any other tile."""
        return self._kpi_value if self._kind() == "kpi" \
            and self._kpi_has_value else None

    def tables(self) -> list:
        """The tables on this tile, for an Excel file (table_save.Table): one,
        or each of a list or of a report card."""
        from ..table_save import in_result, in_view
        from .page_export import report_tables
        node, title, kind = self._node(), self._title(), self._kind()
        view = self.table_view()
        if kind in ("sheet", "table") or \
                kind == "generic" and view is not None:
            return [in_view(view, title, node)]
        cache = self._engine.cache
        if kind == "report":
            return report_tables(self._graph, cache, card_text(node), node)
        return in_result(cache.outputs_for(node.id).get(self.tile.port),
                         title, node) if kind == "generic" else []

    @staticmethod
    def _image_scale(node) -> float:
        try:
            pct = float(node.params.get("scale", 100) or 100)
        except (TypeError, ValueError):
            pct = 100.0
        return min(400.0, max(25.0, pct)) / 100.0

    def _paint_image(self, painter: QPainter) -> None:
        w, h = self._size
        content = self._content_rect()
        rect = QRectF(content.left(), content.top(), content.width(),
                      max(0.0, h - content.top() - max(2.0, content.left())))
        self._pager = None    # re-established below if chevrons get drawn
        if rect.isEmpty():
            return
        image = self._card_image()
        if not image.has_content():
            return
        painter.save()
        # keep the picture inside the tile's rounded outline
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, w, h), 6, 6)
        painter.setClipPath(clip)
        image.paint(painter, rect, self._image_render_ratio())
        painter.restore()
        self._paint_page_number(painter, rect, image)

    def _paint_page_number(self, painter: QPainter, rect: QRectF,
                           image) -> None:
        """The page pill and its chevrons, on a PDF tile.

        A dashboard is the page somebody is *handed*, so this is the surface
        that most needs them: the reader of a dashboard has no properties
        panel, and often no idea there is a graph behind the page at all.
        Same painter as the canvas card — see pdf_card.paint_pager — so the
        control is the same control in both places.
        """
        node = self._node()
        if (self._kind() != "pdf" or image.error or node is None
                or not node.params.get("show_page_number", True)):
            return
        from ..canvas.pdf_card import paint_pager
        self._pager = paint_pager(painter, rect, image.page_caption(),
                                  image.shown_page(), image.page_count(),
                                  self._pager_hover)

    def _image_render_ratio(self) -> float:
        """Device pixels per logical pixel, so a tile inspected close up (or
        maximized) decodes sharp rather than being upscaled."""
        ratio = 1.0
        scene = self.scene()
        views = scene.views() if scene is not None else []
        if views:
            view = views[0]
            ratio *= (view.viewport().devicePixelRatioF() or 1.0)
            ratio *= view.transform().m11()
        return min(4.0, max(1.0, ratio))

    def on_param_changed(self) -> None:
        """Params drive the painted caption/format of kpi tiles, the cells of
        Table node tiles and the tick states of slicer tiles (properties
        panel edits, undo, an edit to the same node elsewhere) — keep those
        live without rebuilding anything. Other tile kinds only re-render on
        runs."""
        kind = self._kind()
        node = self._node()
        if kind == "kpi":
            self.update()
        elif kind in ("button", "note", "pagelinks"):
            # a note's text, what a button says it will do when clicked, or
            # which pages a strip of links shows
            self.refresh_content()
        elif kind in ("image", "pdf"):
            # the picture (or the page) *is* a param, so picking a different
            # file — or changing page/fit/scale — has to redraw without a run
            self.refresh_content()
        elif kind == "sheet" and self._sheet_model is not None:
            # set_sheet no-ops when nothing changed, so the edit that caused
            # this doesn't reset the grid under the user's cursor. Goes
            # through _sheet_source so a linked table redraws its merge and
            # not the handful of columns the node stores.
            self._sheet_model.set_sheet(self._sheet_source())
            node = self._node()
            self._sheet_model.set_rules(
                node.params.get("rules", "") if node else "")
            # an undo that replaced the sheet leaves the formula bar showing
            # the source it had before, which would be a lie about the cell
            self._sheet_view.sync()
        elif kind == "report" and self._report_view is not None:
            # the text is the param that just changed — but re-render
            # through the same path, so its embeds stay in step too
            self._render_report()
        elif kind == "control" and self._control_widget is not None \
                and node is not None:
            # sync() holds a guard, so the edit that caused this can't come
            # straight back out as another commit
            self._control_widget.sync(node.params)
        elif kind == "slicer" and self._slicer_panel is not None \
                and not self._slicer_panel.isHidden() and node is not None:
            self._slicer_panel.sync_params(node.params)
        elif kind == "table" and self._table_view is not None:
            # a pick made on the canvas card, an undo, or a hand edit
            self._sync_table_picks()

    def _sync_table_picks(self) -> None:
        node = self._node()
        if self._table_view is None or node is None:
            return
        from flograph.core.table_picks import pick_by, pick_mode
        for view in self._table_views():
            view.set_pick_by(pick_by(node.params))
            view.set_pick_mode(pick_mode(node.params))
            view.set_picks(str(node.params.get("selected", "") or ""))

    def _table_views(self) -> list:
        """The table on the tile, and the one over the page if it is
        maximized: they show the same."""
        import shiboken6
        return [view for view in (self._table_view, self._big_table)
                if view is not None and shiboken6.isValid(view)]

    def _commit_table_picks(self, text: str) -> None:
        """A pick on a table tile: commit it and re-run what it feeds —
        same flow as the table's canvas card."""
        scene = self.scene()
        node = self._node()
        if scene is None or node is None \
                or text == node.params.get("selected", ""):
            return
        from ..commands import SetParamCommand
        scene.undo_stack.push(SetParamCommand(
            self._graph, node.id, "selected", text))
        scene.view_changed.emit(node.id)

    def refresh_render_ratio(self) -> None:
        """Keep embedded matplotlib figures crisp under view zoom and DPR —
        called by the scene when the view's zoom settles."""
        if self._figure_view is None:
            return
        ratio = 1.0
        scene = self.scene()
        views = scene.views() if scene is not None else []
        if views:
            ratio *= (views[0].viewport().devicePixelRatioF() or 1.0)
            ratio *= views[0].transform().m11()
        self._figure_view.set_render_ratio(min(8.0, max(1.0, ratio)))

    # ------------------------------------------------------------- painting

    def _is_stale(self) -> bool:
        """Dirty node while the tile still shows the previous output: an
        edit evicts it from the cache, but our content widgets hold the
        last-rendered data by reference until the next run, and a refresh
        that could not be done leaves it there to go on with. Or a clean one,
        with what it had before a source file went (`refresh_freshness`)."""
        node = self._node()
        # a control tile shows the value being set, and a Table node tile
        # the cells the user is typing — both are input, not a rendered
        # output, so "STALE" would be wrong on either. Not on a Table with a
        # wire into it, which shows what came down the wire.
        # an image tile draws the node's own source, not a computed output,
        # so a dirty node does not make the picture out of date either
        if node is None or not (node.dirty or self._on_old_file) \
                or self._kind() in ("button", "control", "image", "pdf"):
            return False
        if self._kind() == "sheet" and self._graph.input_connection(
                node.id, "table") is None:
            return False
        if self._kind() == "kpi":  # painted, not widget-backed
            return self._kpi_has_value
        widget = self._content_widget()
        return widget is not None and not widget.isHidden()

    def _has_stopped(self) -> bool:
        node = self._node()
        return node is not None and node.status == NodeStatus.ERROR

    def _is_updating(self) -> bool:
        """Is the stale thing on screen already being replaced?

        A dashboard is read while it is being driven, so "this number is out
        of date" and "this number is on its way" are different answers and
        the second one is the one that says to wait. The node is being
        recomputed if it is in a running plan, or if a reactive re-run has
        been asked for and hasn't started — which on a big flow is most of
        the wait, since the request sits behind whatever is already running.
        """
        node = self._node()
        if node is None:
            return False
        return (node.status in (NodeStatus.QUEUED, NodeStatus.RUNNING)
                or self._engine.is_requested(node.id))

    def refresh_freshness(self) -> None:
        """Re-read staleness and dim the content while it is being replaced.

        The dim is the honest part: a chart that is merely labelled STALE
        still reads as a chart, and on a flow that takes half a minute the
        old numbers get read as the new ones. Fading it says don't trust
        this yet, without throwing away what is there — blanking it would
        lose the comparison the user is usually mid-way through making.
        """
        self._on_old_file = self.tile.node_id in state_for(self._graph).old()
        dim = self._is_stale() and self._is_updating()
        self._proxy.setOpacity(0.45 if dim else 1.0)
        self.update()

    def _title(self) -> str:
        node = self._node()
        if node is None:
            return "(deleted node)"
        if self.styleable() and self.look().title_text:
            return self.look().title_text
        return node.label

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if self._kind() == "button":
            self._paint_button(painter)
            return
        if self._kind() == "note":
            self._paint_note(painter)
            return
        if self._kind() == "pagelinks":
            self._paint_page_links(painter)
            return
        w, h = self._size
        look = self.look()
        body = QRectF(0, 0, w, h)
        painter.setRenderHint(QPainter.Antialiasing)
        # square while maximized: the tile is flush to the viewport there, so
        # rounded corners would leave four notches of canvas showing at the
        # edges of the screen — which is exactly what the native overlay (a
        # plain rectangular widget) never does
        radius = 0.0 if self._fullscreen else look.radius
        if self._casts_shadow():
            self._paint_shadow(painter, body, radius)
        outline = QPainterPath()
        outline.addRoundedRect(body, radius, radius)
        if look.background not in (None, TRANSPARENT):
            painter.fillPath(self._fill_path(outline),
                             QColor(look.background))

        title_h = self._title_h()
        if title_h and look.title_background not in (None, TRANSPARENT):
            # clipped to the body, so the bar's lower corners are square
            # whatever shows beneath them — a transparent tile included
            painter.save()
            painter.setClipPath(outline)
            painter.fillRect(QRectF(0, 0, w, title_h),
                             QColor(look.title_background))
            painter.restore()
        self._paint_outline(painter, body, radius, theme.NODE_BORDER)

        if title_h:
            self._paint_title(painter, look, title_h)

        if self._shows_handle() and not self._fullscreen:
            # the grip is an invitation to resize; on a locked page, and on a
            # maximized tile sized by the viewport rather than by dragging
            # (see _edge_at, which already refuses both), it would be an
            # invitation to nothing
            painter.setPen(QPen(theme.NODE_SUBTEXT, 1.2))
            hr = self._handle_rect()
            for i in (4.0, 8.0, 12.0):
                painter.drawLine(QPointF(hr.right() - i, hr.bottom() - 2),
                                 QPointF(hr.right() - 2, hr.bottom() - i))

        if self._kind() == "kpi" and self._kpi_has_value:
            # a KPI is painted rather than widget-backed, so it fades here
            # instead of through the proxy's opacity
            updating = self._is_stale() and self._is_updating()
            painter.setOpacity(0.45 if updating else 1.0)
            self._paint_kpi_value(painter)
            painter.setOpacity(1.0)
        elif self._kind() in ("image", "pdf"):
            self._paint_image(painter)
        if self.grip_active():
            self._paint_grip(painter)

    def _paint_grip(self, painter: QPainter) -> None:
        """A title-less tile's furniture, over its content: the STALE pill
        always, and under the pointer the grip strip (while the page is
        being arranged) and the maximize glyph."""
        self.paint_stale_pill(painter)
        if not self._hovered or self._on_paper():
            return
        width = self._size[0]
        if self.grip_live():
            ground = QColor(theme.NODE_HEADER)
            ground.setAlphaF(0.85)
            radius = 0.0 if self._fullscreen else self.look().radius
            body = QPainterPath()
            body.addRoundedRect(QRectF(0, 0, width, self._size[1]),
                                radius, radius)
            painter.save()
            painter.setClipPath(body)
            painter.fillRect(self._grip_rect(), ground)
            painter.restore()
            # six dots, the grip every toolkit draws for "drag me"
            painter.save()
            painter.setPen(Qt.NoPen)
            painter.setBrush(theme.NODE_SUBTEXT)
            centre = width / 2.0
            for dx in (-6.0, 0.0, 6.0):
                for y in (4.5, 9.5):
                    painter.drawEllipse(QPointF(centre + dx, y), 1.2, 1.2)
            painter.restore()
        if self.can_fullscreen():
            box = self._fs_button_rect().adjusted(-2, -2, 2, 2)
            ground = QColor(theme.NODE_HEADER)
            ground.setAlphaF(0.92)
            painter.save()
            painter.setPen(Qt.NoPen)
            painter.setBrush(ground)
            painter.drawRoundedRect(box, 4.0, 4.0)
            painter.restore()
            self._paint_fullscreen_glyph(painter)

    def _paint_title(self, painter: QPainter, look, title_h: float) -> None:
        w, _ = self._size
        stale = self._is_stale()
        updating = stale and self._is_updating()
        word, colour = _stale_badge(updating, self._has_stopped())
        # the longer words need the wider reservation
        stale_w = (44.0 if word == "STALE" else 62.0) if stale else 0.0
        glyph_w = FS_BTN + 8.0 if self.can_fullscreen() else 0.0
        painter.setPen(QPen(QColor(look.title_color)))
        font = painter.font()
        font.setBold(bool(look.title_bold))
        font.setPointSizeF(look.title_size)
        painter.setFont(font)
        reserved = stale_w + glyph_w
        if look.title_align == "center":
            # the same room off both sides, or a centred title sits left of
            # the middle by the width of the badges
            rect = QRectF(10 + reserved, 0, w - 20 - 2 * reserved, title_h)
            align = Qt.AlignHCenter
        else:
            rect = QRectF(10, 0, w - 20 - reserved, title_h)
            align = (Qt.AlignRight if look.title_align == "right"
                     else Qt.AlignLeft)
        text = painter.fontMetrics().elidedText(
            self._title(), Qt.ElideRight, int(max(0.0, rect.width())))
        painter.drawText(rect, Qt.AlignVCenter | align, text)
        if stale:
            # amber for "you changed something and nothing is coming", the
            # calmer blue for "it is being recomputed" — one is a prompt to
            # act, the other a reason not to
            painter.setPen(QPen(colour))
            small = painter.font()
            small.setBold(True)
            small.setPointSizeF(7.5)
            painter.setFont(small)
            painter.drawText(
                QRectF(0, 0, w - 10 - glyph_w, title_h),
                Qt.AlignVCenter | Qt.AlignRight, word)
        if self.can_fullscreen():
            self._paint_fullscreen_glyph(painter)

    def paint_stale_pill(self, painter: QPainter) -> None:
        """STALE / UPDATING / STOPPED for a tile with no title bar to say it
        in: a small pill in the top corner, over the content."""
        if not self._is_stale():
            return
        word, colour = _stale_badge(self._is_updating(), self._has_stopped())
        glyph_w = FS_BTN + 8.0 if self.can_fullscreen() else 0.0
        painter.save()
        font = painter.font()
        font.setBold(True)
        font.setPointSizeF(7.0)
        painter.setFont(font)
        width = painter.fontMetrics().horizontalAdvance(word) + 12.0
        rect = QRectF(self._size[0] - 6.0 - glyph_w - width, 5.0, width, 14.0)
        ground = QColor(theme.NODE_HEADER)
        ground.setAlphaF(0.92)
        painter.setPen(Qt.NoPen)
        painter.setBrush(ground)
        painter.drawRoundedRect(rect, 7.0, 7.0)
        painter.setPen(QPen(colour))
        painter.drawText(rect, Qt.AlignCenter, word)
        painter.restore()

    def outline_pen(self, default_colour=None) -> Optional[QPen]:
        """The pen the tile's edge is drawn with, or None for no edge: the
        selection, its frame, or — for a frameless tile under the pointer
        while the page is being arranged — a faint dashed line, so there is
        something to find it by. Only under the pointer: a frameless page
        is meant to look frameless while it is being built, not covered in
        dashed boxes. A locked page draws none."""
        look = self.look()
        if self._looks_selected():
            return QPen(theme.SELECTION_OUTLINE,
                        max(1.5, look.frame_width if look.frame else 1.5))
        if look.frame:
            return QPen(QColor(look.frame_color) if look.frame_color
                        else (default_colour or theme.NODE_BORDER),
                        look.frame_width)
        if self._hovered and self._shows_handle() and not self._fullscreen:
            faint = QColor(theme.NODE_SUBTEXT)
            faint.setAlphaF(0.55)
            return QPen(faint, 1.0, Qt.DashLine)
        return None

    def _paint_outline(self, painter: QPainter, rect: QRectF, radius: float,
                       default_colour) -> None:
        pen = self.outline_pen(default_colour)
        if pen is None:
            return
        # drawn inside the edge, so a wide frame never spills past the tile
        # into its neighbour or outside the bounding rect
        half = pen.widthF() / 2.0
        inner = max(0.0, radius - half)
        painter.save()
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect.adjusted(half, half, -half, -half),
                                inner, inner)
        painter.restore()

    @staticmethod
    def _paint_shadow(painter: QPainter, rect: QRectF, radius: float) -> None:
        """A soft drop shadow: rings of faint black, dropped a little, which
        a raster blur would do better and at many times the cost per paint.

        Clipped to outside the tile. The tile paints over its content (the
        proxy stacks behind it), so rings drawn across the whole rect lay
        six veils of black over a chart — which turned a white tile's
        content grey."""
        painter.save()
        outside = QPainterPath()
        outside.addRect(rect.adjusted(-SHADOW_PAD, -SHADOW_PAD,
                                      SHADOW_PAD, SHADOW_PAD))
        body = QPainterPath()
        body.addRoundedRect(rect, radius, radius)
        painter.setClipPath(outside.subtracted(body), Qt.IntersectClip)
        painter.setPen(Qt.NoPen)
        steps = 6
        for i in range(steps, 0, -1):
            grow = i * 1.4
            if _theme.style("card_shadow") == "soft":
                # black rings read as a bruise on a pale page: a faint,
                # cool shadow lifts the card without outlining it
                painter.setBrush(QColor(30, 41, 70, 3 + (steps - i) * 2))
            else:
                painter.setBrush(QColor(0, 0, 0, 9 + (steps - i) * 5))
            painter.drawRoundedRect(rect.adjusted(-grow, -grow + 3.0,
                                                  grow, grow + 3.0),
                                    radius + grow, radius + grow)
        painter.restore()

    def _paint_fullscreen_glyph(self, painter: QPainter) -> None:
        """Four corner brackets, like a video player's fullscreen toggle:
        drawn on the outer box to maximize, on a smaller inner one to
        restore."""
        box = self._fs_button_rect().adjusted(2, 2, -2, -2)
        if self._fullscreen:
            box = box.adjusted(2, 2, -2, -2)
        # shorter arms on the smaller box, or the four brackets close up
        # into a plain square
        arm = box.width() / (3.6 if self._fullscreen else 2.6)
        painter.setPen(QPen(theme.NODE_TEXT if self._fs_hover
                            else theme.NODE_SUBTEXT, 1.3))
        for corner, sx, sy in ((box.topLeft(), 1, 1),
                               (box.topRight(), -1, 1),
                               (box.bottomRight(), -1, -1),
                               (box.bottomLeft(), 1, -1)):
            painter.drawLine(corner,
                             QPointF(corner.x() + sx * arm, corner.y()))
            painter.drawLine(corner,
                             QPointF(corner.x(), corner.y() + sy * arm))

    def _paint_kpi_value(self, painter: QPainter) -> None:
        """The KPI number and caption, painted like the canvas Card body —
        vector text stays crisp at every zoom, no proxy widget needed."""
        node = self._node()
        rect = self._content_rect()
        avail = rect.adjusted(8, 2, -8, -20)
        text = kpi_text(self._kpi_value,
                        str(node.params.get("format", "") or ""))
        size = min(avail.height() * 0.62,
                   avail.width() / (0.62 * max(1, len(text))))
        font = painter.font()
        font.setBold(True)
        font.setPointSizeF(max(9.0, size))
        painter.setFont(font)
        advance = painter.fontMetrics().horizontalAdvance(text)
        while advance > avail.width() and font.pointSizeF() > 9.0:
            font.setPointSizeF(
                max(9.0, font.pointSizeF() * avail.width() * 0.99 / advance))
            painter.setFont(font)
            advance = painter.fontMetrics().horizontalAdvance(text)
        painter.setPen(QPen(theme.NODE_TEXT))
        painter.drawText(avail, Qt.AlignCenter, text)

        painter.setPen(QPen(theme.NODE_SUBTEXT))
        font = painter.font()
        font.setBold(False)
        font.setPointSizeF(8.0)
        painter.setFont(font)
        caption = painter.fontMetrics().elidedText(
            kpi_caption(node.params), Qt.ElideRight, int(rect.width() - 16))
        painter.drawText(
            QRectF(rect.left() + 8, rect.bottom() - 18,
                   rect.width() - 16, 16),
            Qt.AlignHCenter | Qt.AlignVCenter, caption)

    def _paint_button(self, painter: QPainter) -> None:
        """The Action Button face, identical to NodeItem._paint_button — a
        button tile IS the button, not a card around one."""
        w, h = self._size
        rect = QRectF(0, 0, w, h)
        painter.setRenderHint(QPainter.Antialiasing)
        body = QPainterPath()
        body.addRoundedRect(rect, 10, 10)
        painter.fillPath(body, theme.BUTTON_ACCENT)
        chosen = self._looks_selected()
        outline = QPen(theme.SELECTION_OUTLINE if chosen
                       else theme.NODE_BORDER, 2.0 if chosen else 1.2)
        painter.setPen(outline)
        painter.drawPath(body)

        painter.setPen(QPen(QColor("#ffffff")))
        font = painter.font()
        font.setBold(True)
        font.setPointSizeF(9.5)
        painter.setFont(font)
        painter.drawText(rect.adjusted(8, 4, -8, -4),
                         Qt.AlignCenter | Qt.TextWordWrap,
                         f"▶  {self._title()}")
        self._paint_edit_mode(painter, body)

    def _paint_edit_mode(self, painter: QPainter, body: QPainterPath) -> None:
        """The dashed outline that says a click will move this, not fire
        it — the canvas button's cue for the same mode."""
        if self._edit:
            painter.setPen(QPen(theme.SELECTION_OUTLINE, 1.2, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(body)

    def _button_does(self) -> str:
        """What clicking this button tile does, for its tooltip."""
        node = self._node()
        if node is not None and node.params.get("action") == "Go to page":
            page = self._graph.pages.get(str(node.params.get("page") or ""))
            return (f"Click to go to {page.title}" if page is not None
                    else "Click to go to a page (none chosen)")
        return "Click to run"

    # ---------------------------------------------------------------- notes

    def _note_document(self):
        """The Note's markdown, laid out to the tile's width. Built once per
        text (refresh_content drops it) and re-flowed when the tile is
        resized, which is far cheaper than a fresh parse per paint."""
        from ..canvas.node_item import NOTE_PAD, note_document
        width = max(1.0, self._size[0] - 2 * NOTE_PAD)
        if self._note_doc is None:
            node = self._node()
            self._note_doc = note_document(
                node.params.get("text", "") if node is not None else "", width)
        elif self._note_doc.textWidth() != width:
            self._note_doc.setTextWidth(width)
        return self._note_doc

    def _paint_note(self, painter: QPainter) -> None:
        """The Note card, the way the canvas paints it — a tinted body, the
        text inset, and a grip — but with no title bar: a note on a page is
        the text itself, not a card with a name on top."""
        from PySide6.QtGui import QAbstractTextDocumentLayout, QPalette
        from ..canvas.node_item import NOTE_PAD
        w, h = self._size
        node = self._node()
        painter.setRenderHint(QPainter.Antialiasing)
        look = self.look()
        rect = QRectF(0, 0, w, h)
        outline = QPainterPath()
        outline.addRoundedRect(rect, look.radius, look.radius)
        if self._casts_shadow():
            self._paint_shadow(painter, rect, look.radius)
        if look.background is None:
            # a note's own ground: its node's colour, tinted, see-through
            body = QColor(theme.tint(theme.NODE_BODY, node.color,
                                     theme.TINT_SOFT)
                          if node is not None and node.color
                          else theme.NODE_BODY)
            body.setAlphaF(0.75)
            painter.fillPath(outline, body)
        elif look.background != TRANSPARENT:
            painter.fillPath(outline, QColor(look.background))
        self._paint_outline(painter, rect, look.radius, theme.GRID_COARSE)

        painter.save()
        painter.translate(NOTE_PAD, NOTE_PAD)
        painter.setClipRect(QRectF(0, 0, w - 2 * NOTE_PAD, h - 2 * NOTE_PAD))
        context = QAbstractTextDocumentLayout.PaintContext()
        context.palette.setColor(
            QPalette.Text, QColor(look.title_color) if look.title_color
            else theme.NODE_TEXT)
        context.palette.setColor(QPalette.Link, theme.SELECTION_OUTLINE)
        self._note_document().documentLayout().draw(painter, context)
        painter.restore()

        if self._shows_handle():
            painter.setPen(QPen(theme.NODE_SUBTEXT, 1.2))
            hr = self._handle_rect()
            for i in (4.0, 8.0):
                painter.drawLine(QPointF(hr.right() - i, hr.bottom() - 2),
                                 QPointF(hr.right() - 2, hr.bottom() - i))

    def _note_link_at(self, pos: QPointF) -> str:
        """The href of the Markdown link under `pos`, or "" — the canvas
        card's hit-test, against the tile's own layout of the text."""
        if self._kind() != "note":
            return ""
        from ..canvas.node_item import NOTE_PAD
        local = QPointF(pos.x() - NOTE_PAD, pos.y() - NOTE_PAD)
        return self._note_document().documentLayout().anchorAt(local)

    def _open_note_link(self, href: str) -> None:
        """Web and mail links only, as on the canvas (ui/web_links.py): a
        note is text someone else wrote, and a file: link in it should not
        be one click from running something."""
        from flograph.core.page_nav import is_page_link
        from ..web_links import open_web_link
        if is_page_link(href):
            # [Costs](page:Costs): to another page of this dashboard
            scene = self.scene()
            if scene is not None and hasattr(scene, "page_link_clicked"):
                scene.page_link_clicked.emit(href)
            return
        open_web_link(href)

    # ----------------------------------------------------- page links (AB3)

    def _linked_pages(self) -> list:
        from flograph.core.page_nav import linked_pages
        node = self._node()
        if node is None:
            return []
        return linked_pages(self._graph.pages, node.params, self._host_page())

    def _host_page(self) -> Optional[str]:
        """The page this tile sits on: its links highlight it, and "this
        page's group" means its group. None off a page (a hover preview)."""
        return getattr(self.scene(), "page_id", None)

    def _page_links_vertical(self) -> bool:
        node = self._node()
        return node is not None and \
            str(node.params.get("layout", "Row")) == "Column"

    def _page_link_at(self, pos: QPointF) -> Optional[str]:
        if self._kind() != "pagelinks":
            return None
        from ..page_links import page_at
        w, h = self._size
        return page_at(QRectF(0, 0, w, h), self._linked_pages(), pos,
                       self._page_links_vertical())

    def _paint_page_links(self, painter: QPainter) -> None:
        from ..page_links import paint_links
        w, h = self._size
        node = self._node()
        paint_links(painter, QRectF(0, 0, w, h), self._linked_pages(),
                    self._host_page(), self._page_links_vertical(),
                    selected=self._looks_selected(),
                    tint=node.color if node is not None else None)
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(0, 0, w, h), 8, 8)
        self._paint_edit_mode(painter, outline)
        if self._shows_handle():
            painter.setPen(QPen(theme.NODE_SUBTEXT, 1.2))
            hr = self._handle_rect()
            for i in (4.0, 8.0):
                painter.drawLine(QPointF(hr.right() - i, hr.bottom() - 2),
                                 QPointF(hr.right() - 2, hr.bottom() - i))

    # ------------------------------------------------------------ behaviour

    def _edge_at(self, pos: QPointF) -> Optional[str]:
        """Which resize edge/corner (if any) a point grabs: "right", "bottom",
        "corner", or None. Buttons are fixed-size and never resize; a
        maximized tile is sized by the viewport, not by dragging."""
        # One choke point for both the resize press and the hover cursor, so
        # a locked tile neither resizes nor pretends it could.
        if self._kind() == "button" or self._fullscreen \
                or self._layout_locked:
            return None
        w, h = self._size
        near_right = w - EDGE_MARGIN <= pos.x() <= w + EDGE_MARGIN
        near_bottom = h - EDGE_MARGIN <= pos.y() <= h + EDGE_MARGIN
        within_h = -EDGE_MARGIN <= pos.y() <= h + EDGE_MARGIN
        within_w = -EDGE_MARGIN <= pos.x() <= w + EDGE_MARGIN
        if self._handle_rect().contains(pos) or (near_right and near_bottom):
            return "corner"
        if near_right and within_h:
            return "right"
        if near_bottom and within_w:
            return "bottom"
        return None

    def _over_fs_button(self, pos: QPointF) -> bool:
        return self.can_fullscreen() and self._fs_button_rect().contains(pos)

    def _pager_at(self, pos: QPointF) -> int:
        """-1 or +1 if `pos` is on a page chevron, 0 if it is not."""
        from ..canvas.pdf_card import chevron_at
        return chevron_at(self._pager, pos)

    def _step_page(self, step: int) -> None:
        """Turn a PDF tile's page.

        "page" is a cosmetic param, so unlike a slicer tick or a sheet edit
        this commits and stops — nothing is dirtied and no re-run is asked
        for, because the page is drawn from a document the tile already has
        open. It goes through the undo stack all the same, so paging is
        undoable and the canvas card follows in the same breath.
        """
        from ..canvas.pdf_card import stepped_page
        scene = self.scene()
        node = self._node()
        if scene is None or node is None or self._image is None:
            return
        page = stepped_page(self._image, step)
        if page == node.params.get("page"):
            return
        from ..commands import SetParamCommand
        scene.undo_stack.push(
            SetParamCommand(self._graph, node.id, "page", page))

    def _apply_edge_cursor(self, pos: QPointF) -> None:
        """The cursor is a promise: it changes shape only where something
        will actually happen.

        On a locked page that leaves very little — the maximize glyph and a
        PDF's page chevrons — because everything else the shapes advertise
        is layout work that view mode has taken away. The title bar is the
        one that gave the game away: `_edge_at` already returns None when
        locked, so the resize arrows were right, but the four-way move
        cursor still appeared over the top of every card, promising a drag
        that could not happen.

        The plain arrow at the end is deliberate, and was briefly an
        unsetCursor() instead on the reasoning that the tile should leave
        the cursor to whatever is under it. It should not: an item with no
        cursor of its own lets the *viewport's* show through, and the
        viewport wears the last cursor an item gave it until something
        takes it back (see DashboardView.set_navigation_locked, which is the
        other half of this). Embedded widgets are child items with cursors
        of their own and are unaffected either way — which is why a slicer
        looked right while every card around it wore a move cursor.
        """
        edge = self._edge_at(pos)
        if (self._over_fs_button(pos) or self._pager_at(pos)
                or self._note_link_at(pos)
                or (not self._edit and self._page_link_at(pos))):
            self.setCursor(Qt.PointingHandCursor)
        elif edge == "corner" or (edge and self.tile.aspect):
            # a shaped tile's edges move both sides at once, so they promise
            # the diagonal rather than the one side they sit on
            self.setCursor(Qt.SizeFDiagCursor)
        elif edge == "right":
            self.setCursor(Qt.SizeHorCursor)
        elif edge == "bottom":
            self.setCursor(Qt.SizeVerCursor)
        elif ((pos.y() < self._title_h()
               or (self.grip_live() and self._grip_rect().contains(pos))
               or self._kind() in ("note", "pagelinks"))
                and not self._fullscreen and not self._layout_locked):
            # the title drag bar — or, for the kinds with none, all of it
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.setCursor(Qt.ArrowCursor)

    def hoverMoveEvent(self, event) -> None:
        if self._kind() == "button":
            super().hoverMoveEvent(event)
            return
        self._set_fs_hover(self._over_fs_button(event.pos()))
        self._set_pager_hover(self._pager_at(event.pos()))
        self._apply_edge_cursor(event.pos())
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self._set_hovered(False)
        self._set_fs_hover(False)
        self._set_pager_hover(0)
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def _set_pager_hover(self, step: int) -> None:
        if step == self._pager_hover:
            return
        self._pager_hover = step
        self.update()

    def _set_fs_hover(self, hovered: bool) -> None:
        if hovered == self._fs_hover:
            return
        self._fs_hover = hovered
        self.setToolTip(("Restore (Esc)" if self._fullscreen
                         else "Maximize to fill the page") if hovered else "")
        self.update()

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemSceneHasChanged and self._built:
            # the page a tile lands on is where half its look comes from
            self.restyle()
        if change == QGraphicsItem.ItemPositionChange and self._dragging \
                and snapping_active(self.scene()):
            step = grid_step(self.scene())
            x, y = snap_point(value.x(), value.y(), step)
            return QPointF(x, y)
        if change == QGraphicsItem.ItemSelectedHasChanged and not value \
                and self._edit:
            # deselected — clicking anywhere else — ends edit mode
            self._edit = False
            self.update()
        if change == QGraphicsItem.ItemVisibleHasChanged:
            # maximizing one tile hides the rest — an animation nobody can
            # see should not be spending frames. A report tile is hidden by
            # its own maximize too, which hands its document to an overlay.
            if self._image is not None:
                self._image.set_playing(bool(value))
            if self._report_animator is not None:
                self._report_animator.set_playing(bool(value))
        return super().itemChange(change, value)

    def mousePressEvent(self, event) -> None:
        if self._kind() == "button":
            if event.button() == Qt.LeftButton and not self._edit:
                # a left-click fires, selected or not — only edit mode (a
                # right-click) turns the face into something that drags,
                # the same semantics as the canvas button
                self._fired = True
                self._fire_button()
                event.accept()
                return
            if event.button() == Qt.RightButton:
                # no context menu on dashboards: right-click is edit mode,
                # in which left-drag moves and Delete removes
                self._enter_edit()
                event.accept()
                return
        if self._kind() == "pagelinks":
            # the Action Button's rules: a click on a page goes there unless
            # the strip is in edit mode (a right-click), when it drags. The
            # gaps between the buttons drag it either way.
            if event.button() == Qt.LeftButton and not self._edit:
                page_id = self._page_link_at(event.pos())
                if page_id is not None:
                    self._fired = True
                    scene = self.scene()
                    if scene is not None and hasattr(scene, "page_link_clicked"):
                        scene.page_link_clicked.emit(page_id)
                    event.accept()
                    return
            if event.button() == Qt.RightButton:
                self._enter_edit()
                event.accept()
                return
        if (event.button() == Qt.LeftButton and not event.modifiers()
                and self._note_link_at(event.pos())):
            # A link in a Note: neither select nor drag, and the release
            # opens it — the canvas card's gesture. Before the lock check,
            # like the pager below: a locked page is the one being read.
            self._note_link_press = QPointF(event.pos())
            event.accept()
            return
        if event.button() == Qt.LeftButton and self._pager_at(event.pos()):
            # Accepted rather than passed on, so paging a document does not
            # also select the tile — and deliberately before the lock check
            # below: a locked page is a *finished* dashboard, which is the
            # one someone is reading and most wants to turn the pages of.
            self._step_page(self._pager_at(event.pos()))
            event.accept()
            return
        if event.button() == Qt.LeftButton and self._over_fs_button(event.pos()):
            self._fs_gesture = True
            self._press_pos = self.pos()
            self._press_size = self._size
            self._request_fullscreen()
            event.accept()
            return
        self._press_scene_pos = event.scenePos()
        self._press_pos = self.pos()
        self._press_size = self._size
        edge = (self._edge_at(event.pos())
                if event.button() == Qt.LeftButton else None)
        if edge is not None:  # buttons return None (fixed-size, like on canvas)
            self._resizing = True
            self._resize_edge = edge
            event.accept()
            return
        if event.button() == Qt.LeftButton and not self._fullscreen \
                and not self._layout_locked:
            # Only the title bar starts a move; a press on the body just
            # selects. Buttons and notes have no title bar and no widget
            # inside to hand the press to, so they drag whole-body.
            if self._kind() not in ("button", "note", "pagelinks") \
                    and event.pos().y() >= self._grab_h():
                self._move_suppressed = True
                self.setFlag(QGraphicsItem.ItemIsMovable, False)
            else:
                self._dragging = True
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._fs_gesture:
            # the toggle already re-enabled ItemIsMovable; without this, hand
            # drift before the button comes back up drags the restored tile
            event.accept()
            return
        if self._resizing:
            edge = self._resize_edge
            width, height = self._size
            delta = event.scenePos() - self._press_scene_pos
            snapping = snapping_active(self.scene(), event.modifiers())
            step = grid_step(self.scene())
            min_w, min_h = self._min_size()
            if edge in ("right", "corner"):
                width = self._press_size[0] + delta.x()
                if snapping:
                    width = snap(width, step)
                width = max(min_w, width)
            if edge in ("bottom", "corner"):
                height = self._press_size[1] + delta.y()
                if snapping:
                    height = snap(height, step)
                height = max(min_h, height)
            aspect = self._drag_aspect(event.modifiers())
            if aspect is not None:
                from flograph.core.aspect import keep_aspect, leading_side
                lead = leading_side(edge, self._press_size, (width, height))
                width, height = keep_aspect(width, height, aspect, lead,
                                            (min_w, min_h))
            self.prepareGeometryChange()
            self._size = (width, height)
            self._layout_proxy()
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def _min_size(self) -> tuple[float, float]:
        """How small a resize may make this tile."""
        if self._kind() == "note":
            return (NOTE_MIN_W, NOTE_MIN_H)
        if self._kind() == "pagelinks":
            return (PAGE_LINKS_MIN_W, PAGE_LINKS_MIN_H)
        return (MIN_W, MIN_H)

    def _enter_edit(self) -> None:
        """Right-click on a button or a strip of page links: select it alone
        and let a left-drag move it (a Page Links strip resizes too) until
        it is deselected. Nothing on a locked page, which has no layout to
        change."""
        if self._layout_locked:
            return
        scene = self.scene()
        if scene is not None:
            # alone, so a drag of it doesn't carry anything else along
            scene.clearSelection()
        self.setSelected(True)
        self._edit = True
        self.update()

    def _drag_aspect(self, modifiers) -> Optional[float]:
        """The shape a resize drag keeps, or None for a free one.

        A tile with a stated shape always keeps it — that is what stating
        it was for — and a different one is picked from the Shape menu, not
        dragged into. Holding Shift keeps the shape a *free* tile had when
        the drag began: the convention drawing programs share, and the one
        modifier the grid's bypass (Ctrl) leaves spare.
        """
        if self.tile.aspect:
            return self.tile.aspect
        if modifiers & Qt.ShiftModifier:
            width, height = self._press_size
            return width / height if height > 0 else None
        return None

    def mouseDoubleClickEvent(self, event) -> None:
        """Double-clicking the title bar maximizes/restores, the way a window
        title bar does. The body belongs to the embedded widget (the proxy
        sits on top of it), so its double-clicks never reach us. On a button
        it is one click: Qt would hand us the second half as another press,
        and what the button sends would go twice."""
        if self._kind() == "button" and not self._edit \
                and event.button() == Qt.LeftButton:
            self._fired = True      # and the release has nothing to do
            event.accept()
            return
        if event.button() == Qt.LeftButton and self.can_fullscreen() \
                and event.pos().y() < self._grab_h():
            # same gesture ownership as the button: the release that follows
            # a double-click must not push the toggled geometry as a move
            self._fs_gesture = True
            self._press_pos = self.pos()
            self._press_size = self._size
            self._request_fullscreen()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        scene = self.scene()
        if self._fired:
            # The press already did its job. Passed on, the release would
            # select the tile — Qt selects an item on the release of a click
            # that didn't move — and a selected button or strip of links
            # drags instead of firing, so the next click on it (coming back
            # to a page a link left from, say) moved it. Found by Dan (AB).
            self._fired = False
            event.accept()
            return
        if self._note_link_press is not None:
            # the press on a link owned the gesture; a release that didn't
            # travel off it is a click, anything else changed its mind
            href = self._note_link_at(event.pos())
            travelled = (event.pos() - self._note_link_press).manhattanLength()
            self._note_link_press = None
            if href and travelled < 4:
                self._open_note_link(href)
            event.accept()
            return
        if self._fs_gesture:
            # ends the toggle gesture, pushing nothing: the geometry either
            # side of it is the view's doing, not a drag
            self._fs_gesture = False
            self._resizing = False
            self._dragging = False
            event.accept()
            return
        if self._fullscreen:
            # geometry is view-owned while maximized — never push a rect
            self._resizing = False
            super().mouseReleaseEvent(event)
            return
        if self._resizing:
            self._resizing = False
            if scene is not None and self._size != self._press_size:
                scene.push_tile_rect(
                    self.tile.id,
                    (self._press_pos.x(), self._press_pos.y(),
                     *self._press_size),
                    (self.pos().x(), self.pos().y(), *self._size))
            event.accept()
            return
        if self._move_suppressed:
            self._move_suppressed = False
            self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self._dragging = False
        super().mouseReleaseEvent(event)
        if self.pos() != self._press_pos and scene is not None:
            scene.push_tile_rect(
                self.tile.id,
                (self._press_pos.x(), self._press_pos.y(), *self._press_size),
                (self.pos().x(), self.pos().y(), *self._size))
