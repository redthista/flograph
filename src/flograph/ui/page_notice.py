"""The line over a dashboard or report page that says what is wrong with it:
one line, and it goes when nothing is.

What stopped, or which file isn't there, is worked out by `ui.stopped`; here it
is put in words for somebody who doesn't know the flow, with the one button that
helps. Under it there is room for a quiet piece of news: that somebody saved the
file again, say.

No disk is asked here: a drive that is switched off would hold up the window.
"""
from __future__ import annotations

import os
import platform
import re
from dataclasses import replace
from html import escape
from typing import Callable, Iterable, Optional, Sequence, Union

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)

from flograph import places, secrets, sources
from flograph.core.page_needs import parts
from flograph.core.sheet import parse_sheet
from flograph.engine import data_read
from flograph.requirements import package_for
from flograph.version import running_version

from . import files_read, theme
from .canvas.node_item import TABLE_TYPE
from .files_read import short_folder, short_name, split_pattern
from .stopped import Trouble, page_trouble, where

#: What a button says and does. None for what only takes the line away.
Button = tuple[str, Optional[Callable]]

#: Where a flow was opened from, if that is no place to leave it in.
_PASSING = {"temp": "a temporary folder", "zip": "a zip file",
            "mail": "an e-mail"}

#: how many lines of a traceback the details end with
_LAST_LINES = 12


class _Line(QWidget):
    """Some words and their buttons. Long words go on in the next line: cut
    off, they would say less than nothing."""

    def __init__(self, name: str, qss: str) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setAttribute(Qt.WA_StyledBackground)
        theme.set_qss(self, qss)
        self.words = QLabel()
        self.words.setObjectName(f"{name}_words")
        self.words.setTextFormat(Qt.RichText)
        self.words.setWordWrap(True)
        self.words.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.buttons: list[QPushButton] = []
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(12, 5, 8, 5)
        self._row.setSpacing(6)
        self._row.addWidget(self.words, 1)
        self.hide()

    def say(self, words: str, buttons: Iterable[Button], tip: str = "") -> None:
        """`words` in HTML, `tip` as plain text."""
        self.words.setText(words)
        self.words.setToolTip(f"<p>{escape(tip)}</p>" if tip else "")
        for button in self.buttons:
            button.hide()
            button.deleteLater()        # it may be the one that was clicked
        self.buttons = []
        for text, slot in buttons:
            button = QPushButton(text)
            button.setAutoDefault(False)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda _=False, s=slot: s())
            self._row.addWidget(button, 0, Qt.AlignVCenter)
            self.buttons.append(button)


_BUTTONS = """
QPushButton { background: transparent; color: #f3f4f6; padding: 3px 10px;
    border: 1px solid %s; border-radius: 4px; }
QPushButton:hover { background: #34363f; }
QPushButton:pressed { background: #3e414c; }
"""

AMBER = """
QWidget#page_trouble, QWidget#page_news {
    background: #6b5a1a; border-bottom: 1px solid #3a3d47; }
QLabel { color: #f3f4f6; background: transparent; }
""" + _BUTTONS % "#9aa0ab"

QUIET = """
QWidget#page_news { background: #23252c; border-bottom: 1px solid #3a3d47; }
QLabel { color: #d6d8de; background: transparent; }
""" + _BUTTONS % "#4b4f5c"


