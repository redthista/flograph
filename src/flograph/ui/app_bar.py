"""What the app view has to click on: App or Edit, Refresh, Save, Export and a
menu, which stand in the title bar, and under it the pages in their groups and
when their data was read. Under a title bar of the system's, which takes no
buttons, all of it is on one bar. `AppView` says what is on it.
"""
from __future__ import annotations

from html import escape
from itertools import groupby
from typing import TYPE_CHECKING, Iterable, Optional

from PySide6.QtCore import QPointF, QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QFrame, QHBoxLayout, QLabel, QMenu, QToolButton,
    QWidget,
)

from . import theme
from . import toolbar as toolbar_style
from .window_frame import (
    _ElidedLabel, _btn_qss, _hold_width, _percent, _ProgressButton,
    frame_icon,
)

if TYPE_CHECKING:
    from flograph.core import Page

#: With the buttons on it, and with no more than the pages: as high as the
#: tabs are in editing, so that a page stays where it is from view to view
HEIGHT, LOW = 46, 30
#: Between two pages; what a long title is cut to, and the name of a group;
#: and the least that is kept free for the pages
_GAP, _LONG, _LEAST = 2, 180, 150
#: What of the words beside Refresh is not given up for more pages, and the
#: width of the bar below which it is
_WORDS, _NARROW = 330, 920
_DOT = 6.0


class ViewSwitch(QFrame):
    """App or Edit: the two views there are of a flow. It has the same place in
    both, so that going to and fro takes no looking for it."""

    chosen = Signal(bool)           # whether it is the app view

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("view_switch")
        row = QHBoxLayout(self)
        row.setContentsMargins(1, 1, 1, 1)
        row.setSpacing(0)
        both = QButtonGroup(self)       # one of them is always down
        self.app, self.edit = QToolButton(), QToolButton()
        for button, text in ((self.app, "App"), (self.edit, "Edit")):
            button.setText(text)
            button.setCheckable(True)
            both.addButton(button)
            row.addWidget(button)
        self.app.clicked.connect(lambda: self.chosen.emit(True))
        self.edit.clicked.connect(lambda: self.chosen.emit(False))
        self.edit.setToolTip(
            "How this flow is made, to change its steps. To type figures, "
            "stay on the page.")
        self.show_view(False, True)
        self._restyle()
        theme.on_change(self._restyle)

    def show_view(self, app: bool, there: bool) -> None:
        """Which view is on, and whether there is a page for the other."""
        (self.app if app else self.edit).setChecked(True)
        self.app.setEnabled(there)
        self.app.setToolTip(
            "This flow as others see it: its pages, and Refresh" if there
            else "This flow has no page to show yet.")

    def _restyle(self) -> None:
        c = theme.chrome
        self.setStyleSheet(f"""
QFrame#view_switch {{ border: 1px solid {c('outline')}; border-radius: 5px; }}
QToolButton {{ background: transparent; border: none; border-radius: 3px;
    padding: 2px 10px; color: {c('fg')}; font-size: 9pt; }}
QToolButton:hover {{ background: {c('hover')}; color: {c('fg_strong')}; }}
QToolButton:checked {{ background: {c('pressed')}; color: {c('fg_strong')}; }}
QToolButton:disabled {{ color: {c('fg_disabled')}; }}
""")


class _RefreshButton(_ProgressButton):
    """Turns into Stop as soon as it is clicked. The second half of a double
    click is not meant for that."""

    def mouseDoubleClickEvent(self, event) -> None:
        event.accept()


