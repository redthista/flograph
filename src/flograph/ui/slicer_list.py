"""The Slicer's card body — hosted by the canvas card and by dashboard
tiles. The widget only reflects and reports the selection; the host commits
the emitted param value and triggers the downstream re-run.

Three things live here:

* `_Selection` — what is ticked, as **paths** down the slicer's columns
  (see `flograph.core.slicer`). It owns every rule about ticking: a parent
  tick standing for its children, unticking one child of a ticked parent,
  and rolling a fully-ticked set of children back up into the parent so the
  saved param stays the size of what you meant rather than the size of the
  data.
* three views over it — a checkbox **tree** (a plain list when there is one
  column), **cards** you click, and a **dropdown**. They are views in the
  strict sense: none of them holds selection state, so switching layout
  cannot change what is selected, and two views of the same node (a canvas
  card and its dashboard tile) cannot drift apart.
* `SlicerPanel` — the whole assembly, and the only thing a host talks to.

A view never edits the selection *and* redraws itself: it asks the model to
change, then rebuilds from the model. A tick can flip an ancestor three
levels up from part-filled to filled, so redrawing only the row that was
clicked would be wrong more often than it was right.
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication, QGridLayout, QLabel, QLineEdit, QScrollArea,
    QSizePolicy, QStyle, QStyleOptionButton, QStyleOptionViewItem,
    QStyledItemDelegate, QToolButton, QTreeWidget, QTreeWidgetItem,
    QTreeWidgetItemIterator, QVBoxLayout, QWidget,
)

from flograph.core.slicer import (SlicerOptions, TreeNode, dump_paths,
                                  is_descendant, normalise, path_label,
                                  selected_paths)

from . import theme
from .canvas import popup_lift
from .controls import in_order
from .flow_layout import FlowLayout
from flograph.ui import theme as _theme  # noqa: E402

# How many rows to *build at once*. Not a cap on the slicer: the full value
# list is held in the model and every value is reachable through the search
# box, which re-renders to the matches. Qt builds one child per row, so
# materialising tens of thousands of them at once locks the UI up while it
# works and scrolls badly afterwards — this bounds that cost without
# bounding what the slicer can filter on. Ticks on values outside the
# rendered window are kept (they live in the selection, not in the rows) and
# reported, so nothing is lost by a value not currently having a row.
RENDER_BUDGET = 500
MODES = ("multi", "single")
LAYOUTS = ("list", "cards", "dropdown")

#: role carrying a row's path, so a view can go from a clicked widget back
#: to the model without keeping a parallel index
_PATH_ROLE = Qt.UserRole + 1

#: the label on a filled tile, once the accent is too light for white
_DARK_INK = "#111827"


def accent_colour(value: str) -> QColor:
    """The slicer's accent as a colour: what the node's "accent" param says,
    or the theme's own button accent when it says nothing.

    A garbled hex is treated as "nothing" rather than allowed through as
    QColor's invalid black, which would silently paint every tick the same
    colour as the card and read as the slicer having broken.
    """
    colour = QColor(value) if value else QColor()
    return colour if colour.isValid() else QColor(theme.BUTTON_ACCENT)


def ink_on(colour: QColor) -> str:
    """Near-black or white — whichever a label stays readable in on top of
    `colour`. A fixed white label disappears on a yellow or lime accent, and
    picking one of those is exactly the sort of thing a filter panel does."""
    luminance = (0.299 * colour.red() + 0.587 * colour.green()
                 + 0.114 * colour.blue()) / 255
    return _DARK_INK if luminance > 0.6 else "#ffffff"


# --------------------------------------------------------------- selection

class MissingNode(TreeNode):
    """A ticked path the slicer's data no longer has — drawn greyed as
    "store A (not in data)" so it can be seen and unticked."""

    __slots__ = ()

    def __init__(self, path) -> None:
        super().__init__(f"{path_label(path)} (not in data)", tuple(path))
        self.row = True


class _Selection:
    """What is ticked, and every rule for changing it.

    Deliberately free of any widget: the three views and both hosts share
    one of these, and a rule that lived in a view would be a rule the other
    two layouts quietly did differently.
    """

    def __init__(self) -> None:
        self.options = SlicerOptions([], [])
        self.mode = "multi"
        self.show_counts = False
        # chrome and colour live here beside mode rather than on each view:
        # the dropdown builds a second toolbar and a second tree inside its
        # popup, and anything held per-view would have to be handed to both
        self.show_search = True
        self.show_buttons = True
        # how far a tree opens when it arrives — see opens_at
        self.open_levels = 0
        # the + and − that open or shut every branch
        self.show_fold = True
        self.accent = ""
        self.filter_text = ""
        self.paths: list[tuple[str, ...]] = []
        self._roots: list[TreeNode] = []
        self._index: dict[tuple[str, ...], TreeNode] = {}
        # ticks on values the data no longer has — see _place_missing
        self._missing: list[TreeNode] = []
        self._missing_index: dict[tuple[str, ...], TreeNode] = {}

    # ---- what there is to pick from

    def set_options(self, options: SlicerOptions) -> None:
        self.options = options
        self._roots = options.tree()
        self._index = {node.path: node
                       for root in self._roots for node in root.walk()}
        self._place_missing()

    def _place_missing(self) -> None:
        """Give every tick on a value the data no longer has a row of its
        own — "store A (not in data)", greyed, at the top.

        The node still filters on such a tick (to no rows, usually: a store
        picked under one region, then the region changed upstream), so a
        card that drew nothing for it showed an empty slicer passing
        nothing. Shown, it says what is filtering and is one click to clear.

        Taken when the data or the saved selection arrives, not on every
        tick, so unticking one leaves its row there, unticked, rather than
        pulling it out from under the click; the next refresh drops it.
        """
        self._missing = [MissingNode(p) for p in self.paths
                         if not self._reachable(p)]
        self._missing_index = {node.path: node for node in self._missing}

    def _reachable(self, path) -> bool:
        """Is `path` still a place in the tree? A path shallower than the
        full depth is a branch, which is as real as a leaf."""
        return tuple(path) in self._index

    @property
    def depth(self) -> int:
        return self.options.depth

    def opens_at(self, depth: int) -> bool:
        """Whether a branch at this depth (0 = the top level) arrives open:
        every one when `open_levels` is 0, otherwise only those whose
        children still sit within the first `open_levels` levels (N5)."""
        return self.open_levels <= 0 or depth + 1 < self.open_levels

    def node(self, path) -> Optional[TreeNode]:
        path = tuple(path)
        return self._index.get(path) or self._missing_index.get(path)

    # ---- reading the state

    def covered(self, path) -> bool:
        """Is this path inside something already ticked? True for the ticked
        path itself and for everything under it."""
        path = tuple(path)
        return any(sel == path or is_descendant(path, sel)
                   for sel in self.paths)

    def state(self, node: TreeNode) -> Qt.CheckState:
        """Filled / part-filled / empty for one row.

        Computed, never stored: a parent whose children are all ticked reads
        as ticked whether or not the parent itself is in the selection, so
        the two ways of arriving at "all of north" look identical.

        Ragged data is the exception. When the parent is a row of its own as
        well as a branch — a store that has its own rows *and* aisles under
        it — ticking every aisle is not ticking the store, because the
        store's own rows are still out. That reads part-filled until the
        store itself is ticked.
        """
        if self.covered(node.path):
            return Qt.Checked
        if node.children:
            states = [self.state(child) for child in node.children]
            if all(s == Qt.Checked for s in states) and not node.row:
                return Qt.Checked
            if any(s != Qt.Unchecked for s in states):
                return Qt.PartiallyChecked
        return Qt.Unchecked

    def is_checked(self, path) -> bool:
        node = self.node(path)
        return node is not None and self.state(node) == Qt.Checked

    # ---- changing it

    def set_paths(self, paths) -> None:
        self.paths = self._compact(normalise(paths))
        self._place_missing()

    def toggle(self, path) -> None:
        path = tuple(path)
        was_on = self.is_checked(path)
        if self.mode == "single":
            # radio behaviour: one at a time, and the ticked one clears
            self.paths = [] if was_on else [path]
            return
        if was_on:
            self._untick(path)
        else:
            kept = [p for p in self.paths if not is_descendant(p, path)]
            kept.append(path)
            self.paths = self._compact(normalise(kept))

    def _untick(self, path) -> None:
        """Clear `path`, including when what is ticked is an *ancestor* of
        it: "north" minus "north > store A" is the rest of north's stores,
        so the ancestor is replaced by the siblings it stood for, level by
        level down to the row that was clicked."""
        kept: list[tuple[str, ...]] = []
        for sel in self.paths:
            if sel == path or is_descendant(sel, path):
                continue                       # inside what is being cleared
            if is_descendant(path, sel):
                kept.extend(self._siblings_along(sel, path))
                continue
            kept.append(sel)
        self.paths = self._compact(normalise(kept))

    def _siblings_along(self, ancestor, path) -> list[tuple[str, ...]]:
        """Everything under `ancestor` that is *not* on the way down to
        `path` — the branches a broken-up parent tick leaves behind."""
        out: list[tuple[str, ...]] = []
        for depth in range(len(ancestor), len(path)):
            parent = self._index.get(tuple(path[:depth]))
            if parent is None:
                continue
            for child in parent.children:
                if child.path != tuple(path[:depth + 1]):
                    out.append(child.path)
        return out

    def _compact(self, paths) -> list[tuple[str, ...]]:
        """Roll a fully-ticked set of children up into their parent.

        Without this, Select All on a two-level slicer over a wide table
        writes every leaf path into the saved param — thousands of entries
        describing "everything". Purely a tidying step: `state()` already
        draws both forms the same and `matches()` already filters them the
        same.

        Not so for a branch that is a row of its own (ragged data): rolling
        its children up into it would quietly add its own rows to the
        filter, so that one stays spelled out.
        """
        chosen = {tuple(p) for p in paths}
        # deepest first, so a rolled-up level is available to the one above
        for node in sorted((n for root in self._roots for n in root.walk()
                            if n.children and not n.row),
                           key=lambda n: -n.depth):
            if node.path in chosen:
                continue
            if all(child.path in chosen for child in node.children):
                for child in node.children:
                    chosen.discard(child.path)
                chosen.add(node.path)
        order = {node.path: i for i, node in
                 enumerate(n for root in self._roots for n in root.walk())}
        return sorted(chosen, key=lambda p: order.get(p, len(order)))

    def trim_to_single(self) -> bool:
        """Entering single mode with several ticks: keep the first, so the
        card and the param it commits never disagree about how many values
        are active. True when something was dropped."""
        if len(self.paths) <= 1:
            return False
        # the first one the card can draw: a tick on a value the data no
        # longer has would leave single mode showing nothing picked while
        # the node still filtered on it
        shown = [p for p in self.paths if self._reachable(p)]
        self.paths = (shown or self.paths)[:1]
        return True

    def select_all(self) -> bool:
        """Tick everything the search currently matches — a no-op in single
        mode, where only one value can be picked."""
        if self.mode == "single":
            return False
        before = list(self.paths)
        self.set_paths(list(self.paths) + self.matching_paths())
        return self.paths != before

    def clear_all(self) -> bool:
        """Untick everything the search currently matches — and any tick
        on a value the data no longer has. Those draw nowhere, so no search
        matches them, yet the node still filters on them: left in, None
        changed nothing and the card stayed stuck on rows it couldn't show."""
        before = list(self.paths)
        self.paths = [p for p in self.paths if self._reachable(p)]
        for path in self.matching_paths():
            if self.is_checked(path):
                self._untick(path)
        return self.paths != before

    def matching_paths(self) -> list[tuple[str, ...]]:
        """The deepest rows the search matches — what All / None act on.
        Reaches matches with no row built, not just the ones on screen."""
        out: list[tuple[str, ...]] = []

        def visit(visible):
            for node, children in visible:
                # a branch that is also a row of its own counts as both:
                # without its own entry, Select All would tick every aisle
                # and still leave the store's own rows filtered out.
                # A missing value is not something to pick — All would
                # put back the tick it is there to let you take away
                if isinstance(node, MissingNode):
                    continue
                if node.row or not children:
                    out.append(node.path)
                visit(children)
        visit(self.visible())
        return out

    # ---- what to draw

    def visible(self) -> list:
        """The tree the search leaves, as nested (node, children) pairs.

        A row survives if it matches, if an ancestor matched (its whole
        branch is relevant), if a descendant matched (you need the branch to
        reach it), or if it is ticked — a tick always keeps a row, so a
        search never hides what it would be undoing.
        """
        needle = self.filter_text.lower()

        def visit(node: TreeNode, ancestor_hit: bool):
            hit = ancestor_hit or not needle or needle in node.value.lower()
            children = [kid for kid in
                        (visit(child, hit) for child in node.children)
                        if kid is not None]
            if hit or children or self.state(node) != Qt.Unchecked:
                return (node, children)
            return None

        # missing values first: they are what is filtering, and kept even
        # when unticked so the row a click just cleared stays under it
        return [(node, []) for node in self._missing] + \
            [row for row in (visit(root, False) for root in self._roots)
             if row is not None]

    def flat_rows(self, budget: int = RENDER_BUDGET):
        """`visible()` flattened for a list-shaped view: (node, depth) in
        display order, plus how many rows were left unbuilt."""
        rows: list[tuple[TreeNode, int]] = []
        overflow = [0]

        def walk(entries, depth):
            for node, children in entries:
                if len(rows) >= budget:
                    overflow[0] += 1 + _count(children)
                    continue
                rows.append((node, depth))
                walk(children, depth + 1)

        def _count(entries) -> int:
            return sum(1 + _count(kids) for _n, kids in entries)

        walk(self.visible(), 0)
        return rows, overflow[0]

    # ---- reporting

    def committed_value(self) -> str:
        return dump_paths(self.paths)

    def selected_leaves(self) -> list[tuple[str, ...]]:
        """Every full-depth row currently ticked — the unit the summary
        counts, so "3/12" means three of twelve rows of data, not three of
        twelve entries in the param."""
        return [path for path in self.options.paths if self.covered(path)]

    def summary(self) -> str:
        total = len(self.options.paths)
        if not total:
            return ""
        return f"{len(self.selected_leaves())}/{total}"

    def button_label(self) -> str:
        """What a dropdown says when it is shut.

        Nothing ticked means the slicer passes everything, which reads as
        "All" — not "none". So does ticking *every* value, because it keeps
        exactly the same rows: a shut dropdown should say what comes
        through it, and "12 selected" over twelve values is a count of the
        clicking rather than an answer.
        """
        if not self.paths:
            return "All"
        total = len(self.options.paths)
        if total and len(self.selected_leaves()) == total:
            return "All"
        if len(self.paths) == 1:
            return path_label(self.paths[0])
        return f"{len(self.paths)} selected"

    def label_for(self, node: TreeNode) -> str:
        if self.show_counts and node.count is not None:
            return f"{node.value}  ({node.count:,})"
        return node.value