class PageNotice(QWidget):
    """Hidden while it has nothing to say, and then it takes no room."""

    def __init__(self, window) -> None:
        super().__init__()
        self._window = window
        self.trouble = _Line("page_trouble", AMBER)
        self.news = _Line("page_news", QUIET)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.trouble)
        layout.addWidget(self.news)
        # what the line over a page is made of, and the page it is for
        self._told: tuple = ()
        self._page_id: Optional[str] = None
        #: [(key, words, buttons)]: news that nobody has answered yet
        self._waiting: list[tuple[str, str, list[Button]]] = []
        self._amber: set[str] = set()       # those that are said in amber
        self._said: set[str] = set()
        self._timer = QTimer(self, singleShot=True, interval=0)
        self._timer.timeout.connect(self.look)
        window.stopped_steps.looked.connect(self.look_soon)
        window.engine.run_finished.connect(self.look_soon)
        window.app_view.fresh.changed.connect(self.look_soon)
        window._canvas_stack.currentChanged.connect(self.look_soon)
        events = window.graph.events
        for event in (events.tile_added, events.tile_removed,
                      events.page_body_changed, events.label_changed):
            event.connect(self.look_soon)
        # taken back, or changed in the panel: it may read another by now
        events.param_changed.connect(lambda *_: self.unsay("chosen"))
        self.hide()

    # -------------------------------------------------- what is wrong with it

    def look_soon(self, *_) -> None:
        """Another page is on show, or something on it changed."""
        self._timer.start()

    def look(self) -> None:
        """Say what is wrong with the page in front, or nothing."""
        window = self._window
        page = (None if window.front_page_visible else
                window.graph.pages.get(window._current_page_id))
        page_id = page.id if page is not None else None
        # What a run comes to is said when it is over, and a Refresh can be
        # several. Until then a step that stopped may only wait for its turn.
        running = window.engine.active or window.app_view.fresh.running
        if not running or page_id != self._page_id:
            troubles = self._troubles(page) if page is not None else []
            self._page_id = page_id
            self._tell(page, troubles)
        self._show()

    def _troubles(self, page) -> list[Trouble]:
        window = self._window
        return page_trouble(window.graph, page, window.stopped_steps.missing,
                            window.engine.cache.reads)

    def _tell(self, page, troubles: list[Trouble]) -> None:
        if not troubles:
            self._told = ()
            return
        words = _Words(self._window, page, troubles)
        told = (words.line(), words.tip())
        if told == self._told:
            return
        self._told = told
        known = secrets.spelt(secrets.of_a_run(self._window.graph))
        line, tip = (secrets.hide(text, known) for text in told)
        head, _, rest = line.partition(": ")
        self.trouble.say(f"<b>{escape(head)}:</b> {escape(rest)}",
                         self._helps(words, troubles[0]), tip)

    def _helps(self, words: "_Words", trouble: Trouble) -> list[Button]:
        """The buttons: what puts it right, if a click can, and Copy
        Details."""
        window, name = self._window, words.file(trouble)
        buttons: list[Button] = []
        if name and files_read.choosable(window.graph, name):
            several = trouble.about.get("why") == "empty"
            buttons.append((
                "Choose Folder..." if several else "Choose File..."
                if trouble.kind in ("file", "unreadable") else
                "Choose Another File...",
                lambda: files_read.choose_another(window, name, several)))
        elif trouble.kind == "secret":
            buttons.append(("Enter It...", window._show_secrets))
        elif trouble.kind == "package" and trouble.about.get("name"):
            buttons.append(("Install...", lambda: window.show_packages_for(
                [_package(trouble)])))
        elif trouble.kind == "folder" and (
                write := window.found_files.write_beside(
                    trouble.about.get("name", ""))):
            buttons.append(("Write Beside This Flow", write))
        return [*buttons, ("Copy Details...", self.show_details)]

    def show_details(self) -> None:
        page = self._window.graph.pages.get(self._page_id)
        if page is None:
            return
        dialog = DetailsDialog(self._window, details(
            self._window, page, self._troubles(page)))
        self._details = dialog          # for tests
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    # ------------------------------------------------------------------ news

    def opened(self, path: str) -> None:
        """A flow was opened, `path` being its file. Said here is what whoever
        opened it should know of the file itself."""
        self._window.found_files.opened()
        made, ours = self._window.graph.made_with, running_version("")
        if _is_newer(made, ours):
            self.say_once(f"newer {made}",
                          f"Made with a newer flograph ({made}). This is "
                          f"{ours}, so some of it may look or work "
                          f"differently here.")
        passing = _PASSING.get(places.kind_of_folder(os.path.dirname(path)))
        if passing:
            self.say_once("passing",
                          f"Opened from {passing}. What is saved there can be "
                          f"gone later. Save it in a folder of your own to "
                          f"keep it.",
                          ("Save As...", lambda: self._window._save_as()))

    def say_once(self, key: str, text: str,
                 button: "Union[Button, Sequence[Button], None]" = None
                 ) -> None:
        """A quiet piece of news, for this flow and once: another with the
        same `key` is not shown again. It stays until a button is pressed.

        `button` is `(what it says, what it does)`, and the user can leave it
        at that. Or it is a list of all there are to choose from, where None as
        the second takes only the line away."""
        if key in self._said:
            return
        self._said.add(key)
        if button is None:
            buttons: list[Button] = [("OK", None)]
        elif isinstance(button, tuple) and isinstance(button[0], str):
            buttons = [button, ("Not Now", None)]
        else:
            buttons = list(button)
        # one that asks for nothing was read when the next one comes
        self._waiting = [each for each in self._waiting
                         if each[2] != [("OK", None)]]
        self._waiting.append((key, text, buttons))
        self._show_news()

    def says(self, key: str) -> bool:
        """Whether such a line is waiting for its answer."""
        return any(each[0] == key for each in self._waiting)

    def say(self, key: str, text: str, buttons: Sequence[Button],
            amber: bool = False) -> None:
        """How something stands now, in the place of what was said of it
        before."""
        if amber:
            self._amber.add(key)
        for i, (each, said, had) in enumerate(self._waiting):
            if each == key:
                self._waiting[i] = (key, text, list(buttons))
                if (said, [b[0] for b in had]) != (text,
                                                   [b[0] for b in buttons]):
                    self._show_news()
                return
        self._said.discard(key)
        self.say_once(key, text, buttons)

    def unsay(self, key: str) -> None:
        """That isn't so any more, and can be news again."""
        self._said.discard(key)
        if self.says(key):
            self._answered(key)

    def chosen(self, text: str) -> None:
        """What is read from now on, for as long as it is so."""
        self.unsay("chosen")
        self.say_once("chosen", text)

    def _show_news(self) -> None:
        if self._waiting:
            key, text, buttons = self._waiting[-1]
            theme.set_qss(self.news, AMBER if key in self._amber else QUIET)
            self.news.say(escape(text), [
                (says, lambda s=slot, k=key: self._answered(k, s))
                for says, slot in buttons])
        self._show()

    def _answered(self, key: str, slot: Optional[Callable] = None) -> None:
        self._waiting = [each for each in self._waiting if each[0] != key]
        self._show_news()
        if slot is not None:
            slot()

    def clear(self) -> None:
        """The flow is going, and all that was said of it."""
        self._window.engine.missing_files.forget()
        self._window.found_files.forget()
        self._waiting, self._said = [], set()
        self._told, self._page_id = (), None
        self._show()

    def _show(self) -> None:
        there = not self._window.front_page_visible
        self.trouble.setVisible(there and bool(self._told))
        self.news.setVisible(there and bool(self._waiting))
        self.setVisible(there and bool(self._told or self._waiting))


