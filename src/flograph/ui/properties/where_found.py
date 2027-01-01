"""Below a path in Properties: where its file is on this PC, if it isn't read
from where the path says, or if another could be meant (`flograph.places`). And
of one that is written, if it still goes where the flow was before.
"""
from __future__ import annotations

import re
from html import escape
from typing import Callable, Optional

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from flograph import places
from flograph.core import varlinks
from flograph.engine import page_run

from .. import theme
from ..aside import Aside


class WhereFound(QObject):
    """The lines of one panel, which is on one step at a time."""

    def __init__(self, panel: QWidget, use: Callable[[str, str, str], None],
                 grown: Callable[[QLabel], None]) -> None:
        """`use(setting, path, another)` puts another file in its place, and
        `grown` makes room for a line that has more or less to say."""
        super().__init__(panel)
        self._use, self._grown = use, grown
        self.lines: dict[str, QLabel] = {}
        #: {setting: the paths in it that could be another, and that one}
        self._others: dict[str, list[tuple[str, str]]] = {}
        #: {path: the labels of the steps that write that file}
        self._writers: dict[str, list[str]] = {}
        #: the settings whose file goes where the flow was before
        self._left: list[str] = []
        self._looking = Aside(_look, self._show, self)

    def clear(self) -> None:
        self._looking.forget()
        self.lines, self._others = {}, {}

    def below(self, widget: QWidget, setting: str) -> QWidget:
        """The widget of a setting with room for a line under it."""
        line = QLabel()
        line.setObjectName(f"param_{setting}_where")
        line.setWordWrap(True)
        line.setTextFormat(Qt.RichText)
        theme.set_qss(line, "color: palette(mid);")
        line.linkActivated.connect(
            lambda link: self._use(setting, *self._others[setting][int(link)]))
        line.hide()
        self.lines[setting] = line
        host = QWidget()
        column = QVBoxLayout(host)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        column.addWidget(widget)
        column.addWidget(line)
        return host

    def ask(self, graph, node, place: Optional[places.Place]) -> None:
        """What there is to say of the paths of this step."""
        if not self.lines:
            return
        self._left = [
            setting for setting, path
            in places.written_by(node, node.params).items()
            if place is not None and any(places._below(folder, path)
                                         for folder in place.was)]
        # one with a variable in it leads somewhere when the step runs
        named = [(setting, path) for setting, path in places.names(node)
                 if setting in self.lines and varlinks.MARKER not in path]
        if place is None or not named:
            self._looking.forget()
            self._show({})
        else:
            self._writers = {path: [
                graph.nodes[step].label
                for step in page_run.written_by_the_flow(graph, path)]
                for _setting, path in named}
            self._looking.ask(named, place)

    def _show(self, found: "dict[str, list[tuple[str, places.Found]]]") -> None:
        for setting, line in self.lines.items():
            words, self._others[setting] = [], []
            if setting in self._left:
                words.append(_LEFT)
            for path, each in found.get(setting, ()):
                said = _to_wrap(places.in_words(each))
                another = each.other or (
                    each.offered[0] if len(each.offered) == 1 else "")
                if another and self._writers.get(path):
                    # This step alone would no longer hear of what is written.
                    # The line over the page changes them together.
                    said += escape(f" {_who_writes(self._writers[path])} the "
                                   "file that is named here.")
                elif another:
                    said += (f' <a href="{len(self._others[setting])}">'
                             "Use that one</a>")
                    self._others[setting].append((path, another))
                words.append(said)
            text = "<br>".join(words)
            if text != line.text():
                line.setText(text)
                line.setVisible(bool(text))
                self._grown(line)


_LEFT = "This is in the folder where the flow was before, not where it is now."


def _who_writes(labels: list[str]) -> str:
    return (f"“{labels[0]}” writes" if len(labels) == 1
            else f"{len(labels)} steps of this flow write")


def _look(named: "list[tuple[str, str]]", place: places.Place
          ) -> "dict[str, list[tuple[str, places.Found]]]":
    found: dict = {}
    for setting, path in named:
        each = places.here(path, place)
        if each.speaks:
            found.setdefault(setting, []).append((path, each))
    return found


def _to_wrap(words: str) -> str:
    """As HTML, in which a long path may go on in the next line."""
    return re.sub(r"([\\/])", "\\1\N{ZERO WIDTH SPACE}", escape(words))
