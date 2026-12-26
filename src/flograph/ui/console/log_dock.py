"""Log console: per-node stdout/stderr/ctx.log lines plus engine errors,
color-coded and capped. Each line also carries a severity mark, so the kind
of line does not rest on colour alone, and its node's name is a link that
selects the node (`node_requested`). Where one click would put a failed step
right, its line ends with that as a link too (`fix_requested`), or with two
where there are two ways to do so.

A step may say thousands of lines at once. They wait in one queue, together
with failures and the start and end of a run so that the order holds, and are
drawn a couple of hundred at a time, with a turn for the rest of the window in
between."""
from __future__ import annotations

import html
import time
from collections import deque
from typing import Callable, Iterable
from urllib.parse import quote, unquote

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QFontDatabase, QIcon, QTextCursor
from PySide6.QtWidgets import (
    QHBoxLayout, QPlainTextEdit, QStyle, QToolButton, QVBoxLayout, QWidget,
)

from flograph.core import Graph
from flograph.engine import ExecutionEngine, NodeError
from flograph.ui import theme
from flograph.ui.stopped import own_code

MAX_BLOCKS = 5000
AT_ONCE = 200           # lines drawn in one go, about 25 ms of work
PAUSE_MS = 20           # between one go and the next
#: A longer line is cut. Laying out one of five million characters held the
#: window for over a minute.
MAX_LINE = 2000

_STREAM_COLORS = {
    "stdout": "#d1d5db",
    "log": "#93c5fd",
    "stderr": "#fb923c",
    "lost": "#eab308",
    "error": "#ef4444",
}


#: a mark per kind of line: errors and warnings are told apart by shape as
#: well as colour (a colour-blind reader, a grey-scale print-out)
_STREAM_MARKS = {
    "stdout": "\u00a0",
    "log": "\u2022",
    "stderr": "!",
    "lost": "\u25b2",         # the triangle its light on the canvas is
    "error": "\u2715",
}

_LINK, _FIX = "node:", "fix:"

#: What a step prints is written for a terminal (see _overwritten).
_PRINTED = ("stdout", "stderr")


def _overwritten(line: str) -> str:
    """What a terminal would show of `line` in the end. A progress bar goes
    back to the start of the line and writes itself again, a hundred times
    over: only the last of them says how far it got."""
    return line.rstrip().rpartition("\r")[2] if "\r" in line else line


def _stamp() -> str:
    """The time, as every line starts with it."""
    return f'<span style="color:#4b5563">[{time.strftime("%H:%M:%S")}]</span> '


