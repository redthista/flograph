"""Below a setting in Properties: that a password or key typed there will be
saved in the flow, and a button that keeps it in Secrets instead.

It only says so. Nothing is moved before somebody presses the button, and
Ctrl+Z puts back what was typed. What was written to the Secrets file stays
there, as it does with the Secrets window: see `SetEnvPathCommand`.
"""
from __future__ import annotations

from typing import Any, Callable, NamedTuple

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import (
    QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from flograph import secrets
from flograph.core import dotenv, varlinks

from .. import theme


class _Line(NamedTuple):
    words: QLabel
    button: QPushButton


class TypedSecrets(QObject):
    """The lines of one panel, which is on one step at a time."""

    def __init__(self, panel: QWidget, keep: Callable[[str], None],
                 grown: Callable[[QLabel], None]) -> None:
        """`keep(setting)` is the button, and `grown` makes room for a line
        that has more or less to say."""
        super().__init__(panel)
        self._keep, self._grown = keep, grown
        self.lines: dict[str, _Line] = {}

    def clear(self) -> None:
        self.lines = {}

    def wanted(self, node, spec, value: Any) -> bool:
        """Whether this setting needs room for a line: a password box always,
        as whoever types in it shouldn't see it made anew, and another one
        while there is something to say."""
        return (spec.type == "password"
                or bool(secrets.typed_into(node, spec, value)))

    def below(self, widget: QWidget, setting: str) -> QWidget:
        """The widget of a setting with room for a line under it."""
        words = QLabel()
        words.setObjectName(f"param_{setting}_typed")
        words.setWordWrap(True)
        words.setTextFormat(Qt.PlainText)
        theme.set_qss(words, "color: palette(mid);")
        button = QPushButton("Keep it in Secrets")
        button.setObjectName(f"param_{setting}_keep")
        button.clicked.connect(lambda: self._keep(setting))
        host = QWidget()
        column = QVBoxLayout(host)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        column.addWidget(widget)
        column.addWidget(words)
        column.addWidget(button, 0, Qt.AlignLeft)
        words.hide()
        button.hide()
        self.lines[setting] = _Line(words, button)
        return host

    def look(self, node) -> None:
        """Say of each setting what there is to say by now."""
        for setting, (words, button) in self.lines.items():
            spec = node.spec.param(setting)
            value = node.params.get(setting)
            found = secrets.typed_into(node, spec, value)
            text, can = "", False
            if found:
                names = [secrets.name_for(node, spec, value, start)
                         for start, _end in found]
                can = varlinks.substitutable(node, spec)
                text = _in_words(names, can)
                button.setText("Keep them in Secrets" if len(names) > 1
                               else "Keep it in Secrets")
                button.setToolTip(
                    "Puts it in the Secrets file on this PC and writes\n"
                    f"${{env:{names[0]}}} here in its place, or a name like "
                    "it.\nCtrl+Z puts back what you typed.")
            if text != words.text():
                words.setText(text)
                words.setVisible(bool(text))
                button.setVisible(can)
                self._grown(words)


def _in_words(names: list[str], can: bool) -> str:
    key = all(name.endswith(("KEY", "TOKEN")) for name in names)
    thing = "key" if key else "password"
    one, it = ((f"This {thing} is", "it") if len(names) == 1
               else (f"These {thing}s are", "them"))
    said = f"{one} saved with the flow. Whoever you send it to can read {it}."
    if not can:
        said += (" To keep it out, add it under Tools ▸ Secrets and write "
                 "${env:NAME} in the step that uses it.")
    return said


def keep(graph, node, setting: str, parent: QWidget) -> "str | None":
    """Put what was typed into a setting in the Secrets file, and give the
    setting's text with references in its place. None if that can't be done,
    and then somebody has been told and nothing has changed."""
    place = graph.place
    path = dotenv.resolve_path(graph.env_path,
                               place.flow if place is not None else None)
    try:
        text = secrets.to_the_file(graph, node, node.spec.param(setting), path)
    except (OSError, ValueError) as exc:
        QMessageBox.warning(
            parent, "Secrets", f"It is still in the flow. {exc}")
        return None
    dotenv.bind(graph, path)
    return text