# ------------------------------------------------------------------ in words

class _Words:
    """What the line says of a page, of the first of its troubles."""

    def __init__(self, window, page, troubles: list[Trouble]) -> None:
        self._graph, self._cache = window.graph, window.engine.cache
        self._reading = window.app_view.on
        # which tiles there are to count is one rule for here and the bar
        self._shows = window.app_view.fresh.has_result
        self._page, self._troubles = page, troubles

    def line(self) -> str:
        first, more = self._troubles[0], len(self._troubles) - 1
        behind = frozenset().union(*(t.parts for t in self._troubles))
        shown = parts(self._graph, self._page)
        # a part is old if there is anything to see on it, and else empty
        old = [i for i in behind if any(map(self._cache.has, shown[i]))]
        said = (f"{'Not refreshed' if old else 'Stopped'}: "
                f"{self.what(first)}. {self._how_many(shown, behind, old)}")
        if more:
            said += (f" There {'is' if more == 1 else 'are'} {more} more "
                     f"problem{'s' * (more > 1)} on this page.")
        return said

    def tip(self) -> str:
        """The whole of what the line cuts short."""
        first = self._troubles[0]
        path = first.about.get("path", "") if first.kind in (
            "file", "held", "folder", "unreadable") else ""
        return path or first.about.get("name", "")

    def _how_many(self, shown: list, behind: frozenset, old: list) -> str:
        report = self._page.kind == "report"
        n = len(old)
        there = len(behind | {i for i, part in enumerate(shown)
                              if any(map(self._shows, part))})
        tiles = "parts of this page" if report else "tiles"
        empty = len(behind) - n
        if not old:
            return ("There is nothing to show yet." if empty == there else
                    f"{empty} of {there} {tiles} "
                    f"{'has' if empty == 1 else 'have'} nothing to show.")
        since = self._since(node_id for i in old for node_id in shown[i])
        said = (f"The page is still from {since}" if n == there else
                f"{n} of {there} {tiles} {'is' if n == 1 else 'are'} still "
                f"from {since}")
        if empty:
            said += (f", and {empty} {'has' if empty == 1 else 'have'} "
                     f"nothing to show")
        return f"{said}."

    def _since(self, node_ids: Iterable[str]) -> str:
        read = data_read.behind(self._graph, self._cache,
                                [n for n in node_ids if self._cache.has(n)])
        return replace(read, newest_file=None).in_words() or "an earlier run"

    # ------------------------------------------------ one sentence for each

    def what(self, trouble: Trouble) -> str:
        """What is in the way, and what whoever reads this can do about it."""
        about, kind = trouble.about, trouble.kind
        name = short_name(about.get("name", ""))
        step = f"“{self._graph.nodes[trouble.node_id].label}”"
        again = "press Refresh" if self._reading else "run the flow again"
        if kind == "file":
            return self._not_there(about, name, step)
        if kind == "folder":
            return self._no_folder(about, name, step)
        if kind == "held":
            return (f"{name or 'a file'} can't be opened. If it is open in "
                    f"another program, such as Excel, close it there and "
                    f"{again}")
        if kind == "unreadable":
            return (f"{name or 'a file'} can't be read. It is empty, or not "
                    f"the kind of file it is taken for")
        if kind == "secret":
            return ("this page needs a password or setting that this PC "
                    f"doesn't have: {name}")
        if kind == "package":
            return (f"{step} needs the package {_package(trouble)}, which "
                    f"isn't installed on this PC")
        if kind in ("column", "numbers"):
            table = self._typed_in(trouble)
            if table:
                return (f"{step} needs numbers, and “{name}” in the table "
                        f"“{table}” has text in it")
            return self._not_in_the_data(kind, name, step,
                                         self.file(trouble))
        if kind == "server":
            return self._no_answer(about.get("why", ""), name, step)
        if kind == "memory":
            return ("there wasn't enough memory. Close other programs and "
                    f"{again}")
        return (f"{step} has stopped. " + (
            where(self._graph).rstrip(".")
            or "Whoever made this file can put that right"))

    @staticmethod
    def _not_there(about, name: str, step: str) -> str:
        path = about.get("path", "")
        if about.get("why") == "empty":
            folder = short_folder(split_pattern(path)[0])
            return (f"there are no files to read in {folder}" if folder
                    else f"there are no files for {step} to read")
        folder = re.sub(r"[\\/]+[^\\/]*$", "", path)
        if not name:
            return f"the file for {step} isn't there"
        return (f"{name} isn't in {short_folder(folder)}"
                if folder != path and places.says_where(path)
                else f"{name} isn't there")

    def _no_folder(self, about, name: str, step: str) -> str:
        folder, place = about.get("path", ""), self._graph.place
        before = place is not None and any(
            places._key(folder) == places._key(was)
            or places._below(was, folder) for was in place.was)
        return (f"{step} writes {name or 'a file'} into "
                f"{short_folder(folder)}"
                + (", where this flow was before" if before else "")
                + ", and that folder isn't there")

    @staticmethod
    def _not_in_the_data(kind: str, name: str, step: str, file: str) -> str:
        source = f"the data from {short_name(file)}" if file else "the data"
        if kind == "column":
            return (f"{step} needs a column called “{name}”, and {source} "
                    f"has none")
        return (f"{step} needs numbers, and “{name}” in {source} is text"
                if name else f"{step} needs numbers, and {source} has text")

    @staticmethod
    def _no_answer(why: str, name: str, step: str) -> str:
        server = f"the server {name}" if name else f"the server for {step}"
        return {"silent": f"{server} didn't answer",
                "login": f"{server} refused the sign-in",
                }.get(why, f"{server} can't be reached")

    def file(self, trouble: Trouble) -> str:
        """The file to choose another for, as the flow names it: the one it is
        about, or the only one that this step's data comes from."""
        if trouble.kind in ("file", "unreadable"):
            return trouble.about.get("name", "")
        if trouble.kind not in ("column", "numbers") \
                or self._typed_in(trouble):
            return ""
        reads = self._cache.reads
        above = {sources.called(read)
                 for node_id in self._graph.with_upstream([trouble.node_id])
                 for read in sources.files(reads.get(node_id))
                 if read["kind"] == sources.FILE}
        return above.pop() if len(above) == 1 else ""

    def _typed_in(self, trouble: Trouble) -> str:
        """The table in which the column that should have numbers is typed.
        No other file would put that right."""
        if trouble.kind != "numbers":
            return ""
        name = trouble.about.get("name", "")
        for node_id in self._graph.with_upstream([trouble.node_id]):
            node = self._graph.nodes[node_id]
            if node.type_id == TABLE_TYPE:
                sheet = parse_sheet(node.params.get("data"))
                if any(column.name == name for column in sheet.columns) \
                        and name not in (sheet.wired or ()):
                    return node.label
        return ""


