"""Save as Excel, wherever a table is on show.

One table and all the tables of a page go the same way, as `Table`s. What they
show is taken down at once, so the file is what was asked for whatever happens
to the tables meanwhile. The file is made on a thread of its own
(`core/table_book`) and put in its place once it is whole, so the window goes
on, and a save that is stopped leaves the old file as it was.

One is made at a time. While it is, every command that would start one stops
it instead: `add_save_action` sees to that for a menu.
"""
from __future__ import annotations

import importlib.util
import json
import os
from dataclasses import dataclass
from functools import partial
from typing import Any, Callable, Iterable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QMessageBox, QProgressBar, QVBoxLayout,
)
from shiboken6 import isValid

from flograph import secrets
from flograph.core import app_facts
from flograph.core.reportlinks import card_text
from flograph.core.table_book import OnShow, book

from .busy import busy
from .table_copy import (
    SAID_MS, _labels_shown, _many, _show_note, as_text, main_window, resting)

SAVE_AS_EXCEL = "Save as Excel…"
TABLES_AS_EXCEL = "Tables as Excel…"
SAVE_TIP = ("Save the table as an Excel file, the way it looks here and with "
            "its real values")
#: How long the status line says it where there is more to say than that it
#: is done.
MORE_MS = 20_000


# ------------------------------------------------------------ which tables

@dataclass
class Table:
    """A table somebody can see."""
    title: str
    #: takes down what it shows, given its title; None if that is nothing yet
    take: Callable[[str], Optional[OnShow]]
    #: the step it is the result of
    node: Any = None


def in_view(view, title: str, node=None) -> Table:
    """The table in a view, which is None where nothing was shown yet."""
    return Table(title, partial(_shown_in, view), node)


def in_result(value: Any, title: str, node=None, style: Any = None
              ) -> list[Table]:
    """The table that is a step's result, or each of a list of them, the way
    its card shows them. Nothing for any other result."""
    import pandas as pd
    if isinstance(value, (list, tuple)):
        return [Table(f"{title} {i}", partial(_styled, each, None), node)
                for i, each in enumerate((v for v in value if isinstance(
                    v, pd.DataFrame)), 1)]
    if isinstance(value, pd.Series):
        value = value.to_frame()
    return [Table(title, partial(_styled, value, style), node)] \
        if isinstance(value, pd.DataFrame) else []


def _shown_in(view, title: str) -> Optional[OnShow]:
    model = view.model() if view is not None else None
    if not hasattr(model, "on_show") or not model.columnCount():
        return None
    if hasattr(view, "table_on_show"):      # a grid knows what it filters out
        return view.table_on_show(title)
    return model.on_show(title, labels=_labels_shown(view))


def _styled(frame, style: Any, title: str) -> Optional[OnShow]:
    from flograph.core.table_format import index_shown

    from .inspector.pandas_model import styled_model
    return styled_model(frame, style).on_show(
        title, labels=index_shown(style)) if len(frame.columns) else None


# -------------------------------------------------------- where they are from

def _about(graph, cache, node) -> list[tuple]:
    """What the sheet About says of a step's table besides its name: when its
    data was read, whether it is out of date, and what was chosen on the
    slicers and controls above it."""
    from flograph.engine.data_read import behind
    lines = [("Data read", behind(graph, cache, [node.id]).in_words()),
             ("Please note", _out_of_date(graph, cache, node))]
    chosen = [f"{name}: {what}" for name, what in _chosen(graph, node.id)]
    lines += [("Chosen" if not i else "", words)
              for i, words in enumerate(chosen)]
    return [line for line in lines if line[1]]


def _out_of_date(graph, cache, node) -> str:
    from .spreadsheet.binding import has_draft
    if getattr(node.spec, "card", None) == "grid":
        if has_draft(node):
            return "It has changes that were not submitted yet."
        if graph.input_connection(node.id, "table") is None:
            return ""                   # what is typed is never out of date
    if not app_facts.behind(graph, node):
        return ""
    since = app_facts.result_from(graph, cache, node)
    return ("The step stopped at its last run, and this is what it had before."
            if app_facts.failed(node) else
            "Out of date: the flow has changed and has to run again."
            if node.dirty else
            "Out of date: a file it was made from wasn't there any more."
            ) + (f" From {app_facts.dated(since)}." if since else "")


def _chosen(graph, node_id: str) -> Iterable[tuple]:
    """(name, what it is set to) for every slicer and control that has a say in
    a step's result."""
    above = graph.upstream(node_id)
    for node in graph.nodes.values():
        setting = {"slicer": "selected", "control": "value"}.get(
            getattr(node.spec, "card", None))
        if node.id not in above or setting not in node.params:
            continue
        name = str(node.params.get("caption") or node.label)
        value, param = node.params[setting], node.spec.param(setting)
        if param is not None and param.type in ("file_open", "folder_open"):
            value = os.path.basename(str(value).rstrip("/\\"))
        words = _in_words(value)
        if words and secrets.is_secret_name(name):
            words = "(not shown)"
        yield name, secrets.hide(words) or (
            "everything" if setting == "selected" else "nothing")


