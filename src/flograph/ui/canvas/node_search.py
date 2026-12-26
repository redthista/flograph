"""Find on the canvas (Ctrl+F): names, settings, columns and files.

A strip in the corner of the view rather than a dialog, for the same reason
the code editor's find bar is one: the thing you are searching has to stay
visible while you type. The list follows every key, and the canvas follows the
list: at once as you arrow through it, and a moment after the last key while
you type, so that it isn't dragged about by a word that is half there. The
step under the cursor is selected and centred, so finding it and looking at it
are the same gesture rather than two.

That is only safe because leaving is free: Esc puts the view back exactly
where it was, zoom included, so a search that found nothing useful costs
nothing, and looking never changes the flow. Enter and a click are the
opposite word, "this one": they may unfold a frame that is in the way, or go
to a page. Enter closes the bar. A click leaves it open, for going through a
list of places one by one, and from then on Esc only closes it. The keyboard
stays in the box, so until something is typed there, the keys are for the
click: Ctrl+C, Ctrl+X, Ctrl+V and Delete do what they do on the canvas, with
the step it went to, and Ctrl+Z and Ctrl+Y are for that and for what the click
unfolded.

What there is to find is read when the bar opens and dropped when it closes
(`core.search.Index`), a slice at a time so that a big flow doesn't hold the
window. An edit meanwhile doesn't change the list under the user's hands; it
is read again at the next key, or the next Ctrl+F.

It searches every canvas and page, not just what is on screen, and only the
window can change tabs. So the window takes `go_requested` over, gives the bar
the `results` and `on_canvas`, and sets `page_memory`, which lets Esc go back
to the tab the search started on as well as to the place.
"""
from __future__ import annotations

import html
import time
from collections import Counter
from typing import NamedTuple, Optional

from PySide6.QtCore import (
    QAbstractListModel, QEvent, QModelIndex, QPointF, QRect, QSize, Qt,
    QTimer, Signal,
)
from PySide6.QtGui import QFont, QFontMetrics, QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListView, QStyle,
    QStyledItemDelegate, QToolButton, QVBoxLayout,
)

from flograph.core import search
from flograph.core.search import (
    CODE, COLUMN, FILE, NAME, SETTING, TEXT, Entry, Hit, Index)

from .. import theme

#: As wide as this, or this much of the view if that is less.
WIDTH, SHARE = 430, 0.45
MIN_WIDTH = 260
#: Hits shown before the list starts scrolling. The list is sized to what it
#: actually holds, so three matches are a three-row box and not a slab of
#: empty panel sitting over the canvas.
MAX_ROWS = 8
MARGIN = 12

#: How long after the last key the canvas follows.
FOLLOW_MS = 200
#: How long one turn at reading the flow may take, in seconds, and how long
#: all of it may take before the bar says what it is doing.
SLICE_S = 0.01
PATIENCE_S = 0.4

#: Below this zoom a node is a smudge — flattened by the canvas LOD at 0.35,
#: and its name unreadable well before that. Jumping to a node the user
#: cannot then read is not arriving, so a jump from further out than this
#: zooms in to something legible on the way.
MIN_REVEAL_ZOOM = 0.6
REVEAL_ZOOM = 1.0

KINDS = {NAME: "Names", SETTING: "Settings", COLUMN: "Columns",
         FILE: "Files read", CODE: "Code", TEXT: "Notes and reports"}
_ALL = "all"

READING = "Reading your code…"
NOTHING = ("Nothing found. Find looks in names, settings you have changed, "
           "columns, files, your own code, notes and pages.")

#: What makes the list out of date: anything it is made from.
_CHANGES = (
    "node_added", "node_removed", "param_changed", "code_changed",
    "label_changed", "description_changed", "connected", "disconnected",
    "status_changed", "item_canvas_changed", "frame_added", "frame_removed",
    "frame_changed", "shape_added", "shape_removed", "shape_changed",
    "page_added", "page_removed", "page_changed", "page_body_changed")