# ------------------------------------------------------------------- views

class _IndicatorDelegate(QStyledItemDelegate):
    """Draws each row's check indicator itself, when the default one will
    not do: as a radio button in single mode, and in the slicer's accent
    colour once one is set.

    Qt has no "exclusive" tree widget, so single mode is still checkboxes
    underneath — but a checkbox promises you can tick several, which single
    mode then silently undoes. Every tool this borrows from (Power BI,
    Excel) draws radios there, so the widget does too.

    The accent is painted rather than styled because a stylesheet cannot
    put a *tick* inside `QTreeWidget::indicator` — only a background and a
    border, or an image from a resource. Styling it at all also replaces
    the native indicator wholesale, so every state not written out renders
    blank. Painting keeps all three states in one place and costs a rect
    and a three-point path per row.

    Purely cosmetic either way: check state is still what the view stores
    and reports.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.radio = False
        #: None leaves the platform style to draw a normal checkbox
        self.accent: Optional[QColor] = None

    def paint(self, painter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        has_check = bool(opt.features
                         & QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator)
        if not has_check or not (self.radio or self.accent is not None):
            super().paint(painter, option, index)
            return

        style = opt.widget.style() if opt.widget else QApplication.style()
        # both measured while the indicator is still declared: dropping it is
        # what lets the row draw without a checkbox, but it also collapses the
        # column the indicator occupied, sliding the label left over the radio
        rect = style.subElementRect(
            QStyle.SE_ItemViewItemCheckIndicator, opt, opt.widget)
        text_left = style.subElementRect(
            QStyle.SE_ItemViewItemText, opt, opt.widget).left()
        state = opt.checkState

        opt.features &= ~QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        opt.checkState = Qt.Unchecked
        # measured rather than assumed: the gap a style leaves around the
        # indicator is a style detail, and the text layout is linear in
        # rect.left, so re-indenting by the difference lands it exactly back
        collapsed_left = style.subElementRect(
            QStyle.SE_ItemViewItemText, opt, opt.widget).left()
        opt.rect = option.rect.adjusted(text_left - collapsed_left, 0, 0, 0)
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)

        if self.accent is None:
            button = QStyleOptionButton()
            button.rect = rect
            button.state = QStyle.State_Enabled | (
                QStyle.State_On if state == Qt.Checked else QStyle.State_Off)
            style.drawPrimitive(
                QStyle.PE_IndicatorRadioButton, button, painter, opt.widget)
            return
        _paint_indicator(painter, rect, state, self.accent, self.radio)


def _paint_indicator(painter, rect: QRect, state, accent: QColor,
                     radio: bool) -> None:
    """One tick box (or radio) in the accent colour.

    Kept square and centred in whatever rect the style measured out, so the
    row's text still lines up with a natively-drawn one beside it — the
    label position is the style's business, not ours.
    """
    size = min(rect.width(), rect.height())
    box = QRectF(rect.x() + (rect.width() - size) / 2.0,
                 rect.y() + (rect.height() - size) / 2.0, size, size)
    box = box.adjusted(1.5, 1.5, -1.5, -1.5)
    on = state == Qt.Checked
    partial = state == Qt.PartiallyChecked

    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(QPen(accent if (on or partial)
                        else QColor(theme.NODE_BORDER), 1.4))
    painter.setBrush(accent if on else Qt.NoBrush)
    if radio:
        painter.drawEllipse(box)
        if on:
            # the dot is punched out of the fill rather than drawn over it,
            # so a light accent keeps a visible centre
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(ink_on(accent)))
            painter.drawEllipse(box.adjusted(3, 3, -3, -3))
        painter.restore()
        return

    painter.drawRoundedRect(box, 2.5, 2.5)
    if on:
        tick = QPainterPath()
        tick.moveTo(box.left() + size * 0.22, box.top() + size * 0.46)
        tick.lineTo(box.left() + size * 0.40, box.top() + size * 0.66)
        tick.lineTo(box.left() + size * 0.76, box.top() + size * 0.24)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(ink_on(accent)), 1.8, Qt.SolidLine,
                            Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(tick)
    elif partial:
        # a bar, not a half-fill: "some of what is under this" reads as one
        # mark, and it stays legible at the 12px a dense tree draws at
        painter.setPen(Qt.NoPen)
        painter.setBrush(accent)
        painter.drawRoundedRect(box.adjusted(3, size * 0.36, -3,
                                             -size * 0.36), 1.0, 1.0)
    painter.restore()


class SlicerTreeWidget(QTreeWidget):
    """The checkbox layout: a flat list on one column, a hierarchy on
    several. One widget for both, because a tree with the branch decoration
    off *is* the list — keeping two would be two places for a bug in how a
    row ticks."""

    selection_changed = Signal()

    def __init__(self, model: _Selection, parent=None) -> None:
        super().__init__(parent)
        self._model = model
        self._syncing = False
        # true while a tick of ours is still being delivered by Qt — see
        # rebuild(), which must not free rows underneath that delivery
        self._in_change = False
        self._built: list = []
        # Every path this tree has built, and of those the ones left open.
        # A branch it has shown keeps the state the hand left it in across a
        # rebuild; only one it has never shown takes the node's default.
        self._shown: set = set()
        self._open: set = set()
        self._levels_for = None
        self.setHeaderHidden(True)
        self.setColumnCount(1)
        self.setUniformRowHeights(True)
        self.setExpandsOnDoubleClick(False)
        self.setIndentation(12)
        self._styled_for = None
        self._apply_style()
        self._delegate = _IndicatorDelegate(self)
        self.setItemDelegate(self._delegate)
        self.itemChanged.connect(self._on_item_changed)

    def _apply_style(self) -> None:
        """Restyle for the current accent. Guarded by `_styled_for` because
        setting a stylesheet re-polishes every row, and rebuild() runs on
        every tick — re-applying an identical sheet would be a full repaint
        per click."""
        accent = self._model.accent
        if accent == self._styled_for:
            return
        self._styled_for = accent
        highlight = accent_colour(accent)
        highlight.setAlpha(60)
        _theme.set_qss(self, 
            f"QTreeWidget {{ background: {theme.dark_hex('NODE_BODY')};"
            f" color: {theme.dark_hex('NODE_TEXT')}; border: none;"
            f" font-size: 9pt; }}"
            f"QTreeWidget::item {{ padding: 1px 2px; }}"
            f"QTreeWidget::item:selected {{ background: rgba("
            f"{highlight.red()}, {highlight.green()}, {highlight.blue()},"
            f" {highlight.alpha()}); color: {theme.dark_hex('NODE_TEXT')}; }}")

    # ---- building

    def rebuild(self) -> None:
        rows, hidden = self._model.flat_rows()
        signature = [(node.path, depth) for node, depth in rows] + \
            ([("\u2026", hidden)] if hidden else [])
        self._delegate.radio = self._model.mode == "single"
        # None (not the theme colour) when nothing was chosen, so the rows
        # keep the platform's own checkbox rather than a hand-drawn
        # look-alike of it
        self._delegate.accent = (accent_colour(self._model.accent)
                                 if self._model.accent else None)
        self._apply_style()
        self.setRootIsDecorated(self._model.depth > 1)
        self.viewport().update()
        if self._model.open_levels != self._levels_for:
            # a new "open levels" re-decides every branch, which a rebuild
            # of the same rows would otherwise keep exactly as it was
            self._levels_for = self._model.open_levels
            self._built = []
            self._shown = set()
            self._open = set()
        if signature == self._built:
            # the same rows, drawn differently — a tick, a mode flip, counts
            # switched on. Rebuilding would throw away the scroll position
            # and the open branches to end up looking identical.
            self.refresh_states()
            return
        if self._in_change:
            # Qt is still delivering the change that led here, and the item
            # it is holding is one of the rows about to be freed. Redraw what
            # is there and do the real rebuild once the stack has unwound.
            self.refresh_states()
            QTimer.singleShot(0, self.rebuild)
            return
        built = {path for path, _depth in self._built if path != "\u2026"}
        self._open = (self._open - built) | self._expanded_paths()
        self._built = signature
        self._syncing = True
        try:
            self.clear()
            stack: list[tuple[int, QTreeWidgetItem]] = []
            for node, depth in rows:
                item = QTreeWidgetItem([self._model.label_for(node)])
                item.setData(0, _PATH_ROLE, node.path)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setCheckState(0, self._model.state(node))
                if len(node.path) > 1:
                    item.setToolTip(0, path_label(node.path))
                if isinstance(node, MissingNode):
                    _grey_missing(item)
                while stack and stack[-1][0] >= depth:
                    stack.pop()
                if stack:
                    stack[-1][1].addChild(item)
                else:
                    self.addTopLevelItem(item)
                stack.append((depth, item))
                # A branch this tree has shown keeps what the hand left it
                # as — open, or shut by Collapse all — so a search or a new
                # run does not spring it back open. One not seen before
                # opens to "open levels", by default every level: a
                # hierarchy that arrives shut looks like a one-column slicer
                # that lost its values.
                if node.path in self._shown:
                    item.setExpanded(node.path in self._open)
                else:
                    item.setExpanded(self._model.opens_at(depth))
            if hidden:
                note = QTreeWidgetItem(
                    [f"… {hidden:,} more — search to narrow the list"
                     if not self._model.filter_text
                     else f"… {hidden:,} more match — refine the search"])
                note.setFlags(Qt.NoItemFlags)
                self.addTopLevelItem(note)
            self._shown |= {node.path for node, _depth in rows}
        finally:
            self._syncing = False

    def _expanded_paths(self) -> set:
        """Which branches are open right now, so a rebuild (every tick
        rebuilds) doesn't collapse the tree under the hand that ticked."""
        out = set()
        it = QTreeWidgetItemIterator(self)
        while it.value():
            item = it.value()
            path = item.data(0, _PATH_ROLE)
            if path is not None and item.isExpanded():
                out.add(tuple(path))
            it += 1
        return out

    # ---- interaction

    def _indicator_rect(self, item: QTreeWidgetItem) -> QRect:
        """Where this row's tick box is drawn, in viewport coordinates."""
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.rect = self.visualItemRect(item)
        option.features |= \
            QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        return self.style().subElementRect(
            QStyle.SE_ItemViewItemCheckIndicator, option, self)

    def mouseReleaseEvent(self, event) -> None:
        """Clicking anywhere on a row ticks it, not just the tick box. A
        slicer row reads as one target — Power BI and Excel both treat it
        that way — and hitting a 14px box is needless precision. The tick box
        itself and the expander arrow are left to the base class, which
        already handles both; doing it here too would toggle twice."""
        position = event.position().toPoint()
        item = self.itemAt(position)
        rect = self.visualItemRect(item) if item is not None else QRect()
        if item is not None and item.flags() & Qt.ItemIsUserCheckable \
                and position.x() >= rect.left() \
                and not self._indicator_rect(item).contains(position):
            self._toggle(item)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _on_item_changed(self, item, _column) -> None:
        if self._syncing:
            return
        self._toggle(item)

    def _toggle(self, item) -> None:
        path = item.data(0, _PATH_ROLE)
        if path is None:
            return
        self._model.toggle(tuple(path))
        self._in_change = True
        try:
            self.refresh_states()
            self.selection_changed.emit()
        finally:
            self._in_change = False

    def refresh_states(self) -> None:
        """Re-read every built row's tick from the model, without touching
        which rows exist.

        A tick can never change the row *set* — only how the rows are drawn,
        and it can redraw rows far from the one clicked (an ancestor filling
        in, a sibling emptying). Rebuilding here instead would destroy, from
        inside Qt's own mouse handling, the very item Qt is still holding —
        which is a segfault, not a repaint.
        """
        self._syncing = True
        try:
            walker = QTreeWidgetItemIterator(self)
            while walker.value():
                item = walker.value()
                path = item.data(0, _PATH_ROLE)
                node = self._model.node(path) if path is not None else None
                if node is not None:
                    item.setCheckState(0, self._model.state(node))
                    item.setText(0, self._model.label_for(node))
                walker += 1
        finally:
            self._syncing = False


