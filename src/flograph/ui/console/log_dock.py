"""Log console: per-node stdout/stderr/ctx.log lines plus engine errors,
color-coded and capped. Each line also carries a severity mark, so the kind
of line does not rest on colour alone, and its node's name is a link that
selects the node (`node_requested`). Where one click would put a failed step
right, its line ends with that as a link too (`fix_requested`), or with two
where there are two ways to do so."""
from __future__ import annotations

import html
import time
from typing import Callable, Iterable
from urllib.parse import quote, unquote

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QFontDatabase, QIcon
from PySide6.QtWidgets import (
    QHBoxLayout, QPlainTextEdit, QStyle, QToolButton, QVBoxLayout, QWidget,
)

from flograph.core import Graph
from flograph.engine import ExecutionEngine, NodeError
from flograph.ui import theme

MAX_BLOCKS = 5000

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

        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        self._text.setMaximumBlockCount(MAX_BLOCKS)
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
        clear_btn.clicked.connect(self._text.clear)
        side = QVBoxLayout()
        side.setContentsMargins(0, 0, 0, 0)
        side.addWidget(clear_btn)
        side.addStretch(1)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        layout.addWidget(self._text, 1)
        layout.addLayout(side)

        engine.node_log.connect(self._on_log)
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

    def _on_log(self, node_id: str, line: str, stream: str,
                offers: Iterable[str] = ()) -> None:
        color = _STREAM_COLORS.get(stream, "#d1d5db")
        mark = _STREAM_MARKS.get(stream, "\u00a0")
        stamp = time.strftime("%H:%M:%S")
        label = html.escape(self._node_label(node_id))
        # A link names its offer: the step may have another one by the time
        # that somebody clicks on an old line.
        links = " or ".join(
            f'<a href="{_FIX}{quote(offer, safe="")}:{html.escape(node_id)}" '
            f'style="color:#93c5fd">{html.escape(offer)}</a>'
            for offer in offers)
        self._text.appendHtml(theme.skin(
            f'<span style="color:#4b5563">[{stamp}]</span> '
            f'<span style="color:{color}">{mark}</span> '
            f'<a href="{_LINK}{html.escape(node_id)}" '
            f'style="color:#9ca3af; text-decoration:none">[{label}]</a> '
            f'<span style="color:{color}">{html.escape(line)}</span>'
            + (links and f" {links}")))

    def _on_failed(self, node_id: str, error: NodeError) -> None:
        self._on_log(node_id, self.why_stopped(node_id) or error.message,
                     "error", [f["label"] for f in self.fixes_for(node_id)])
        # a stop in flograph's own words says it all: a page of Python under it
        # would push the way out of sight. The Code tab still copies it whole.
        plain = not error.message.startswith(error.exc_type)
        if error.formatted_tb and not plain:
            for tb_line in error.formatted_tb.splitlines():
                self._on_log(node_id, tb_line, "error")

    def _append_raw(self, text: str, color: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self._text.appendHtml(theme.skin(
            f'<span style="color:#4b5563">[{stamp}]</span> '
            f'<span style="color:{color}">— {html.escape(text)} —</span>'))