def not_known(steps: int) -> str:
    """That some columns can't be found yet, "" if all can."""
    if not steps:
        return ""
    if steps == 1:
        return ("The columns of 1 step aren't known, because it has no "
                "result yet.")
    return (f"The columns of {steps:,} steps aren't known, because they have "
            f"no result yet.")


class RowText(NamedTuple):
    """What one row says: `title` and `where` above, `label` and `line` below,
    with the match from `at` to `end` in the line."""
    title: str
    where: str
    label: str = ""
    line: str = ""
    at: int = 0
    end: int = 0
    more: int = 0


def line_of(entry: Entry, asked: str, room: int = 200
            ) -> tuple[str, str, int]:
    """`(label, line, where in it the match begins)` for the first line of an
    entry that has what was asked for. Of a long line, which may be all of a
    megabyte of JSON, about `room` letters on either side of the match."""
    at = max(entry.low.find(asked), 0)
    number, begins, line = search.line_at(entry.text, at)
    label = entry.label
    if "\n" in entry.text:
        label += f", line {number}"
    if not entry.shown:
        label += " (not showing in Properties)"
    at -= begins
    start = min(len(line) - len(line.lstrip()), at)
    if at - start > room:
        start = at - room
        line, at, start = "…" + line[start:], room + 1, 0
    return (f"{label}: ", line[start:at + len(asked) + room], at - start)


class _Rows(QAbstractListModel):
    """The hits, each described only when its row is drawn."""

    def __init__(self, bar: "NodeSearchBar") -> None:
        super().__init__(bar)
        self._bar = bar
        self.hits: list[Hit] = []

    def put(self, hits: list[Hit]) -> None:
        self.beginResetModel()
        self.hits = hits
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.hits)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self.hits):
            return None
        hit = self.hits[index.row()]
        if role == Qt.UserRole:
            return hit
        if role == Qt.DisplayRole:
            row = self._bar.describe(hit)
            return f"{row.title}, {row.where}: {row.label}{row.line}"
        if role == Qt.ToolTipRole:
            return self._bar.tooltip(hit)
        return None