class LogConsole(QWidget):
    #: a node's name was clicked in the log -- go to that node
    node_requested = Signal(str)
    #: an offer at the end of a failed step's line was clicked: node, label
    fix_requested = Signal(str, str)

    def __init__(self, graph: Graph, engine: ExecutionEngine, parent=None) -> None:
        super().__init__(parent)
        self._graph = graph
        # as InspectorPanel.fixes_for
        self.fixes_for: Callable[[str], list[dict]] = lambda _node_id: []
        self.why_stopped: Callable[[str], str] = lambda _node_id: ""

        # What is still to be drawn, as _add takes it.
        self._waiting: deque[tuple] = deque(maxlen=MAX_BLOCKS)
        self._pause = QTimer(self)
        self._pause.setSingleShot(True)
        self._pause.setInterval(PAUSE_MS)
        self._pause.timeout.connect(self._draw)
        self._drawn = 0         # how many lines are on show
        self._gone = 0          # and how many were, or never got there

        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        # and one more, to say how many came before (_say_what_went)
        self._text.setMaximumBlockCount(MAX_BLOCKS + 1)
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        font.setPointSizeF(9.0)
        self._text.setFont(font)
        self._text.viewport().installEventFilter(self)
        self._text.viewport().setMouseTracking(True)

        # the log runs the full height; Clear is a small icon in a narrow
        # column to its right rather than a row of its own above it
        clear_btn = QToolButton()
        clear_btn.setIcon(QIcon.fromTheme(
            "edit-clear-all",
            self.style().standardIcon(QStyle.SP_LineEditClearButton)))
        clear_btn.setToolTip("Clear the log")
        clear_btn.setAutoRaise(True)
        clear_btn.clicked.connect(self._clear)
        side = QVBoxLayout()
        side.setContentsMargins(0, 0, 0, 0)
        side.addWidget(clear_btn)
        side.addStretch(1)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        layout.addWidget(self._text, 1)
        layout.addLayout(side)

        engine.node_lines.connect(self._on_lines)
        engine.node_failed.connect(self._on_failed)
        engine.run_started.connect(
            lambda: self._append_raw("run started", "#6b7280"))
        engine.run_finished.connect(
            lambda ok: self._append_raw(
                "run finished" if ok else "\u2715 run finished with errors",
                "#6b7280" if ok else _STREAM_COLORS["error"]))

    def _anchor_at(self, pos) -> str:
        return self._text.cursorForPosition(pos).charFormat().anchorHref()

    def eventFilter(self, watched, event) -> bool:
        """A click on a node's name selects that node, one on an offer takes
        it; the pointer turns to a hand over either, so that the link is
        discoverable."""
        if watched is self._text.viewport():
            kind = event.type()
            if kind == QEvent.MouseMove:
                watched.setCursor(Qt.PointingHandCursor
                                  if self._anchor_at(event.position().toPoint())
                                  else Qt.IBeamCursor)
            elif (kind == QEvent.MouseButtonRelease
                  and event.button() == Qt.LeftButton
                  and not self._text.textCursor().hasSelection()):
                href = self._anchor_at(event.position().toPoint())
                if href.startswith(_FIX):
                    offer, _, node_id = href[len(_FIX):].partition(":")
                    if node_id in self._graph.nodes:
                        self.fix_requested.emit(node_id, unquote(offer))
                elif (node_id := href[len(_LINK):]) in self._graph.nodes:
                    self.node_requested.emit(node_id)
        return super().eventFilter(watched, event)

    def _node_label(self, node_id: str) -> str:
        node = self._graph.nodes.get(node_id)
        return node.label if node is not None else node_id[:8]

    def _on_lines(self, node_id: str, lines: list[tuple[str, str]],
                  after: str = "") -> None:
        """What a step said: [(line, stream), ...]. `after` is HTML to go at
        the end of each line."""
        stamp = _stamp()
        name = (f'<a href="{_LINK}{html.escape(node_id)}" '
                f'style="color:#9ca3af; text-decoration:none">'
                f'[{html.escape(self._node_label(node_id))}]</a>')
        fronts = {
            stream: f'{stamp}<span style="color:{color}">'
                    f'{_STREAM_MARKS[stream]}</span> {name} '
            for stream, color in _STREAM_COLORS.items()}
        kept = lines[-MAX_BLOCKS:]
        self._add([(fronts[stream], _STREAM_COLORS[stream],
                    _overwritten(line) if stream in _PRINTED else line, after)
                   for line, stream in kept], len(lines) - len(kept))

    def _on_log(self, node_id: str, line: str, stream: str,
                offers: Iterable[str] = ()) -> None:
        # A link names its offer: the step may have another one by the time
        # that somebody clicks on an old line.
        links = " or ".join(
            f'<a href="{_FIX}{quote(offer, safe="")}:{html.escape(node_id)}" '
            f'style="color:#93c5fd">{html.escape(offer)}</a>'
            for offer in offers)
        self._on_lines(node_id, [(line, stream)], links and f" {links}")

    def _on_failed(self, node_id: str, error: NodeError) -> None:
        self._on_log(node_id, self.why_stopped(node_id) or error.message,
                     "error", [f["label"] for f in self.fixes_for(node_id)])
        # a stop in flograph's own words says it all: a page of Python under it
        # would push the way out of sight. The Code tab still copies it whole.
        # In the user's own code that page is where to look.
        node = self._graph.nodes.get(node_id)
        plain = (not error.message.startswith(error.exc_type)
                 and not (node and own_code(node)))
        # One that never got to run has no such page, only the message again.
        if error.formatted_tb != error.message and not plain:
            for tb_line in error.formatted_tb.splitlines():
                self._on_log(node_id, tb_line, "error")

    def _append_raw(self, text: str, color: str) -> None:
        self._add([(_stamp(), color, f"— {text} —", "")])

    # ------------------------------------------------------------- drawing

    def _add(self, lines: list[tuple[str, str, str, str]],
             left_out: int = 0) -> None:
        """Queue lines behind the ones that wait: (HTML in front, colour,
        words, HTML after). `left_out` more came before them, too many to
        keep. If nothing waits they are drawn at once."""
        left_out += max(0, len(self._waiting) + len(lines) - MAX_BLOCKS)
        if left_out:
            # What waits now fills the log by itself, and all that is on show
            # is older. The next _draw starts afresh.
            self._gone += left_out + self._drawn
            self._drawn = 0
        self._waiting.extend(       # the oldest beyond MAX_BLOCKS fall out
            (front, color, words if len(words) <= MAX_LINE else
             f"{words[:MAX_LINE]}… ({len(words):,} characters)", after)
            for front, color, words, after in lines)
        if not self._pause.isActive():
            self._draw()

    def _draw(self) -> None:
        if not self._drawn:
            self._text.clear()
            self._say_what_went()
        for _ in range(min(AT_ONCE, len(self._waiting))):
            front, color, words, after = self._waiting.popleft()
            # Text of several lines counts as one, so it is broken with the
            # one character that Qt doesn't take for the start of another.
            words = "\u2028".join(words.splitlines())
            # As it was said: pre-wrap, or a printed table loses its columns,
            # and past the theme, which would change a colour it speaks of.
            style = f"color:{color}; white-space:pre-wrap"
            self._text.appendHtml(
                theme.skin(f'{front}<span style="{style}">')
                + html.escape(words) + "</span>" + theme.skin(after))
            self._drawn += 1
        if self._drawn > MAX_BLOCKS:
            self._gone += self._drawn - MAX_BLOCKS
            self._drawn = MAX_BLOCKS
        self._say_what_went()
        if self._waiting:
            self._pause.start()

    def _say_what_went(self) -> None:
        """Once lines have gone, the first line of the log says how many. It
        is written over the one before it, or over the oldest line where that
        has been pushed out: the log has room for one more than it keeps."""
        if not self._gone:
            return
        first = QTextCursor(self._text.document())
        first.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
        first.insertHtml(theme.skin(
            f'<span style="color:#6b7280">— {self._gone:,} earlier '
            f'line{"" if self._gone == 1 else "s"} not shown: the log keeps '
            f'the last {MAX_BLOCKS:,} —</span>'))

    def _clear(self) -> None:
        self._pause.stop()
        self._waiting.clear()
        self._text.clear()
        self._drawn = self._gone = 0
