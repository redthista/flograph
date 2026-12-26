"""Tools > What Changed: which results of the open flow an update changes,
from what to what (flograph issue #156).

The check itself is `flograph check`, in a process of its own: a step can take
all the memory there is, or never end, and neither may happen to the window.
`Child` is that process, `WhatChanged` knows when to start it and what to say
when it is done, and `WhatChangedDialog` shows what it found.

After an update a check starts by itself when a flow is opened, for small
steps only. If something changes, or may and could not be checked, a notice in
the corner says so, once for each file and flograph. If nothing does, the
results count as current again, and a line at the bottom is all there is of it.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from PySide6.QtCore import (
    QObject, QPoint, QProcess, QRect, QSize, QStorageInfo, Qt, QTimer, Signal,
)
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QHeaderView, QLabel, QProgressBar,
    QPushButton, QTreeWidget, QTreeWidgetItem, QTreeWidgetItemIterator,
    QVBoxLayout,
)

import flograph
from flograph.check_cli import (
    _many, _names, also, as_text, in_short, kept_old, left_open, this_one)
from flograph.core.corrections import number, since
from flograph.core.serialization import FLOGRAPH_VERSION
from flograph.core.svgplot import shorten
from flograph.core.usage import all_uses
from flograph.engine.cache_persistence import can_be_compared
from flograph.engine.check import SAVED_OVER, TOO_LATE, Finding, Report
from flograph.engine.check_steps import OWN_CODE
from flograph.processes import end_process_tree

from . import theme, update_check
from .settings_dialog import wrapped_tooltip
from .stats_window import _BODY, _DIM
from .table_copy import copy_on_ctrl_c

#: Settings ▸ General: whether a check starts by itself after an update.
SETTING = "updates/check_results"
#: Which files the notice has been shown for, and by which flograph.
TOLD = "updates/told_of_changes"
TOLD_MOST = 100
#: How long after opening a check starts by itself: the window has been drawn
#: by then, and the cards have what they show.
START_MS = 1000
#: How often the window is filled again while a check is going on.
REFILL_MS = 400
#: What the line at the bottom says until it is over, after "Opened ...".
CHECKING = "checking what changes"
#: Said over an earlier list: the file has been saved since.
NO_MORE = "Nothing in the file changes with the update any more."


# ------------------------------------------------------------------ the check

#: Starts this flograph, whose folder comes first, and not another one that
#: Python may have installed. The folder is taken off the path again: it can be
#: site-packages, and what lies there must not come before Python's own modules.
#: Those that flograph itself begins with are there before it.
_RUN = ("import os, sys, typing; sys.path.insert(0, sys.argv.pop(1)); "
        "import flograph; del sys.path[0]; from flograph.cli import main; "
        "sys.exit(main())")


class Child(QObject):
    """`flograph check --events` on one file, and what it prints."""

    event = Signal(dict)
    #: it is over, whether it got to the end or not
    ended = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rest = b""
        process = self._process = QProcess(self)
        process.setStandardErrorFile(QProcess.nullDevice())
        process.readyReadStandardOutput.connect(self._read)
        process.finished.connect(self._over)
        process.errorOccurred.connect(self._over)

    def start(self, path: str, options: Iterable[str]) -> None:
        # -P: a json.py lying in the folder flograph was started in is not to
        # run. Its input stays open. When that closes, because this window is
        # gone, however it went, the child ends as well.
        self._process.start(sys.executable, [
            "-P", "-c", _RUN, str(Path(flograph.__file__).resolve().parent.parent),
            "check", "--events", *options, path])

    def _read(self) -> None:
        *lines, self._rest = (
            self._rest + bytes(self._process.readAllStandardOutput())
        ).split(b"\n")
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            self.event.emit(event)

    def _over(self, *_args) -> None:
        if self._process.state() == QProcess.NotRunning:
            self._read()
            self.ended.emit()

    def end(self, wait: bool = False) -> None:
        """End it now, and hear no more of it. `wait` until it is gone, when
        the application is about to be."""
        self.blockSignals(True)
        process = self._process
        if process.state() == QProcess.NotRunning:
            self.deleteLater()
            return
        process.finished.connect(self.deleteLater)
        process.closeWriteChannel()
        end_process_tree(process.processId())
        if wait:
            process.waitForFinished(2000)


class WhatChanged(QObject):
    """The check of the flow that is open in `window`."""

    changed = Signal()

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        self._child: Optional[Child] = None
        self._dialog: Optional[WhatChangedDialog] = None
        self._file = ("", 0)
        #: what was found, by the check that is going on or the last one
        self.report: Optional[Report] = None
        self.quick = self.own_code = False
        #: where `report` is an earlier list, what the last check said, and
        #: whether that is all there is to say now: nothing changes any more
        self.said, self.over = "", False
        #: the last list with changes in it, when that was, and whether own
        #: code was run for it
        self._earlier: Optional[tuple[Report, str, bool]] = None
        #: what came out the same (Report.same), and waits for a run to be over
        self._same: dict[str, Finding] = {}
        #: what there is to tell in the notice, which waits until somebody is
        #: at the window
        self._news: Optional[Report] = None
        self._notice: Optional[update_check.NoticeToast] = None
        #: something else about the file is being said at the bottom
        self._quiet = False
        #: the file that was opened, when it was written, and the corrected
        #: steps that gave results in it, as in Report.updated
        self._opened: tuple[str, int, list[dict]] = ("", 0, [])
        #: how many results there are to look at
        self.steps = 0
        self.when = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._start_quick)
        window.engine.run_started.connect(self._overtaken)
        window.engine.run_finished.connect(self._after_run)
        QApplication.instance().focusWindowChanged.connect(self._show_notice)

    @property
    def running(self) -> bool:
        return self._child is not None

    def wanted(self, path) -> bool:
        """Whether to check the project at `path` by ourselves, now that its
        results are back."""
        cache = self._window.engine.cache
        return bool(
            any(map(can_be_compared, cache.before.values()))
            and self._window.settings.value(SETTING, True, type=bool)
            and not any(number(cache.get(n).made.get("flograph"))
                        > number(FLOGRAPH_VERSION) for n in cache.before)
            and not _far_away(path))

    def opened(self, path, quiet: bool = False) -> None:
        self._quiet = quiet
        if self.wanted(path):
            self._opened = (os.path.abspath(path), _written_at(path),
                            _corrected(self._window))
            self._timer.start(START_MS)

    def _start_quick(self) -> None:
        # the cards first, and a Save As, whose file is not there before
        if self._window._warm_watch_active or (
                self._window._cache_save_signals is not None and
                os.path.abspath(self._window._project_path)
                != self._opened[0]):
            self._timer.start(START_MS)
        elif self._window.isVisible():
            self.start(quick=True)

    def start(self, quick: bool = False, own_code: bool = False) -> None:
        """Check the open project as it was last saved."""
        path = self._window._project_path
        if not path:
            return
        self._timer.stop()
        self._end_child()
        path = os.path.abspath(path)
        if self.report is not None and (
                _changes(self.report) or left_open(self.report) and (
                    _came_late(self.report)
                    or self._file[1] != _written_at(self._file[0]))):
            self._earlier = self.report, self.when, self.own_code
        self.report, self.steps = None, 0
        self.said, self.over = "", False
        self.quick, self.own_code = quick, own_code
        now = datetime.now()
        self.when = f"{now.day} {now:%b %H:%M}"
        self._file = path, _written_at(path)
        child = self._child = Child(self)
        child.event.connect(self._on_event)
        child.ended.connect(lambda: self._finish(
            "It ended before it was done."))
        child.start(path, [*(["--quick"] if quick else ()),
                           *(["--own-code"] if own_code else ())])
        self.changed.emit()

    def stop(self, why: str = "You stopped it.") -> None:
        """End the check. What was found so far stays."""
        if self.running:
            self._conclude(why)

    def forget(self, wait: bool = False) -> None:
        """Another flow is taking the place of this one, or the window is
        closing: end the check, without a word."""
        self._timer.stop()
        if self._notice is not None:
            self._notice.close()        # it is about the other flow
        self._end_child(wait)
        self.report = self._earlier = self._news = self._notice = None
        self.said, self.over, self._same = "", False, {}
        self._opened = "", 0, []
        self.changed.emit()

    def _end_child(self, wait: bool = False) -> None:
        child, self._child = self._child, None
        if child is not None:
            child.end(wait)

    def _overtaken(self) -> None:
        """The flow is being run. A check that somebody asked for has no
        limits, and leaves the computer to the run. One that started by
        itself goes on: it reads the file, not what is on the canvas, and
        whoever opens a flow and runs it at once would never hear of it."""
        if not self.quick:
            self.stop("It was ended because the flow was run.")

    def _after_run(self, *_args) -> None:
        self.adopt()
        if self._notice is not None:
            self._notice.set_sub(self._second_line())

    def _report(self) -> Report:
        if self.report is None:
            self.report = Report(self._file[0], "")
        return self.report

    # ----------------------------------------------------- what comes of it

    def _on_event(self, event: dict) -> None:
        kind = event.pop("event")
        if kind == "start":
            self.steps = event.pop("steps")
            self.report = Report(**event)
        elif kind == "step":
            finding = Finding(**event)
            self._report().findings[finding.id] = finding
        else:
            self._finish(event["stopped"], event["complete"])
            return
        self.changed.emit()

    def _conclude(self, stopped: str, complete: bool = False) -> Report:
        """It is over, one way or another: what this check found."""
        self._end_child()
        report = self._report()
        report.complete, report.stopped = complete, stopped
        if CHECKING in self._window.status_message():
            self._window.show_status("")
        if self._earlier and not _changes(report):
            if _changes(self._earlier[0]) or not _touches(report):
                # Once the flow has been run and saved, the old figures are in
                # that list and nowhere else.
                checked = complete and not report.unchecked()
                self.over = checked or report.current
                self.said = NO_MORE if checked else in_short(report)
                self.report, self.when, self.own_code = self._earlier
            else:
                self._earlier = None    # it was not done, and this one knows
        self.changed.emit()
        return report

    def _finish(self, stopped: str, complete: bool = False) -> None:
        if not self.running:
            return
        if gone := self._gone():
            stopped, complete = TOO_LATE, False
            report = self._report()
            report.current = False
            for kind in gone:
                there = next((u for u in report.updated if u["says"] ==
                              kind["says"] and u["type_id"] == kind["type_id"]
                              ), None)
                if there is None:
                    report.updated.append(kind)
                else:
                    there["steps"] = [*there["steps"], *kind["steps"]]
                for n in kind["steps"]:
                    # as it is now, which is not what was asked
                    if n in report.findings and (
                            report.findings[n].state == "same"):
                        del report.findings[n]
        report = self._conclude(stopped, complete)
        self._same = report.same()
        self.adopt()
        saved_over = (self.quick and report.current or not complete
                      and self._file[1] != _written_at(self._file[0]))
        if _is_news(report) or not saved_over:
            self._tell(report)

    def _gone(self) -> list[dict]:
        """The corrected steps, as in Report.updated, whose old results the
        check did not find in the file: somebody has run the flow, or part of
        it, and saved it sooner than the check could read it. Nobody would
        hear that the figures were others."""
        _path, written, corrected = self._opened
        if not (self.quick and corrected) or (
                _written_at(self._file[0]) == written):
            return []
        report, nodes = self._report(), self._window.graph.nodes
        found = {n for u in report.updated for n in u["steps"]} | {
            f.id for f in report.findings.values()
            if f.state in ("off", "frozen")}
        return [{**kind, "steps": left} for kind in corrected
                if (left := [n for n in kind["steps"]
                             if n in nodes and n not in found])]

    def adopt(self) -> None:
        """What came out the same does not have to run again for the update.
        While a run or a save is going that has to wait."""
        if (self._same and not self._window.engine.active
                and self._window._cache_save_signals is None):
            self._window.adopt_checked(self._same)
            self._same = {}

    def _tell(self, report: Report) -> None:
        """Say how it ended, to somebody who does not have the list open."""
        if (self.quick and _is_news(report)
                and _mark(report.path) not in self._told()):
            self._news = report
            self._show_notice()
        elif not (self._is_listed() or self.quick and self._quiet
                  or self._window.engine.active):
            more = ("" if report.newer or report.exit_code() == 0
                    and not kept_old(report) else
                    " See Tools ▸ What Changed.")
            self._window.show_status(
                f"{in_short(report, pages_of(self._window.graph))}{more}",
                10000)

    def _show_notice(self) -> None:
        """The notice in the corner, as soon as somebody is at the window to
        see it: it goes by itself, and comes once for a file and a flograph,
        or whoever opens a flow every day and never saves it has it daily."""
        if self._news is None or self._notice is not None:
            return
        listed = self._is_listed()
        if not (listed or self._window.isActiveWindow()):
            return
        self._window.settings.setValue(
            TOLD, [*self._told(), _mark(self._news.path)][-TOLD_MOST:])
        if listed:
            self._news = None
            return
        self._notice = update_check.NoticeToast(
            self._window, in_short(
                self._news, pages_of(self._window.graph), notice=True),
            self._second_line(), on_click=self.show, name="changed_toast")
        self._notice.show_in_corner()

    def _second_line(self) -> str:
        """Of the notice: a figure, and what to do as long as the pages still
        show an old one."""
        engine, pages = self._window.engine, pages_of(self._window.graph)
        old = not engine.active and any(
            f.id in pages and f.id in engine.cache.before and not f.waits_for
            for f in self._news.moved())
        return (example(self._news, pages)
                + " Run the flow to update your pages." * old)

    def _told(self) -> list[str]:
        told = self._window.settings.value(TOLD, []) or []
        return [told] if isinstance(told, str) else list(told)

    def _is_listed(self) -> bool:
        return self._dialog is not None and self._dialog.isVisible()

    def show(self, *_args) -> None:
        if self._dialog is None:
            self._dialog = WhatChangedDialog(self._window, self)
        self._dialog.show()
        self._dialog.raise_()
        self._dialog.activateWindow()


def _changes(report: Report) -> bool:
    return bool(report.moved() or report.stops())


def _came_late(report: Report) -> bool:
    """Whether the figures it would have compared are no longer in the file."""
    return report.stopped in (TOO_LATE, SAVED_OVER)


def _touches(report: Report) -> bool:
    """Whether the update has anything to do with a result in the file."""
    return bool(report.updated or report.made_by or report.newer)


def _corrected(window) -> list[dict]:
    """The steps of the flow that have been put right since they gave the
    result the file has, or last ran, as in Report.updated. The check says
    this better, but it takes a while to get there."""
    cache, kinds = window.engine.cache, {}
    for n, node in window.graph.nodes.items():
        entry = cache.get(n)
        made = cache.unkept.get(n) if entry is None else entry.made
        if made is None or node.forked or node.bypassed or node.frozen:
            continue
        put_right = since(node.type_id, made.get("step"),
                          made.get("flograph"), node.spec.version)
        if put_right:
            kinds.setdefault(node.type_id, {
                "type_id": node.type_id, "label": node.spec.label,
                "from": made.get("step", ""), "to": node.spec.version,
                "steps": [], "says": [each.says for each in put_right],
            })["steps"].append(n)
    return list(kinds.values())


def _is_news(report: Report) -> bool:
    """Whether figures change, or may: whoever opens a flow, runs it and saves
    it at once has others from then on, and nothing left to compare. Or stay
    as they are, because a step that was corrected is frozen."""
    return bool(_changes(report) or left_open(report) or kept_old(report))


def _mark(path: str) -> str:
    """This file and this flograph, for the list of what somebody has been
    told of. As a hash: which files they work on is no business of that."""
    name = os.fsencode(os.path.normcase(os.path.abspath(path)))
    return f"{hashlib.sha256(name).hexdigest()[:16]} {FLOGRAPH_VERSION}"


def _written_at(path: str) -> int:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def _far_away(path) -> bool:
    """Whether the file is on a network drive. Reading it a second time can
    take minutes there, and nobody asked for it."""
    path = os.path.abspath(path)
    if sys.platform == "win32":
        import ctypes
        drive = os.path.splitdrive(path)[0]
        return (drive.startswith("\\\\")
                or ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\") == 4)
    kind = bytes(QStorageInfo(path).fileSystemType()).decode().lower()
    return kind.startswith(("nfs", "cifs", "smb", "afp", "9p", "webdav",
                            "davfs", "fuse.sshfs", "fuse.rclone",
                            "fuse.gvfs"))


# --------------------------------------------------------------- in plain words

def pages_of(graph) -> dict[str, list[str]]:
    """{node id: the pages that show it}, in the order they are met."""
    return {node_id: list(dict.fromkeys(use.title for use in uses))
            for node_id, uses in all_uses(graph).items()}


def example(report: Report, pages: dict[str, list[str]]) -> str:
    """One change to go with that: a figure somebody knows, so from a page if
    there is one, and a single number rather than a column added up."""
    moved = {f.id: f for f in report.moved() if f.old or f.new}
    best = min((moved[n] for n in [*pages, *moved] if n in moved),
               key=lambda f: (f.id not in pages, bool(f.what)), default=None)
    if best is None:
        return f"Click to see {'which' if _changes(report) else 'more'}."
    name = best.label + (f", {best.what}" if best.what else "")
    return (f"{shorten(name, 48)}: {shorten(best.old or 'nothing', 48)} "
            f"becomes {shorten(best.new or 'nothing', 48)} on the same data.")


# ----------------------------------------------------------------- the window

STEP, PAGE, WHAT, SAVED, NOW, CHANGE = range(6)
#: What a row is about: the step a click goes to, and for one that opens and
#: closes, by which name to remember whether it was open.
_ID, _KEY = Qt.UserRole, Qt.UserRole + 1
#: A list no longer than this is shown opened.
FEW = 25


class WhatChangedDialog(QDialog):
    """Modeless, and one of it. Everything in it comes from the last check."""

    def __init__(self, window, check: WhatChanged) -> None:
        super().__init__(window)
        self.setWindowTitle("What Changed")
        self.resize(860, 600)
        self._window, self._check = window, check
        #: {_KEY: open or closed, where somebody has said so}
        self._opened: dict[str, bool] = {}
        self._filled = None

        self._headline = QLabel()
        self._headline.setObjectName("changed_headline")
        self._headline.setTextFormat(Qt.PlainText)
        self._headline.setWordWrap(True)
        theme.set_qss(self._headline, _BODY + "font-size: 10pt; "
                                              "font-weight: 600;")
        self._about = QLabel()
        self._about.setObjectName("changed_about")
        self._about.setTextFormat(Qt.PlainText)
        self._about.setWordWrap(True)
        theme.set_qss(self._about, _DIM)
        self._bar = QProgressBar()
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(4)

        tree = self._tree = QTreeWidget()
        tree.setObjectName("changed_tree")
        tree.setHeaderLabels(["Step", "Page", "What", "Saved", "Now", "Change"])
        for column in (SAVED, NOW, CHANGE):
            tree.headerItem().setTextAlignment(
                column, Qt.AlignRight | Qt.AlignVCenter)
        tree.setExpandsOnDoubleClick(False)
        tree.header().setStretchLastSection(False)
        tree.header().setSectionResizeMode(STEP, QHeaderView.Stretch)
        tree.itemClicked.connect(self._on_clicked)
        copy_on_ctrl_c(tree)
        # Not itemActivated: a double click, and on some desktops a single
        # one, gives that as well, and what was opened would close again.
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QShortcut(QKeySequence(key), tree, context=Qt.WidgetShortcut
                      ).activated.connect(self._on_enter)
        tree.itemExpanded.connect(lambda item: self._remember(item, True))
        tree.itemCollapsed.connect(lambda item: self._remember(item, False))

        self._again = QPushButton()
        self._again.setObjectName("changed_check_button")
        self._again.clicked.connect(
            lambda: check.start(own_code=check.own_code))
        self._own = QPushButton("Include My Own Code")
        self._own.setObjectName("changed_own_code_button")
        self._own.setToolTip(wrapped_tooltip(
            "Check again, and run your Python Scripts, edited steps and own "
            "nodes for it as well. Left out all the same is what looks as if "
            "it writes files, sends something or changes a database. If that "
            "doesn't show in the code, it really happens, and may happen "
            "twice."))
        self._own.clicked.connect(lambda: check.start(own_code=True))
        self._stop = QPushButton("Stop")
        self._stop.setObjectName("changed_stop_button")
        self._stop.clicked.connect(lambda: check.stop())
        self._copy = QPushButton("Copy")
        self._copy.setObjectName("changed_copy_button")
        self._copy.setToolTip("Copy the whole list as text")
        self._copy.clicked.connect(self._copy_all)
        close = QPushButton("Close")
        close.clicked.connect(self.close)

        buttons = QHBoxLayout()
        for button in (self._again, self._own, self._stop, None, self._copy,
                       close):
            if button is None:
                buttons.addStretch(1)
            else:
                # Enter is for the row that is selected
                button.setAutoDefault(False)
                buttons.addWidget(button)

        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        layout.addWidget(self._headline)
        layout.addWidget(self._about)
        layout.addWidget(self._bar)
        layout.addWidget(tree, 1)
        layout.addStretch(0)
        layout.addLayout(buttons)
        close.setFocus()        # not the list, which would mark its first row

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.refresh)
        check.changed.connect(self._later)
        window.undo_stack.cleanChanged.connect(self._later)

    def showEvent(self, event) -> None:
        self.refresh()
        super().showEvent(event)

    def _later(self) -> None:
        if not self._timer.isActive():
            self._timer.start(REFILL_MS if self._check.running else 0)

    # -------------------------------------------------------------- contents

    def refresh(self) -> None:
        if not self.isVisible() and self._filled is not None:
            return                      # showEvent does it
        check, report = self._check, self._check.report
        running, saved = check.running, bool(self._window._project_path)
        if report is None and not running:
            self._opened.clear()        # another flow
        pages = pages_of(self._window.graph)
        self._headline.setText(self._what_came_of_it(pages))
        self._about.setText(about := self._about_it())
        self._about.setVisible(bool(about))
        self._bar.setVisible(running)
        self._bar.setRange(0, check.steps)
        self._bar.setValue(len(report.findings) if report else 0)

        self._stop.setVisible(running)
        self._again.setVisible(not running)
        self._again.setEnabled(saved)
        unchecked = report.unchecked() if report else ()
        self._again.setText(
            "Check Now" if report is None else "Check Everything"
            if check.quick and not (
                report.current or report.newer or _came_late(report)) and (
                not report.complete or any(f.kind == "size" for f in unchecked))
            else "Check Again")
        self._own.setVisible(not (running or check.over) and any(
            f.reason == OWN_CODE for f in unchecked))
        self._copy.setEnabled(bool(
            report and report.findings and not running))

        # Filling it is the slow part, and most of what comes in while a
        # check is going on is that one more step is the same.
        filled = (id(report), running, len(report.moved()) + len(report.stops())
                  if report else 0)
        if not running or filled != self._filled:
            self._fill(report, pages)
        self._filled = filled

    def _what_came_of_it(self, pages) -> str:
        check, report = self._check, self._check.report
        if not check.running:
            if report is not None:
                return check.said if check.over else in_short(report, pages)
            return ("Not checked yet." if self._window._project_path else
                    "Save this flow first: the check goes by the results that "
                    "are saved in the file.")
        found = len(report.moved()) + len(report.stops()) if report else 0
        return ("Checking what the update changes…" + (
            f" {_many(found, 'result')} so far." if found else ""))

    def _about_it(self) -> str:
        check, report = self._check, self._check.report
        if check.running:
            return (f"{len(report.findings)} of {_many(check.steps, 'result')} "
                    f"looked at. You can go on working"
                    f"{'' if check.quick else '; a Run ends the check'}."
                    if report and check.steps else "Opening the file…")
        if report is None:
            return ("The steps an update has changed are worked out again, "
                    "from the results saved in the file, and what comes after "
                    "them. Nothing is written, and the flow stays as it is.")
        if report.newer:
            return ("Update flograph on this computer before you run the flow: "
                    "a Run here can work things out the old way.")
        if not (report.findings or check.said):
            return ""
        said = [f"The list below is from the check of {check.when}."
                if check.said else f"Checked {check.when}."]
        if check.own_code:
            said.append("Your own code was run for it.")
        if _changes(report) and not self._window.undo_stack.isClean():
            said.append("What you have changed since the last save is not in "
                        "it.")
        lines = [" ".join(said)]
        if check.said and not check.over:
            lines.append(f"The last check says: {check.said}")
        if report.moved():
            by = report.made_by or report.saved_by
            lines.append(f"Saved: worked out by flograph {by}." * bool(by)
                         + f" Now: what {this_one(report)} gives on the same "
                         f"data.")
            lines.append("A Run reads your files again, so its figures are "
                         "different if those have changed.")
        return "\n".join(line.strip() for line in lines)

    def _fill(self, report: Optional[Report], pages) -> None:
        tree = self._tree
        at = tree.verticalScrollBar().value()
        current = tree.currentItem() and _place(tree.currentItem())
        tree.setUpdatesEnabled(False)
        tree.blockSignals(True)
        tree.clear()
        if report is not None and not report.newer:
            self._pages = pages
            self._fill_updated(report)
            self._fill_changes(report)
            self._fill_stops(report)
            self._fill_lost(report)
            self._fill_unchecked(report)
            waits: dict[str, int] = {}
            for f in report.moved():
                if f.waits_for:
                    waits[f.waits_for] = waits.get(f.waits_for, 0) + 1
            self._section("Also", [
                *(f"{_many(count, 'result')} above change"
                  f"{'s' * (count == 1)} only when {self._label(n)} is asked "
                  f"to run." for n, count in waits.items()),
                *also(report, self._label)])
        moved = report.moved() if report else []
        tree.setHeaderHidden(not moved)
        tree.setColumnHidden(PAGE, not any(f.id in pages for f in moved))
        for column in range(PAGE, CHANGE + 1):
            tree.resizeColumnToContents(column)
            tree.setColumnWidth(column, min(tree.columnWidth(column) + 14, 170))
        if current:
            # For somebody who goes through the list with the arrow keys. To
            # scroll to a row opens what it is in, which may be folded.
            rows = QTreeWidgetItemIterator(tree)
            while rows.value() and _place(rows.value()) != current:
                rows += 1
            tree.setAutoScroll(False)
            tree.setCurrentItem(rows.value())
            tree.setAutoScroll(True)
        tree.blockSignals(False)
        tree.setUpdatesEnabled(True)
        tree.verticalScrollBar().setValue(at)
        tree.setVisible(tree.topLevelItemCount() > 0 or self._check.running)

    def _fill_updated(self, report: Report) -> None:
        put_right = [u for u in report.updated if u["says"]]
        others = [f"{u['label']} ({_many(len(u['steps']), 'step')})"
                  for u in report.updated if not u["says"]]
        self._section("What was corrected", [
            f"{u['label']} ({_many(len(u['steps']), 'step')}): "
            f"{' '.join(u['says'])}" for u in put_right])
        self._section("Updated as well" if put_right else "What was updated",
                      [_names(others)] if others else [])

    def _fill_changes(self, report: Report) -> None:
        moved = {f.id: f for f in report.moved()}
        shown = [moved[n] for n in self._pages if n in moved]
        if shown:
            section = self._head(f"On your pages ({len(shown)})", True)
            for f in shown:
                self._row(section, f)
        others: dict[tuple, list[Finding]] = {}
        for f in moved.values():
            if f.id not in self._pages:
                others.setdefault(tuple(f.because), []).append(f)
        count = sum(map(len, others.values()))
        if not count:
            return
        section = self._head(
            f"{'Other results' if shown else 'Results'} that change ({count})"
            + (", by the step where the change begins"
               if count > len(others) else ""), not shown)
        for starts, below in others.items():
            first = next((f for f in below if (f.id,) == starts), None)
            if first is not None or len(below) == 1:
                first = first or below[0]
                below.remove(first)
                group = self._row(section, first)
                if below:
                    group.setText(STEP, f"{first.label}, and "
                                  f"{_many(len(below), 'step')} after it")
            else:
                group = self._line(section, "Begins at "
                                   f"{_names(map(self._label, starts), 4)}",
                                   starts[0] if starts else None)
            for f in below:
                self._row(group, f)
            self._fold(group, f"from {starts}", count <= FEW)

    def _fill_stops(self, report: Report) -> None:
        stops = report.stops()
        if stops:
            section = self._head(f"Now stops with an error ({len(stops)})",
                                 True)
            for f in stops:
                told = f.reason.partition(": ")[2]
                self._line(section, f"{self._where(f)}"
                           f"{': ' * bool(told)}{told}", f.id)

    def _fill_lost(self, report: Report) -> None:
        """What the steps that were run say they leave out (`ctx.lost`),
        whether the figure changed by it or not."""
        said = [(f, line) for f in report.findings.values() for line in f.lost]
        if said:
            section = self._head(f"Left out by a step ({len(said)})",
                                 len(said) <= FEW)
            for f, line in said:
                self._line(section, f"{self._where(f)}: {line}", f.id)

    def _fill_unchecked(self, report: Report) -> None:
        unchecked = report.unchecked()
        if not unchecked:
            return
        reasons: dict[str, list[Finding]] = {}
        for f in unchecked:
            reasons.setdefault(f.reason, []).append(f)
        section = self._head(f"Not checked ({len(unchecked)})",
                             len(reasons) <= FEW)
        for why, left in sorted(reasons.items(), key=lambda r: -len(r[1])):
            why = why[:1].upper() + why[1:]
            if len(left) == 1:
                self._line(section, f"{self._where(left[0])}: {left[0].reason}",
                           left[0].id)
                continue
            group = self._line(section, f"{why} ({len(left)})")
            for f in left:
                self._line(group, self._where(f), f.id)
            self._fold(group, f"why {why}", len(left) <= 5)

    # ------------------------------------------------------------------ rows

    def _label(self, node_id: str) -> str:
        """As it was called in the file, or if the check has not got to it,
        is called on the canvas."""
        known = self._check.report.findings.get(
            node_id, self._window.graph.nodes.get(node_id))
        return known.label if known is not None else node_id

    def _where(self, f: Finding) -> str:
        pages = self._pages.get(f.id)
        return f"{f.label} (on {_names(pages, 2)})" if pages else f.label

    def _head(self, title: str, opened: bool) -> QTreeWidgetItem:
        item = self._line(self._tree.invisibleRootItem(), title)
        font = item.font(STEP)
        font.setBold(True)
        item.setFont(STEP, font)
        item.setSizeHint(STEP, QSize(
            0, round(1.7 * self._tree.fontMetrics().height())))
        self._fold(item, title.partition(" (")[0], opened)
        return item

    def _section(self, title: str, lines: list[str]) -> None:
        if lines:
            head = self._head(title, True)
            for line in lines:
                self._line(head, line)

    def _line(self, parent: QTreeWidgetItem, text: str,
              node_id: Optional[str] = None) -> QTreeWidgetItem:
        """A row that is a sentence, across all columns."""
        text = " ".join(text.split())
        item = QTreeWidgetItem(parent, [text])
        item.setFirstColumnSpanned(True)
        item.setToolTip(STEP, wrapped_tooltip(text))
        item.setData(STEP, _ID, node_id)
        return item

    def _row(self, parent: QTreeWidgetItem, f: Finding) -> QTreeWidgetItem:
        pages = self._pages.get(f.id, [])
        figures = f.old or f.new
        item = QTreeWidgetItem(parent, [
            f.label, pages[0] + (f" +{len(pages) - 1}" if len(pages) > 1
                                 else "") if pages else "",
            f.what if figures else f.words, f.old or "nothing" * bool(f.new),
            f.new or "nothing" * bool(f.old), f.change])
        said = [f.words or f"{f.old} is now {f.new}."]
        if starts := [n for n in f.because if n != f.id]:
            said.append(f"The change begins at "
                        f"{_names(map(self._label, starts))}.")
        if f.lost:
            said.append(f"The step says: {' '.join(f.lost)}")
        if pages:
            said.append(f"Shown on {_names(pages)}.")
        if f.waits_for:
            said.append(f"It changes when {self._label(f.waits_for)} is asked "
                        f"to run.")
        if f.not_written:
            said.append(f"Not written: the next Run writes it to "
                        f"{f.not_written}.")
        tip = wrapped_tooltip(" ".join(said))
        for column in range(CHANGE + 1):
            item.setToolTip(column, tip)
        for column in (SAVED, NOW, CHANGE):
            item.setTextAlignment(column, Qt.AlignRight | Qt.AlignVCenter)
        item.setData(STEP, _ID, f.id)
        return item

    def _fold(self, item: QTreeWidgetItem, key: str, opened: bool) -> None:
        item.setData(STEP, _KEY, key)
        item.setExpanded(self._opened.get(key, opened))

    def _remember(self, item: QTreeWidgetItem, opened: bool) -> None:
        self._opened[item.data(STEP, _KEY)] = opened

    def _copy_all(self) -> None:
        report = self._check.report
        text = "\n".join([
            f"{Path(report.path).stem}: "
            f"{in_short(report, pages_of(self._window.graph))}",
            "", as_text(report)])
        # that is an option of the command, not of this window
        QApplication.clipboard().setText(
            text.replace(" (--own-code runs it)", "").strip())

    # -------------------------------------------------------------- the jump

    def _on_enter(self) -> None:
        if self._tree.currentItem() is not None:
            self._on_clicked(self._tree.currentItem())

    def _on_clicked(self, item: QTreeWidgetItem, _column: int = 0) -> None:
        node_id = item.data(STEP, _ID)
        if node_id is None:
            item.setExpanded(not item.isExpanded())
        elif node_id not in self._window.graph.nodes:
            self._window.show_status("That step is no longer in the flow.",
                                     4000)
        else:
            self._window._go_to_node(node_id)
            self._keep_in_sight()

    def _keep_in_sight(self) -> None:
        """The jump puts the step in the middle of the canvas, which is where
        this window tends to be. Move the canvas so that the step is in what
        is left free beside us, and if it doesn't fit there, ourselves to the
        corner of the screen that shows the most of it."""
        view = self._window.view
        item = next(iter(view.scene().selectedItems()), None)
        if item is None:
            return
        port = view.viewport()
        area = QRect(port.mapToGlobal(QPoint(0, 0)), port.size())
        box = view.mapFromScene(item.sceneBoundingRect()).boundingRect()
        us = self.frameGeometry()
        if not us.intersects(box.translated(area.topLeft())):
            return
        screen = self.screen().availableGeometry()
        far = screen.bottomRight() - QPoint(us.width(), us.height())
        # where we are comes first, and wins if it is as good
        shown, free, corner = max(
            ((*_beside(area, QRect(corner, us.size()), box.size()), corner)
             for corner in (us.topLeft(),
                            screen.topRight() - QPoint(us.width(), 0), far,
                            screen.topLeft(), QPoint(screen.left(), far.y()))),
            key=lambda place: place[0])
        if not shown:
            return
        if corner != us.topLeft():
            self.move(corner)
        # one that is too big shows its upper left corner, with the name
        at = free.topLeft() - area.topLeft() + QPoint(
            max(0, free.width() - box.width()) // 2,
            max(0, free.height() - box.height()) // 2)
        view.center_on_scene(view.mapToScene(
            port.rect().center() + box.topLeft() - at))


def _place(item: QTreeWidgetItem) -> str:
    """What to know a row by when the list is filled again."""
    return item.data(STEP, _KEY) or item.data(STEP, _ID) or item.text(STEP)


def _beside(area: QRect, cover: QRect, step: QSize) -> tuple[int, QRect]:
    """The part of `area` that `cover` leaves free, to a side of it, above or
    below, where the most of a step of that size can be seen: how much, and
    the part."""
    if not area.intersects(cover):
        parts = [area]
    else:
        parts = [QRect(area) for _ in range(4)]
        parts[0].setRight(cover.left() - 1)
        parts[1].setLeft(cover.right() + 1)
        parts[2].setBottom(cover.top() - 1)
        parts[3].setTop(cover.bottom() + 1)
    return max(
        ((min(part.width(), step.width()) * min(part.height(), step.height()),
          part) for part in parts if part.isValid()),
        key=lambda seen: (seen[0], seen[1].width() * seen[1].height()),
        default=(0, area))