class _RowPainter(QStyledItemDelegate):
    """Two lines for each hit: what it is and where, and what matched."""

    def __init__(self, bar: "NodeSearchBar") -> None:
        super().__init__(bar)
        self._bar = bar

    def sizeHint(self, option, _index) -> QSize:
        return QSize(10, 2 * option.fontMetrics.height() + 8)

    def paint(self, painter, option, index) -> None:
        row = self._bar.describe(index.data(Qt.UserRole))
        selected = bool(option.state & QStyle.State_Selected)
        ink = theme.CANVAS_BG if selected else theme.NODE_TEXT
        faint = theme.CANVAS_BG if selected else theme.NODE_SUBTEXT
        plain, bold = QFont(option.font), QFont(option.font)
        bold.setBold(True)
        thin, thick = QFontMetrics(plain), QFontMetrics(bold)
        painter.save()
        # the list's own fill would keep the colour of the theme it began in
        painter.fillRect(option.rect, theme.SELECTION_OUTLINE if selected
                         else theme.CANVAS_BG)
        area = option.rect.adjusted(6, 3, -6, -3)
        height = thin.height()

        def put(x: int, y: int, text: str, width: int, font: QFont,
                colour, side=Qt.AlignLeft) -> None:
            painter.setFont(font)
            painter.setPen(colour)
            painter.drawText(QRect(x, y, max(width, 0), height),
                             side | Qt.AlignVCenter | Qt.TextSingleLine, text)

        top, below = area.top(), area.top() + height + 2
        # The frame directly round it says most, so a long way in is cut at
        # its beginning.
        room = min(thin.horizontalAdvance(row.where), area.width() * 6 // 10)
        put(area.right() - room, top,
            thin.elidedText(row.where, Qt.ElideLeft, room), room, plain,
            faint, Qt.AlignRight)
        room = area.width() - room - 10
        put(area.left(), top, thick.elidedText(row.title, Qt.ElideRight, room),
            room, bold, ink)

        more = f"  +{row.more} more" if row.more else ""
        end = area.right() - thin.horizontalAdvance(more)
        put(end, below, more, area.right() - end, plain, faint, Qt.AlignRight)
        x = area.left()
        label = thin.elidedText(row.label, Qt.ElideRight, area.width() // 2)
        put(x, below, label, end - x, plain, faint)
        x += thin.horizontalAdvance(label)
        before, match, after = (row.line[:row.at], row.line[row.at:row.end],
                                row.line[row.end:])
        if (thin.horizontalAdvance(before) + thick.horizontalAdvance(match)
                > end - x):
            before = "…" + before[-12:]
        for text, font, colour in ((before, plain, faint), (match, bold, ink),
                                   (after, plain, faint)):
            metrics = thick if font is bold else thin
            text = metrics.elidedText(text.replace("\t", " "), Qt.ElideRight,
                                      max(end - x, 0))
            put(x, below, text, end - x, font, colour)
            x += metrics.horizontalAdvance(text)
        painter.restore()


class _Box(QLineEdit):
    """What is looked for. The keys and the Edit menu call these by name, and
    the bar is asked before the text is."""

    def __init__(self, bar: "NodeSearchBar") -> None:
        super().__init__(bar)
        self._bar = bar

    def undo(self) -> None:
        if not self._bar.take_back():
            super().undo()

    def redo(self) -> None:
        if not self._bar.take_back(again=True):
            super().redo()

    def copy(self) -> None:
        if not self._bar.do_on_canvas("copy"):
            super().copy()

    def cut(self) -> None:
        if not self._bar.do_on_canvas("cut"):
            super().cut()

    def paste(self) -> None:
        if not self._bar.do_on_canvas("paste"):
            super().paste()

    def delete(self) -> None:
        # with the cursor moved back into the text there is a letter to delete
        if (self.cursorPosition() < len(self.text())
                or not self._bar.do_on_canvas("delete")):
            self.del_()


class NodeSearchBar(QFrame):
    """Incremental search over everything in one flow."""

    #: (Hit, keep): the highlighted row changed, or with `keep` the user
    #: chose it, by Enter or a click
    go_requested = Signal(object, bool)

    def __init__(self, view) -> None:
        super().__init__(view)
        self._view = view
        self._home: Optional[QPointF] = None
        self._home_zoom = 1.0
        #: (current, restore) for the tab being looked at, set by the window:
        #: `current()` names it and `restore(name)` goes back to it. Without
        #: one the bar is a single canvas's and only the place is restored.
        self.page_memory = None
        self._home_page = None
        #: the dashboard or report that made way for the search, if one did
        self._came_from: Optional[str] = None
        #: Called for the OutputCache, set by the window. Without one there
        #: are no columns and no files to be found.
        self.results = None
        #: Does "copy", "cut", "paste" or "delete" on the canvas, set by the
        #: window. False if what is on the clipboard isn't for the canvas.
        self.on_canvas = None

        self._index: Optional[Index] = None     # what is looked in
        self._next: Optional[Index] = None      # and what will be, half read
        self._outdated = False
        self._since = 0.0
        self._reader = QTimer(self)
        self._reader.setInterval(0)
        self._reader.timeout.connect(self._read_on)

        self._kind: Optional[int] = None
        self._counts: Counter = Counter()
        #: the place chosen last, for finding its row again
        self._at: Optional[tuple[str, str]] = None
        self._due = False                       # the canvas is yet to follow
        self._clicked = False                   # Esc is to stay here
        self._typing = True                     # nothing clicked since
        #: From where to where on the undo list the steps are that the last
        #: click made, set by whoever goes there, and the keys after it.
        #: Ctrl+Z in the box takes back those and no others, and none once
        #: anything else has been done or undone: that would be a change
        #: nobody is looking at.
        self.click_made = (0, 0)
        self._taking_back = False
        view.scene().undo_stack.indexChanged.connect(self._on_undo_moved)
        self._follower = QTimer(self)
        self._follower.setSingleShot(True)
        self._follower.setInterval(FOLLOW_MS)
        self._follower.timeout.connect(self._follow)

        self._edit = _Box(self)
        self._edit.setPlaceholderText("Find a name, setting, column or file")
        self._edit.setClearButtonEnabled(True)
        self._edit.textChanged.connect(self._on_typed)
        self._edit.returnPressed.connect(self.accept)
        self._edit.installEventFilter(self)
        # a click anywhere on the bar leaves the keyboard in the box, where
        # Down and Esc go on working
        self.setFocusPolicy(Qt.ClickFocus)
        self.setFocusProxy(self._edit)

        self._count = QLabel("", self)

        close_btn = QToolButton(self)
        close_btn.setText("✕")
        close_btn.setToolTip("Close (Esc)")
        close_btn.clicked.connect(self.cancel)

        # How many of each kind, and a click on one shows only those
        self._kinds = QLabel("", self)
        self._kinds.setWordWrap(True)
        self._kinds.setTextFormat(Qt.RichText)
        self._kinds.setTextInteractionFlags(Qt.LinksAccessibleByMouse)
        self._kinds.linkActivated.connect(self._on_kind_clicked)

        self._rows = _Rows(self)
        self._list = QListView(self)
        self._list.setModel(self._rows)
        self._list.setItemDelegate(_RowPainter(self))
        self._list.setUniformItemSizes(True)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._list.setFocusPolicy(Qt.NoFocus)
        self._list.clicked.connect(self._on_clicked)

        self._foot = QLabel("", self)
        self._foot.setWordWrap(True)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self._edit, 1)
        row.addWidget(self._count)
        row.addWidget(close_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        layout.addLayout(row)
        layout.addWidget(self._kinds)
        layout.addWidget(self._list)
        layout.addWidget(self._foot)

        self.setFrameShape(QFrame.StyledPanel)
        # The bar floats over the canvas, so it is dressed as canvas
        # furniture (the minimap's neighbours) rather than as a dock widget:
        # left to the desktop palette the list comes out a white slab on a
        # dark graph.
        theme.set_qss(self,
            f"NodeSearchBar {{ background: {theme.dark_hex('NODE_BODY')};"
            f" border: 1px solid {theme.dark_hex('NODE_BORDER')};"
            f" border-radius: 4px; }}"
            f"QLabel {{ color: {theme.dark_hex('NODE_SUBTEXT')}; }}"
            f"QLineEdit {{ background: {theme.dark_hex('CANVAS_BG')};"
            f" color: {theme.dark_hex('NODE_TEXT')};"
            f" border: 1px solid {theme.dark_hex('NODE_BORDER')};"
            f" border-radius: 3px; padding: 2px 4px; }}"
            f"QToolButton {{ color: {theme.dark_hex('NODE_SUBTEXT')};"
            f" border: none; }}"
            f"QToolButton:hover {{ color: {theme.dark_hex('NODE_TEXT')}; }}")
        theme.style_scroll_area(
            self._list,
            f"QListView {{ background: {theme.dark_hex('CANVAS_BG')};"
            f" border: 1px solid {theme.dark_hex('NODE_BORDER')};"
            f" border-radius: 3px; outline: none; }}")
        self.hide()

    # ------------------------------------------------------------- lifecycle

    def open_bar(self, came_from: Optional[str] = None) -> None:
        """Show the bar and remember where the canvas was, so Esc can undo
        the whole excursion in one key. The canvas stays where it is, and
        what was looked for last is there again, on the same row.
        `came_from` is the page that has just made way for the canvas."""
        if self._home is None or self._clicked or came_from is not None:
            self._clicked = False
            self._typing = True
            self._came_from = came_from
            self._home = self._view.mapToScene(
                self._view.viewport().rect().center())
            self._home_zoom = self._view.zoom
            if self.page_memory is not None:
                self._home_page = self.page_memory[0]()
        events = self._view.scene().graph.events
        for name in _CHANGES:
            getattr(events, name).connect(self._mark_outdated)
        self.show()
        self.raise_()
        self._edit.setFocus()
        self._edit.selectAll()
        self._read_again()
        self._refresh()

    def accept(self) -> None:
        """Take the current row and close — the canvas stays where the
        search took it."""
        self.finish_reading()       # or the row to take isn't there yet
        hit = self.current_hit()
        # closed first: it hands the keyboard to the canvas, and a report
        # that is gone to wants it after that
        self._close()
        if hit is not None and self._is_there(hit):
            self._at = hit.place
            self.go_requested.emit(hit, True)

    def cancel(self) -> None:
        """Close, and put the view back where the search started unless a
        click has said that this is the place."""
        home, self._home = self._home, None
        came_from = None
        if home is not None and not self._clicked:
            came_from = self._came_from
            if self.page_memory is not None:
                # first the tab, then the place on it: going back to the tab
                # puts its own remembered place back, which is this one
                self.page_memory[1](self._home_page)
            self._view.set_zoom(self._home_zoom)
            self._view.center_on_scene(home)
        self._close()
        if came_from is not None:
            self.page_memory[1](came_from)

    def _close(self) -> None:
        self._home = self._came_from = None
        self._due = self._clicked = False
        self._typing = True
        self._follower.stop()
        self._reader.stop()
        events = self._view.scene().graph.events
        for name in _CHANGES:
            getattr(events, name).disconnect(self._mark_outdated)
        self.hide()
        self._index = self._next = None
        self._rows.put([])
        self._view.setFocus()

    def reposition(self) -> None:
        """Top-left of the viewport: the minimap already owns the top-right,
        and a bar down the bottom would sit under the status readouts."""
        self.move(MARGIN, MARGIN)
        if not self.isHidden():
            self._fit()

    def changeEvent(self, event) -> None:       # noqa: N802 — Qt override
        super().changeEvent(event)
        # the links carry their colours with them
        if event.type() == QEvent.StyleChange and not self.isHidden():
            self._show_kinds()

    # --------------------------------------------------------- what is there

    def _mark_outdated(self, *_args) -> None:
        self._outdated = True

    def _read_again(self) -> None:
        """Start reading the flow afresh. The names are there at once. While
        the rest is read, a bar that has something to look in goes on using
        that."""
        self._outdated = False
        self._since = time.perf_counter()
        self._next = Index(self._view.scene().graph,
                           self.results() if self.results else None)
        self._read_on()

    def _read_on(self) -> None:
        end = time.perf_counter() + SLICE_S
        done = self._next.read_on(lambda: time.perf_counter() >= end)
        if self._index is None:
            self._index = self._next
        if not done:
            self._reader.start()
            self._show_count()
            return
        was_reading = self._reader.isActive()
        self._reader.stop()
        self._index, self._next = self._next, None
        if was_reading:
            self._refresh()
            if not self._follower.isActive():
                self._follow()

    def finish_reading(self) -> None:
        """Read what is left in one go."""
        while self._next is not None:
            self._read_on()

    # ---------------------------------------------------------------- search

    def current_hit(self) -> Optional[Hit]:
        return self._list.currentIndex().data(Qt.UserRole)

    def current_node_id(self) -> Optional[str]:
        hit = self.current_hit()
        return hit.place[1] if hit and hit.place[0] == "node" else None

    def matches(self) -> list[str]:
        """The ids of what is listed, best first — for tests and for anything
        that wants the result without the widget."""
        return [hit.place[1] for hit in self._rows.hits]

    def _is_there(self, hit: Hit) -> bool:
        """Whether what was found is still in the flow."""
        kind, item_id = hit.place
        return item_id in getattr(self._view.scene().graph, f"{kind}s")

    def _on_typed(self, text: str) -> None:
        if self.isHidden():
            return
        self._kind = self._at = None
        self._typing = True
        self._due = bool(text.strip())
        if self._outdated:
            self._read_again()
        self._refresh()
        if self._due:
            self._follower.start()
        else:
            self._follower.stop()

    def _on_kind_clicked(self, which: str) -> None:
        self._kind = None if which == _ALL else int(which)
        self._refresh()
        self._due = True
        self._follow()

    def _refresh(self) -> None:
        """List what matches now. Moves nothing on the canvas."""
        typed = self._edit.text()
        hits, self._counts = search.find(
            self._index.entries, typed, self._kind)
        if self._kind is not None and not hits:
            self._kind = None
            hits, self._counts = search.find(self._index.entries, typed)
        self._rows.put(hits)
        row = next((n for n, hit in enumerate(hits) if hit.place == self._at),
                   0 if typed.strip() and hits else -1)
        self._list.setCurrentIndex(self._rows.index(row, 0))
        self._show_kinds()
        self._show_count()
        self._show_foot()
        self._fit()
        if row >= 0:
            self._list.scrollTo(self._rows.index(row, 0),
                                QListView.PositionAtCenter)

    def _show_kinds(self) -> None:
        links = []
        for kind, name in ((None, "All"), *KINDS.items()):
            if not self._counts[kind]:
                continue
            chosen = kind == self._kind
            ink = theme.NODE_TEXT if chosen else theme.NODE_SUBTEXT
            said = f"{name}\N{NO-BREAK SPACE}{self._counts[kind]:,}".replace(
                " ", "\N{NO-BREAK SPACE}")
            links.append(
                f'<a href="{_ALL if kind is None else kind}" style="color:'
                f'{ink.name()};text-decoration:none">'
                f'{f"<b>{said}</b>" if chosen else said}</a>')
        self._kinds.setText(" \N{MIDDLE DOT} ".join(links))
        self._kinds.setVisible(bool(links))

    def _show_count(self) -> None:
        total, row = len(self._rows.hits), self._list.currentIndex().row()
        nothing = False
        if not self._edit.text().strip():
            said = ""
        elif self._next is not None and (
                time.perf_counter() - self._since > PATIENCE_S):
            said = READING
        elif total:
            said = f"{row + 1:,} of {total:,}"
        else:
            nothing = self._next is None
            said = "none" if nothing else ""
        self._count.setText(said)
        theme.set_qss(self._edit,
                      f"color: {theme.WIRE_INVALID.name()};" if nothing
                      else "")

    def _show_foot(self) -> None:
        said = ""
        if self._next is None and self._edit.text().strip():
            if not self._rows.hits:
                said = f"{NOTHING} {not_known(self._index.no_result)}"
            elif self._kind == COLUMN:
                said = not_known(self._index.no_result)
        self._foot.setText(said.strip())
        self._foot.setVisible(bool(said))

    def _fit(self) -> None:
        """Grow the box to the hits, up to MAX_ROWS and what the view has
        room for, and drop the list entirely when there are none — a search
        with no answer should not leave an empty pane over the canvas."""
        width = max(MIN_WIDTH, min(WIDTH, int(self._view.width() * SHARE)))
        self.setFixedWidth(width)
        count = len(self._rows.hits)
        self._list.setVisible(bool(count))
        layout = self.layout()
        if count:
            row = self._list.sizeHintForRow(0)
            frame = 2 * self._list.frameWidth() + 2
            self._list.setFixedHeight(row + frame)
            layout.invalidate()
            others = self._height(width) - row
            room = (self._view.height() - 2 * MARGIN - others) // row
            self._list.setFixedHeight(
                max(1, min(count, MAX_ROWS, room)) * row + frame)
        layout.invalidate()
        self.resize(width, self._height(width))

    def _height(self, width: int) -> int:
        layout = self.layout()
        return (layout.totalHeightForWidth(width)
                if layout.hasHeightForWidth()
                else layout.totalSizeHint().height())

    # ------------------------------------------------------ what a row says

    def describe(self, hit: Hit) -> RowText:
        """Worked out as a row is drawn, for the few there are on show."""
        kind, item_id = hit.place
        best = hit.entries[0]
        more = len(hit.entries) - 1
        if kind == "shape":
            shape = self._view.scene().graph.shapes.get(item_id)
            title = "Shape (hidden)" if shape and shape.hidden else "Shape"
        else:
            title = self._index.at[hit.place][0].text
        where = self._where(kind, item_id)
        if best.kind == NAME:
            return RowText(title, where, line=self._apart(hit.place),
                           more=more)
        label, line, at = line_of(best, hit.asked)
        return RowText(title, where, label, line, at, at + len(hit.asked),
                       more)

    def _where(self, kind: str, item_id: str) -> str:
        """The canvas tab, if it isn't the Model one, and the frames round it,
        the outermost first. For a page, what kind of page it is."""
        scene = self._view.scene()
        graph = scene.graph
        if kind == "page":
            return self._index.at[(kind, item_id)][0].label
        item = getattr(graph, f"{kind}s").get(item_id)
        if item is None:
            return "deleted"
        parts = []
        if item.canvas:
            # The tab of a box that is closed goes by the name of the box
            tab = graph.pages.get(item.canvas)
            box = next((frame for frame in graph.frames.values()
                        if frame.own_canvas == item.canvas), None)
            if tab is not None:
                parts.append(self._title("page", tab))
            elif box is not None:
                parts.append(self._title("frame", box))
        parts += [self._title("frame", frame)
                  + (" (folded)" if frame.collapsed else "")
                  for frame in scene.frames_round(kind, item_id)]
        return " ▸ ".join(parts)

    def _title(self, kind: str, item) -> str:
        """The name of a frame or page as the list has it: without the
        passwords in it."""
        listed = self._index.at.get((kind, item.id))
        return listed[0].text if listed else item.title

    def _apart(self, place: tuple[str, str]) -> str:
        """What tells one of many Filter Rows from the next: its type if it
        has another name, and what is set in it."""
        name, *others = self._index.at[place]
        said = [name.label] if name.label and place[0] != "page" else []
        node = self._view.scene().graph.nodes.get(place[1])
        for entry in others:
            if entry.kind not in (SETTING, TEXT) or not entry.shown:
                continue
            spec = node.spec.param(entry.param) if node is not None else None
            if spec is not None and spec.cosmetic:
                continue            # the size of its card
            first = entry.text.strip().split("\n", 1)[0]
            said.append(f"{entry.label}: {first[:200]}")
            if len(said) == 4:
                break
        return "  ·  ".join(said)

    def tooltip(self, hit: Hit) -> str:
        """Everything that matched there, a line for each."""
        row = self.describe(hit)
        lines = [f"<b>{html.escape(row.title)}</b>"]
        if row.where:
            lines[0] += f"  {html.escape(row.where)}"
        for entry in hit.entries[:12]:
            if entry.kind == NAME:
                line = self._apart(hit.place)
            else:
                label, line, _ = line_of(entry, hit.asked, room=80)
                line = label + line
            lines += [html.escape(line)] if line else []
        if len(hit.entries) > 12:
            lines.append(f"and {len(hit.entries) - 12:,} more")
        return "<br>".join(lines)

    # ------------------------------------------------------------ going there

    def follow_now(self) -> None:
        """Bring the canvas to the current row without the wait."""
        self.finish_reading()
        self._follow()

    def _follow(self) -> None:
        """Bring the canvas to the current row, if it has changed since. Not
        before everything is read: until then a better one may come."""
        self._follower.stop()
        hit = self.current_hit()
        if self._due and self._next is None and hit is not None:
            self._go(hit, False)

    def _go(self, hit: Hit, keep: bool) -> None:
        self._due = False
        self._follower.stop()
        self._at = hit.place
        if not self._is_there(hit):
            return
        self.go_requested.emit(hit, keep)

    def _on_clicked(self, index: QModelIndex) -> None:
        self._clicked = True
        self._typing = False
        self.click_made = (0, 0)
        # Opened again, the bar has its text selected, and Ctrl+C would copy
        # that and not the step
        self._edit.end(False)
        self._show_count()
        self._go(index.data(Qt.UserRole), True)

    def _on_undo_moved(self, _index: int) -> None:
        if not self._taking_back:
            self.click_made = (0, 0)

    def take_back(self, again: bool = False) -> bool:
        """Undo what the last click on a row did to the flow, or do it
        `again`. False if that isn't what is next on the undo list, or
        something was typed since: then the key is for the text."""
        first, last = self.click_made
        stack = self._view.scene().undo_stack
        at = stack.index()
        if self._typing or not (
                first <= at < last if again else first < at <= last):
            return False
        self._taking_back = True
        try:
            stack.redo() if again else stack.undo()
        finally:
            self._taking_back = False
        return True

    def do_on_canvas(self, what: str) -> bool:
        """`on_canvas`, for the step clicked last. False if something was typed
        since or is selected in the box: then the key is for the text. On the
        row of a page or of a deleted step it does nothing: what is selected
        on the canvas is another step."""
        if (self._typing or self._edit.hasSelectedText()
                or self.on_canvas is None):
            return False
        scene = self._view.scene()
        hit = self.current_hit()
        item = hit and getattr(scene, f"{hit.place[0]}_items", {}).get(
            hit.place[1])
        if what != "paste" and scene.selectedItems() != [item]:
            return True
        stack = scene.undo_stack
        (first, last), before = self.click_made, stack.index()
        if not self.on_canvas(what):
            return False
        if stack.index() != before:
            self.click_made = (first if last == before else before,
                               stack.index())
        return True

    # -------------------------------------------------------------- keyboard

    def _step(self, delta: int, wrap: bool = True) -> None:
        """Move `delta` rows on, past any whose step has been deleted."""
        hits = self._rows.hits
        row = self._list.currentIndex().row()
        if row < 0 and delta < 0:
            row = len(hits)
        for _ in hits:
            row += delta
            if wrap:
                row %= len(hits)    # so a short list has no dead ends
            else:
                row = max(0, min(row, len(hits) - 1))
                delta = -1 if delta > 0 else 1
            if self._is_there(hits[row]):
                self._list.setCurrentIndex(self._rows.index(row, 0))
                self._show_count()
                self._go(hits[row], False)
                return

    def event(self, event) -> bool:
        # During a run Esc is the window's Stop, whose shortcut would take the
        # key before the bar sees it
        if (event.type() == QEvent.ShortcutOverride
                and event.key() == Qt.Key_Escape):
            event.accept()
            return True
        return super().event(event)

    def eventFilter(self, obj, event) -> bool:
        if (obj is self._edit and event.type() == QEvent.FocusOut
                and event.reason() not in (Qt.PopupFocusReason,
                                           Qt.ActiveWindowFocusReason)):
            # Gone elsewhere, by F8 or a click: the canvas is not to be moved
            # from there by what was typed just before
            self._due = False
        if (obj is not self._edit or not isinstance(event, QKeyEvent)
                or event.type() != QEvent.KeyPress):
            return super().eventFilter(obj, event)
        for key, act in ((QKeySequence.Undo, self._edit.undo),
                         (QKeySequence.Redo, self._edit.redo),
                         (QKeySequence.Copy, self._edit.copy),
                         (QKeySequence.Cut, self._edit.cut),
                         (QKeySequence.Paste, self._edit.paste),
                         (QKeySequence.Delete, self._edit.delete)):
            if event.matches(key):
                act()
                return True
        step = {Qt.Key_Down: (1,), Qt.Key_Up: (-1,),
                Qt.Key_PageDown: (MAX_ROWS, False),
                Qt.Key_PageUp: (-MAX_ROWS, False)}.get(event.key())
        if step is not None:
            self._step(*step)
            return True
        if event.key() == Qt.Key_Escape:
            self.cancel()
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key_Escape:
            self.cancel()
            return
        super().keyPressEvent(event)