class _PageButton(QToolButton):
    """A page, or the list of those there was no room for. An amber dot while
    something on it is older than it should be."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("page_btn")
        self.setCheckable(True)
        self.behind = False
        self._cut = ""          # the whole title, where there is no room

    def say(self, title: str) -> None:
        short = _short(self, title)
        self._cut = title if short != title else ""
        self.setText(_as_text(short))

    def mark(self, front: bool, behind: bool) -> None:
        self.setChecked(front)
        if behind != self.behind:
            self.behind = behind
            self.update()
        self.setToolTip("".join(f"<p>{escape(line)}</p>" for line in (
            self._cut, behind and "Something on this page is out of date.")
            if line))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.behind:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing)
            _paint_dot(painter, QPointF(self.width() - 7, 8))
            painter.end()


def _short(widget: QWidget, name: str) -> str:
    return widget.fontMetrics().elidedText(name, Qt.ElideRight, _LONG)


def _paint_dot(painter: QPainter, middle: QPointF) -> None:
    painter.setPen(Qt.NoPen)
    painter.setBrush(toolbar_style.RESET)
    painter.drawEllipse(middle, _DOT / 2, _DOT / 2)


def _dot_icon() -> QIcon:
    """The same dot for a line in a menu."""
    pixmap = QPixmap(32, 32)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    _paint_dot(painter, QPointF(8, 8))
    painter.end()
    return QIcon(pixmap)


class _PageStrip(QWidget):
    """The pages, as many as there is room for, and a list of the others."""

    chosen = Signal(str)            # page_id

    def __init__(self) -> None:
        super().__init__()
        self._pages: "list[Page]" = []
        #: every widget from left to right, with its page. None for the name
        #: of a group and for the line before one
        self._parts: "list[tuple[QWidget, Optional[Page]]]" = []
        self._named: list[tuple] = []
        self._front, self._behind = "", frozenset()
        #: the pages that are in the list
        self.left_out: "list[Page]" = []
        self.least = _LEAST
        self.list_btn = _PageButton(self)
        self.list_btn.setPopupMode(QToolButton.InstantPopup)
        self.list_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.list_btn.setLayoutDirection(Qt.RightToLeft)    # the arrow last
        menu = QMenu(self.list_btn)
        menu.aboutToShow.connect(lambda: self._fill(menu))
        self.list_btn.setMenu(menu)

    def set_pages(self, pages: "Iterable[Page]") -> None:
        pages = list(pages)
        named = [(page.id, page.title, page.group) for page in pages]
        if named == self._named:
            return
        self._named = named
        for widget, _ in self._parts:
            widget.hide()
            widget.deleteLater()
        self._pages, self._parts = pages, []
        for group, members in groupby(self._pages, key=lambda p: p.group):
            if self._parts:
                line = QWidget(self)
                line.setObjectName("group_line")
                line.setAttribute(Qt.WA_StyledBackground)
                line.setFixedSize(1, 20)
                self._parts.append((line, None))
            if group:
                name = QLabel(self)
                name.setObjectName("group_name")
                name.setTextFormat(Qt.PlainText)
                name.setText(_short(name, group))
                name.setToolTip(f"<p>{escape(group)}</p>"
                                if name.text() != group else "")
                self._parts.append((name, None))
            for page in members:
                button = _PageButton(self)
                button.say(page.title)
                button.clicked.connect(
                    lambda _=False, i=page.id: self._choose(i))
                self._parts.append((button, page))
        self.updateGeometry()
        self._lay_out()

    def show_state(self, front: str, behind: Iterable[str]) -> None:
        """Which page is in front, and which have something out of date."""
        self._front, self._behind = front, frozenset(behind)
        for widget, page in self._parts:
            if page is not None:
                widget.mark(page.id == front, page.id in self._behind)
        self._lay_out()

    def _choose(self, page_id: str) -> None:
        self.chosen.emit(page_id)
        # a click on the page in front would leave it without its mark
        self.show_state(self._front, self._behind)

    def _fill(self, menu: QMenu) -> None:
        menu.clear()
        for group, members in groupby(self.left_out, key=lambda p: p.group):
            if menu.actions():
                menu.addSeparator()
            if group:
                menu.addAction(_as_text(group)).setEnabled(False)
            for page in members:
                action = menu.addAction(_as_text(page.title))
                if page.id in self._behind:
                    action.setIcon(_dot_icon())
                if page.id == self._front:
                    action.setCheckable(True)
                    action.setChecked(True)
                action.triggered.connect(
                    lambda _=False, i=page.id: self._choose(i))

    # ------------------------------------------------- what there is room for

    def sizeHint(self) -> QSize:
        return QSize(self._width_of(self._parts), LOW - 2)

    def minimumSizeHint(self) -> QSize:
        return QSize(min(self.sizeHint().width(), self.least), LOW - 2)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._lay_out()

    def _lay_out(self) -> None:
        fit = len(self._parts)
        while fit and (self._width_of(self._parts[:fit])
                       + self._name_the_list(fit) > self.width()):
            fit -= 1
            # never the name of a group without a page of it
            while fit and self._parts[fit - 1][1] is None:
                fit -= 1
        self._name_the_list(fit)        # where nothing fits it wasn't asked
        x = 0
        for n, (widget, _) in enumerate(self._parts):
            widget.setVisible(n < fit)
            if n < fit:
                x = self._put(widget, x)
        self.list_btn.setVisible(bool(self.left_out))
        hidden = {page.id for page in self.left_out}
        self.list_btn.mark(self._front in hidden,
                           bool(hidden & self._behind))
        self._put(self.list_btn, x)

    def _name_the_list(self, fit: int) -> int:
        """Call the list by what is in it when `fit` parts stand beside it: by
        the page in front, if that is there. How wide its button is then."""
        self.left_out = [page for _, page in self._parts[fit:] if page]
        if not self.left_out:
            return 0
        n = len(self.left_out)
        front = [p.title for p in self.left_out if p.id == self._front]
        self.list_btn.say(
            self.fontMetrics().elidedText(front[0], Qt.ElideRight, min(
                _LONG, max(self.width(), _LEAST) - 50))
            if front else f"{n} pages" if n == len(self._pages)
            else f"{n} more")
        return _size(self.list_btn).width()

    @staticmethod
    def _width_of(parts) -> int:
        return sum(_size(widget).width() + _GAP for widget, _ in parts)

    def _put(self, widget: QWidget, x: int) -> int:
        size = _size(widget)
        widget.setGeometry(x, (self.height() - size.height()) // 2,
                           size.width(), size.height())
        return x + size.width() + _GAP


def _size(widget: QWidget) -> QSize:
    return widget.sizeHint().expandedTo(widget.minimumSize()).boundedTo(
        widget.maximumSize())


def _as_text(name: str) -> str:
    """For a button or a menu, where & marks a key."""
    return name.replace("&", "&&")


class _Line(_ElidedLabel):
    """A line cut off at its end, whole when the mouse rests on it."""

    def __init__(self, name: str) -> None:
        super().__init__("", 520)
        self.least = _WORDS
        self.setObjectName(name)
        self.setTextFormat(Qt.PlainText)
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

    def say(self, text: str) -> None:
        if text != self.full_text():
            self._full = text
            self._elide(self.contentsRect().width())
            self.updateGeometry()
        self.setVisible(bool(text))

    def minimumSizeHint(self) -> QSize:
        return QSize(min(self.sizeHint().width(), self.least),
                     super().minimumSizeHint().height())

    def _elide(self, width: int) -> None:
        shown = self.fontMetrics().elidedText(
            self._full, Qt.ElideRight, max(0, width))
        QLabel.setText(self, shown)
        self.setToolTip("" if shown == self._full
                        else f"<p>{escape(self._full)}</p>")


class AppBar(QWidget):

    page_chosen = Signal(str)       # page_id

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("app_bar")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setFixedHeight(HEIGHT)
        row = self._row = QHBoxLayout(self)
        row.setContentsMargins(10, 0, 8, 0)
        row.setSpacing(4)
        self.switch = ViewSwitch()
        row.addWidget(self.switch, 0, Qt.AlignVCenter)
        self.pages = _PageStrip()
        self.pages.chosen.connect(self.page_chosen)
        row.addWidget(self.pages)
        row.addStretch(1)
        self.data_read, self.words = _Line("data_read"), _Line("words")
        lines = self._lines = QBoxLayout(QBoxLayout.TopToBottom)
        lines.setSpacing(0)
        lines.addStretch(1)
        lines.addWidget(self.data_read)
        lines.addWidget(self.words)
        lines.addStretch(1)
        row.addLayout(lines)
        row.addSpacing(8)

        self.refresh = _RefreshButton()
        self.refresh.setObjectName("refresh_btn")
        self.save = QToolButton()
        self.save.setText("Save")
        self.export = QToolButton()
        self.export.setText("Export")
        self.export.setToolTip("Take this page or its tables along as a file")
        for button in (self.refresh, self.save, self.export):
            button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            row.addWidget(button)
        self.menu_btn = QToolButton()
        self.menu_btn.setToolTip("Menu")
        row.addWidget(self.menu_btn)
        for button in (self.export, self.menu_btn):
            button.setPopupMode(QToolButton.InstantPopup)
            button.setMenu(QMenu(button))
        self.menu = self.menu_btn.menu()
        self.menu.setToolTipsVisible(True)
        self._running = False
        #: the title bar, where that is ours and has the buttons
        self._above = None
        self._restyle()
        theme.on_change(self._restyle)

    def move_up(self, title_bar) -> None:
        """Give the title bar all but the pages and what is said of them."""
        self._above = title_bar
        self.save.hide()
        self.save.deleteLater()
        self.save = title_bar.take_in(
            self.menu_btn, self.switch, (self.refresh, self.export))
        self.setFixedHeight(LOW)
        self._row.setContentsMargins(6, 0, 12, 0)
        # one beside the other, and what Refresh did first: the other one is
        # always there, and stays where it is
        for end in (self._lines.count() - 1, 0):
            self._lines.takeAt(end)     # the room over and under the two
        self._lines.setDirection(QBoxLayout.RightToLeft)
        self._lines.setSpacing(16)

    def show_save(self, unsaved: bool) -> None:
        if self._above is not None:
            self._above.show_save()     # which also says that one is going on
        else:
            self.save.setVisible(unsaved)

    def _restyle(self) -> None:
        c = theme.chrome
        self.setStyleSheet(
            f"QWidget#app_bar {{ background: {c('bar_bg')};"
            f" border-bottom: 1px solid {c('bar_border')}; }}"
            + _btn_qss() +
            f"""
