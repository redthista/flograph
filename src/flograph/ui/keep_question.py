"""The question whether to keep what a reader did, before the flow goes, and
the words for each thing that was put in: "Region: North (was All)".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import groupby
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Optional

from PySide6.QtCore import QLocale, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
    QScrollArea, QVBoxLayout, QWidget)

from flograph.core import controls
from flograph.core.input_panel import parse_fields, parse_values
from flograph.core.managed_folder import FILES_PARAM, METADATA_PARAM

from .spreadsheet import binding

if TYPE_CHECKING:
    from flograph.core import Graph, NodeInstance

#: (step, setting)
Setting = tuple[str, str]

#: What a longer value is cut to, and how much of the list is seen at once.
_LONG, _WIDTH, _WIDEST, _HEIGHT = 40, 460, 720, 240


@dataclass(frozen=True)
class Entry:
    """One thing that was put in."""

    text: str
    #: what to put back if it isn't to be kept
    settings: tuple[Setting, ...]


# ------------------------------------------------------------- in words

def entries(graph: "Graph", in_file: Mapping[Setting, Any],
            changed: Iterable[Setting]) -> list[Entry]:
    """`changed`, a line for each step. `in_file`: what each of them was. The
    controls that choose from a list come first: the others go by them."""
    found: dict[Any, tuple[str, list[str], list[Setting]]] = {}
    for step, settings in groupby(sorted(
            changed, key=lambda each: _place(graph, each)), lambda e: e[0]):
        node = graph.nodes[step]
        # what isn't submitted has a tick of its own
        was = {name: in_file[step, name] for _step, name in settings
               if name != "draft" or not node.params.get("draft")}
        if not was:
            continue
        name, before = next(iter(was.items()))
        # one file for several steps was chosen once, and is one line
        key = ((before, node.params.get(name))
               if _names_a_file(node, name) else step)
        _said_so, names, together = found.setdefault(
            key, (_said(node, was), [], []))
        names.append(_name(node))
        together += [(step, name) for name in was]
    return [Entry(f"{', '.join(names)}: {said}", tuple(together))
            for said, names, together in found.values()]


def _names_a_file(node: "NodeInstance", name: str) -> bool:
    param = node.spec.param(name)
    return param is not None and param.type in ("file_open", "folder_open")


def _place(graph: "Graph", setting: Setting) -> tuple:
    node = graph.nodes[setting[0]]
    lists = node.spec.control in ("choice", "list", "multi")
    return not lists, node.pos[1], node.pos[0], setting


def _name(node: "NodeInstance") -> str:
    """What it is called on the page."""
    return str(node.params.get("caption") or "").strip() or node.label


def _said(node: "NodeInstance", was: dict[str, Any]) -> str:
    """What was done to a step, `was` being what its settings were before."""
    card, now = node.spec.card, node.params
    if set(was) == {"draft"}:
        return "what was typed there before, and not submitted, is gone"
    if card == "grid":
        return _cells(node, was["data"])
    if card == "form":
        return _fields(was["value"], now.get("value"))
    if FILES_PARAM in was:
        return _files(was[FILES_PARAM], now.get(FILES_PARAM))
    name = next(name for name in was if name != "draft")
    if _names_a_file(node, name) or name == "filename":
        return _now_and_before(*_file_names(now.get(name), was[name]))
    if card != "control":
        return "changed"
    if node.spec.control == "panel":
        return _panel(node, was[name], now.get(name))
    return _now_and_before(_shown(node, now.get(name)),
                           _shown(node, was[name]))


def _now_and_before(now: str, before: str) -> str:
    if not now:
        return "changed"
    return f"{now} (was {before})" if before else now


def _shown(node: "NodeInstance", value: Any) -> str:
    """A control's value as its card has it, "" where a few words can't say
    it or it is not for others to see."""
    params, shape = node.params, node.spec.control
    if params.get("mask"):
        return ""
    if shape in ("slider", "number"):
        return _number(params, value)
    if shape == "range":
        low, high = controls.range_values(value, None, None)
        return "" if low is None else (
            f"{_number(params, low)} to {_number(params, high)}")
    if shape in ("list", "multi"):
        everything = params.get("none_means", "all") == "all"
        return _short(", ".join(controls.selected_values(value))
                      or ("All" if everything else "none"))
    if shape == "choice" and not value:
        return "All" if params.get("all_option") else ""
    if shape == "date_range":
        dates = controls._range_pair(str(value or ""))
        return " to ".join(dates) if dates else str(value or "")
    return _plain(value)


def _number(params: Mapping[str, Any], value: Any) -> str:
    number = controls.as_number(value, None)
    if number is None:
        return ""
    locale = QLocale()
    if not params.get("thousands"):
        locale.setNumberOptions(QLocale.OmitGroupSeparator)
    places = params.get("decimals")
    if places is None:
        places = 0 if number.is_integer() else 2
    return (f"{params.get('prefix') or ''}"
            f"{locale.toString(number, 'f', int(places))}"
            f"{params.get('suffix') or ''}")


def _plain(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, list):
        return _short(", ".join(map(str, value)))
    return "" if value is None else _short(str(value))


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _LONG else f"{text[:_LONG - 1].rstrip()}…"


def _panel(node: "NodeInstance", before: Any, now: Any) -> str:
    """Of an Input Panel: the field, if it is only one."""
    before, now = parse_values(before), parse_values(now)
    fields = {each["name"]: each["label"] for each
              in parse_fields(node.params.get("fields"))[0]}
    changed = [name for name in fields if now.get(name) != before.get(name)]
    if len(changed) != 1:
        return f"{len(changed)} fields" if changed else "changed"
    name = changed[0]
    return f"{fields[name]}, " + _now_and_before(
        _plain(now.get(name)), _plain(before.get(name)))


def _fields(before: Any, now: Any) -> str:
    """Of a form. Not what is in them: there may be a password."""
    before, now = parse_values(before), parse_values(now)
    return _count(sum(now.get(name) != before.get(name)
                      for name in {*before, *now}), "field")


def _cells(node: "NodeInstance", before: Any) -> str:
    changed = binding.pending_changes(SimpleNamespace(params={
        "data": before, "draft": node.params.get("data"),
        "known_by": node.params.get("known_by")}))
    return _count(changed, "cell") if changed else "the table was changed"


def _files(before: Any, now: Any) -> str:
    before, now = before or {}, now or {}
    changed = [name for name in {**before, **now}
               if before.get(name) != now.get(name)]
    if len(changed) != 1:
        return _count(len(changed), "file") if changed else "changed"
    name = changed[0]
    return f"{_short(name)} " + ("added" if name not in before else
                                 "removed" if name not in now else "replaced")


def _file_names(now: Any, before: Any) -> list[str]:
    """Of two paths, the names, with the folder if they are the same."""
    parts = [re.split(r"[\\/]", str(path or "").rstrip("\\/"))
             for path in (now, before)]
    several = parts[0][-1:] == parts[1][-1:]
    return [_short("/".join(each[-2:] if several else each[-1:]))
            for each in parts]


def _count(number: int, what: str) -> str:
    return f"{number:,} {what}{'' if number == 1 else 's'}"


# ---------------------------------------------------------- the question

@dataclass
class Offer:
    """What there is to keep."""

    file: str
    #: what is to be said of the figures now, "" for nothing
    news: Callable[[], str]
    #: {step: its name} of those with something typed and not submitted
    typed: dict[str, str] = field(default_factory=dict)
    entries: list[Entry] = field(default_factory=list)
    #: something else isn't saved, see keeping.PageStack.others
    others: bool = False
    #: other people may open the file
    shared: bool = False


@dataclass
class Answer:
    save: bool
    #: the steps to submit first
    submit: list[str] = field(default_factory=list)
    #: what to put back as the file has it
    back: list[Setting] = field(default_factory=list)


class KeepDialog(QDialog):

    def __init__(self, window, offer: Offer) -> None:
        super().__init__(window)
        self._offer = offer
        self.answer: Optional[Answer] = None        # Cancel
        title = (f"Keep the new figures in {offer.file}?" if offer.file
                 else "Keep the new figures?")
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        heading = _label(title)
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        layout.addWidget(heading)

        self.news = _label("")
        layout.addWidget(self.news)
        self.submit = {step: self._add_typed(layout, name)
                       for step, name in offer.typed.items()}
        if offer.others:
            layout.addWidget(_label(
                "The flow has other changes that are not saved yet."))
        self.keep = [_tick(entry.text) for entry in offer.entries]
        if self.keep:
            layout.addWidget(self._list(self.keep))
            layout.addWidget(_label("What you untick goes back to what it "
                                    "was in the file."))
        if offer.shared:
            layout.addWidget(_label("Others who open this file will see "
                                    "them."))
        for tick in self.submit.values():
            tick.toggled.connect(self._go_together)
        self._go_together()

        buttons = QDialogButtonBox()
        save = buttons.addButton("Save", QDialogButtonBox.AcceptRole)
        self.dont = buttons.addButton("Don't Save",
                                      QDialogButtonBox.DestructiveRole)
        buttons.addButton(QDialogButtonBox.Cancel)
        save.setDefault(True)
        buttons.accepted.connect(self._save)
        self.dont.clicked.connect(self._dont_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.say_news()
        save.setFocus()

    def _add_typed(self, layout: QVBoxLayout, name: str) -> QCheckBox:
        row = QHBoxLayout()
        row.addWidget(_label(f"What you typed in {name} is not submitted "
                             f"yet."), 1)
        tick = _tick("Submit It")
        row.addWidget(tick)
        layout.addLayout(row)
        return tick

    def _list(self, ticks: list[QCheckBox]) -> QWidget:
        inside = QWidget()
        rows = QVBoxLayout(inside)
        rows.setContentsMargins(0, 0, 0, 0)
        for tick in ticks:
            rows.addWidget(tick)
        area = QScrollArea()
        area.setFrameShape(QFrame.NoFrame)
        area.setWidgetResizable(True)
        area.setWidget(inside)
        bar = area.verticalScrollBar().sizeHint().width()
        wanted = inside.sizeHint()
        area.setMinimumWidth(min(wanted.width() + bar, _WIDEST))
        too_wide = wanted.width() + bar > _WIDEST
        area.setFixedHeight(min(wanted.height() + bar * too_wide, _HEIGHT))
        return area

    def _go_together(self, _on: bool = True) -> None:
        """What is submitted last has in it what was submitted there before."""
        for entry, keep in zip(self._offer.entries, self.keep):
            fixed = any(step in self.submit and self.submit[step].isChecked()
                        for step, _name in entry.settings)
            keep.setEnabled(not fixed)
            keep.setChecked(keep.isChecked() or fixed)

    def say_news(self) -> None:
        said = self._offer.news()
        self.news.setText(said)
        self.news.setVisible(bool(said))

    def _save(self) -> None:
        submit = [step for step, tick in self.submit.items()
                  if tick.isChecked()]
        self.answer = Answer(True, submit, [
            *((step, "draft") for step in self.submit if step not in submit),
            *(setting for entry, keep in zip(self._offer.entries, self.keep)
              if not keep.isChecked() for setting in entry.settings)])
        self.accept()

    def _dont_save(self) -> None:
        self.answer = Answer(False)
        self.accept()


def _label(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setMinimumWidth(_WIDTH if len(text) > _LONG else 0)
    return label


def _tick(text: str) -> QCheckBox:
    tick = QCheckBox(text.replace("&", "&&"))
    tick.setChecked(True)
    return tick


def ask(window, offer: Offer, changed) -> Optional[Answer]:
    """`changed` is the signal that there is other news. None for Cancel."""
    dialog = KeepDialog(window, offer)
    changed.connect(dialog.say_news)
    try:
        dialog.exec()
        return dialog.answer
    finally:
        changed.disconnect(dialog.say_news)
        dialog.deleteLater()