def _in_words(value: Any) -> str:
    """What a control holds, which for more than one thing is JSON."""
    if isinstance(value, str):
        try:
            held = json.loads(value)
        except ValueError:
            return value.strip()
        if not isinstance(held, (list, dict)):
            return value.strip()
        value = held
    if isinstance(value, dict):
        return "; ".join(f"{k}: {_in_words(v)}" for k, v in value.items())
    if isinstance(value, list):
        return ", ".join(" › ".join(map(str, v)) if isinstance(v, list)
                         else str(v) for v in value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return "" if value is None else str(value)


# --------------------------------------------------------------- saving them

class SaveJob:
    """A workbook on its way into a file."""

    #: the one that is being made
    now: "Optional[SaveJob]" = None

    def __init__(self, window, tables: list, name: str, path: str,
                 about: list, left_out: list, view=None) -> None:
        from .report.layout_job import LayoutJob
        self.window, self.view = window, view
        self.tables, self.path, self.about = tables, path, about
        self.left_out = left_out
        self.what = f"“{name}”" if len(tables) == 1 \
            else f"{len(tables)} tables of “{name}”"
        self.file = os.path.basename(path)
        self.note = f"Saving {self.file}…"
        self.stopped = self.failed = False
        #: whether `may_close` is asking about it
        self.asked = False
        SaveJob.now = self
        LayoutJob(0, None, self._work, self._done, lays_out=True).start()

    def _work(self, _):
        from flograph.engine.report_export import put_in_place
        from flograph.engine.worker import _load_excel_library
        _load_excel_library("openpyxl")
        made = book(self.tables, self.about, resting(self._is_stopped))
        if made is None:
            return None

        def check() -> None:
            if self.stopped:
                raise _Stopped
        try:
            said = put_in_place(self.path, made.content, stopped=check)
        except _Stopped:
            return None
        return made, said

    def _is_stopped(self) -> bool:
        return self.stopped

    def stop(self) -> None:
        self.stopped = True

    def _done(self, job) -> None:
        result, error = job.result, job.error
        job.release()
        self.failed = error is not None
        SaveJob.now = None
        if self.view is not None and isValid(self.view):
            _show_note(self.view)
        if not isValid(self.window):
            return
        if error is not None:
            self.window.show_status("")
            QMessageBox.warning(self.window, "Not saved", _why(error))
        elif result is None:
            self.window.show_status(f"Stopped: {self.what} was not saved.",
                                    SAID_MS)
        else:
            self._say(*result)

    def _say(self, made, written: str) -> None:
        more = [*made.said, *self.left_out, written and f"{written}."]
        words = " ".join(filter(None, more))
        self.window.show_status(
            f"Saved {self.what} to {self.file}: {_many(made.rows, 'row')} and "
            f"{_many(made.columns, 'column')}. {words}".rstrip(),
            MORE_MS if words else SAID_MS)


class _Stopped(Exception):
    """Stop was pressed while the file was being written."""


# ------------------------------------------------- flograph closes meanwhile

def may_close(window) -> bool:
    """Whether flograph can go. A file that somebody asked for is not left
    out unless they say so. False too if it could not be saved, which they
    have just been told: they may want it somewhere else."""
    job = SaveJob.now
    if job is None:
        return True
    if job.asked:               # closed once more, with the question still up
        return False
    job.asked, dialog = True, _Leaving(window, job)
    try:
        dialog.exec()
    finally:
        job.asked = False
        dialog.deleteLater()
    return job.stopped or not job.failed


class _Leaving(QDialog):
    """The question, and then the wait. It goes by itself when the save is
    over, whether anybody has answered or not."""

    def __init__(self, window, job: SaveJob) -> None:
        super().__init__(window)
        self.setWindowTitle("Close flograph")
        self._job = job
        self._words = QLabel(f"{job.file} is still being saved.")
        self._words.setTextFormat(Qt.PlainText)
        self._bar = QProgressBar()
        self._bar.setRange(0, 0)
        self._bar.hide()
        buttons = QDialogButtonBox()
        self.wait = buttons.addButton("Wait for It",
                                      QDialogButtonBox.AcceptRole)
        self.stop = buttons.addButton("Stop Saving",
                                      QDialogButtonBox.DestructiveRole)
        self.wait.setDefault(True)
        self.wait.clicked.connect(self.reject)
        self.stop.clicked.connect(self._stop)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        for widget in (self._words, self._bar, buttons):
            layout.addWidget(widget)
        look = QTimer(self, interval=50)
        look.timeout.connect(self._look)
        look.start()

    def reject(self) -> None:
        """Wait for It. Esc and the cross are the same: nothing is lost by
        it."""
        if not self._job.stopped:
            self._now(f"flograph closes as soon as {self._job.file} is saved.")
            self.stop.setAutoDefault(False)     # Enter was for the other one

    def _stop(self) -> None:
        self._job.stop()
        self.stop.hide()
        self._now("Stopping…")

    def _now(self, words: str) -> None:
        self._words.setText(words)
        self.setFocus()
        self.wait.hide()
        self._bar.show()

    def _look(self) -> None:
        if SaveJob.now is not self._job:
            self.accept()


def _why(error: BaseException) -> str:
    from flograph.engine.errors import file_words
    if isinstance(error, OSError):
        return file_words(error)
    if isinstance(error, MemoryError):
        return ("There is not enough memory for so big a workbook. Show fewer "
                "rows or columns, or have the flow write the table with "
                "Write Parquet or Write CSV.")
    return str(error) or type(error).__name__


def save(window, name: str, tables: list[Table], page: str = "",
         also: Iterable[tuple] = (), view=None) -> Optional[SaveJob]:
    """Ask where to, and save these tables as one workbook. `page` is what they
    are on, `also` more lines for the sheet About, and `view` the table that
    shows a note meanwhile."""
    if SaveJob.now is not None:
        window.show_status(f"{SaveJob.now.file} is still being saved: save "
                           "this one after it.", SAID_MS)
        return None
    if not _can_write_excel(window):
        return None
    with busy(window):
        shown, empty = _taken(window, tables)
    if not shown:
        window.show_status("Nothing saved: there is no table here yet. Run "
                           "the flow first.", SAID_MS)
        return None
    path = window._save_path_for(name, ".xlsx", "Save as Excel",
                                 "Excel workbooks (*.xlsx)")
    if path is None:
        return None
    project = getattr(window, "_project_path", None)
    job = SaveJob(window, shown, name, path, [
        (label, value) for label, value in (
            ("Page", page), ("From", project and os.path.basename(project)),
            *also) if value is not None and value != ""],
        [f"“{title}” has nothing to show yet and is left out."
         for title in empty], view)
    window.show_status(f"Saving {job.what} to {job.file}…")
    if view is not None:
        _show_note(view)
    return job


def _taken(window, tables: list[Table]) -> tuple:
    """(what they show, the titles of those that show nothing yet)."""
    shown, empty = [], []
    for table in tables:
        on = table.take(table.title)
        if on is None:
            empty.append(table.title)
            continue
        if table.node is not None:
            on.about += _about(window.graph, window.engine.cache, table.node)
        shown.append(on)
    return shown, empty


def _can_write_excel(window) -> bool:
    if importlib.util.find_spec("openpyxl") is not None:
        return True
    if QMessageBox.question(
            window, "Save as Excel",
            "Excel files are written with openpyxl, a Python package that is "
            "not installed.\n\nOpen Manage Packages to install it?",
            QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes:
        window.show_packages_for(["openpyxl"])
    return False


def save_table(view, title: str = "", node=None) -> None:
    """Save the table in this view. Without a `title` whoever it is on show in
    is asked (`whose_table`, on one of the widgets it is in)."""
    window = main_window(view)
    if window is None:
        return
    page = ""
    if not title:
        title, node, page = _whose(view)
    save(window, title, [in_view(view, title, node)], page, view=view)


def _whose(view) -> tuple:
    """(what the table is called, the step it is the result of, its page)."""
    host = view.parentWidget()
    while host is not None and not hasattr(host, "whose_table"):
        host = host.parentWidget()
    return host.whose_table() if host is not None else ("Table", None, "")


def add_for_card(menu, window, item) -> None:
    """What a card on the canvas has to take along, into its step's menu."""
    node, value = item.node, item.shown_value()
    report = card_text(node)
    if report is not None:
        from .dashboard.page_export import report_tables
        tables = report_tables(window.graph, window.engine.cache, report, node)
    else:
        tables = [Table(node.label, item.table_on_show, node)] \
            if item.offers_table() else []
    if tables:
        add_save_action(
            menu, lambda: save(window, node.label, tables),
            SAVE_AS_EXCEL if report is None else TABLES_AS_EXCEL)
    if value is not None:
        copy = menu.addAction("Copy Value")
        copy.setToolTip("Put the value on the clipboard, in full")
        copy.triggered.connect(lambda: copy_value(value))


def copy_value(value: Any) -> None:
    QGuiApplication.clipboard().setText(as_text(value))


def being_saved(view) -> Optional[SaveJob]:
    """The save of this table that is still going on."""
    job = SaveJob.now
    return job if job is not None and job.view is view else None


def save_command(start: Callable[[], Any], text: str = SAVE_AS_EXCEL
                 ) -> tuple:
    """(name, tooltip, what it does) of the command for a menu: Save as Excel,
    or Stop while a file is being made."""
    job = SaveJob.now
    if job is None:
        return text, SAVE_TIP, start
    return (f"Stop Saving {job.file}",
            "Leave the file as it was before the save", job.stop)


def add_save_action(menu, start: Callable[[], Any],
                    text: str = SAVE_AS_EXCEL):
    """That command, in a menu whose commands do what they do by themselves."""
    name, tip, does = save_command(start, text)
    action = menu.addAction(name)
    action.setToolTip(tip)
    action.triggered.connect(lambda: does())
    return action