class _CardsView(QScrollArea):
    """The tile layout: every value a button you click, wrapping to as many
    rows as the card is wide — Power BI's "tile" slicer. A hierarchy keeps
    its shape: a branch is a button of its own (click it for the whole
    branch) with its children indented underneath."""

    selection_changed = Signal()

    #: how far each level of a hierarchy is indented
    INDENT = 10

    def __init__(self, model: _Selection, parent=None) -> None:
        super().__init__(parent)
        self._model = model
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        _theme.set_qss(self, 
            f"QScrollArea {{ background: {theme.dark_hex('NODE_BODY')};"
            f" border: none; }}")
        self._host = QWidget()
        _theme.set_qss(self._host, f"background: {theme.dark_hex('NODE_BODY')};")
        self._column = QVBoxLayout(self._host)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(2)
        self.setWidget(self._host)
        self._buttons: dict[tuple[str, ...], QToolButton] = {}
        self._built: list = []
        self._in_change = False
        self._style_for: Optional[str] = None
        self._style = ""
        self._ensure_style()

    def _ensure_style(self) -> bool:
        """Recompute the tile stylesheet if the accent moved. Returns
        whether it did, so a caller knows to push it onto the tiles that
        already exist."""
        if self._style_for == self._model.accent:
            return False
        self._style_for = self._model.accent
        self._style = card_style(self._model.accent)
        return True

    def rebuild(self) -> None:
        restyle = self._ensure_style()
        signature = [node.path for node, _kids in
                     _flatten(self._model.visible())]
        if restyle:
            # every tile carries its own copy of the sheet, so a colour
            # change has to reach each of them; the rows themselves are
            # unchanged, so this is not a reason to rebuild
            for button in self._buttons.values():
                _theme.set_qss(button, self._style)
        if signature == self._built and self._buttons:
            self.refresh_states()
            return
        if self._in_change:
            # the tile whose click we are inside is one of these — see the
            # tree's rebuild for why that cannot be freed here
            self.refresh_states()
            QTimer.singleShot(0, self.rebuild)
            return
        self._built = signature
        _clear_layout(self._column)
        self._buttons = {}
        built = self._render(self._model.visible(), 0, RENDER_BUDGET)
        if built < 0:
            note = QLabel("… more values — search to narrow the list")
            _theme.set_qss(note, 
                f"color: {theme.dark_hex('NODE_SUBTEXT')}; font-size: 8pt;")
            self._column.addWidget(note)
        self._column.addStretch(1)

    def _render(self, entries, depth: int, budget: int) -> int:
        """Cards for one level, then a block per branch. Returns how much of
        the budget is left, or -1 once it ran out."""
        leaves = [(node, kids) for node, kids in entries if not kids]
        branches = [(node, kids) for node, kids in entries if kids]
        if leaves:
            flow = FlowLayout(margin=0, spacing=3)
            for node, _kids in leaves:
                if budget <= 0:
                    return -1
                flow.addWidget(self._card(node))
                budget -= 1
            self._column.addLayout(_indented(flow, depth * self.INDENT))
        for node, kids in branches:
            if budget <= 0:
                return -1
            row = FlowLayout(margin=0, spacing=3)
            row.addWidget(self._card(node, branch=True))
            self._column.addLayout(_indented(row, depth * self.INDENT))
            budget = self._render(kids, depth + 1, budget - 1)
            if budget < 0:
                return -1
        return budget

    def _card(self, node: TreeNode, branch: bool = False) -> QToolButton:
        state = self._model.state(node)
        button = QToolButton()
        button.setText(self._model.label_for(node))
        button.setCheckable(True)
        button.setChecked(state == Qt.Checked)
        button.setToolTip(path_label(node.path))
        button.setCursor(Qt.PointingHandCursor)
        button.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        # a part-filled branch has no checkbox to draw the third state in,
        # so it is drawn as the accent outline without the accent fill
        button.setProperty("slicerState",
                           "partial" if state == Qt.PartiallyChecked
                           else "on" if state == Qt.Checked else "off")
        button.setProperty("slicerBranch", branch)
        if isinstance(node, MissingNode):
            button.setProperty("slicerMissing", True)
            button.setToolTip(MISSING_TIP)
        _theme.set_qss(button, self._style)
        button.clicked.connect(lambda _c=False, p=node.path: self._pick(p))
        self._buttons[node.path] = button
        return button

    def _pick(self, path) -> None:
        self._model.toggle(path)
        self._in_change = True
        try:
            self.refresh_states()
            self.selection_changed.emit()
        finally:
            self._in_change = False

    def refresh_states(self) -> None:
        """Repaint the tiles from the model without rebuilding them — the
        same reason the tree refreshes in place: the button whose click we
        are inside must outlive the click."""
        for path, button in self._buttons.items():
            node = self._model.node(path)
            if node is None:
                continue
            state = self._model.state(node)
            button.setChecked(state == Qt.Checked)
            button.setText(self._model.label_for(node))
            button.setProperty("slicerState",
                               "partial" if state == Qt.PartiallyChecked
                               else "on" if state == Qt.Checked else "off")
            # a property-driven stylesheet only re-reads the property on a
            # re-polish; without this the tile keeps its old colours
            button.style().unpolish(button)
            button.style().polish(button)