QToolButton {{ padding: 5px 9px; }}
QToolButton#page_btn:checked {{ background: {c('pressed')};
    color: {c('fg_strong')}; }}
QToolButton#refresh_btn {{ border-color: {c('outline')}; }}
QLabel {{ color: {c('fg')}; font-size: 9pt; background: transparent; }}
QLabel#group_name {{ color: {c('fg_dim')}; padding: 0 4px; }}
QLabel#words[amber="true"] {{ color: {c('reset')}; }}
QWidget#group_line {{ background: {c('outline')}; }}
""")
        self.pages.list_btn.setIcon(frame_icon("chevron"))
        self.save.setIcon(frame_icon("save"))
        self.export.setIcon(frame_icon("export"))
        self.menu_btn.setIcon(frame_icon("hamburger"))
        self._show_button()
        self.pages.updateGeometry()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        words = _WORDS
        if self._above is not None:
            # there is room for both here, and the names of a few pages come
            # before the end of a sentence
            words //= 2
            self.pages.least = max(_LEAST, self.width() * 2 // 5)
            self.pages.updateGeometry()
        for line in (self.data_read, self.words):
            line.least = max(30, words - max(0, _NARROW - self.width()))
            line.updateGeometry()

    # ------------------------------------------------------------- Refresh

    def show_refresh(self, running: bool, percent: int, key: str,
                     stop_key: str) -> None:
        """Refresh, or Stop with how far it is. `key` and `stop_key` are what
        else does it."""
        self._running = running
        self.refresh.setText(
            f"Stop  {_percent(percent / 100)}" if running else "Refresh")
        self.refresh.setToolTip(
            "Stop what is running" + (f"  ({stop_key})" if stop_key else "")
            if running else "Bring the figures on all pages up to date"
            + (f"  ({key})" if key else ""))
        self.refresh.set_progress(
            percent / 100 if running else None, toolbar_style.RUN)
        self._show_button()
        _hold_width(self.refresh, running)

    def _show_button(self) -> None:
        self.refresh.setIcon(toolbar_style.toolbar_icon(
            "cancel" if self._running else "run_all"))

    def show_words(self, data_read: str, words: str, amber: bool) -> None:
        self.data_read.say(data_read)
        self.words.say(words)
        if self.words.property("amber") != amber:
            self.words.setProperty("amber", amber)
            self.words.style().unpolish(self.words)
            self.words.style().polish(self.words)
