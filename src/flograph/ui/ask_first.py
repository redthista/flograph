"""The question before a flow from somebody else is opened, as a page in the
window like the start screen. What needs no question is in `allowed`.

To open a flow is to run code of it: its own steps' as they are read, and
whatever is in its saved results. So the question comes before any of that,
and what the page says of the flow is read from the text of the file alone.

The disk is asked on a thread. A flow can lie on a slow share, among a great
many folders, and the window goes on meanwhile.
"""
from __future__ import annotations

import html
import os
import re
import tokenize
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from itertools import chain
from typing import TYPE_CHECKING, Any, Callable, Iterable, Iterator, Optional

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QFontDatabase, QKeyEvent
from PySide6.QtWidgets import (QApplication, QCheckBox, QFileDialog, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QListWidget,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from flograph import allowed, copied, opening, places, what_it_runs
from flograph.core.container import (
    ProjectFile, content_of, flow_and_results, flow_to_open, stamp)
from flograph.core.graph import GraphError
from flograph.what_it_runs import WhatItRuns

from . import in_time, theme
from .aside import Aside
from .busy import busy
from .editor.highlighter import PythonHighlighter
from .start_screen import _QSS

if TYPE_CHECKING:
    from flograph.core.container import Stamp

    from .mainwindow import MainWindow

#: A line of text longer than this is hard to follow.
_WIDTH = 640
#: How much of each kind the long list names.
_MOST = 40
#: How many letters of the code are shown, of one step and of all of them, and
#: how long a line of it gets. Qt holds the window up over more.
_MOST_CODE, _MOST_CODE_IN_ALL, _LINE = 200_000, 3_000_000, 1000
#: How many bytes a flow may have for flograph to say what it runs.
_MOST_READ = 16 << 20
_FOLDER_WIDTH = 280

_NOT_NOTED = ("flograph can't write to its own folder, so it can't note that "
              "you opened this flow. It will ask again the next time.")
_NOT_NOTED_SAVED = ("flograph can't write to its own folder, so it can't note "
                    "that this flow is yours. It will ask about it when you "
                    "open it.")


@dataclass(frozen=True)
class _Cleared:
    """A file that can be opened, by a yes or without one, as it was then."""

    look: allowed.Look
    #: why it needs no question, "" after a yes
    why: str = ""
    #: what the page was read from, see `_content`, "" if it hadn't been yet
    content: str = ""
    #: what lay beside it, None where that doesn't matter
    beside: Optional[allowed.Beside] = None
    #: the folder that was allowed along with it
    folder: str = ""


class _Asking:
    """What a window knows of its question."""

    def __init__(self) -> None:
        self.page: "Optional[_Page]" = None
        self.cleared: Optional[_Cleared] = None
        #: who asks the disk, see `_ask_the_disk`
        self.disk: Optional[Aside] = None
        #: and what the window says meanwhile
        self.says: "Optional[_Opening]" = None
        #: what waits until a flow is open, or isn't to be
        self.waiting: list[Callable[[], object]] = []
        #: said once, and not at every save
        self.told = False
        #: steps from elsewhere that got a yes, to be pasted once more
        self.pasted: Optional[dict] = None

    @property
    def looking(self) -> bool:
        return self.disk is not None and self.disk.looking


def _of(window: "MainWindow") -> _Asking:
    asking = getattr(window, "_asking", None)
    if asking is None:
        asking = window._asking = _Asking()
    return asking


def may_open(window: "MainWindow", path: str,
             then: Callable[[], bool]) -> bool:
    """`then()`, which opens `path`, at once or after a yes, and never after a
    no. False if it isn't open yet: the question is up, or the disk takes its
    time. And for a file that can't be read, which was said."""
    if not allowed.asks(window.settings):
        return then()
    return _ask_the_disk(
        window, path, _judge, path, then=then,
        ask=lambda look: _page_of(window).ask(look, then))


def let_in(window: "MainWindow", file: ProjectFile, view: str,
           then: Callable[[], bool]) -> bool:
    """`then()`, which loads `file`: a yes was given, or none was needed. From
    here on its code may find what lies beside it. Not if somebody has written
    to it since, or put something beside it: then the question is up, about
    what is there now. False as for `may_open`."""
    path, asking, edits = str(file), _of(window), window.edits

    def load() -> bool:
        if window.edits != edits:
            # there is other work by now that isn't saved
            return window._open_allowed(path, True, view)
        _note(window, file)
        return then()

    if not allowed.asks(window.settings):
        asking.cleared = None
        return load()
    return _ask_the_disk(
        window, path, _judge_again, file, asking.cleared, then=load,
        ask=lambda look: _page_of(window).ask(
            look, lambda: window._open_allowed(
                path, window.edits != edits, view), changed=True))


def _note(window: "MainWindow", file: ProjectFile) -> None:
    """It is about to be loaded: nobody needs to be asked again."""
    asking = _of(window)
    cleared, asking.cleared = asking.cleared, None
    # One that is open because its folder is allowed counts only as long as
    # that is so.
    in_a_folder = cleared is not None and (
        cleared.why == allowed.FOLDER or bool(cleared.folder)
        and allowed.set_folders([*allowed.folders(), cleared.folder]))
    if not in_a_folder and not allowed.saved(str(file), stamp(file)):
        _tell_once(window, _NOT_NOTED)
    allowed.find_beside(os.path.dirname(os.path.abspath(file)))


def _ask_the_disk(window: "MainWindow", path: str, judge: Callable[..., Any],
                  *args: Any, then: Callable[[], bool],
                  ask: Callable[[allowed.Look], None]) -> bool:
    """`then()` or `ask(look)`, by what `judge(*args)` finds out on a thread.
    A disk of this PC is that quick that it all happens at once. For any other
    the window waits a moment and goes on: this gives False, and the rest
    comes later, unless another flow is opened by then."""
    asking, opened = _of(window), []

    def go_on(found: "_Cleared | allowed.Look | Exception") -> None:
        if asking.says is not None:
            asking.says.hide()
        if isinstance(found, _Cleared):
            asking.cleared = found
            opened.append(then())
        elif isinstance(found, allowed.Look):
            ask(found)
        else:
            window._say_not_opened(path, found)
        _settle(window)

    if asking.disk is not None:
        asking.disk.forget()
        asking.disk.deleteLater()
    asking.disk = disk = Aside(judge, go_on, window)
    doing = f"Opening {os.path.basename(path)}…"
    with busy(window, doing):
        disk.ask(*args)
        disk.wait(in_time.PATIENCE_S)
    disk.take()
    if disk.looking:
        window.show_status(doing)
        if not is_up(window):
            asking.says = asking.says or _Opening(window)
            asking.says.say(doing)
    return opened == [True]


def _settle(window: "MainWindow") -> None:
    """Once neither somebody nor the disk is asked any more: back to what was
    there before, and on with what has waited."""
    asking = _of(window)
    if asking.looking:
        return
    if asking.says is not None:
        asking.says.hide()
    if is_up(window):
        if asking.page.asks:
            return
        asking.page.go_back()
    waiting, asking.waiting = asking.waiting, []
    for do in waiting:
        QTimer.singleShot(0, window, do)


def _judge(path: str) -> "_Cleared | allowed.Look | Exception":
    """Whether a file can be opened, or has to be asked about, or can't be
    read. On a thread, as all that looks at the disk."""
    try:
        look = allowed.look(path)
        why = allowed.known(look)
    except Exception as exc:
        return exc
    # A copy is only known as one where nothing lies beside it.
    return _Cleared(look, why, beside=allowed.Beside() if (
        why == allowed.CONTENT) else None) if why else look


def _judge_again(file: ProjectFile, cleared: Optional[_Cleared]
                 ) -> "_Cleared | allowed.Look | Exception":
    """The same right before it is loaded. Somebody may have thought for long
    about the work that isn't saved."""
    try:
        if cleared is not None and _is_the_one(cleared, file):
            return cleared
        found = _judge(str(file))
        # A yes a moment ago was to what the page said then. And some of what
        # is known is known of this very file, not of its place.
        if isinstance(found, _Cleared) and (
                cleared is not None and not cleared.why
                or found.look.state != file.state and found.look.downloaded
                or found.why == allowed.CONTENT
                and not allowed.is_a_copy(file)):
            return found.look
        return found
    except Exception as exc:
        return exc


def _is_the_one(cleared: _Cleared, file: ProjectFile) -> bool:
    """Whether this is the file that was looked at, as it was then, and what
    lies beside it as well. The size and the date of a file can be those of
    another one."""
    look = cleared.look
    return (look.state == file.state and look.path == os.path.abspath(file)
            and cleared.content in ("", _content(file))
            and (cleared.why != allowed.CONTENT or allowed.is_a_copy(file))
            and (cleared.beside is None or not allowed.what_lies_beside(
                look.path).is_news(cleared.beside)))


def _content(file: ProjectFile) -> str:
    """What the page is read from, in one short text."""
    return content_of(flow_to_open(file) or b"", flow_and_results(file)[1])


def may_paste(window: "MainWindow", payload: dict) -> bool:
    """True to go on and paste `payload`. What was copied on this PC needs no
    question, and nor does a built-in step as it comes out of the library.
    Anything else can have been put on the clipboard by a web page, or dragged
    from one, and code of a step runs as soon as it is read."""
    if (not payload.get("nodes") or not allowed.asks(window.settings)
            or allowed.is_ours(payload) or payload == _of(window).pasted
            or copied.plain_step(payload, window.registry)):
        return True
    runs = what_it_runs.read_copied(payload, window.registry)
    box = QMessageBox(window)
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle("Paste steps")
    box.setTextFormat(Qt.RichText)
    box.setText("<b>These steps weren't copied in flograph on this PC.</b>")
    box.setInformativeText(
        "Paste them only if you know where they come from. Code of their own "
        "runs as soon as they are pasted.<br><br>" + "<br>".join(
            f"<b>{name}:</b> {says}" if name else says
            for name, says in _in_short(_Seen(runs, ""))))
    if runs.code or runs.sql:
        box.setDetailedText(_all_code(runs, ()))
    paste = box.addButton("Paste", QMessageBox.AcceptRole)
    box.setDefaultButton(box.addButton(QMessageBox.Cancel))
    box.exec()
    if box.clickedButton() is not paste:
        return False
    _of(window).pasted = payload
    return True


def is_up(window: "MainWindow") -> bool:
    """Whether the question stands in front of the flow."""
    page = _of(window).page
    return page is not None and window._canvas_stack.currentWidget() is page


def nothing_is_open(window: "MainWindow") -> bool:
    """No flow, and nothing that somebody has begun either."""
    return (not window._project_path and not window.graph.nodes
            and window.undo_stack.isClean())


def when_answered(window: "MainWindow", do: Callable[[], object]) -> None:
    """`do()` now, or once the question that is up has its answer."""
    asking = _of(window)
    if is_up(window) or asking.looking:
        asking.waiting.append(do)
    else:
        do()


def saved(window: "MainWindow", stamp: "Optional[Stamp]") -> None:
    """The window's flow is in its file, which is this PC's own from now on.
    None for a stamp nobody took."""
    path = window._project_path
    if not path:
        return
    if not allowed.saved(path, stamp):
        _tell_once(window, _NOT_NOTED_SAVED)
    allowed.find_beside(os.path.dirname(os.path.abspath(path)), another=False)


def _tell_once(window: "MainWindow", text: str) -> None:
    """After what is said of the opening or the save itself."""
    if not _of(window).told:
        _of(window).told = True
        QTimer.singleShot(0, window, lambda: window.show_status(text, 12000))


def _page_of(window: "MainWindow") -> "_Page":
    asking = _of(window)
    if asking.page is None:
        asking.page = _Page(window)
        window._canvas_stack.addWidget(asking.page)
    return asking.page


class _Opening(QLabel):
    """Says in the middle of the window what is being opened, while a disk
    takes its time. A click goes to what is behind it."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window._canvas_stack)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setTextFormat(Qt.PlainText)
        theme.set_qss(self, f"background: {theme.dark_hex('NODE_HEADER')};"
                            f" color: {theme.dark_hex('NODE_TEXT')};"
                            f" border: 1px solid {theme.dark_hex('NODE_BORDER')};"
                            f" border-radius: 9px; padding: 12px 22px;")
        window._canvas_stack.installEventFilter(self)
        window._canvas_stack.currentChanged.connect(self._put_in_the_middle)

    def say(self, text: str) -> None:
        self.setText(_plain(text, 80))
        self.show()
        self._put_in_the_middle()

    def eventFilter(self, _stack, event: QEvent) -> bool:
        if event.type() == QEvent.Resize:
            self._put_in_the_middle()
        return False

    def _put_in_the_middle(self, _index: int = 0) -> None:
        self.adjustSize()
        here = self.rect()
        here.moveCenter(self.parentWidget().rect().center())
        self.move(here.topLeft())
        self.raise_()


# ---------------------------------------------------------------- in words

def _plain(text: Any, most: int = 200) -> str:
    """As it can stand in a sentence: in one line, and without the characters
    that turn the letters after them around. It is somebody else's text."""
    shown = " ".join("".join(
        c if c.isprintable() else " " for c in str(text)).split())
    return shown if len(shown) <= most else f"{shown[:most - 1]}…"


def _html(text: Any, most: int = 200) -> str:
    """A path can break after each of its folders."""
    shown = html.escape(_plain(text, most), quote=False)
    return shown.replace("\\", "\\\u200b").replace("/", "/\u200b")


def _bold(text: Any) -> str:
    return f"<b>{_html(text, 80)}</b>"


def _some(texts: Iterable[str], most: int, between: str) -> str:
    texts = list(dict.fromkeys(texts))
    more = len(texts) - most
    return between.join(texts[:most]) + (
        f"{between}and {more} more" if more > 0 else "")


def _count(number: int, one: str) -> str:
    return f"{number} {one}{'' if number == 1 else 's'}"


def lost_files(lost: list[tuple[str, str]]) -> str:
    """A sentence about the files that were kept in a damaged flow, each with
    the step it was in, to go after another one. "" if there are none."""
    if not lost:
        return ""
    names = _some((_plain(name, 60) + (f" ({_plain(step, 60)})" if step else "")
                   for name, step in lost), 5, ", ")
    was = "was kept in it is" if len(lost) == 1 else "were kept in it are"
    return f"\n\n{_count(len(lost), 'file')} that {was} lost: {names}."


def _on(when: float) -> str:
    try:
        day = datetime.fromtimestamp(when)
    except (OSError, OverflowError, ValueError):
        return ""
    year = "" if day.year == datetime.now().year else f" {day.year}"
    return f" on {day.day} {day:%B}{year} at {day:%H:%M}"


@dataclass(frozen=True)
class _Seen:
    """What was read of a file for its page."""

    runs: WhatItRuns
    #: see `_content`
    content: str
    damaged: bool = False


def _in_short(seen: _Seen) -> list[tuple[str, str]]:
    """What stands on the page without anybody asking for it."""
    runs = seen.runs
    outside = _some((_html(does, 100) for _step, does in runs.acts), 3, ", ")
    if runs.writes:
        outside += (", " if outside else "") + \
            f"writes {_count(len(runs.writes), 'file')}"
    rows = [
        ("Runs code of its own",
         f"in {_count(len(runs.code), 'step')}" if runs.code else ""),
        ("Uses a pack you have", _some(
            (_html(pack, 60) for _step, pack in runs.packs), 4, ", ")),
        ("Outside the flow", outside),
        ("Uses your secrets", _some(
            (_html(f"{name} {goes}", 100) for name, goes in runs.secrets), 3,
            "<br>")),
        ("Can't be read", _count(len(runs.unread), "step")
         if runs.unread else "")]
    rows = [row for row in rows if row[1]] or [("", (
        "flograph found no code of its own in it, nothing that it sends or "
        "writes, and no password or key that it uses."
        + (" Its saved results could hold code." if runs.results else "")))]
    return rows + _damage(seen)


def _in_full(seen: _Seen) -> list[tuple[str, str]]:
    runs = seen.runs
    lines = [*(f"{_bold(step)} {_html(does)}" for step, does in runs.acts),
             *(f"{_bold(step)} writes {_html(file)}"
               for step, file in runs.writes)]
    rows = [
        ("Runs code of its own", _steps(step for step, _code in runs.code)
         or "none found"),
        ("Uses a pack you have", _some(
            (f"{_bold(step)} is a step of {_html(pack, 60)}"
             for step, pack in runs.packs), _MOST, "<br>")),
        ("Outside the flow", _some(lines, _MOST, "<br>")),
        ("Reads", _some(map(_html, runs.reads), _MOST, "<br>")),
        ("Web addresses", _some(map(_html, runs.web), _MOST, "<br>")),
        ("Uses your secrets", _some(
            (f"{_bold(name)} {_html(goes)}" for name, goes in runs.secrets),
            _MOST, "<br>")),
        ("Can't be read", _steps(runs.unread)),
        ("Brings along", f"{_count(runs.results, 'saved result')}. "
         f"{'It is' if runs.results == 1 else 'They are'} opened with the "
         f"flow and could hold code as well. flograph can't look inside "
         f"{'it' if runs.results == 1 else 'them'} before."
         if runs.results else "")]
    return [row for row in rows if row[1]] + _damage(seen)


def _steps(names: Iterable[str]) -> str:
    """Each name once, with how many steps have it."""
    return _some((_html(name, 80) + (f" ({number} steps)" if number > 1 else "")
                  for name, number in Counter(names).items()), _MOST, " · ")


def _damage(seen: _Seen) -> list[tuple[str, str]]:
    return [("", "The file is damaged. What is left of the flow in it can be "
                 "opened as a new copy.")] if seen.damaged else []


def _around(beside: allowed.Beside, most: int) -> list[tuple[str, str]]:
    """What there is to say of what lies beside the file."""
    files, says = beside.files, []
    if files:
        one = len(files) == 1
        says.append(
            f"{_count(len(files), 'Python file')} {'lies' if one else 'lie'} "
            f"beside it: {_some(map(_html, files), most, ', ')}. Once the "
            f"flow is open, {'it' if one else 'they'} can run as well.")
    if not beside.all:
        says.append("flograph didn't have the time to look in all the folders "
                    f"beside it. There may be {'more ' if files else ''}"
                    "Python files in them, which can run as well.")
    return [("", text) for text in says]


def _all_code(runs: WhatItRuns, beside: Iterable[tuple[str, str]]) -> str:
    pieces, left = [], _MOST_CODE_IN_ALL
    for name, code in chain(runs.code, runs.sql, beside):
        if left <= 0:
            pieces.append("# The rest of it is too long to show.")
            break
        most = min(left, _MOST_CODE)
        cut = " (too long to show all of it)" if len(code) > most else ""
        pieces.append(f"# {'-' * 8} {_plain(name, 80)}{cut}\n"
                      f"{_in_sight(code[:most].strip())}")
        left -= min(most, len(code))
    return "\n\n\n".join(pieces)


def _in_sight(code: str) -> str:
    """With nothing in it that is easily missed: a character that nobody sees,
    or that turns the letters after it around, stands there as its number, no
    line goes on for ever, and many empty lines are counted."""
    code = code.replace("\r\n", "\n").replace("\r", "\n").translate(
        {ord(c): f"\\u{ord(c):04x}" for c in set(code)
         if not c.isprintable() and c not in "\t\r\n"})
    code = "\n".join(line[at:at + _LINE] for line in code.split("\n")
                     for at in range(0, max(len(line), 1), _LINE))
    return re.sub(
        r"\n(?:[ \t]*\n){20,}",
        lambda empty: f"\n\n# ({empty.group().count(chr(10)) - 1} empty "
                      f"lines)\n\n", code)


def _code_of(look: allowed.Look, runs: WhatItRuns,
             beside: allowed.Beside) -> str:
    """All of it that can be read. On a thread."""
    return _all_code(runs, _read_beside(look, beside))


def _read_beside(look: allowed.Look,
                 beside: allowed.Beside) -> Iterator[tuple[str, str]]:
    """The Python files there, as Python will read them."""
    for name in beside.files:
        path, text = os.path.join(os.path.dirname(look.path), name), ""
        try:
            if not name.lower().endswith((".py", ".pyw")):
                text = "# This one can't be shown: it is no text."
            elif os.path.isfile(path):
                with open(path, "rb") as file:
                    kind, _lines = tokenize.detect_encoding(file.readline)
                with open(path, encoding=kind, errors="replace") as file:
                    text = file.read(_MOST_CODE + 1)
        except (OSError, SyntaxError, ValueError):
            text = "# This one can't be read."
        yield name, text


def _look_inside(look: allowed.Look, known) -> "_Seen | str":
    """What it runs, or why nobody can say. On a thread of its own."""
    try:
        file = opening.read(look.path, whole=False, most=_MOST_READ)
        if file.state != look.state:
            return "It has changed since. Choose Don't Open and open it again."
        return _Seen(what_it_runs.read(file, known), _content(file),
                     file.is_bundle and flow_and_results(file)[0] is None)
    except MemoryError:
        return ("The flow in this file is too big for flograph to say what it "
                "runs.")
    except Exception:       # whatever is wrong with it, or with what it holds
        return ("The flow in this file can't be read, so flograph can't say "
                "what it runs.")


# ---------------------------------------------------------------- the page

_PAGE_QSS = _QSS + """
QScrollArea, QWidget#ask_rows { background: transparent; border: none; }
QLabel { color: #e5e7eb; background: transparent; }
QLabel#ask_title { color: #f3f4f6; }
QLabel#ask_dim { color: #8b8f99; }
QLabel#ask_head { color: #9ca3af; font-weight: bold; }
QPushButton { text-align: center; padding: 8px 18px; }
QPushButton:disabled, QPushButton#start_primary:disabled {
    background: #24262c; color: #8b8f99; border-color: #3a3d46;
}
QPushButton#start_link { padding: 8px 6px; }
QFrame#ask_box {
    background: #24262c; border: 1px solid #3a3d46; border-radius: 6px;
}
QCheckBox { color: #c9ccd3; spacing: 6px; }
QCheckBox::indicator {
    width: 14px; height: 14px; border-radius: 3px;
    background: #24262c; border: 1px solid #8b8f99;
}
QPlainTextEdit {
    background: #24262c; color: #e5e7eb; border: 1px solid #3a3d46;
    border-radius: 6px; padding: 6px;
}
""" + f"""
QCheckBox::indicator:hover {{ border-color: {theme.BUTTON_ACCENT.name()}; }}
QCheckBox::indicator:checked {{
    background: {theme.BUTTON_ACCENT.name()};
    border-color: {theme.BUTTON_ACCENT.name()};
}}
"""


class _Page(QWidget):
    """Who is this from? Open It, Don't Open, and what it runs."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self._window = window
        self.setObjectName("start_screen")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.StrongFocus)
        theme.set_qss(self, _PAGE_QSS)
        self._look: Optional[allowed.Look] = None
        self._then: Optional[Callable[[], object]] = None
        #: what is found out about it, each None until then
        self._seen: "Optional[_Seen | str]" = None
        self._beside: Optional[allowed.Beside] = None
        self._code = ""
        #: the start screen was in front, and is again after a no
        self._from_start = False
        self._reading = Aside(_look_inside, self._say_what_it_runs, self)
        self._around = Aside(allowed.what_lies_beside,
                             self._say_what_lies_beside, self)
        self._copying = Aside(_code_of, self._say_code, self)
        # A second click of a double click that chose the file would land on
        # whatever button is under it.
        self._steady = QTimer(self)
        self._steady.setSingleShot(True)
        self._steady.timeout.connect(self._let_answer)
        window._canvas_stack.currentChanged.connect(self._on_page_changed)
        self._build()

    # ------------------------------------------------------------ building

    def _build(self) -> None:
        inside = QWidget()
        inside.setObjectName("ask_rows")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFocusPolicy(Qt.NoFocus)
        scroll.setWidget(inside)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        middle = QHBoxLayout(inside)
        middle.setContentsMargins(32, 30, 32, 24)
        body = QWidget()
        body.setMaximumWidth(_WIDTH)
        middle.addStretch(1)
        middle.addWidget(body, 100)
        middle.addStretch(1)

        column = QVBoxLayout(body)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        column.addStretch(1)
        title = self._label("ask_title")
        title.setText("Do you know who this flow is from?")
        font = title.font()
        font.setPointSizeF(font.pointSizeF() * 1.9)
        font.setBold(True)
        title.setFont(font)
        column.addWidget(title)
        self.about = self._label()
        column.addWidget(self.about)
        program = self._label()
        program.setText(
            "A flow is a program. Once it is open, it can read, change and "
            "send whatever you can on this PC. flograph can't tell whether a "
            "flow is safe, so open it only if you know who made it.")
        column.addWidget(program)
        column.addSpacing(4)
        column.addWidget(self._build_box())
        self.read_note = self._label("ask_dim")
        self.read_note.setText(
            "Read from the file. Nothing was run. This list can't show "
            "whether the code does harm.")
        column.addWidget(self.read_note)
        self.code = QPlainTextEdit()
        self.code.setReadOnly(True)

        self.code.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.code.setMinimumHeight(260)
        PythonHighlighter(self.code.document())
        column.addWidget(self.code)
        column.addSpacing(6)
        column.addLayout(self._build_answers())
        self.folder_box = QCheckBox()
        column.addWidget(self.folder_box)
        column.addSpacing(4)
        self.how_often = self._label("ask_dim")
        column.addWidget(self.how_often)
        column.addStretch(2)

    def _build_box(self) -> QFrame:
        box = QFrame()
        box.setObjectName("ask_box")
        self._rows = QGridLayout(box)
        self._rows.setContentsMargins(16, 12, 16, 12)
        self._rows.setHorizontalSpacing(18)
        self._rows.setVerticalSpacing(8)
        self._rows.setColumnStretch(1, 1)
        # As high as it will be, so that nothing moves under the mouse when
        # the file has been read.
        box.setMinimumHeight(26 + 3 * self.fontMetrics().lineSpacing() + 2 * 8)
        return box

    def _build_answers(self) -> QHBoxLayout:
        self.open_button = QPushButton("Open It")
        self.open_button.setObjectName("start_primary")
        self.open_button.clicked.connect(self._open)
        self.no_button = QPushButton("Don't Open")
        self.no_button.clicked.connect(self.dont_open)
        self.more_button = QPushButton()
        self.more_button.setObjectName("start_link")
        self.more_button.clicked.connect(self._show_more)
        answers = QHBoxLayout()
        answers.setSpacing(10)
        for button in (self.open_button, self.no_button, self.more_button):
            button.setCursor(Qt.PointingHandCursor)
            button.setAutoDefault(False)
            answers.addWidget(button)
        answers.addStretch(1)
        return answers

    @staticmethod
    def _label(name: str = "") -> QLabel:
        label = QLabel()
        label.setObjectName(name)
        label.setWordWrap(True)
        return label

    # ------------------------------------------------------------- content

    def ask(self, look: allowed.Look, then: Callable[[], object],
            changed: bool = False) -> None:
        """Ask about this file. `changed`: it is another one than what was
        asked about a moment ago."""
        window = self._window
        if not is_up(window):
            self._from_start = window.start_screen_visible
        self._forget()
        self._look, self._then = look, then
        folder = os.path.dirname(look.path)
        allowed.hide(folder)
        since = ("It or a file beside it has changed since you were asked. "
                 if changed else "")
        self.about.setText(
            f"{since}<b>{_html(os.path.basename(look.path))}</b> "
            + ("was downloaded from the internet." if look.downloaded
               else "was not saved on this PC.")
            + f" It lies in {_html(folder, 400)} and was last changed"
              f"{_on(look.mtime_ns / 1e9) or ' at a time nobody can tell'}.")
        self.folder_box.setChecked(False)
        self.folder_box.setVisible(not places.kind_of_folder(folder))
        self.folder_box.setToolTip(_plain(folder, 400))
        self.folder_box.setText(
            "Open every flow in "
            + self.fontMetrics().elidedText(
                _plain(folder, 400), Qt.ElideMiddle, _FOLDER_WIDTH)
            .replace("&", "&&")
            + ", and in the folders there, without asking")
        self.how_often.setText(
            _NOT_NOTED if not allowed.can_keep_a_list() else
            "You are asked once for each download." if look.downloaded else
            "You are asked once. After that the flow opens straight away, "
            "also when it has changed, as long as it stays where it is.")
        self.code.hide()
        self.read_note.hide()
        self.more_button.setText("See What It Runs")
        self.more_button.hide()
        self._tell()
        self._reading.ask(look, window.registry)
        self._around.ask(look.path)
        self._steady.start(QApplication.doubleClickInterval())
        self._let_answer()
        self._put_in_front()

    @property
    def asks(self) -> bool:
        """Whether somebody still has to answer."""
        return self._then is not None

    def _forget(self) -> None:
        self._then = self._seen = self._beside = None
        self._code = ""
        for each in (self._reading, self._around, self._copying):
            each.forget()

    def _put_in_front(self) -> None:
        window = self._window
        was_away = window._docks_away()
        window._canvas_stack.setCurrentWidget(self)
        window._place_model_docks(was_away)
        window._sync_start_screen_chrome()
        window.show_status("")
        self.setFocus()

    def _let_answer(self) -> None:
        """A yes only once it is known what lies beside the flow: that can run
        as well, and it doesn't take long to find out."""
        steady = not self._steady.isActive()
        self.open_button.setEnabled(steady and self._beside is not None)
        self.no_button.setEnabled(steady)

    def _fill(self, rows: list[tuple[str, str]]) -> None:
        while (item := self._rows.takeAt(0)) is not None:
            item.widget().hide()
            item.widget().deleteLater()
        for at, (head, text) in enumerate(rows):
            label = self._label()
            label.setTextFormat(Qt.RichText)
            label.setText(text)
            if head:
                name = self._label("ask_head")
                name.setWordWrap(False)
                name.setText(head)
                self._rows.addWidget(name, at, 0, Qt.AlignTop)
            self._rows.addWidget(label, at, 1 if head else 0, 1,
                                 1 if head else 2, Qt.AlignTop)

    def _tell(self) -> None:
        """What is known of it by now, in short or in full."""
        seen, beside, short = self._seen, self._beside, self.read_note.isHidden()
        if isinstance(seen, _Seen):
            rows = (_in_short if short else _in_full)(seen)
        else:
            rows = [("", html.escape(seen or "Reading what it runs…",
                                     quote=False))]
        if beside is not None:
            rows += _around(beside, 3 if short else _MOST)
        elif seen is not None:
            rows.append(("", "Looking for Python files beside it…"))
        self._fill(rows)

    def _say_what_it_runs(self, seen: "_Seen | str") -> None:
        self._seen = seen
        self.more_button.setVisible(isinstance(seen, _Seen))
        self._tell()
        self._copy_the_code()

    def _say_what_lies_beside(self, beside: allowed.Beside) -> None:
        self._beside = beside
        self._let_answer()
        self._tell()
        self._copy_the_code()

    def _copy_the_code(self) -> None:
        if isinstance(self._seen, _Seen) and self._beside is not None:
            self._copying.ask(self._look, self._seen.runs, self._beside)

    def _say_code(self, code: str) -> None:
        self._code = code
        if not self.read_note.isHidden():
            self._offer_the_code()

    def _show_more(self) -> None:
        """First the long list, then the code and back."""
        if not isinstance(self._seen, _Seen):
            return
        if self.read_note.isHidden():
            self.read_note.show()
            self._tell()
            self._offer_the_code()
            return
        self.code.setVisible(self.code.isHidden())
        self.more_button.setText("Show the Code" if self.code.isHidden()
                                 else "Hide the Code")

    def _offer_the_code(self) -> None:
        self.code.setPlainText(self._code)
        self.more_button.setText("Show the Code")
        self.more_button.setVisible(bool(self._code))

    # ------------------------------------------------------------- answers

    def _open(self) -> None:
        window, look, then = self._window, self._look, self._then
        if look is None or then is None:
            return
        allowed_too = (self.folder_box.isChecked()
                       and not self.folder_box.isHidden())
        _of(window).cleared = _Cleared(
            look, content=self._seen.content if isinstance(
                self._seen, _Seen) else "", beside=self._beside,
            folder=os.path.dirname(look.path) if allowed_too else "")
        self._then = None
        self.open_button.setEnabled(False)
        then()
        _settle(window)

    def dont_open(self) -> None:
        self._then = None
        self.go_back()

    def go_back(self) -> None:
        """To what was there before, unless the flow is open by now."""
        window = self._window
        if not is_up(window):
            return
        if self._from_start or (
                nothing_is_open(window) and window.start_screen_on_launch):
            window.show_start_screen()
        else:
            window.leave_start_screen()

    def _on_page_changed(self, _index: int) -> None:
        """Whatever took its place: an answer, or something else that was
        opened, and then nobody needs to know any more."""
        if is_up(self._window):
            return
        self._forget()
        self.code.clear()
        disk = _of(self._window).disk
        if disk is not None:
            disk.forget()
        _settle(self._window)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key_Escape:
            self.dont_open()
        else:
            super().keyPressEvent(event)


# ----------------------------------------------- Settings > General > Opening

#: Folders where files from elsewhere end up: said before one is allowed.
_WIDE = {
    "downloads": "What is downloaded lands there, so flograph would never "
                 "ask about it.",
    "mail": "What comes with an email is put there when it is opened, so "
            "flograph would never ask about it.",
    "zip": "What comes in a zip file is put there when it is opened, so "
           "flograph would never ask about it.",
    "temp": "Programs put files from elsewhere there, such as what comes "
            "with an email, and flograph would never ask about them."}
_WIDE_ELSE = ("Files from elsewhere can end up there as well, in a folder of "
              "its own, and flograph would never ask about them.")


class AskSwitch(QWidget):
    """Whether to ask, and what it means as it is set."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self._window = window
        self.check = QCheckBox(
            "Ask before opening a flow that was not saved on this PC")
        self.check.setObjectName("ask_first_checkbox")
        self.check.toggled.connect(self._set)
        self.meaning = QLabel()
        self.meaning.setObjectName("ask_first_meaning")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 2, 0, 4)
        column.setSpacing(2)
        column.addWidget(self.check)
        column.addWidget(self.meaning)
        self.sync()

    def _set(self, on: bool) -> None:
        self._window.settings.setValue(allowed.SETTING, bool(on))
        self.sync()

    def sync(self) -> None:
        """As the settings have it."""
        on = self._window.settings.value(allowed.SETTING, True, type=bool)
        blocked = self.check.blockSignals(True)
        self.check.setChecked(on)
        self.check.blockSignals(blocked)
        self.meaning.setText(
            "Once for each flow, before anything of it runs." if on else
            "Every flow you open can then run its code at once.")


class AllowedFolders(QWidget):
    """The folders whose flows open without a question."""

    def __init__(self) -> None:
        super().__init__()
        self.list = QListWidget()
        self.list.setObjectName("allowed_folders_list")
        self.list.setMaximumHeight(4 * self.fontMetrics().height() + 24)
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.currentRowChanged.connect(self._sync_buttons)
        self.add_button = QPushButton("Add…")
        self.add_button.setObjectName("allowed_folders_add")
        self.add_button.clicked.connect(self._add)
        self.remove_button = QPushButton("Remove")
        self.remove_button.setObjectName("allowed_folders_remove")
        self.remove_button.clicked.connect(self._remove)
        buttons = QHBoxLayout()
        buttons.addWidget(self.add_button)
        buttons.addWidget(self.remove_button)
        buttons.addStretch(1)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 4, 0, 4)
        column.setSpacing(4)
        column.addWidget(self.list)
        column.addLayout(buttons)
        self.sync()

    def sync(self) -> None:
        self.list.clear()
        for folder in allowed.folders():
            self.list.addItem(folder)
            self.list.item(self.list.count() - 1).setToolTip(folder)
        self._sync_buttons()

    def _sync_buttons(self, _row: int = -1) -> None:
        self.remove_button.setEnabled(self.list.currentRow() >= 0)

    def _add(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Open the flows in a folder without asking")
        if not folder:
            return
        folder = os.path.abspath(folder)
        kind = places.kind_of_folder(folder)
        if kind and QMessageBox.question(
                self, "A folder with files from elsewhere",
                f"{_WIDE.get(kind, _WIDE_ELSE)}\n\nAdd {folder} anyway?",
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel) != QMessageBox.Yes:
            return
        self._keep([*allowed.folders(), folder])

    def _remove(self) -> None:
        folders = allowed.folders()
        row = self.list.currentRow()
        if 0 <= row < len(folders):
            self._keep(folders[:row] + folders[row + 1:])

    def _keep(self, folders: list[str]) -> None:
        if not allowed.set_folders(folders):
            QMessageBox.warning(
                self, "Not kept", "flograph can't write to its own folder, so "
                "the list of folders stays as it was.")
        self.sync()