def card_style(accent: str = "") -> str:
    """The tile stylesheet for one accent colour.

    A function rather than a constant because the accent is per-node: two
    slicers on the same dashboard can be different colours, and a shared
    constant would hand whichever was built last to both.
    """
    colour = accent_colour(accent)
    return f"""
QToolButton {{
    background: {theme.dark_hex('NODE_HEADER')};
    color: {theme.dark_hex('NODE_TEXT')};
    border: 1px solid {theme.dark_hex('NODE_BORDER')};
    border-radius: 4px; padding: 3px 8px; font-size: 8pt;
}}
QToolButton:hover {{ border-color: {colour.name()}; }}
QToolButton[slicerState="on"] {{
    background: {colour.name()};
    border-color: {colour.name()};
    color: {ink_on(colour)};
}}
QToolButton[slicerState="partial"] {{
    border: 1px solid {colour.name()};
    color: {theme.dark_hex('NODE_TEXT')};
}}
QToolButton[slicerBranch="true"] {{ font-weight: 600; }}
QToolButton[slicerMissing="true"] {{
    background: transparent;
    border: 1px dashed {colour.name()};
    color: {theme.dark_hex('NODE_SUBTEXT')};
    font-style: italic;
}}
QToolButton[slicerMissing="true"][slicerState="off"] {{
    border-color: {theme.dark_hex('NODE_BORDER')};
}}
"""