def _package(trouble: Trouble) -> str:
    # {}: what is installed here is of no help, and is on the disk
    return package_for(trouble.about.get("name", ""), {})[0]


def _is_newer(made: str, ours: str) -> bool:
    made, ours = ([int(n) for n in re.findall(r"\d+", text.split("+")[0])]
                  for text in (made, ours))
    return bool(ours) and made > ours


# --------------------------------------------------------------- Copy Details

def details(window, page, troubles: list[Trouble]) -> str:
    """What whoever made the flow needs to know, with no secret in it."""
    graph, words = window.graph, _Words(window, page, troubles)
    read = data_read.behind(graph, window.engine.cache,
                            [n for shown in parts(graph, page) for n in shown])
    blocks = [
        f"Page: {page.title}",
        f"Data read on: {read.in_words() or 'nothing yet'}",
        f"flograph {running_version('(unknown version)')}, "
        f"Python {platform.python_version()}, {platform.platform()}"]
    for trouble in troubles:
        blocks.append("\n".join(["", *_one(graph, words, trouble)]))
    return secrets.hide("\n".join(blocks),
                        secrets.spelt(secrets.of_a_run(graph)))


def _one(graph, words: _Words, trouble: Trouble) -> list[str]:
    lines = [f"What is wrong: {words.what(trouble)}."]
    if trouble.about.get("path"):
        lines.append(f"File: {trouble.about['path']}")
    for step in trouble.steps:
        node = graph.nodes[step]
        lines.append(f"Step: {node.label} ({node.spec.label})")
        if node.error is None:
            continue
        lines.append(node.error.message)
        last = node.error.formatted_tb.strip().splitlines()[-_LAST_LINES:]
        if last != node.error.message.splitlines():
            lines += [f"    {line}" for line in last]
    return lines


class DetailsDialog(QDialog):
    """The details, to be read before they are copied and passed on."""

    def __init__(self, window, text: str) -> None:
        super().__init__(window)
        self.setWindowTitle("Details")
        self.resize(620, 380)
        self._window = window
        note = QLabel("This is what is copied, for whoever made this file. "
                      "It can have names and figures of yours in it, so read "
                      "it before you send it.")
        note.setWordWrap(True)
        self.text = QPlainTextEdit(text)
        self.text.setObjectName("page_details")
        self.text.setReadOnly(True)
        copy, close = QPushButton("Copy"), QPushButton("Close")
        copy.setDefault(True)
        copy.clicked.connect(self.copy)
        close.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(copy)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(note)
        layout.addWidget(self.text, 1)
        layout.addLayout(buttons)

    def copy(self) -> None:
        QGuiApplication.clipboard().setText(self.text.toPlainText())
        self._window.show_status("Details copied", 4000)
        self.accept()
