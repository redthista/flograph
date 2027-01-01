"""Run > Schedule: when the open flow runs by itself, and how every flow that
does is doing.

**This Flow** says what a run with nobody there will make, from the file as it
was last saved (`engine.outline`), and takes the times and values. **All on
This PC** lists the schedules, with what happened in the last run of the one
that is selected (`engine.runlog`).

Nothing here waits for a file or for Windows. What takes time goes through
`windows_tasks.ask`: reading the flow, the orders ("start this schedule") and
looking at how a run gets on. Until an order has been carried out and read
back, the window doesn't say that it has.
"""
from __future__ import annotations

import getpass
import os
import re
import subprocess
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from itertools import chain, pairwise
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple, Optional

import shiboken6
from PySide6.QtCore import QSize, Qt, QTime, QTimer, QUrl
from PySide6.QtGui import (
    QColor, QDesktopServices, QFontDatabase, QGuiApplication, QIcon, QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QSpinBox, QTabWidget, QTimeEdit, QToolButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from flograph import notifications, schedules, secrets
from flograph.core import serialization
from flograph.core.container import is_project_name
from flograph.core.reportlinks import is_reader, readers_of
from flograph.engine import runlog
from flograph.engine.errors import file_words
from flograph.engine.outline import Held, Makes, Outline, _ONE_DAY, outline
from flograph.engine.runlog import GOOD, RUNNING, Run
from flograph.launch import run_command
from flograph.processes import end_process_tree
from flograph.schedules import DAYS, Schedule, When

from . import theme, windows_tasks
from .schedule_watch import (
    FLOW_GONE, STILL, ScheduleWatch, Standing, _LIGHTS, _tasks,
    has_task_scheduler, launch_for, lower_first, short_moment)
from .settings_dialog import wrapped_tooltip
from .stats_window import _BODY, _DIM
from .table_copy import copy_on_ctrl_c

LIGHTS = {"green": "#22c55e", "amber": "#eab308", "red": "#ef4444",
          "grey": "#6b7280"}
#: How long after the last change the list of what it makes is worked out again.
REPLAN_MS = 250
#: How often a run that is going on is looked at.
POLL_MS = 1000
#: How often it looks while nothing runs, and how soon after Windows starts a run
SEE_MS, BEGUN_MS = 30_000, 5000
#: Windows starts a run at once. This long, and it hasn't.
STARTS_WITHIN_S = 60
#: How long somebody waits for an answer before being told that there is none.
PATIENCE_MS = 10_000
NO_ANSWER = ("There is no answer yet. Until it comes, nothing can be changed "
             "here.")
#: So many steps with code of the user's own are named one by one.
OWN_CODE_NAMED = 3
#: Files of one run that are named one by one: a flow can make one a customer.
SHOWN_FILES = 8
#: Lines of any other kind.
SHOWN_LINES = 20
_WATCH_FOLDER = "flograph.io.watch_folder"
_DRAFTS = "flograph.automation.draft_emails"
_KINDS = ("daily", "weekdays", "days", "monthly")


# ------------------------------------------------------------- on the thread

@dataclass
class _Flow:
    """The open flow as it was last saved, or why it can't be read."""

    path: str
    written: int = 0
    graph: Any = None
    why_not: str = ""


@dataclass
class _Plan:
    """What a run of it does, with the values and on the day it was asked for,
    and what only the flow itself can tell of the steps in it."""

    outline: Outline
    reports: set[str] = field(default_factory=set)      # steps that save one
    #: labels of steps that open windows, for somebody who is there
    drafts: set[str] = field(default_factory=set)
    watched: list[str] = field(default_factory=list)    # labels
    #: steps a saved result answers for: with a report below them, and those
    #: that read something
    under_report: set[str] = field(default_factory=set)
    readers: set[str] = field(default_factory=set)
    #: labels of what the schedule counts on, and this flow doesn't make
    missed: list[str] = field(default_factory=list)


def _written(path: str) -> int:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def _read_flow(path: str, registry, known: Optional[int]) -> Optional[_Flow]:
    """None if the file is still the one of that time."""
    flow = _Flow(path, _written(path))
    if flow.written == known:
        return None
    try:
        flow.graph = serialization.load(path, registry)
    except FileNotFoundError:
        flow.why_not = FLOW_GONE
    except OSError as exc:
        flow.why_not = f"The saved flow can't be read: {file_words(exc)}"
    except Exception as exc:        # whatever is wrong, the window says so
        flow.why_not = f"The saved flow can't be read: {exc}"
    return flow


def _plan(flow: _Flow, values: dict[str, str], when: Optional[datetime],
          kept: Optional[Schedule]) -> _Plan:
    graph = flow.graph
    found = outline(graph, flow.path, values, when)
    held = {one.node_id for one in found.held}
    reports = {one.node_id for one in found.makes
               if is_reader(graph.nodes[one.node_id])}
    return _Plan(
        found, reports,
        {n for n in graph.nodes if graph.nodes[n].type_id == _DRAFTS},
        [node.label for node in graph.nodes.values()
         if node.type_id == _WATCH_FOLDER and node.active and not (
             node.frozen or node.bypassed or node.id in held)
         and node.params.get("remember", True)],
        {n for n in held if reports & graph.downstream(n)},
        {n for n in held if any(p.type in ("file_open", "folder_open")
                                for p in graph.nodes[n].spec.params)},
        [] if kept is None or found.refused else _missed(kept, flow, found))


def _missed(schedule: Schedule, flow: _Flow, found: Outline) -> list[str]:
    """As a run of it will see it. For one that was deleted, another step may
    write the same file now."""
    runs, there = runlog.runs(flow.path), flow.graph.nodes
    labels, wrote = {}, {}
    for run in reversed(runs):
        labels.update({one.node_id: one.label
                       for one in (*run.wrote, *run.steps)})
        wrote.update({one.node_id: set() for one in run.wrote})
        for one in run.wrote:
            wrote[one.node_id].add(schedules.any_day(one.path))
    files = {schedules.any_day(one.path) for one in found.makes}
    gone = schedules.counts_on(schedule, runs, there) - set(_promises(found))
    return sorted(there[id].label if id in there else
                  labels.get(id, "a step that is gone") for id in gone
                  if id in there or not wrote.get(id, {""}) <= files)


def _promises(found: Outline) -> list[str]:
    return [one.node_id for one in (*found.makes, *found.sends)]


def _with_promises(schedule: Schedule, flow: _Flow) -> Schedule:
    """What the flow makes now is written down in its schedule, for the runs to
    be measured by. ValueError for one that would not even start."""
    found = outline(flow.graph, flow.path, schedule.values)
    if found.refused:
        raise ValueError(found.refused)
    return replace(
        schedule, promised=_promises(found),
        promised_at=datetime.now().isoformat(),
        reports={one.node_id: one.path for one in found.makes
                 if one.path and one.each_time != "new"
                 and is_reader(flow.graph.nodes[one.node_id])})


@contextmanager
def _saved(schedule: Schedule) -> Iterator[None]:
    """Save it, and put back what was there if what follows can't be done."""
    path, made = schedules.path_of(schedule.id), schedule.made
    before = path.read_bytes() if path.exists() else None
    schedules.save(schedule)
    try:
        yield
    except Exception:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(before)
        raise
    if schedule.made != made:       # and Windows has it from now on
        with suppress(OSError):
            schedules.count_from(schedule)


class _Kept(NamedTuple):
    """What became of an order to keep a schedule."""

    schedule: Schedule
    refused: str = ""               # why Windows won't have it
    #: Windows won't have flograph's name for notifications, so it shows none
    unnamed: bool = False


def _put(schedule: Schedule, icon: str) -> _Kept:
    """Save it and have Windows know, or neither."""
    schedule, named = replace(schedule, as_file=False), True
    try:
        with _saved(schedule):
            if has_task_scheduler():
                named = notifications.register_name(icon)
                windows_tasks.put(schedule, launch_for(schedule.id))
    except windows_tasks.Refused as exc:
        _leave_no_name()
        return _Kept(schedule, str(exc) if exc.left else
                     f"{exc} So nothing has changed.")
    return _Kept(schedule, unnamed=not named)


def _merged(old: Schedule, said: Schedule, now: Schedule) -> Schedule:
    """`now`, with what somebody has changed in the form since it showed `old`.
    The rest can be newer: another window has saved it meanwhile."""
    changed = {name: getattr(said, name) for name in (
        "when", "catch_up", "wake", "note", "limit_minutes")
        if getattr(said, name) != getattr(old, name)}
    values = dict(now.values)
    for name in {*old.values, *said.values}:
        if said.values.get(name) != old.values.get(name):
            values.pop(name, None)
            if name in said.values:
                values[name] = said.values[name]
    return replace(now, values=values, **changed)


def _only_one(schedule: Schedule) -> None:
    """ValueError if its flow has another schedule: it would run twice."""
    other = schedules.for_flow(schedule.flow)
    if other is not None and other.id != schedule.id:
        often = lower_first(schedules.often(other.when))
        raise ValueError(f"{other.name} has a schedule already, {often}. "
                         f"Nothing has changed.")


def _keep(said: Schedule, old: Optional[Schedule], flow: _Flow,
          in_windows: bool, icon: str) -> _Kept:
    """The same for one that somebody has just filled in, over `old` if there
    was one. Without `in_windows` the task is right as it is."""
    if old is not None:
        now = schedules.load(schedules.path_of(old.id))
        # which is another name than it had, if somebody has renamed the PC
        said = replace(_merged(old, said, now),
                       computer=schedules.this_computer())
    _only_one(said)
    if not has_task_scheduler():
        schedules.cron_line(said, launch_for(said.id))  # says what it can't
    schedule = _with_promises(said, flow)
    if in_windows:
        return _put(schedule, icon)
    schedules.save(schedule)
    return _Kept(schedule)


def _put_again(id: str, changes: dict[str, Any], icon: str, registry) -> _Kept:
    schedule = replace(schedules.load(schedules.path_of(id)), **changes)
    _only_one(schedule)
    if "flow" in changes:           # its reports lie in another place as well
        flow = _read_flow(schedule.flow, registry, None)
        if flow.why_not:
            raise ValueError(flow.why_not)
        # the window says of one that would not start why, once it is found
        with suppress(ValueError):
            schedule = _with_promises(schedule, flow)
    return _put(schedule, icon)


def _pause(id: str, paused: bool) -> None:
    schedule = replace(schedules.load(schedules.path_of(id)), paused=paused)
    with _saved(schedule):
        if has_task_scheduler():
            windows_tasks.pause(schedule, paused,
                                None if paused else launch_for(id))


def _switch(id: str) -> None:
    """Have the task in Windows switched on, or off, as it is here."""
    schedule = schedules.load(schedules.path_of(id))
    windows_tasks.pause(schedule, schedule.paused, None if schedule.paused
                        else launch_for(id))


def _take_out(one: Standing) -> bool:
    """Whether nothing of it is left. Where Windows can't be asked nobody knows
    of a task that was saved as a file whether it was imported, and one that
    can't be read doesn't say. Those can be removed all the same, or there
    would be no end to them."""
    schedule, asked = one.schedule, True
    if has_task_scheduler() and one.is_ours:
        try:
            _tasks()
        except windows_tasks.Refused:
            if one.task or not (schedule.as_file
                                or one.trouble in ("lost", "newer")):
                raise
            asked = False
        else:
            windows_tasks.remove(schedule.id)
    schedules.remove(schedule.id)
    _leave_no_name()
    return asked


def _leave_no_name() -> None:
    """With the last schedule goes what flograph has in Windows for them. One
    from when this PC had another name still tells of itself."""
    if not has_task_scheduler():
        return
    with suppress(windows_tasks.Refused):       # then nobody knows
        here = schedules.here()
        held = _tasks() if here else {}
        if not any(one.is_here or one.id in held for one in here):
            notifications.forget_name()


def _write_task(schedule: Schedule, path: str, icon: str) -> _Kept:
    """The task as a file, for somebody to hand to Windows. It starts the
    schedule by its own file, so that is kept as well."""
    schedule = replace(schedule, as_file=True)
    try:
        with _saved(schedule):
            user = f"{os.environ.get('USERDOMAIN', '.')}\\{getpass.getuser()}"
            Path(path).write_text(schedules.task_xml(
                schedule, launch_for(schedule.id), user, datetime.now()),
                encoding="utf-16")
            named = notifications.register_name(icon)
    except Exception:
        _leave_no_name()
        raise
    return _Kept(schedule, unnamed=not named)


def _history(flow: str, id: str) -> list[Run]:
    return [run for run in runlog.runs(flow) if run.schedule == id]


def _newest(flow: str) -> tuple[str, Optional[Run]]:
    """The name of the last run's record, and that run."""
    run = runlog.last(flow)
    return (run.path.name if run else ""), run


def _newest_of(flows: list[str]) -> list[tuple[str, Optional[Run]]]:
    return [_newest(flow) for flow in flows]


def _begin(schedule: Schedule, through_windows: bool
           ) -> "tuple[str, Optional[subprocess.Popen]]":
    """Start a run now. Windows starts the task, as it will when it is due;
    without one it is the same command. What the last record was before."""
    before, _run = _newest(schedule.flow)
    if through_windows:
        windows_tasks.run_now(schedule)
        return before, None
    schedules.check(schedule)
    file, folder = schedules.path_of(schedule.id), None
    if file.exists() and not schedule.paused:
        asked = ["--schedule", str(file)]
    else:                           # in the folder that a schedule runs it in
        folder = os.path.dirname(schedule.flow)
        asked = [schedule.flow, "--unattended",
                   *(["--timeout", f"{schedule.limit_minutes}m"]
                     if schedule.limit_minutes else []),
                   *([] if schedule.note else ["--no-note"]),
                   *(f"--var={name}={value}"
                     for name, value in schedule.values.items())]
    return before, subprocess.Popen(
        run_command("run", *asked), cwd=folder, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _end(schedule: Schedule, run: Optional[Run],
         process: "Optional[subprocess.Popen]", before: str) -> None:
    """End that run and everything it has started, and say in its record who
    did: nothing else tells it from one that stopped by itself. Without a `run`
    it has only just been started: its record is the next after `before`, and
    may not be there yet, or not say yet which processes it has."""
    def begun() -> Optional[Run]:
        name, newest = _newest(schedule.flow)
        return newest if name != before else None

    run = run or begun()
    if run is None or not run.processes:
        if process is not None:
            end_process_tree(process.pid)
        else:
            windows_tasks.stop(schedule)
        run = begun()
        if run is None:
            return
    for pid, began in run.processes:
        if runlog._going(pid, began):
            end_process_tree(pid)
    until = time.monotonic() + 5
    while (now := runlog.read(run.path)).outcome == RUNNING and (
            time.monotonic() < until):
        time.sleep(0.05)
    if now.code is None:
        record = runlog.Writer(run.path)
        record.finish(1, f"It was stopped by hand{runlog.stopped_at(now)}.")
        record.close()


def _windows_says(id: str) -> str:
    """How the last start of this task went, as Windows sees it."""
    task = next((one for one in windows_tasks.tasks() if one.id == id), None)
    return ("Windows has no task for it." if task is None else
            schedules.windows_result_in_words(task.last_result))


# ----------------------------------------------------------- pieces of a page

def _text(words: str, qss: str = _BODY, wrap: bool = True) -> QLabel:
    label = QLabel(words)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(wrap)
    if wrap:
        label.setMinimumWidth(1)    # or a long name is wider than the window
    theme.set_qss(label, qss)
    return label


def _head(words: str) -> QLabel:
    label = _text(words, _BODY + "font-size: 9.5pt; font-weight: 600;")
    label.setContentsMargins(0, 8, 0, 0)
    return label


def _button(words: str, name: str, slot: Callable, tip: str = ""
            ) -> QPushButton:
    button = QPushButton(words)
    button.setObjectName(f"schedule_{name}_button")
    button.setAutoDefault(False)
    button.setToolTip(wrapped_tooltip(tip) if tip else "")
    button.clicked.connect(lambda: slot())
    return button


def _dot(light: str, size: int = 9) -> QPixmap:
    dot = QPixmap(size * 3, size * 3)
    dot.setDevicePixelRatio(3)
    dot.fill(Qt.transparent)
    painter = QPainter(dot)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor(LIGHTS[light]))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(0, 0, size, size)
    painter.end()
    return dot


def _dot_icon(light: str) -> QIcon:
    icon = QIcon(_dot(light, 10))
    icon.addPixmap(_dot(light, 10), QIcon.Selected)     # not tinted
    return icon


def _path_words(path: str) -> str:
    """With places in it where the line may go on in the next one."""
    return re.sub(r"([\\/])", "\\1\u200b", path)


class _Do(NamedTuple):
    """A button at the end of a line: what is to be done about it."""

    words: str
    name: str
    slot: Callable[[], None]


class _Line(NamedTuple):
    """A dot, what there is, and a smaller line about it. `boxed` for something
    to know before anything else: a frame then, in place of the dot."""

    light: str
    words: str
    more: str = ""
    do: Optional[_Do] = None
    boxed: bool = False

    @property
    def says(self) -> tuple:
        """All of it that can be seen."""
        return (*self[:3], self.do and self.do[:2], self.boxed)


def _notice(light: str, words: str, do: Optional[_Do] = None) -> _Line:
    return _Line(light, words, do=do, boxed=True)


def _at_most(lines: list[_Line], where: str = "") -> list[_Line]:
    """The first of them, and how many more there are. Nobody reads hundreds,
    and each has to be made and measured."""
    left = len(lines) - SHOWN_LINES
    return lines if left <= 1 else [
        *lines[:SHOWN_LINES], _Line("", f"and {left:,} more", where)]


class _Stack(QWidget):
    """Lines one below the other. One that is there and says the same stays."""

    def __init__(self) -> None:
        super().__init__()
        self._column = QVBoxLayout(self)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(3)
        self._shown: list[tuple[_Line, QWidget]] = []

    def fill(self, lines: list[_Line]) -> None:
        old, self._shown = self._shown, []
        if [line.says for line in lines] != [line.says for line, _ in old]:
            self.hide()     # or each new one has all the others laid out again
        there: dict[tuple, list[QWidget]] = {}
        for line, widget in old:
            there.setdefault(line.says, []).append(widget)
        for place, line in enumerate(lines):
            same = there.get(line.says)
            widget = same.pop(0) if same else self._draw(line)
            if self._column.indexOf(widget) != place:
                self._column.removeWidget(widget)
                self._column.insertWidget(place, widget)
            self._shown.append((line, widget))
        for widget in chain(*there.values()):
            self._column.removeWidget(widget)
            widget.hide()
            widget.deleteLater()
        self.setVisible(bool(lines))

    def _draw(self, line: _Line) -> QWidget:
        """A line in a widget of its own. Its button does what the last line
        that says the same is about."""
        widget = QFrame() if line.boxed else QWidget()
        row = QHBoxLayout(widget)
        if line.boxed:
            widget.setObjectName("schedule_notice")
            theme.set_qss(widget, f"#schedule_notice {{ border: 1px solid "
                                  f"{LIGHTS[line.light]}; border-radius: 5px; "
                                  f"}}")
            row.setContentsMargins(10, 6, 8, 6)
        else:
            row.setContentsMargins(2, 1, 2, 1)
            row.setSpacing(8)
            dot = QLabel()
            dot.setPixmap(_dot(line.light) if line.light else QPixmap())
            dot.setFixedWidth(12)
            dot.setContentsMargins(0, 5, 0, 0)
            row.addWidget(dot, 0, Qt.AlignTop | Qt.AlignHCenter)
        column = QVBoxLayout()
        column.setSpacing(0)
        column.addWidget(_text(line.words))
        if line.more:
            column.addWidget(_text(line.more, _DIM))
        if not line.boxed:
            column.addStretch(1)    # beside a button: level with the dot
        row.addLayout(column, 1)
        if line.do is not None:
            row.addWidget(_button(
                line.do.words, line.do.name, lambda: next(
                    now for now, its in self._shown if its is widget
                    ).do.slot()), 0, Qt.AlignVCenter)
        return widget


class _Schedules(QTreeWidget):
    """The list of them. A long name, or many days, is cut short before the
    result is: that is what the list is for."""

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.share_out()

    def share_out(self) -> None:
        header = self.header()
        needs = [max(self.sizeHintForColumn(column),
                     header.sectionSizeHint(column)) for column in range(5)]
        room = self.viewport().width() - needs[LAST] - needs[NEXT]
        left = max(room // 2, room - needs[RESULT])
        flow = min(needs[FLOW], max(left // 2, left - needs[RUNS]))
        header.resizeSection(FLOW, flow)
        header.resizeSection(RUNS, min(needs[RUNS], left - flow))


def _page() -> tuple[QScrollArea, QVBoxLayout]:
    page = QWidget()
    column = QVBoxLayout(page)
    column.setSpacing(5)
    column.setContentsMargins(12, 10, 12, 8)
    area = QScrollArea()
    area.setFrameShape(QFrame.NoFrame)
    area.setWidgetResizable(True)
    area.setWidget(page)
    return area, column


class _Wheelless:
    """Scrolling the page must not change what the pointer happens to be over."""

    def wheelEvent(self, event) -> None:
        event.ignore()


class _Choice(_Wheelless, QComboBox):
    pass


class _Hours(_Wheelless, QSpinBox):
    pass


class _At(_Wheelless, QTimeEdit):
    pass


def _open_file(path: "str | os.PathLike") -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


# ------------------------------------------------------------- when, in a form

class _WhenRow(QWidget):
    """How often, on which days and at what time."""

    def __init__(self, changed: Callable[[], None]) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.kind = _Choice()
        self.kind.setObjectName("schedule_kind")
        self.kind.addItems(["Every day", "Every weekday (Monday to Friday)",
                            "On certain days of the week", "Once a month"])
        row.addWidget(self.kind)
        self.days = []
        for name in DAYS:
            day = QToolButton()
            day.setText(name[:3])
            day.setToolTip(name)
            day.setCheckable(True)
            day.setChecked(name in DAYS[:5])
            theme.set_qss(day, f"QToolButton:checked {{ background: "
                               f"{theme.BUTTON_ACCENT.name()}; color: #ffffff; "
                               f"border-radius: 3px; }}")
            day.toggled.connect(lambda _on: changed())
            self.days.append(day)
            row.addWidget(day)
        self.day = _Choice()
        self.day.setObjectName("schedule_day")
        self.day.addItems([f"on the {schedules._nth(day)}"
                           for day in range(1, 29)] + ["on the last day"])
        row.addWidget(self.day)
        row.addWidget(_text("at", wrap=False))
        self.at = _At()
        self.at.setObjectName("schedule_at")
        self.at.setDisplayFormat("HH:mm")
        row.addWidget(self.at)
        row.addStretch(1)
        self.kind.currentIndexChanged.connect(
            lambda _index: (self._show_days(), changed()))
        self.day.currentIndexChanged.connect(lambda _index: changed())
        self.at.timeChanged.connect(lambda _time: changed())
        self._show_days()

    def _show_days(self) -> None:
        kind = _KINDS[self.kind.currentIndex()]
        for day in self.days:
            day.setVisible(kind == "days")
        self.day.setVisible(kind == "monthly")

    def fill(self, when: When) -> None:
        if when == self.when():     # half of a time may be typed already
            return
        self.kind.setCurrentIndex(_KINDS.index(when.kind))
        for i, day in enumerate(self.days):
            # somebody who wants other days takes some of these away
            day.setChecked(i in (when.days or range(5)))
        self.day.setCurrentIndex((when.day or 29) - 1)
        self.at.setTime(QTime(when.hour, when.minute))
        self._show_days()

    def when(self) -> When:
        kind, at = _KINDS[self.kind.currentIndex()], self.at.time()
        return When(
            kind, at.hour(), at.minute(),
            days=tuple(i for i, day in enumerate(self.days) if day.isChecked())
            if kind == "days" else (),
            day=(self.day.currentIndex() + 1) % 29 if kind == "monthly" else 1)


class _Values(QWidget):
    """The flow's variables, with a value of the schedule's own for each."""

    def __init__(self, changed: Callable[[], None]) -> None:
        super().__init__()
        self._changed = changed
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(4)
        for column, stretch in enumerate((2, 3, 3)):
            self._grid.setColumnStretch(column, stretch)
        self._shown: list = []
        self.edits: dict[str, QLineEdit] = {}

    def fill(self, variables: list, mine: dict[str, str]) -> None:
        """`mine` are the schedule's, for a field that is new. What is in one
        that is there stays: this comes from another thread, and somebody may
        be typing. One that the flow no longer has stays in the list, or nobody
        could take it out."""
        shown = [(var.name, var.value, var.from_wire) for var in variables]
        there = {name for name, _value, _wire in shown}
        shown += [(name, None, None) for name in {**mine, **self.values()}
                  if name not in there]
        if shown != self._shown:
            self._shown = shown
            self._build(mine)
        self.setVisible(bool(shown))

    def set(self, mine: dict[str, str]) -> None:
        for name, edit in self.edits.items():
            if edit.text() != mine.get(name, ""):
                edit.setText(mine.get(name, ""))

    def clear(self) -> None:
        """For another flow, whose variables can have the same names."""
        self._shown = []
        self._build({})

    def _build(self, mine: dict[str, str]) -> None:
        before, self.edits = self.edits, {}
        stay = [before[name] for name, *_ in self._shown if name in before]
        while self._grid.count():
            part = self._grid.takeAt(0).widget()
            if part not in stay:
                part.deleteLater()
        for column, words in enumerate(("Variable", "In the flow",
                                        "For this schedule")):
            self._grid.addWidget(_text(words, _DIM), 0, column)
        for row, (name, value, wire) in enumerate(self._shown, 1):
            self._grid.addWidget(_text(name), row, 0)
            self._grid.addWidget(_text(
                "not in the flow any more" if value is None
                else f"comes from {wire}" if wire
                else "(hidden)" if secrets.is_secret_value(name, value)
                else value, _DIM if value is None or wire else _BODY), row, 1)
            edit = before.get(name)
            if edit is None:
                edit = QLineEdit(mine.get(name, ""))
                edit.setObjectName(f"schedule_value_{name}")
                edit.setPlaceholderText("as in the flow")
                edit.textChanged.connect(lambda _text: self._changed())
            given = bool(wire) and not edit.text()
            edit.setEnabled(not given)
            edit.setToolTip(wrapped_tooltip(
                f"{wire} hands the values over, and those come before anything "
                f"that is set here.") if given else "")
            self._grid.addWidget(edit, row, 2)
            self.edits[name] = edit
        for one, after in pairwise(self.edits.values()):
            QWidget.setTabOrder(one, after)

    def values(self) -> dict[str, str]:
        return {name: edit.text() for name, edit in self.edits.items()
                if edit.text()}


# ------------------------------------------------------------------ this flow

class _FlowTab:
    """The page for the flow that is open. `dialog` carries out the orders."""

    def __init__(self, dialog: "ScheduleDialog") -> None:
        self._dialog = dialog
        self.kept: Optional[Schedule] = None    # as it is saved, if it is
        self._draft: Optional[Schedule] = None  # one that is not yet
        self._path = ""             # the file all this is about
        #: what is to be said of the one before, if its form was changed
        self.let_go = ""
        self.flow: Optional[_Flow] = None
        self.plan: Optional[_Plan] = None
        self.asked_page = ""
        self._reads, self._plans = 0, 0
        #: the file is being looked at; and it has to be looked at once more
        self._reading = self._again = False
        #: it was saved, and what is in `flow` is from before that
        self._behind = False
        self._last_run: Optional[Path] = None   # the last one that is over
        #: the time that `plan` is made for: a file can have the day in its name
        self._due: Optional[datetime] = None
        self._filling = False
        self._launch = None         # what the line for cron starts
        self._new_line = False      # that cron hasn't been given yet

        self.area, column = _page()
        self._headline = _text("", _BODY + "font-size: 10pt; "
                                           "font-weight: 600;")
        self._headline.setObjectName("schedule_headline")
        self._about = _text("", _DIM)
        self._about.setObjectName("schedule_about")
        self._notices = _Stack()
        self._notices.setObjectName("schedule_notices")
        for part in (self._headline, self._about, self._notices):
            column.addWidget(part)

        self._form = QWidget()
        form = QVBoxLayout(self._form)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(5)
        column.addWidget(self._form)
        column.addStretch(1)
        self._build_when(form)
        self._values_head = _head("With these values")
        self._values = _Values(self._on_form)
        self._fixed = _text("", _DIM)
        for part in (self._values_head, self._values, self._fixed):
            form.addWidget(part)
        self._makes = _Stack()
        self._makes.setObjectName("schedule_makes")
        form.addWidget(_head("What it makes"))
        form.addWidget(self._makes)
        self._held_head = _head("What does not run as usual")
        self._held = _Stack()
        self._held.setObjectName("schedule_held")
        form.addWidget(self._held_head)
        form.addWidget(self._held)
        self._build_fails(form)

        self._timer = QTimer(self.area)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self._replan())

    def _build_when(self, form: QVBoxLayout) -> None:
        form.addWidget(_head("When"))
        self._when = _WhenRow(self._on_form)
        form.addWidget(self._when)
        self._echo = _text("", _BODY + "font-weight: 600;")
        self._echo.setObjectName("schedule_echo")
        form.addWidget(self._echo)
        self._catch_up = QCheckBox("If the PC is off or asleep then, run as "
                                   "soon as it is back on")
        self._catch_up.setObjectName("schedule_catch_up")
        self._wake = QCheckBox("Wake the PC for it")
        self._wake.setObjectName("schedule_wake")
        self._wake.setToolTip(wrapped_tooltip(
            "From sleep. A PC that is off stays off, and some are set never "
            "to be woken by a timer."))
        for box in (self._catch_up, self._wake):
            box.setVisible(has_task_scheduler())
            box.toggled.connect(lambda _on: self._on_form())
            form.addWidget(box)
        form.addWidget(_text(
            "The PC has to be on and you signed in to Windows. The screen may "
            "be locked, and flograph need not be open."
            if has_task_scheduler() else
            "The PC has to be on. flograph need not be open, and nobody need "
            "be signed in. A time at which it is off or asleep is left out.",
            _DIM))
        self._cron = QWidget()
        cron = QGridLayout(self._cron)
        cron.setContentsMargins(0, 6, 0, 0)
        self._cron_words = _text("")
        self._cron_line = QLineEdit()
        self._cron_line.setObjectName("schedule_cron_line")
        self._cron_line.setReadOnly(True)
        self._cron_line.setFont(QFontDatabase.systemFont(
            QFontDatabase.FixedFont))
        self._copy = _button("Copy", "copy", self._dialog.copy_line)
        cron.addWidget(self._cron_words, 0, 0, 1, 2)
        cron.addWidget(self._cron_line, 1, 0)
        cron.addWidget(self._copy, 1, 1)
        cron.addWidget(_text("The command crontab -e opens the list it goes "
                             "in. The line stays the same when only the "
                             "values change.", _DIM), 2, 0, 1, 2)
        self._cron.setVisible(not has_task_scheduler())
        form.addWidget(self._cron)

    def _build_fails(self, form: QVBoxLayout) -> None:
        form.addWidget(_head("If it fails"))
        self._who_tells = _text("", _DIM)
        self.tells(windows=has_task_scheduler())
        form.addWidget(self._who_tells)
        self._note = QCheckBox("Put a note beside the old report, for the "
                               "people who wait for it")
        self._note.setObjectName("schedule_note")
        self._note.setToolTip(wrapped_tooltip(
            "A small text file by the name of the report, ending in NOT "
            "UPDATED, that says how old the report is. It goes away with the "
            "next run that works."))
        self._note.toggled.connect(lambda _on: self._on_form())
        form.addWidget(self._note)
        row = QHBoxLayout()
        self._limited = QCheckBox("Stop it after")
        self._limited.setObjectName("schedule_limited")
        self._limited.toggled.connect(lambda _on: self._on_form())
        self._hours = _Hours()
        self._hours.setObjectName("schedule_hours")
        self._hours.setRange(1, 72)
        self._hours.valueChanged.connect(lambda _hours: self._on_form())
        row.addWidget(self._limited)
        row.addWidget(self._hours)
        row.addWidget(_text("hours", wrap=False))
        row.addStretch(1)
        form.addLayout(row)

    def tells(self, windows: bool) -> None:
        """Whether Windows shows a notice of a run that fails."""
        self._who_tells.setText(
            "The steps after it don't run, so the files they make stay as "
            "they were. " + ("Windows shows a notice, and this window says "
                             if windows else "This window says ")
            + "which step stopped and why.")

    # -------------------------------------------------------------- the form

    def _fill(self, one: Schedule) -> None:
        self._filling = True
        self._when.fill(one.when)
        self._catch_up.setChecked(one.catch_up)
        self._wake.setChecked(one.wake)
        self._note.setChecked(one.note)
        self._limited.setChecked(bool(one.limit_minutes))
        hours = -(-(one.limit_minutes or 240) // 60)
        if self._hours.value() != hours:    # as with the time
            self._hours.setValue(hours)
        if self.plan:
            self._values.fill(self.plan.outline.variables, one.values)
            self._values.set(one.values)
        self._filling = False

    def said(self) -> Optional[Schedule]:
        """The schedule as the form has it now."""
        base = self.kept or self._draft
        if base is None:
            return None
        limit = self._hours.value() * 60 if self._limited.isChecked() else 0
        if limit and base.limit_minutes and (
                -(-base.limit_minutes // 60) * 60 == limit):
            limit = base.limit_minutes      # 90 minutes, made elsewhere
        # before the flow is read there are no fields for the values
        values = (self._values.values() if self.plan else dict(base.values))
        return replace(base, when=self._when.when(), values=values,
                       catch_up=self._catch_up.isChecked(),
                       wake=self._wake.isChecked(),
                       note=self._note.isChecked(), limit_minutes=limit)

    @property
    def changed(self) -> bool:
        return self.kept is not None and self._touched

    @property
    def _touched(self) -> bool:
        """Whether the form says something else than it was filled with, for a
        flow that isn't scheduled yet too."""
        said, base = self.said(), self.kept or self._draft
        return said != base and (
            replace(said, when=base.when) != base
            or not schedules.same_times(said.when, base.when))

    @property
    def ready(self) -> bool:
        """The flow is saved, and has been read as it is now."""
        return bool(self.plan and self.flow and not self.flow.why_not
                    and not self._behind)

    @property
    def makes_nothing(self) -> bool:
        """Every run of it would count as failed."""
        found = self.plan.outline if self.plan else Outline()
        return not (found.makes or found.sends or found.own_code)

    def _on_form(self) -> None:
        if self._filling:
            return
        self._show_echo()
        self._timer.start(REPLAN_MS)
        self._dialog.sync_buttons()

    def _show_echo(self) -> None:
        when, one = self._when.when(), self._dialog.standing_here()
        often = schedules.often(when)
        words = (f"{often}." if often and self.kept and self.kept.paused else
                 schedules.in_words(when, datetime.now()))
        if one is not None and often and (
                one.trouble in ("times", *STILL) or self.kept is not None
                and not schedules.same_times(when, self.kept.when)):
            words = f"When you save it: {lower_first(words)}"
        self._echo.setText(words)
        self._hours.setEnabled(self._limited.isChecked())
        self._show_cron()

    # -------------------------------------------------------------- the flow

    def follow(self, saved: bool = False) -> None:
        """Look at what is open now, and read it if that is another file or
        another state of it. `saved`: it is another state."""
        path = self._dialog.flow_path()
        if path != self._path:
            self.let_go = (f"Your changes to the schedule of "
                           f"{Path(self._path).stem} weren't saved."
                           if self._touched and not self._dialog._busy
                           else "")
            self._path = path
            self._reads += 1        # an answer about the other one is no use
            self._reading = self._behind = self._new_line = False
            self.flow = self.plan = self.kept = None
            self._values.clear()
            self._draft = schedules.new(
                path, When("weekdays", 7, 30)) if path else None
            if self._draft:
                self._fill(self._draft)
            self._take_standing()
            self._dialog.another_flow(self.let_go)
        self._behind = self._behind or saved
        if path:
            self._read()
        self.show()

    def _read(self) -> None:
        """On the thread, the question whether there is anything new included:
        the drive it is on may be asleep, or gone."""
        self._again = self._reading
        if self._reading:
            return
        self._reading = True
        self._reads += 1
        this, path = self._reads, self._path

        def done(flow: Optional[_Flow], refused: str) -> None:
            if this != self._reads or not shiboken6.isValid(self.area):
                return
            self._reading = False
            if refused:
                flow = _Flow(path, why_not=refused)
            self.flow = flow or self.flow
            if self._again:
                self._read()
            else:
                self._behind = False
            if flow is None:
                self._dialog.sync_buttons()
            elif flow.why_not:
                self.show()
            else:
                self._replan()
        windows_tasks.ask(done, _read_flow, path, self._dialog.registry(),
                          self.flow and self.flow.written)

    def _replan(self) -> None:
        said = self.said()
        if said is None or self.flow is None or self.flow.why_not:
            return
        self._plans += 1
        this, self._due = self._plans, self._next()

        def done(plan: Optional[_Plan], refused: str) -> None:
            if this != self._plans or not shiboken6.isValid(self.area):
                return
            if plan is None:
                self.flow.why_not = refused
            else:
                self.plan = plan
                self._values.fill(plan.outline.variables,
                                  (self.kept or self._draft).values)
            self.show()
        windows_tasks.ask(done, _plan, self.flow, said.values, self._due,
                          self.kept)

    def _next(self) -> Optional[datetime]:
        said = self.said()
        return said and schedules.next_due(said.when, datetime.now())

    def standing_changed(self) -> None:
        """What is known of the schedules has been read again, or the window
        was opened again, on another day perhaps."""
        if self._take_standing() or self._next() != self._due:
            self._replan()
        self.show()

    def _take_standing(self) -> bool:
        """Whether the schedule, or what is known of its runs, is another one
        now. What somebody has changed in the form stays there: this comes from
        another thread, at any moment."""
        one = self._dialog.standing_here()
        kept = one.schedule if one and one.trouble != "newer" else None
        run = one.run if one else None
        last = run.path if run and run.outcome != RUNNING else self._last_run
        new = kept != self.kept or last != self._last_run
        self._last_run = last
        if kept is None and self.kept is not None:
            self._draft = replace(self.kept, id=schedules.new(
                self.kept.flow, self.kept.when).id, paused=False)
        elif kept != self.kept:
            self._fill(_merged(self.kept or self._draft, self.said(), kept))
        self.kept = kept
        return new

    def saved(self, said: Schedule) -> None:
        """What was in the form then is what is saved now."""
        if _same(self._path, said.flow):
            self.kept = said

    # -------------------------------------------------------------- showing

    def show(self) -> None:
        path, one = self._dialog.flow_path(), self._dialog.standing_here()
        self._headline.setText(self._headline_words(path, one))
        about = self._about_words(path, one)
        self._about.setText(about)
        self._about.setVisible(bool(about))
        self._notices.fill([_notice(*said) for said in
                            self._what_to_know(path, one)])
        # while it is read again after a save, what was there stays
        readable = self.plan is not None and not (
            self.flow and self.flow.why_not) and not (
            one and one.trouble == "newer")
        self._form.setVisible(readable)
        if readable:
            self._show_plan()
        self._show_echo()
        self._dialog.sync_buttons()

    def _headline_words(self, path: str, one: Optional[Standing]) -> str:
        if not path:
            return "Save this flow first."
        name = Path(path).stem
        if one is None:
            return (name if self._dialog.waits() or
                    self._dialog.why_not_looked() else
                    f"{name} is not scheduled.")
        if one.trouble == "newer":
            return f"{name} has a schedule."
        if one.schedule.paused:
            return f"{name} is paused."
        if one.trouble == "flow":
            return f"{name} can't run by itself just now."
        if one.trouble == "unasked" or (
                one.trouble not in STILL and not has_task_scheduler()):
            return f"{name} has a schedule."
        if one.trouble == "file":
            return f"{name} does not run by itself yet."
        if one.trouble in STILL:
            return f"{name} does not run by itself any more."
        return f"{name} runs by itself on this PC."

    def _about_words(self, path: str, one: Optional[Standing]) -> str:
        if not path or one is not None and one.result.light == "red":
            return ""               # a notice says it
        if self._dialog.waits():
            return self._dialog.waits()
        if self.plan is None and not (self.flow and self.flow.why_not):
            return "Reading the flow…"
        if one is not None and one.trouble == "newer":
            return ""
        if one is None:
            return (f"Choose when, and "
                    f"{'Windows' if has_task_scheduler() else 'cron'} runs it "
                    f"for you. The saved flow isn't changed by it: opening it "
                    f"shows the results you saved last.")
        run = one.run
        if run is None or run.started is None:
            return one.result.words
        if one.result.kind == "running":
            return one.result.words
        words = (schedules._how_it_went(run) if one.schedule.paused
                 else one.result).words
        return (f"Last run: "
                f"{schedules.moment_in_words(run.started, datetime.now())}. "
                f"{words}")

    def _what_to_know(self, path: str, one: Optional[Standing]
                      ) -> Iterator[tuple]:
        dialog = self._dialog
        if not path:
            yield "amber", dialog.why_no_file(), _Do(
                "Save As…", "save_as", dialog.save_flow)
            return
        if dialog.why_not_looked():
            yield "red", dialog.why_not_looked()
        if one is not None and one.trouble:
            yield (*_about_trouble(one), dialog.mend(one))
        if self.flow is not None and self.flow.why_not:
            if one is None or one.trouble != "flow":
                yield "red", self.flow.why_not
            return
        if self.plan and self.plan.outline.refused:
            yield "red", (f"As it is, no run would start. "
                          f"{_sentence(self.plan.outline.refused)}")
        if dialog.has_changes():
            saved = self.flow and schedules.moment_in_words(
                datetime.fromtimestamp(self.flow.written / 1e9),
                datetime.now())
            yield "amber", (
                f"You have changes that aren't saved. The schedule "
                f"{'runs' if one else 'will run'} the file as it was last "
                f"saved{f', {saved}' if saved else ''}."
            ), _Do("Save Flow", "save_flow", dialog.save_flow)
        if one is not None and one.result.light == "red":
            yield "red", (_in_full(one)), _Do(
                "See More", "see_more",
                lambda: dialog.open_at(True, one.schedule.id))
        if one is not None and self.plan and self.plan.missed:
            that, it = (("those", "them") if self.plan.missed[1:]
                        else ("that", "it"))
            yield "amber", (
                f"The schedule counts on {_listed(self.plan.missed)}, and this "
                f"flow no longer makes {that}. A run without {it} counts as "
                f"made in part, until you save the schedule again."), _Do(
                "Save Schedule", "expect_less", dialog.start)

    def _show_plan(self) -> None:
        plan, said = self.plan, self.said()
        found = plan.outline
        self._values_head.setVisible(not self._values.isHidden())
        fixed = self._fixed_words(found, said.values)
        self._fixed.setText(fixed)
        self._fixed.setVisible(bool(fixed))
        self._makes.fill(list(self._what_it_makes(plan)))
        self._held.fill(_at_most([  # the ones that cost a file come first
            _Line("amber", *_about_held(one, plan))
            for one in sorted(found.held, key=lambda one: not one.makes)]))
        self._held_head.setVisible(bool(found.held))
        self._note.setVisible(bool(plan.reports))

    @staticmethod
    def _fixed_words(found: Outline, mine: dict[str, str]) -> str:
        fixed = [(var.name, mine.get(var.name, var.value).strip())
                 for var in found.variables if not var.from_wire]
        return " ".join(f"{name} stays {value} at every run."
                        for name, value in fixed if _ONE_DAY.fullmatch(value))

    def _what_it_makes(self, plan: _Plan) -> Iterator[_Line]:
        found = plan.outline
        yield from _at_most([
            _Line("grey", f"{one.label}: {one.what}", _where(one))
            for one in found.makes])
        yield from _at_most([
            _Line("amber", f"{one.label} {one.what}",
                  "With nobody at the PC they stay there, unsent.")
            if one.node_id in plan.drafts else
            _Line("grey", f"{one.label} {one.what}",
                  "It does so at every run, Run Now included.")
            for one in found.sends])
        own = found.own_code
        if len(own) > OWN_CODE_NAMED:
            names = _listed([*(one.label for one in own[:OWN_CODE_NAMED]),
                             f"{len(own) - OWN_CODE_NAMED} more"])
            yield _Line("grey", f"{len(own)} steps run your own code: {names}",
                        "What they write or send isn't listed.")
        else:
            for one in own:
                yield _Line("grey", f"{one.label} runs your own code",
                            "What it writes or sends isn't listed.")
        for label in plan.watched:
            yield _Line("grey", f"{label} looks for new files",
                        "The files this run takes count as seen, so flograph "
                        "won't show them when you open the flow.")
        nothing = not (found.makes or found.sends)
        pages = [page for page in self._dialog.unsaved_pages()
                 if nothing or page.id == self.asked_page]
        if self.makes_nothing and any(one.makes for one in found.held):
            yield _Line("amber", "Nothing: the steps that save something don't "
                                 "run.", "What keeps them from it is listed "
                                         "below.")
        elif self.makes_nothing and not pages:
            yield _Line("amber", "Nothing yet: no step in this flow saves a "
                                 "file.",
                        "If you have just added one, save the flow."
                        if self._dialog.has_changes() else
                        "Add one that does, such as Write CSV, Write Excel or "
                        "Save Report, and save the flow.")
        for page in pages:
            yield _Line("amber", f"No step saves the report page {page.title}",
                        "A Save Report step does, at every run.",
                        _Do("Add a Save Report Step", "add_report",
                            lambda id=page.id:
                            self._dialog.add_report_step(id)))

    # ----------------------------------------------------- where cron does it

    def set_command(self, launch) -> None:
        self._launch = launch
        self._show_cron()

    def _show_cron(self) -> None:
        if has_task_scheduler() or self.said() is None:
            return
        said, line, words = self.said(), "", (
            "On this system cron makes the schedule. Add this line:")
        if self.kept is not None:
            words = "The line that has cron run it:"
            if self._new_line or not schedules.same_times(said.when,
                                                          self.kept.when):
                words = ("The times are in the line for cron. Put this one in "
                         "place of the old one:")
        try:
            if self._launch is not None:
                line = schedules.cron_line(said, self._launch)
        except ValueError as exc:
            words = str(exc)
        self._cron_words.setText(words)
        if line != self._cron_line.text():      # or what is selected in it goes
            self._cron_line.setText(line)
            self._cron_line.setCursorPosition(0)
        self._copy.setEnabled(bool(line) and self.ready)

    def line_is(self, new: bool) -> None:
        """Whether cron has an old line until somebody puts in this one."""
        self._new_line = new

    @property
    def cron_line(self) -> str:
        return self._cron_line.text()


# -------------------------------------------------------------- in plain words

def _listed(words: list[str]) -> str:
    return schedules.listed(list(words))


def _sentence(words: str) -> str:
    return words[:1].upper() + words[1:].rstrip(".") + "."


def _in_full(one: Standing) -> str:
    """How the last run went, with when that was."""
    if one.run is None or one.run.started is None or (
            one.result.kind == "did_not_run"):
        return one.result.words
    started = schedules.moment_in_words(one.run.started, datetime.now())
    return f"The last run, {started}: {one.result.words}"


def _about_trouble(one: Standing) -> tuple[str, str]:
    return _LIGHTS[one.trouble] or "amber", one.words


def _where(one: Makes) -> str:
    """Where a file goes, and what comes of the last one."""
    if not one.path:
        return "It has no file name yet, so the run stops there."
    path = _path_words(one.path)
    words = {"new": f"Next: {path}, a new file each time",
             "over": f"{path}, written over at every run",
             "adds": f"{path}, each run adds to it",
             "parts": f"{path}. Only the folders for the values in its table "
                      f"are replaced",
             "fails": f"{path}. It stops if that file is there already"
             }[one.each_time]
    if one.relative:
        words += ". No folder is set for it, so it goes beside the flow"
    return words


def _about_held(one: Held, plan: _Plan) -> tuple[str, str]:
    """A step that isn't run as it is in the window, and what that means."""
    words = f"{one.label} {one.words}"
    if one.why == "bypassed":
        return words, "It hands on what it is given, and makes nothing itself."
    if one.why == "frozen" or one.saved_from is not None:
        what = ("what it read" if one.node_id in plan.readers else
                "the result it gave")
        since = (f" {schedules.day_in_words(one.saved_from, datetime.now())}"
                 if one.saved_from else " last")
        who = ("The report goes on using" if one.node_id in plan.under_report
               else "Every run uses")
        return words, f"{who} {what}{since}."
    below = ("" if not one.below else " and the step below it" if one.below == 1
             else f" and the {one.below} steps below it")
    made = f" Not made: {', '.join(one.makes)}." if one.makes else ""
    return words, f"It{below} {'are' if below else 'is'} left out.{made}"


def _lines_of(run: Run) -> Iterator[_Line]:
    """What happened in one run, in its own words."""
    after = ""
    if run.not_reached:
        steps = f"{run.not_reached} step{'s' * (run.not_reached != 1)}"
        after = (f"{steps} after it {'was' if run.not_reached == 1 else 'were'} "
                 f"not reached.")
    why = {one.node_id: one.says for one in run.left_out}
    for lines in (
            [_Line("red", f"{one.label} stopped: {one.says}",
                   after if one is run.failed[0] else "")
             for one in run.failed],
            [_Line("amber", f"{label or id} was not made",
                   f"It {why[id]}." if id in why else "")
             for id, label in run.not_made],
            [_Line("amber", f"{one.label} left something out", one.says)
             for one in run.lost],
            [_Line("amber" if one.behind else "grey",
                   f"{one.label} was not run: its saved result"
                   + (f" from {runlog.day_in_words(one.when)}" if one.when
                      else "") + " was used",
                   "Its settings, or something above it, have changed since."
                   if one.behind else
                   "The file it came from has changed since.")
             for one in run.saved if one.changed or one.behind]):
        yield from _at_most(lines, "Open Log names them all.")
    made = list(dict.fromkeys(one.path for one in run.wrote))
    shown = made if len(made) <= SHOWN_FILES else made[:SHOWN_FILES - 1]
    for path in shown:
        yield _Line("green", f"Made {_path_words(path)}")
    if made[len(shown):]:
        yield _Line("green", f"Made {len(made) - len(shown):,} more files",
                    "Open Log names them all.")
    yield from _at_most([
        _Line("", f"A note stands beside the old report: {_path_words(path)}")
        for path in run.notes])
    if run.outcome == RUNNING:
        yield _Line("grey", _how_far(run) or "No step of it has started yet.")
    elif not (run.failed or run.not_made or run.wrote or run.lost) or (
            run.outcome == runlog.STOPPED):
        yield _Line("red" if run.outcome not in GOOD else "green",
                    run.sentence or "It worked.")


def _how_far(run: Run) -> str:
    """Of one that is still going."""
    at = runlog.names_in_words(step.label for step in run.at_work())
    done = sum(bool(step.outcome) for step in run.steps)
    return " ".join(filter(None, [
        at and f"{at} is at work.",
        done and f"{done} step{'s' * (done != 1)} done."]))


def _how_it_ended(run: Run) -> str:
    took = runlog.span_in_words(run.seconds)
    return {"running": "still running",
            "worked": f"worked, in {took}", "amber": f"worked, in {took}",
            "nothing": f"made nothing, in {took}",
            "stopped": "stopped in the middle"}.get(
        run.outcome, f"failed after {took}")


def _before_that(history: list[Run], now: datetime) -> str:
    """How it had been doing, for a run that went wrong."""
    if history[0].outcome in (*GOOD, RUNNING) or len(history) < 2:
        return ""
    times = next((n for n, run in enumerate(history[1:])
                  if run.outcome not in GOOD), len(history) - 1)
    if not times:
        return ""
    last = schedules.moment_in_words(history[1].started, now)
    return (f"Before that it worked, {last}." if times == 1 else
            f"Before that it worked {times} times in a row, last {last}.")


# ----------------------------------------------------------- all on this PC

FLOW, RUNS, LAST, RESULT, NEXT = range(5)
_ID = Qt.UserRole
_SHORT = {"lost": "Can't be read", "newer": "Made by a newer flograph",
          "flow": "The flow is gone", "task": "No longer in Windows",
          "file": "Not in Windows yet", "odd": "Can't be read in Windows",
          "renamed": "This PC has another name now",
          "gone": "Its flograph is gone", "moved": "Its schedule has moved",
          "program": "Runs another flograph",
          "switched": "Switched off in Windows"}


class _PcTab:
    """Every schedule there is, and what became of the one selected."""

    def __init__(self, dialog: "ScheduleDialog") -> None:
        self._dialog = dialog
        self._reads = 0
        self._about_id = ""         # whose runs are shown below the list
        #: the runs of the selected one, the newest first
        self.history: list[Run] = []
        self._earlier_shown: list[tuple] = []
        self.area, column = _page()
        self._headline = _text("", _BODY + "font-size: 10pt; "
                                           "font-weight: 600;")
        self._headline.setObjectName("schedules_headline")
        self._about = _text("Open a flow, and say when in the tab This Flow.",
                            _DIM)
        self._why_not = _Stack()
        column.addWidget(self._headline)
        column.addWidget(self._about)
        column.addWidget(self._why_not)
        self.list = self._tree(_Schedules(), "schedules_list", [
            "Flow", "Runs", "Last run", "Result", "Next run"], RESULT)
        for long in (FLOW, RUNS):
            self.list.header().setSectionResizeMode(long, QHeaderView.Fixed)
        self.list.currentItemChanged.connect(lambda *_items: self._chosen())
        self.list.itemDoubleClicked.connect(
            lambda *_item: dialog.open_flow())
        column.addWidget(self.list)
        self._head = _head("")
        self._head.setObjectName("schedule_last_run")
        self._lines = _Stack()
        self._lines.setObjectName("schedule_details")
        column.addWidget(self._head)
        column.addWidget(self._lines)
        self._earlier_head = _head("Earlier runs")
        self.earlier = self._tree(QTreeWidget(), "schedule_earlier_runs", [
            "When", "How long", "Result"], 2)
        self.earlier.setToolTip("Double-click to open the log")
        self.earlier.itemActivated.connect(lambda *_item: dialog.open_log())
        column.addWidget(self._earlier_head)
        column.addWidget(self.earlier)
        column.addStretch(1)
        for part in (self.list, self._head, self._lines, self._earlier_head,
                     self.earlier):
            part.hide()

    @staticmethod
    def _tree(tree: QTreeWidget, name: str, titles: list[str], wide: int
              ) -> QTreeWidget:
        tree.setObjectName(name)
        tree.setRootIsDecorated(False)
        tree.setUniformRowHeights(True)
        tree.setHeaderLabels(titles)
        tree.setTextElideMode(Qt.ElideRight)
        tree.setIconSize(QSize(10, 10))
        header = tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(wide, QHeaderView.Stretch)
        header.setSectionsMovable(False)
        copy_on_ctrl_c(tree)
        return tree

    @staticmethod
    def _fit(tree: QTreeWidget, most: int) -> None:
        """As high as its rows, up to so many. The page scrolls, and a list
        that scrolls as well catches the wheel."""
        rows = max(1, min(tree.topLevelItemCount(), most))
        row = tree.sizeHintForRow(0)
        tree.setFixedHeight(tree.header().sizeHint().height() + rows * row
                            + 2 * tree.frameWidth() + 2)

    def fill(self, known: list[Standing], why_not: str) -> None:
        chosen, now = self.chosen_id(), datetime.now()
        bar = self.list.verticalScrollBar()
        at = bar.value()
        self._why_not.fill([_notice("red", why_not)] if why_not else [])
        mine = [one for one in known if one.is_ours]
        self._headline.setText(self._dialog.waits() or self._how_many(mine))
        self._about.setVisible(not (mine or why_not or self._dialog.waits()))
        self.list.blockSignals(True)
        self.list.clear()
        for one in known:
            self.list.addTopLevelItem(self._row(one, now))
        self.list.blockSignals(False)
        self._fit(self.list, 8)
        self.list.share_out()
        self.list.setVisible(bool(known))
        self.choose(chosen or next(
            (one.schedule.id for one in known if one.needs_a_look),
            known[0].schedule.id if known else ""))
        if chosen and chosen == self.chosen_id():
            self.list.doItemsLayout()       # or there is nowhere to scroll yet
            bar.setValue(at)

    @staticmethod
    def _how_many(mine: list[Standing]) -> str:
        """Of this PC's, how many do run, and what is with the others."""
        bad = sum(one.needs_a_look for one in mine)
        paused = sum(one.schedule.paused and not one.needs_a_look
                     for one in mine)
        run = sum(not one.schedule.paused and one.trouble not in STILL
                  for one in mine)
        return " ".join(filter(None, [
            "Windows can't be asked just now which flows run by themselves."
            if any(one.trouble == "unasked" for one in mine) else
            "No flow runs by itself on this PC." if not run else
            "1 flow runs by itself on this PC." if run == 1 else
            f"{run} flows run by themselves on this PC.",
            paused and f"{paused} {'is' if paused == 1 else 'are'} paused.",
            bad and f"{bad} need{'s' * (bad == 1)} a look."]))

    def _row(self, one: Standing, now: datetime) -> QTreeWidgetItem:
        schedule, run = one.schedule, one.run
        due = (one.task.next_run if one.trouble == "times" and one.task else
               schedules.next_due(schedule.when, now))
        row = QTreeWidgetItem([
            schedule.name,
            "" if one.trouble in ("lost", "newer") else schedules.often(
                one.times) if one.times else "As set in Windows",
            short_moment(run.started, now) if run and run.started
            else "never" if one.is_ours and one.trouble != "lost" else "",
            _SHORT.get(one.trouble) or one.result.words.rstrip("."),
            "" if one.trouble in (*_SHORT, "unasked") or not one.is_ours
            else "paused" if schedule.paused
            else short_moment(due, now) if due else ""])
        row.setData(FLOW, _ID, schedule.id)
        row.setIcon(RESULT, _dot_icon(one.light))
        row.setToolTip(FLOW, schedule.flow)
        row.setToolTip(RUNS, row.text(RUNS))
        row.setToolTip(RESULT, wrapped_tooltip(" ".join(filter(None, (
            one.words, one.result.words)))))
        wide = self.list.fontMetrics().horizontalAdvance(row.text(RESULT))
        row.setSizeHint(RESULT, QSize(wide + 30, 24))   # with the dot
        if not one.is_ours:
            for column in range(5):
                row.setForeground(column, theme.skin_color(QColor("#9ca3af")))
        return row

    def chosen_id(self) -> str:
        item = self.list.currentItem()
        return item.data(FLOW, _ID) if item else ""

    def choose(self, id: str) -> None:
        rows = [self.list.topLevelItem(i)
                for i in range(self.list.topLevelItemCount())]
        self.list.blockSignals(True)
        self.list.setCurrentItem(next(
            (row for row in rows if row.data(FLOW, _ID) == id),
            rows[0] if rows else None))
        self.list.blockSignals(False)
        self._chosen()

    def _chosen(self) -> None:
        """Read the runs of the one that is selected now."""
        self._reads += 1
        this, one = self._reads, self._dialog.chosen()
        id = one.schedule.id if one else ""
        if id != self._about_id:    # what is there is about another one
            self._about_id = id
            self._show_history(None)
        self._dialog.sync_buttons()
        if one is None:
            return

        def done(history, _refused: str) -> None:
            if this == self._reads and shiboken6.isValid(self.area):
                self._show_history(history or [])
                self._dialog.sync_buttons()
        windows_tasks.ask(done, _history, one.schedule.flow, one.schedule.id)

    def _show_history(self, its: Optional[list[Run]]) -> None:
        """None until its runs have been read."""
        self.history = history = its or []
        one, now = self._dialog.chosen(), datetime.now()
        lines = []
        if one is not None and one.trouble:
            lines.append(_Line(*_about_trouble(one),
                               do=self._dialog.mend(one)))
        if one is not None and one.result.kind == "did_not_run":
            lines.append(_Line("red", one.result.words,
                               self._what_windows_says(one)))
        if one is not None and not one.is_ours:
            lines.append(_Line("grey", one.result.words,
                               "Its runs can be seen there."))
        if history:
            run = history[0]
            lines += _lines_of(run)
            if before := _before_that(history, now):
                lines.append(_Line("", before))
        self._head.setText("" if one is None else (
            f"{one.schedule.name}, "
            f"{schedules.moment_in_words(history[0].started, now)}: "
            f"{_how_it_ended(history[0])}" if history and history[0].started
            else one.schedule.name if its is None
            or one.trouble in ("lost", "newer") or not one.is_ours
            else f"{one.schedule.name} has not run yet."))
        self._head.setVisible(one is not None)
        self._lines.fill(lines)
        self._show_earlier([
            (run.path, short_moment(run.started, now) if run.started else "",
             runlog.span_in_words(run.seconds), schedules._how_it_went(run))
            for run in history[1:]])

    def _show_earlier(self, runs: list[tuple]) -> None:
        """While another run goes on, this comes every second, and somebody may
        have one of them selected."""
        if runs == self._earlier_shown:
            return
        row = self._earlier_row()
        chosen = self._earlier_shown[row][0] if row is not None else None
        self._earlier_shown = runs
        self.earlier.clear()
        for path, started, took, how in runs:
            row = QTreeWidgetItem([started, took, how.words.rstrip(".")])
            row.setIcon(2, _dot_icon(how.light))
            row.setToolTip(2, wrapped_tooltip(how.words))
            self.earlier.addTopLevelItem(row)
            if path == chosen:
                self.earlier.setCurrentItem(row)
        self._fit(self.earlier, 6)
        for part in (self._earlier_head, self.earlier):
            part.setVisible(bool(runs))

    def _earlier_row(self) -> Optional[int]:
        """Which of the earlier runs is selected."""
        return (self.earlier.currentIndex().row()
                if self.earlier.selectedItems() else None)

    @staticmethod
    def _what_windows_says(one: Standing) -> str:
        """For a time that nothing came of: Windows may know why."""
        task = one.task
        if task is None or task.last_run is None or task.last_result == 0:
            return ""
        return (f"Windows, about {short_moment(task.last_run, datetime.now())}"
                f": {schedules.windows_result_in_words(task.last_result)}")

    def log(self) -> Optional[Path]:
        """Of the earlier run that is selected, or else of the last one."""
        row = self._earlier_row()
        if row is not None:
            return self.history[row + 1].log
        return self.history[0].log if self.history else None


# ------------------------------------------------------------------ the window

@dataclass
class _Started:
    """A run that somebody began in this window."""

    schedule: Schedule
    before: str                     # the last record there was
    process: "Optional[subprocess.Popen]"
    since: float
    run: Optional[Run] = None
    stopping: bool = False


class ScheduleDialog(QDialog):
    """Modeless, and one of it. What it knows of the schedules is `watch`'s."""

    def __init__(self, window, watch: ScheduleWatch) -> None:
        super().__init__(window)
        self.setWindowTitle("Schedule")
        self._window, self._watch = window, watch
        #: what is being waited for, or "" : no other order until then
        self._busy = ""
        #: by flow
        self._started: dict[str, _Started] = {}
        self._polling = False
        #: somebody has had the last word (`_say`) in front of them
        self._seen = True
        #: no answer has come for a while: see `waits`
        self._late = False
        #: what the list was last filled with
        self._listed: Optional[tuple[list[Standing], str, date]] = None

        self._this, self._all = _FlowTab(self), _PcTab(self)
        self._tabs = QTabWidget()
        self._tabs.setObjectName("schedule_tabs")
        self._tabs.addTab(self._this.area, "This Flow")
        self._tabs.addTab(self._all.area, "All on This PC")
        self._tabs.currentChanged.connect(lambda _tab: self._tab_changed())
        self._word = _Stack()       # how the last thing asked for went
        self._word.setObjectName("schedule_word")
        self._word.fill([])
        # down here, where nothing moves away under the pointer when it comes
        self._unsaved = _Stack()
        self._unsaved.setObjectName("schedule_unsaved")
        self._unsaved.fill([_notice(
            "amber", "These changes aren't saved yet. Until then it runs as it "
                     "was saved.")])
        self._unsaved.hide()
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.addWidget(self._tabs, 1)
        layout.addWidget(self._word)
        layout.addWidget(self._unsaved)
        layout.addLayout(self._build_buttons())
        room = QGuiApplication.primaryScreen().availableGeometry()
        # narrower, and the page has to be scrolled sideways
        self.setMinimumWidth(min(700, room.width() - 40))
        self.resize(min(760, room.width() - 40), min(740, room.height() - 60))

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._patience = QTimer(self)
        self._patience.setSingleShot(True)
        self._patience.timeout.connect(self._no_answer)
        watch.changed.connect(self._standings_changed)
        window.undo_stack.cleanChanged.connect(self._later)
        window.undo_stack.indexChanged.connect(self._edited)

    def _build_buttons(self) -> QHBoxLayout:
        self._run = _button("Run Now", "run", self.run_or_stop)
        self._pause = _button("Pause", "pause", self.pause)
        self._remove = _button("Remove", "remove", self.remove)
        self._open = _button("Open Flow", "open", self.open_flow)
        self._log = _button("Open Log", "log", self.open_log,
                            "What the run did, step by step, as a text file")
        self._go = _button("Start Schedule", "start", self.start)
        close = _button("Close", "close", self.close)
        row = QHBoxLayout()
        for button in (self._run, self._pause, self._remove, self._open,
                       self._log):
            row.addWidget(button)
        row.addStretch(1)
        row.addWidget(self._go)
        row.addWidget(close)
        close.setFocus()
        return row

    # ----------------------------------------------------------- what is shown

    def open_at(self, all_of_them: bool = False, id: str = "",
                page: str = "") -> None:
        self._this.asked_page = page
        self._tabs.setCurrentIndex(int(all_of_them))
        if not self.isVisible():
            self.another_flow()
            self.show()
        self.raise_()
        self.activateWindow()
        self._watch.look()
        if self.waits():
            self._late = False
            self._patience.start(PATIENCE_MS)
        self._standings_changed()
        self._seen = True
        if id:
            self._all.choose(id)
        if not has_task_scheduler() and self._this._draft is not None:
            self._ask_for_command()
        self._sync_timer()

    def follow(self, saved: bool = False) -> None:
        """Another flow is open in the window, or this one was saved."""
        if self.isVisible():
            self._this.follow(saved)
            if not has_task_scheduler() and self._this._draft is not None:
                self._ask_for_command()

    def _later(self, *_args) -> None:
        # it says so once more as the main window is taken down
        if self.isVisible() and shiboken6.isValid(self._window.undo_stack):
            self._this.follow()

    def _edited(self, *_args) -> None:
        """On the canvas: a report page, or the step for one, can be gone."""
        if self.isVisible() and shiboken6.isValid(self._window.undo_stack):
            self._this.show()

    def _standings_changed(self) -> None:
        if not self.isVisible():
            return
        known = self._watch.known
        here = sum(one.is_ours for one in known)
        self._tabs.setTabText(1, f"All on This PC ({here})" if here
                              else "All on This PC")
        # with the day: what it calls "today" is so for that day only
        listed = (known, self.waits() or self.why_not_looked(),
                  datetime.now().date())
        if listed != self._listed:
            self._listed = listed
            self._all.fill(known, self.why_not_looked())
        self._this.follow()
        self._this.standing_changed()
        self._see()
        self._sync_timer()

    def _tab_changed(self) -> None:
        self._see()
        self.sync_buttons()

    def _see(self) -> None:
        """Whoever has it in front of them needs no notice about it."""
        if self._tabs.currentIndex() == 1:
            self._watch.seen(self._watch.known)
        elif one := self.standing_here():
            self._watch.seen([one])

    def flow_path(self) -> str:
        """The open flow's file, or "" if it isn't in a project file yet."""
        path = self._window._project_path or ""
        return os.path.abspath(path) if is_project_name(path) else ""

    def why_no_file(self) -> str:
        path = self._window._project_path
        return (f"{Path(path).name} holds the steps alone, without results or "
                f"settings of the window. A schedule needs the project."
                if path else "A schedule runs the file, with nobody there, "
                             "and this flow has none yet.")

    def why_not_looked(self) -> str:
        """That what is shown may be out of date, or ""."""
        why = self._watch.why_not
        return why and (f"The schedules can't be looked at just now, so this "
                        f"may be out of date: {why}")

    def waits(self) -> str:
        """Until the first answer has come nobody knows what is scheduled."""
        if self._watch.looked:
            return ""
        ask = "Asking Windows" if has_task_scheduler() else "Looking up"
        return (f"{ask} what is scheduled…"
                + (f" {NO_ANSWER}" if self._late else ""))

    def _no_answer(self) -> None:
        if self._busy:
            self._say(f"{self._busy} {NO_ANSWER}")
        elif self.waits():
            self._late = True
            self._standings_changed()

    def registry(self):
        return self._window.registry

    def has_changes(self) -> bool:
        return not self._window.undo_stack.isClean()

    def standing_here(self) -> Optional[Standing]:
        return self._watch.of(self.flow_path())

    def chosen(self) -> Optional[Standing]:
        """The one that is selected in the list."""
        id = self._all.chosen_id()
        return next((one for one in self._watch.known
                     if one.schedule.id == id), None)

    def _subject(self) -> Optional[Standing]:
        """The one the buttons are about."""
        return (self.chosen() if self._tabs.currentIndex() == 1
                else self.standing_here())

    def unsaved_pages(self) -> list:
        """The report pages on the canvas that no step saves."""
        graph = self._window.graph
        return [page for page in graph.pages.values()
                if page.kind == "report" and not readers_of(graph, page.id)]

    def sync_buttons(self) -> None:
        listing = self._tabs.currentIndex() == 1
        one, this = self._subject(), self._this
        idle = not (self._busy or self.waits())
        here = one is not None and one.schedule.is_here
        ready = this.ready and not this.plan.outline.refused
        going = self._going(one)
        for button, shown in (
                (self._pause, one is not None or listing),
                (self._remove, one is not None or listing),
                (self._open, listing), (self._log, listing),
                (self._go, not listing and (has_task_scheduler() or
                                            one is not None))):
            button.setVisible(shown)
        self._run.setText("Stop" if going else "Run Now")
        self._run.setToolTip("" if going else wrapped_tooltip(
            "Run the saved flow now, the way the schedule does. What it sends "
            "is really sent."))
        self._run.setEnabled(idle and (going or (
            here and one.trouble not in ("lost", "newer", "flow", "gone",
                                         "moved"))
            if one is not None or listing else ready))
        self._pause.setText("Resume" if one and one.schedule.paused
                            else "Pause")
        self._pause.setEnabled(idle and here and one.trouble not in (
            "lost", "newer", "task", "file", "odd"))
        self._remove.setEnabled(idle and one is not None and not going)
        self._remove.setToolTip(wrapped_tooltip(
            "It is running now. Press Stop first, or wait until it is over.")
            if going else "")
        self._open.setEnabled(idle and one is not None and one.trouble not in (
            "lost", "flow"))
        self._log.setEnabled(self._all.log() is not None)
        self._go.setText("Start Schedule" if one is None else "Save Schedule")
        self._go.setEnabled(idle and ready and (
            not this.makes_nothing if one is None else
            one.trouble != "newer" and (this.changed or bool(one.trouble))))
        self._show_unsaved(not listing and this.changed)

    def _show_unsaved(self, there: bool) -> None:
        one, new = self.standing_here(), there and self._unsaved.isHidden()
        runs = one is not None and not one.schedule.paused and (
            one.trouble not in ("times", *STILL))
        if there:
            self._unsaved.fill([_notice(
                "amber", "These changes aren't saved yet."
                + (" Until then it runs as it was saved." if runs else ""))])
        else:
            self._unsaved.hide()
        if new:         # it takes room away from the page
            QTimer.singleShot(0, self, self._show_field)

    def _show_field(self) -> None:
        """The one that somebody is typing in."""
        field, area = self.focusWidget(), self._this.area
        if field is not None and area.widget().isAncestorOf(field):
            self.layout().activate()
            area.ensureWidgetVisible(field, 0, 8)

    def _say(self, words: str, light: str = "grey",
             do: Optional[_Do] = None) -> None:
        """How it goes, or went. In the main window if this one was closed
        before the answer came; what is still under way is no news there."""
        self._word.fill([_notice(light, words, do)] if words else [])
        self._seen = self.isVisible()
        if words and light != "grey" and not self._seen:
            self._watch.say(words, light)

    def another_flow(self, words: str = "") -> None:
        """What was said last is about the one before, or from another day."""
        if self._seen and not self._busy:
            self._say(words, "amber")

    # -------------------------------------------------------------- the orders

    def _order(self, words: str, then: Callable[[Any], None],
               verb: Callable, *args: Any) -> None:
        """Have it done on the thread. `then` gets the answer, unless it could
        not be done, which is said here."""
        self._busy = words
        self._say(words)
        self._patience.start(PATIENCE_MS)
        self.sync_buttons()

        def done(answer: Any, refused: str) -> None:
            if not shiboken6.isValid(self):
                return
            self._busy = ""
            self._patience.stop()
            self._say(refused, "red")
            if not refused:
                then(answer)
            self.sync_buttons()
        self._watch.order(done, verb, *args)

    def _icon(self) -> str:
        """The picture the notifications go by: it is painted, so not on the
        thread."""
        from .desktop_shortcut import ensure_icon
        return str(ensure_icon() or "")

    def start(self) -> None:
        """Save what the form says, and have Windows go by it."""
        said, one = self._this.said(), self.standing_here()
        if said is None or not self._this.ready or self._busy:
            return
        old = self._this.kept
        alike = old is not None and one is not None and not one.trouble and (
            schedules.same_times(old.when, said.when)
            and all(getattr(old, name) == getattr(said, name) for name in
                    ("flow", "catch_up", "wake", "limit_minutes")))
        in_windows = has_task_scheduler() and not alike

        def then(kept: _Kept) -> None:
            if kept.refused:
                self._windows_refused(kept)
                return
            self._this.saved(said)
            now = kept.schedule
            when = lower_first(schedules.in_words(now.when, datetime.now()))
            if now.paused:
                words = "Saved. It is still paused."
            elif not has_task_scheduler():
                words = "Saved. The line that cron has stays as it is."
                if not schedules.same_times(old.when, now.when):
                    self._this.line_is(new=True)
                    words = ("Saved. Now put the new line in your crontab, in "
                             "place of the old one: until then cron goes by "
                             "that.")
            elif old is not None:
                words = f"Saved. {now.name} runs {when}"
            else:
                words = f"{now.name} runs by itself now: {when}"
                if _same(self.flow_path(), now.flow):   # it is open still
                    words += (" To try it out, press Run Now: Windows starts "
                              "it, the way it will then.")
            self._put_well(kept, words)
        self._order("Asking Windows…" if in_windows else "Saving…", then,
                    _keep, said, old, self._this.flow, in_windows,
                    self._icon() if in_windows else "")

    def _put_well(self, kept: _Kept, words: str) -> None:
        if kept.unnamed:
            words += (" Windows won't show a notice if a run fails: it didn't "
                      "take flograph's name for them.")
        self._this.tells(windows=has_task_scheduler() and not kept.unnamed)
        self._say(words, "amber" if kept.unnamed else "green")

    def _windows_refused(self, kept: _Kept) -> None:
        self._say(f"{kept.refused} The task of {kept.schedule.name} can be "
                  f"saved as a file, for you or whoever looks after this PC to "
                  f"import in Windows Task Scheduler.", "red",
                  _Do("Save the Task as a File…", "save_task",
                      lambda: self._save_task(kept.schedule)))

    def _save_task(self, schedule: Schedule) -> None:
        path, _kind = QFileDialog.getSaveFileName(
            self, "Save the Task as a File",
            f"{schedules.task_name(schedule).rpartition(chr(92))[2]}.xml",
            "Task for Windows Task Scheduler (*.xml)")
        if not path:
            return
        self._order("Saving…", lambda kept: self._put_well(
            kept, f"Saved {_path_words(path)}. In Windows Task Scheduler, make "
            f"a folder called flograph, select it and choose Import Task…"),
            _write_task, schedule, path, self._icon())

    def pause(self) -> None:
        one = self._subject()
        if one is None:
            return
        paused, name = not one.schedule.paused, one.schedule.name
        still = ("The run that is going on now still ends by itself. After "
                 "that nothing" if self._going(one) else "Nothing")
        when = (", at the times set in Windows." if one.trouble == "times" else
                ": " + lower_first(schedules.in_words(one.schedule.when,
                                                      datetime.now())))
        self._order(
            "Asking Windows…" if has_task_scheduler() else "Saving…",
            lambda _none: self._say(
                f"{name} is paused. {still} runs until you press Resume."
                if paused else f"{name} runs again{when}", "green"),
            _pause, one.schedule.id, paused)

    def remove(self) -> None:
        one = self._subject()
        if one is None or not self._may_remove(one):
            return
        def then(asked: bool) -> None:
            rest = "" if asked else (
                " Windows can't be asked about its task. If it has one, "
                "delete that in Windows Task Scheduler.")
            if one.is_ours and not has_task_scheduler():
                rest = " Take its line out of the list that crontab -e opens."
            self._say(f"The schedule of {one.schedule.name} is gone.{rest}",
                      "green" if asked else "amber")
        self._order(
            "Asking Windows…" if has_task_scheduler() else "Removing…", then,
            _take_out, one)

    def _may_remove(self, one: Standing) -> bool:
        name = one.schedule.name
        words = (
            f"Remove the schedule of {name}?\n\nIt won't run by itself any "
            f"more. The flow stays, and so do the logs of its runs."
            if one.is_ours else
            f"Remove the schedule of {name}, which belongs to "
            f"{one.schedule.computer}?\n\nOnly do so if it isn't used there any "
            f"more: every run on that computer would fail.")
        ask = QMessageBox(QMessageBox.Question, "Remove Schedule", words,
                          parent=self)
        remove = ask.addButton("Remove", QMessageBox.AcceptRole)
        ask.addButton(QMessageBox.Cancel)
        ask.exec()
        return ask.clickedButton() is remove

    def mend(self, one: Standing) -> Optional[_Do]:
        """What to do about `one.trouble`."""
        def again(**changes) -> Callable[[], None]:
            return lambda: self._put_again(one, **changes)

        words, slot = {
            "flow": ("Find…", lambda: self._find(one)),
            "task": ("Start Again", again(paused=False)),
            "file": ("Ask Windows Again", again()),
            "odd": ("Start Again", again()),
            "renamed": ("Run It on This PC",
                        again(computer=schedules.this_computer())),
            "gone": ("Use This One", again()),
            "moved": ("Start Again", again()),
            "program": ("Use This One", again()),
            "switched": ("Switch It Off" if one.schedule.paused
                         else "Switch It On", lambda: self._order(
                             "Asking Windows…", lambda _task: self._say(""),
                             _switch, one.schedule.id)),
        }.get(one.trouble, ("", None))
        return _Do(words, "mend", slot) if words else None

    def _put_again(self, one: Standing, **changes) -> None:
        def then(kept: _Kept) -> None:
            now = kept.schedule
            if kept.refused:
                self._windows_refused(kept)
            else:
                self._put_well(kept, f"{now.name} " + (
                    "is still paused." if now.paused else
                    "runs by itself again: " + lower_first(schedules.in_words(
                        now.when, datetime.now())))
                    + ("" if has_task_scheduler() else
                       " If cron here has no line for it, copy the one in This "
                       "Flow."))
        self._order("Asking Windows…" if has_task_scheduler() else "Saving…",
                    then, _put_again, one.schedule.id, changes, self._icon(),
                    self.registry())

    def _find(self, one: Standing) -> None:
        path, _kind = QFileDialog.getOpenFileName(
            self, f"Find {one.schedule.name}",
            os.path.dirname(one.schedule.flow),
            "flograph projects (*.flograph)")
        if path:
            self._put_again(one, flow=os.path.abspath(path))

    # ---------------------------------------------------------------- one run

    def _going(self, one: Optional[Standing]) -> bool:
        """Whether a run of it is going on that Stop would end."""
        if started := self._begun(one):
            return not started.stopping
        return one is not None and one.result.kind == "running"

    def _begun(self, one: Optional[Standing]) -> Optional[_Started]:
        """The run of it, or of the open flow, that was begun in here."""
        return self._started.get(os.path.normcase(
            one.schedule.flow if one else self.flow_path()))

    def _over(self, started: _Started, words: str, light: str,
              do: Optional[_Do] = None) -> None:
        """There is no more to come of this one."""
        del self._started[os.path.normcase(started.schedule.flow)]
        self._say(words, light, do)
        self._sync_timer()
        self.sync_buttons()

    def run_or_stop(self) -> None:
        one = self._subject()
        if self._going(one):
            self._stop(one)
        elif one is not None or self._this.ready:
            self._run_now(one)

    def _run_now(self, one: Optional[Standing]) -> None:
        schedule = one.schedule if one else self._this.said()
        by_windows = (one is not None and one.task is not None
                      and one.task.enabled and not schedule.paused)

        def then(answer) -> None:
            before, process = answer
            self._started[os.path.normcase(schedule.flow)] = _Started(
                schedule, before, process, time.monotonic())
            self._say(f"{schedule.name} is starting…")
            self._sync_timer()
        self._order("Asking Windows to start it…" if by_windows
                    else "Starting…", then, _begin, schedule, by_windows)

    def _stop(self, one: Optional[Standing]) -> None:
        started = self._begun(one)

        def done(_none) -> None:
            if started:
                started.stopping = True
        self._order("Stopping…", done, _end, *(
            (started.schedule, started.run, started.process, started.before)
            if started else (one.schedule, one.run, None, "")))

    def _sync_timer(self) -> None:
        """Look at how a run gets on as long as somebody has the window open.
        With none going, look now and then: Windows starts one by itself, and
        tells nobody."""
        if not self.isVisible():
            self._timer.stop()
            return
        wait, now = POLL_MS, datetime.now()
        if not self._started and not any(
                one.result.kind == "running" or one.task and one.task.running
                for one in self._watch.known):
            wait = min([SEE_MS, *(
                round((one.task.next_run - now).total_seconds() * 1000)
                + BEGUN_MS for one in self._watch.known
                if one.task and one.task.next_run and one.task.next_run > now)])
        if wait != POLL_MS or not self._timer.isActive() or (
                self._timer.interval() != POLL_MS):
            self._timer.start(wait)

    def _poll(self) -> None:
        if not self.isVisible():
            self._timer.stop()
        elif not self._started:
            if not self._watch.looking:     # or no answer is ever the last one
                self._watch.look()
        elif not self._polling and not self._busy:
            self._polling, going = True, dict(self._started)

            def done(found, _refused: str) -> None:
                if not shiboken6.isValid(self):
                    return
                self._polling = False
                for (flow, started), answer in zip(going.items(), found or ()):
                    if started is self._started.get(flow) and not self._busy:
                        self._got_on(started, *answer)
            windows_tasks.ask(done, _newest_of, [
                started.schedule.flow for started in going.values()])

    def _got_on(self, started: _Started, name: str,
                run: Optional[Run]) -> None:
        if run is None or name == started.before:
            self._not_yet(started)
            return
        started.run = run
        flow = started.schedule.name
        if run.outcome == RUNNING:
            if len(self._started) > 1 and (
                    self._begun(self._subject()) is not started):
                return
            since = schedules.since_in_words(run.started, datetime.now())
            self._say(f"{flow} has been running since {since}. "
                      f"{_how_far(run)}")
            return
        if started.process is not None:
            if started.process.poll() is None:
                return              # it is on its way out
            started.process.stdout.close()
        words = schedules._how_it_went(run)
        when = (schedules.moment_in_words(run.started, datetime.now())
                if run.started else "just now")
        self._over(started, f"{flow}, run {when}: {words.words}",
                   words.light, _Do("Open Log", "run_log",
                                    lambda: _open_file(run.log)))
        self._watch.look()

    def _not_yet(self, started: _Started) -> None:
        """No record so far. It may never come: a run that is refused, because
        another of the same flow is going on, leaves none."""
        process, name = started.process, started.schedule.name
        if process is not None and process.poll() is None:
            return
        said = (process.communicate()[0].decode("utf-8", "replace").strip()
                if process is not None else "")
        if started.stopping:
            self._over(started, f"{name}, run just now: It was stopped by "
                                f"hand.", "red")
        elif process is not None:
            self._over(started, f"{name} was not started. "
                                f"{said or 'It gave no reason.'}", "red")
        elif time.monotonic() - started.since > STARTS_WITHIN_S:
            self._over(started, "", "red")
            self._order("Asking Windows why nothing has come of it…",
                        lambda words: self._say(
                            f"No run of {name} has come of it. Windows says: "
                            f"{words}", "red"),
                        _windows_says, started.schedule.id)

    # ----------------------------------------------------------- in the window

    def save_flow(self) -> None:
        self._window.keeping.save()
        self.follow()

    def add_report_step(self, page_id: str) -> None:
        self._window.add_save_report_step(page_id)
        self._this.show()

    def open_flow(self) -> None:
        one, self._this.let_go = self.chosen(), ""
        if one is not None and one.trouble not in ("lost", "flow") and (
                self._window.open_path(one.schedule.flow)):
            self.close()
            if self._this.let_go:
                self._watch.say(self._this.let_go, "amber")

    def open_log(self) -> None:
        log = self._all.log()
        if log is not None and log.exists():
            _open_file(log)
        elif log is not None:
            self._say("That log is gone: flograph lets go of the oldest ones "
                      "when they take too much room.")

    # -------------------------------------------------- Linux and macOS: cron

    def _ask_for_command(self) -> None:
        schedule = self._this.kept or self._this._draft

        def done(launch, _refused: str) -> None:
            if shiboken6.isValid(self) and launch is not None:
                self._this.set_command(launch)
        windows_tasks.ask(done, launch_for, schedule.id)

    def copy_line(self) -> None:
        """The line starts the schedule by its file, so that is saved first."""
        said, line = self._this.said(), self._this.cron_line

        def then(_kept: _Kept) -> None:
            self._this.saved(said)
            self._this.line_is(new=False)
            QGuiApplication.clipboard().setText(line)
            self._say("Copied. Type crontab -e in a terminal, and put the line "
                      "at the end.", "green")
        self._order("Saving…", then, _keep, said, self._this.kept,
                    self._this.flow, False, "")


def _same(one: str, other: str) -> bool:
    return os.path.normcase(one) == os.path.normcase(other)