class _ChevronButton(QToolButton):
    """The dropdown slicer's button, with the chevron drawn on.

    It used to be Qt's own menu indicator, which needs the button to *have*
    a menu — and the menu is what could not be used here (see
    `_DropdownView`). The mark is the same size and in the same place, so
    the button looks as it did.
    """

    MARK = 14       # the room kept clear for it on the right

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        box = self.rect().adjusted(0, 0, -6, 0)
        middle = box.center()
        pen = QPen(self.palette().color(QPalette.ButtonText), 1.4)
        pen.setCapStyle(Qt.RoundCap)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(pen)
        right, half = box.right(), 3
        painter.drawLine(right - 2 * half, middle.y() - half + 1,
                         right - half, middle.y() + half - 1)
        painter.drawLine(right - half, middle.y() + half - 1,
                         right, middle.y() - half + 1)
        painter.end()


class _DropdownView(QWidget):
    """The compact layout: one button saying what is picked, with the whole
    tree — search, All / None and all — inside its popup. For a dashboard
    where a slicer should cost a line rather than a panel."""

    selection_changed = Signal()

    def __init__(self, model: _Selection, parent=None) -> None:
        super().__init__(parent)
        self._model = model
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        self._button = _ChevronButton()
        self._button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self._button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._styled_for: Optional[str] = None
        self._apply_style()
        self._button.clicked.connect(self.open_popup)
        column.addWidget(self._button)
        column.addStretch(1)

        # A window of its own, not a menu hung off the button: a slicer is
        # drawn on a card, and Qt puts a popup belonging to a widget on a
        # card back *into* the canvas as part of that card — where it is
        # clipped by the card's own frame, and where a click anywhere else
        # never reaches it, so the only way out is picking something. See
        # canvas.popup_lift. Built once and reused, because rebuilding it
        # per open would drop the search text the moment a tick reopened it.
        self._popup = popup_lift.CardPopup()
        inner = QVBoxLayout(self._popup)
        inner.setContentsMargins(4, 4, 4, 4)
        inner.setSpacing(3)
        self.tree = SlicerTreeWidget(model)
        self.toolbar = SlicerToolbar(model)
        self.toolbar.filter_changed.connect(self.tree.rebuild)
        self.toolbar.selection_changed.connect(self._refresh_after_toolbar)
        self.toolbar.expand_requested.connect(
            lambda open_: self.tree.expandAll() if open_
            else self.tree.collapseAll())
        inner.addWidget(self.toolbar)
        inner.addWidget(self.tree, 1)
        self._popup.setMinimumSize(QSize(240, 260))
        self.tree.selection_changed.connect(self._on_changed)

    def open_popup(self) -> None:
        """Show the values, under the button, wherever it looks like it
        is — a proxied widget's own coordinates are an offscreen
        container's and say nothing about the screen."""
        self._popup.open_against(self._button)

    def _apply_style(self) -> None:
        """The button borrows the accent for its border and its open-state
        highlight — with the values hidden behind a popup it is the only
        part of a dropdown slicer that can carry the colour at all."""
        if self._model.accent == self._styled_for:
            return
        self._styled_for = self._model.accent
        colour = accent_colour(self._model.accent)
        border = (colour.name() if self._model.accent
                  else theme.dark_hex('NODE_BORDER'))
        _theme.set_qss(self._button, 
            f"QToolButton {{ background: {theme.dark_hex('NODE_HEADER')};"
            f" color: {theme.dark_hex('NODE_TEXT')};"
            f" border: 1px solid {border};"
            f" border-radius: 3px; font-size: 9pt; text-align: left;"
            # room on the right for the chevron _ChevronButton draws
            f" padding: 3px {_ChevronButton.MARK}px 3px 6px; }}"
            f"QToolButton:hover {{ border-color: {colour.name()}; }}")

    def _refresh_after_toolbar(self) -> None:
        self.tree.rebuild()
        self._on_changed()

    def _on_changed(self) -> None:
        self._button.setText(self._model.button_label())
        self.toolbar.refresh_summary()
        self.selection_changed.emit()

    def rebuild(self) -> None:
        self._apply_style()
        self.tree.rebuild()
        # the popup's own toolbar answers to the same two toggles; hiding
        # both leaves the popup as a bare list of values
        self.toolbar.setVisible(self.toolbar.refresh_chrome())
        self.toolbar.refresh_summary()
        self._button.setText(self._model.button_label())


# ----------------------------------------------------------------- toolbar

class SlicerToolbar(QWidget):
    """Compact search box + Select All / None row driving a `_Selection` —
    a separate widget so every host and the dropdown's popup can lay it out
    above their view without the view itself changing shape."""

    #: The least room a search box is worth beside the buttons. Narrower
    #: than this it cannot show what was typed, so it takes a row of its
    #: own and the buttons go under it (see _rows_for).
    SEARCH_MIN = 70

    #: the *filter* changed: the view must rebuild, but nothing was ticked,
    #: so nothing downstream needs re-running
    filter_changed = Signal()
    #: All / None actually changed what is ticked — commit and re-run
    selection_changed = Signal()
    #: + (True) or − (False): open or shut every branch of the tree below.
    #: Nothing is ticked and nothing re-runs.
    expand_requested = Signal(bool)

    def __init__(self, model: _Selection, parent=None) -> None:
        super().__init__(parent)
        self._model = model
        # A grid rather than a box: the same four widgets are re-placed into
        # one row or two by _relayout as the card is resized.
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 2)
        self._grid.setHorizontalSpacing(2)
        self._grid.setVerticalSpacing(2)
        # rows in use: 1 (all on one), 2 (search above the buttons) or 3
        # (search, All / None / count, then + and −). `_wrapped` is "the
        # search has a row of its own".
        self._rows: int | None = None
        self._wrapped: bool | None = None

        search = QLineEdit()
        search.setPlaceholderText("Search…")
        search.setClearButtonEnabled(True)
        search.setMinimumWidth(0)
        search.textChanged.connect(self._on_search)
        self._search = search

        select_all = QToolButton()
        select_all.setText("All")
        select_all.setToolTip("Select every visible value")
        select_all.clicked.connect(self._on_all)
        self._select_all = select_all

        clear = QToolButton()
        clear.setText("None")
        clear.setToolTip("Clear the selection")
        clear.clicked.connect(self._on_none)
        self._clear = clear

        expand = QToolButton()
        expand.setText("+")
        expand.setToolTip("Open every branch")
        expand.clicked.connect(lambda: self.expand_requested.emit(True))
        self._expand = expand

        collapse = QToolButton()
        collapse.setText("\u2212")
        collapse.setToolTip("Close every branch")
        collapse.clicked.connect(lambda: self.expand_requested.emit(False))
        self._collapse = collapse
        #: whether the view below is a tree these two can fold — the host
        #: says; a cards layout has levels but nothing to open or shut
        self.tree_buttons = True

        count = QLabel("")
        count.setToolTip("Values ticked, of the total on this column")
        self._count = count

        self._relayout(1)
        self._styled_for: Optional[str] = None
        self._apply_style()

    def _apply_style(self) -> None:
        if self._model.accent == self._styled_for:
            return
        self._styled_for = self._model.accent
        colour = accent_colour(self._model.accent)
        _theme.set_qss(self, 
            f"QLineEdit {{ background: {theme.dark_hex('NODE_BODY')};"
            f" color: {theme.dark_hex('NODE_TEXT')};"
            f" border: 1px solid {theme.dark_hex('NODE_BORDER')};"
            f" border-radius: 3px; padding: 1px 3px; font-size: 8pt; }}"
            f"QLineEdit:focus {{ border-color: {colour.name()}; }}"
            f"QToolButton {{ font-size: 8pt; padding: 1px 4px; }}"
            f"QToolButton:hover {{ color: {colour.name()}; }}"
            f"QLabel {{ color: {theme.dark_hex('NODE_SUBTEXT')}; font-size: 8pt; }}")

    def refresh_chrome(self) -> bool:
        """Show or hide the search box and the All / None / count group, and
        say whether anything is left — the host hides the whole strip when
        nothing is, rather than leaving an empty two-pixel band above the
        values.

        Hiding the search also *clears* it. A filter with no box to see it
        in leaves the slicer showing a fraction of its values with nothing
        on screen explaining why, and no way back.
        """
        self._apply_style()
        model = self._model
        self._search.setVisible(model.show_search)
        if not model.show_search and model.filter_text:
            model.filter_text = ""
            self._search.blockSignals(True)
            self._search.clear()
            self._search.blockSignals(False)
        # Select All is meaningless once only one value can be picked
        self._select_all.setVisible(model.show_buttons
                                    and model.mode != "single")
        self._clear.setVisible(model.show_buttons)
        self._count.setVisible(model.show_buttons)
        # + and − only where there is something to fold: a tree of more
        # than one level, drawn as a tree — and on their own switch, apart
        # from All / None
        folding = bool(model.show_fold and self.tree_buttons
                       and getattr(model, "options", None) is not None
                       and model.depth > 1)
        self._expand.setVisible(folding)
        self._collapse.setVisible(folding)
        # What fits on a row depends on what is showing, so the rows are
        # worked out again; _relayout only re-stretches when they change,
        # and hiding the search need not change them.
        self._relayout(self._rows_for(self.width()))
        self._apply_stretch()
        self.updateGeometry()
        return bool(model.show_search or model.show_buttons or folding)

    def _buttons(self) -> tuple:
        return (self._select_all, self._clear, self._expand, self._collapse,
                self._count)

    def _span(self, widgets) -> int:
        """How wide these widgets sit side by side — the ones showing."""
        try:
            shown = [w for w in widgets if not w.isHidden()]
            return (sum(w.sizeHint().width() for w in shown)
                    + self._grid.horizontalSpacing() * max(0, len(shown) - 1))
        except RuntimeError:
            # a layout can still ask for a size while the card is being torn
            # down, after the buttons' C++ halves are gone
            return 0

    def _rows_for(self, width: int) -> int:
        """How many rows the widgets showing need at this width.

        Worked out from what they actually measure rather than a fixed
        threshold: a fixed one went stale the moment + and − joined the
        row, and the buttons were cut off at widths it still called wide.
        """
        buttons = self._span(self._buttons())
        search = 0 if self._search.isHidden() else self.SEARCH_MIN
        gap = self._grid.horizontalSpacing() if search and buttons else 0
        if width >= search + gap + buttons:
            return 1
        if search and width >= buttons:
            return 2
        return 3

    def minimumSizeHint(self) -> QSize:
        """As narrow as the three-row arrangement.

        The grid's own minimum is that of the arrangement it is in *now*,
        and one row of search, All, None, +, − and a count is 200px: a
        toolbar reporting that could never be given less, so it never got
        narrow enough to wrap, and the card cut its buttons off instead.
        """
        width = max(self._span((self._select_all, self._clear, self._count)),
                    self._span((self._expand, self._collapse)))
        return QSize(width, super().minimumSizeHint().height())

    def _relayout(self, rows: int) -> None:
        """Place the widgets on one row, two (the search above the buttons)
        or three (the search, then All / None / count, then + and −)."""
        if rows == self._rows:
            return
        self._rows = rows
        self._wrapped = rows > 1
        buttons = self._buttons()
        firsts = (self._select_all, self._clear, self._count)
        folds = (self._expand, self._collapse)
        for w in (self._search, *buttons):
            self._grid.removeWidget(w)
        if rows == 1:
            self._grid.addWidget(self._search, 0, 0)
            for column, w in enumerate(buttons, start=1):
                self._grid.addWidget(w, 0, column)
            self._tail_column = len(buttons)
        elif rows == 2:
            self._grid.addWidget(self._search, 0, 0, 1, len(buttons))
            for column, w in enumerate(buttons):
                self._grid.addWidget(w, 1, column)
            self._tail_column = len(buttons) - 1
        else:
            self._grid.addWidget(self._search, 0, 0, 1, len(firsts))
            for column, w in enumerate(firsts):
                self._grid.addWidget(w, 1, column)
            for column, w in enumerate(folds):
                self._grid.addWidget(w, 2, column)
            self._tail_column = len(firsts) - 1
        self._apply_stretch()
        # the rows it needs changed, and so did the height it wants
        self.updateGeometry()

    def _apply_stretch(self) -> None:
        """Give the spare width to the search box, or — when it is hidden —
        to the column after the buttons, so All / None stay on the left with
        the values they act on rather than drifting to the right edge."""
        search = self._search.isVisibleTo(self)
        # cleared first: the tail moves when the row wraps, and a stretch
        # left on the old tail would push the buttons apart
        for column in range(self._grid.columnCount()):
            self._grid.setColumnStretch(column, 0)
        self._grid.setColumnStretch(0, 1 if search else 0)
        self._grid.setColumnStretch(self._tail_column, 0 if search else 1)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout(self._rows_for(event.size().width()))

    def _on_search(self, text: str) -> None:
        """Typing narrows the list and nothing else. It is emphatically not
        a selection change: routing it through the commit path would ask the
        engine to re-run everything downstream once per keystroke, for a
        filter the flow cannot even see."""
        self._model.filter_text = text.strip()
        self.filter_changed.emit()

    def _on_all(self) -> None:
        self._emit(self._model.select_all())

    def _on_none(self) -> None:
        self._emit(self._model.clear_all())

    def _emit(self, changed: bool) -> None:
        (self.selection_changed if changed else self.filter_changed).emit()

    def refresh_summary(self) -> None:
        """Re-read the "N/M" count off the model — hosts call this after
        repopulating it."""
        self._count.setText(self._model.summary())


# ------------------------------------------------------------------- panel

RUN_PROMPT = "Run the graph to load slicer values."


class SlicerPanel(QWidget):
    """A Slicer's whole card body: the run-me placeholder, the toolbar and
    whichever layout the node asks for. The only thing a host talks to."""

    #: the new "selected" param value: JSON, or "" for nothing ticked
    selection_committed = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.model = _Selection()
        self._layout_name = "list"
        self._has_options = False

        # the card's own ground: the tree and the cards paint their own, but
        # a dropdown is one button with empty card below it, and an unpainted
        # widget there borrows the OS palette and reads as a light hole
        self.setAutoFillBackground(True)
        _theme.set_qss(self, 
            f"SlicerPanel {{ background: {theme.dark_hex('NODE_BODY')}; }}")

        column = QVBoxLayout(self)
        column.setContentsMargins(2, 2, 2, 2)
        column.setSpacing(0)
        self._column = column

        self._placeholder = QLabel(RUN_PROMPT)
        self._placeholder.setAlignment(Qt.AlignCenter)
        self._placeholder.setWordWrap(True)
        _theme.set_qss(self._placeholder, "color: #6b7280;")
        column.addWidget(self._placeholder, 1)

        self.toolbar = SlicerToolbar(self.model)
        self.toolbar.filter_changed.connect(self._after_filter)
        self.toolbar.selection_changed.connect(self._after_toolbar)
        self.toolbar.expand_requested.connect(self._fold_all)
        self.toolbar.hide()
        column.addWidget(self.toolbar)

        self._views: dict[str, QWidget] = {}
        self.view: QWidget | None = None
        self._install_view("list")

    # ---- views

    def _install_view(self, name: str) -> QWidget:
        view = self._views.get(name)
        if view is None:
            factory = {"list": SlicerTreeWidget, "cards": _CardsView,
                       "dropdown": _DropdownView}[name]
            view = factory(self.model)
            view.selection_changed.connect(self._commit)
            view.hide()
            self._column.addWidget(view, 1)
            self._views[name] = view
        return view

    def set_layout_name(self, name: str) -> None:
        """"list" (checkboxes, a tree on several columns), "cards" (tiles)
        or "dropdown". Purely how the same selection is drawn."""
        name = name if name in LAYOUTS else "list"
        if name == self._layout_name and self.view is not None:
            return
        self._layout_name = name
        if self.view is not None:
            self.view.hide()
        self.view = self._install_view(name)
        self._apply_chrome()
        if self._has_options:
            self.view.rebuild()
            self.view.show()

    def set_prompt(self, text: str) -> None:
        """What to say until there are values."""
        self._placeholder.setText(text)

    # ---- the host's four calls

    def set_options(self, options: Optional[SlicerOptions],
                    params: dict) -> None:
        """Rebuild from the column's values (from the upstream cache),
        ticking what the "selected" param holds — called once the engine
        reports this node done. None reverts to the run-me placeholder."""
        if options is None:
            self._has_options = False
            if self.view is not None:
                self.view.hide()
            self.toolbar.hide()
            self._placeholder.show()
            return
        self._has_options = True
        self._read_params(params)
        self.model.set_options(options)
        self._tick(params)
        self._placeholder.hide()
        self.set_layout_name(str(params.get("layout", "list") or "list"))
        self._apply_chrome()
        self.view.rebuild()
        self.view.show()
        self.toolbar.refresh_summary()

    def sync_params(self, params: dict) -> None:
        """Re-apply mode, layout and the ticked set from the node's params
        without re-reading the data — for when they change elsewhere
        (properties panel, undo)."""
        if not self._has_options:
            return
        entering_single = (str(params.get("mode", "multi") or "multi")
                           == "single" and self.model.mode != "single")
        self._read_params(params)
        self._tick(params)
        self.set_layout_name(str(params.get("layout", "list") or "list"))
        self._apply_chrome()
        # flipping to single with several ticked trims to the first, so the
        # card and the param it commits never disagree about how many are on
        if entering_single and self.model.trim_to_single():
            self.view.rebuild()
            self.toolbar.refresh_summary()
            self._commit()
            return
        self.view.rebuild()
        self.toolbar.refresh_summary()

    def _tick(self, params: dict) -> None:
        """Tick what the "selected" param holds, on the rows as they are
        listed now: one saved as 2026.0 is the row that says 2026."""
        with in_order(self):
            self.model.set_paths(self.model.options.listed(
                selected_paths(params.get("selected", ""))))

    def _read_params(self, params: dict) -> None:
        mode = str(params.get("mode", "multi") or "multi")
        self.model.mode = mode if mode in MODES else "multi"
        self.model.show_counts = bool(params.get("show_counts", False))
        # default True: a slicer saved before these existed had both,
        # and must not lose them on load
        self.model.show_search = bool(params.get("show_search", True))
        self.model.show_buttons = bool(params.get("show_buttons", True))
        self.model.show_fold = bool(params.get("show_fold", True))
        self.model.accent = str(params.get("accent", "") or "")
        try:
            self.model.open_levels = max(0, int(params.get("open_levels", 0)
                                                or 0))
        except (TypeError, ValueError):
            self.model.open_levels = 0

    def _apply_chrome(self) -> None:
        """Show the toolbar only when it has something left on it, and
        only where it belongs — the dropdown carries its own copy inside
        the popup, and a second one above a single button would be most
        of the card."""
        self.toolbar.tree_buttons = self._layout_name == "list"
        wanted = self.toolbar.refresh_chrome()
        self.toolbar.setVisible(self._has_options and wanted
                                and self._layout_name != "dropdown")

    # ---- reporting

    def has_options(self) -> bool:
        return self._has_options

    def selected_paths(self) -> list[tuple[str, ...]]:
        return list(self.model.paths)

    def selected_values(self) -> list[str]:
        """The ticked rows as flat strings — the deepest value of each."""
        from flograph.core.slicer import leaf_values
        return leaf_values(self.model.paths)

    def selection_summary(self) -> str:
        return self.model.summary()

    def _fold_all(self, open_: bool) -> None:
        """+ / − on the toolbar: open or shut every branch of the tree."""
        if isinstance(self.view, SlicerTreeWidget):
            if open_:
                self.view.expandAll()
            else:
                self.view.collapseAll()

    def _after_filter(self) -> None:
        """A search narrowed the list: redraw it, and stop there."""
        self.view.rebuild()

    def _after_toolbar(self) -> None:
        self.view.rebuild()
        self.toolbar.refresh_summary()
        self._commit()

    def _commit(self) -> None:
        self.toolbar.refresh_summary()
        self.selection_committed.emit(self.model.committed_value())


# ------------------------------------------------------------------ helpers

MISSING_TIP = ("Ticked, but no longer in the data — the slicer still "
               "filters on it. Click to untick.")


def _grey_missing(item: QTreeWidgetItem) -> None:
    """Draw a tree row for a missing value greyed and in italics."""
    item.setForeground(0, theme.NODE_SUBTEXT)
    font = item.font(0)
    font.setItalic(True)
    item.setFont(0, font)
    item.setToolTip(0, MISSING_TIP)

def _flatten(entries) -> list:
    """A nested (node, children) tree as a flat list, parents first."""
    out = []
    for node, children in entries:
        out.append((node, children))
        out.extend(_flatten(children))
    return out


def _indented(layout, left: int):
    """Wrap a layout in one that pads it from the left, for a hierarchy's
    levels. Qt has no per-layout margin on an already-built layout."""
    holder = QVBoxLayout()
    holder.setContentsMargins(left, 0, 0, 0)
    holder.addLayout(layout)
    return holder


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        child = item.layout()
        if child is not None:
            _clear_layout(child)
