"""Run > Schedule and what the main window shows of it.

Windows is played by `Windows` below: no test makes a task, starts one, writes
to the registry or shows a notification. A few tests start a real run of a flow,
in a process of its own.
"""
import json
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QPoint, QSettings, QTime, QTimer
from PySide6.QtWidgets import (
    QApplication, QLabel, QMessageBox, QPushButton, QWidget)

from flograph import schedules
from flograph.core import NodeRegistry, container
from flograph.engine import runlog
from flograph.launch import Launch
from flograph.schedules import When
from flograph.ui import (
    keeping, mainwindow, schedule_dialog, schedule_watch, windows_tasks)
from flograph.ui.commands import RemovePageCommand
from flograph.ui.schedule_dialog import (
    FLOW, LAST, NEXT, RESULT, RUNS, ScheduleDialog)
from flograph.ui.update_check import NoticeToast
from tests.headless_runs import STEP, Flow

NAPS = STEP.replace("    ctx.log(", '''    import time
    for _ in range(600):
        ctx.check_cancelled()
        time.sleep(0.1)
    ctx.log(''')


class Windows:
    """Task Scheduler, the names that notifications go by, and their order."""

    def __init__(self):
        self.held, self.did, self.refuses, self.on = {}, [], "", set()

    def _say(self, verb):
        self.did.append(verb)
        self.on.add(threading.current_thread() is threading.main_thread())
        if self.refuses:
            raise windows_tasks.Refused(self.refuses)

    def tasks(self):
        self.on.add(threading.current_thread() is threading.main_thread())
        return [self._now(task) for task in self.held.values()]

    @staticmethod
    def _now(task):
        """Windows works out the next time whenever it is asked, and that is
        not before the first day in the task."""
        first = re.search("<StartBoundary>([^<]+)", task.xml)
        when = first and schedules.read_task(task.xml).when
        if when is None or task.next_run is None:
            return task
        return replace(task, next_run=schedules.next_due(when, max(
            schedule_watch.datetime.now(),
            datetime.fromisoformat(first[1]) - timedelta(seconds=1))))

    def put(self, schedule, launch):
        self._say("put")
        xml = schedules.task_xml(schedule, launch, "PC\\ann", datetime.now())
        self.held[schedule.id] = windows_tasks.Task(
            schedule.id, schedules.task_name(schedule), not schedule.paused,
            False, None, 0x41303, schedules.next_due(schedule.when,
                                                     datetime.now()), 0, xml)
        return self.held[schedule.id]

    def pause(self, schedule, paused=True, launch=None):
        self._say("pause" if paused else "resume")
        if held := self.held.get(schedule.id):      # it keeps its own times
            there = schedules.read_task(held.xml).when
            schedule = replace(schedule, when=there or schedule.when)
        return self._again(schedule, launch or a_launch(schedule.id))

    def _again(self, schedule, launch, first="2020"):
        """Have the task for years, without being asked for it."""
        did, on, self.refuses = list(self.did), set(self.on), ""
        task = self.put(schedule, launch)
        self.did, self.on = did, on
        self.held[task.id] = replace(task, xml=re.sub(
            r"(<StartBoundary>)\d{4}", rf"\g<1>{first}", task.xml))
        return self.held[task.id]

    def run_now(self, schedule):
        self._say("run")

    def stop(self, schedule):
        self._say("stop")

    def remove(self, id):
        self._say("remove")
        self.held.pop(id, None)

    def register_name(self, icon=""):
        assert Path(icon).is_file()
        self.did.append("name")
        return True

    def forget_name(self):
        self.did.append("no name")
        return True


def a_launch(id):
    return Launch(["pythonw", "-P", "-m", "flograph", "run", "--schedule",
                   str(schedules.path_of(id))], "folder", "module", "")


@pytest.fixture(scope="module")
def registry():
    registry = NodeRegistry()
    registry.load_builtins()
    return registry


@pytest.fixture
def outside(tmp_path, monkeypatch):
    """A user folder and settings of the test's own."""
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    monkeypatch.setenv("FLOGRAPH_KEYS", "file")
    ini = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mainwindow, "QSettings", lambda *a, **k: QSettings(
        ini, QSettings.IniFormat))
    for module in (schedule_watch, schedule_dialog):
        monkeypatch.setattr(module, "launch_for", a_launch)
    return monkeypatch


def renamed(monkeypatch, name="NEW-NAME"):
    monkeypatch.setattr(schedules, "this_computer", lambda: name)


def pretend(monkeypatch, is_windows):
    for module in (schedule_watch, schedule_dialog):
        monkeypatch.setattr(module, "has_task_scheduler", lambda: is_windows)


@pytest.fixture
def ahead(outside):
    """ahead(days=1): it is that much later, to everything in the window."""
    by = [timedelta()]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + by[0]

    for module in (schedule_watch, schedule_dialog):
        outside.setattr(module, "datetime", Clock)

    def go(**time):
        by[0] = timedelta(**time)
        return Clock.now()
    return go


def in_days(days, hour=7, minute=30):
    """Once a week, and that many days from now."""
    return When("days", hour, minute,
                ((datetime.now() + timedelta(days=days)).weekday(),))


@pytest.fixture
def windows(outside):
    """Every system here is Windows, and this is it."""
    pretend(outside, True)
    one = Windows()
    for verb in ("tasks", "put", "pause", "run_now", "stop", "remove"):
        outside.setattr(windows_tasks, verb, getattr(one, verb))
    for verb in ("register_name", "forget_name"):
        outside.setattr(schedule_dialog.notifications, verb,
                        getattr(one, verb))
    yield one
    assert True not in one.on, "the window waited for Windows"


@pytest.fixture
def flow(registry, tmp_path):
    folder = tmp_path / "Reports"
    folder.mkdir()
    one = Flow(registry, folder)
    one.path = folder / "Weekly Sales.flograph"
    return one


def a_window(qtbot, registry):
    win = mainwindow.MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    return win


@pytest.fixture
def window(qtbot, registry, outside):
    """One in which schedules were turned on some time ago."""
    mainwindow.QSettings().setValue(schedule_watch.ON, True)
    return a_window(qtbot, registry)


@pytest.fixture
def unasked(qtbot, registry, outside):
    """One of somebody who has never heard of schedules."""
    return a_window(qtbot, registry)


@pytest.fixture
def show(qtbot, window):
    """The Schedule window at the flow that is saved at this path."""
    def one(flow=None, all_of_them=False, **at):
        if flow is not None:
            assert window.open_path(str(flow.save()))
        window.schedules.show(all_of_them, **at)
        settle(qtbot, window)
        return window.schedules._dialog
    return one


def settle(qtbot, window):
    """Until everything that was asked has been answered, and is on show."""
    def done():
        dialog = window.schedules._dialog
        return not windows_tasks._waiting and (
            dialog is None or not dialog._this._timer.isActive())
    qtbot.waitUntil(done, timeout=60000)
    QApplication.processEvents()        # a new line is shown a moment later


def texts(widget):
    """What can be read in there, a line for each label and button."""
    return "\n".join(
        part.text().replace("\u200b", "") for part in widget.findChildren(QWidget)
        if isinstance(part, (QLabel, QPushButton)) and part.text()
        and not _hidden(part, widget))


def _hidden(part, within):
    while part is not None and part is not within:
        if part.isHidden():
            return True
        part = part.parentWidget()
    return False


def button(widget, name):
    found = [one for one in widget.findChildren(
        QPushButton, f"schedule_{name}_button") if not _hidden(one, widget)]
    assert len(found) == 1, (name, texts(widget))
    return found[0]


def click(qtbot, window, name):
    dialog = window.schedules._dialog
    one = button(dialog, name)
    assert one.isEnabled(), (name, texts(dialog))
    one.click()
    settle(qtbot, window)


def shown(dialog, name):
    """What stands in the part of the page that goes by this name."""
    return texts(dialog.findChild(object, name))


def say(dialog):
    return texts(dialog._word)


def scheduled(flow, windows=None, when=None, **rest):
    """A schedule for the flow, made some time ago."""
    flow.save()
    one = schedules.new(flow.path, when or When("daily", 7, 30))
    for name, value in rest.items():
        setattr(one, name, value)
    schedules.save(one, now=datetime.now() - timedelta(days=400))
    if windows is not None:
        windows._again(one, a_launch(one.id))
    return one


def a_run(one, days_ago=0.0, *lines, code=0, says="It ran.", seconds=14,
          **finish):
    """The record of a run of this schedule, that long ago."""
    began = datetime.now() - timedelta(days=days_ago, seconds=seconds + 1)
    ended = began + timedelta(seconds=seconds)
    path = runlog.folder(one.flow) / (  # the later, the higher its number
        f"{int(began.timestamp())}-{began:%Y%m%d-%H%M%S}-1.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    said = [{"do": "start", "flow": one.flow, "by": "schedule",
             "schedule": one.id, "values": {}, "key": runlog.key(one.values),
             "at": began.isoformat()},
            *({"at": ended.isoformat(), **line} for line in lines)]
    if code is not None:
        said.append({"do": "finish", "code": code, "says": says,
                     "at": ended.isoformat(), **finish})
    path.write_text("\n".join(map(json.dumps, said)), encoding="utf-8")
    path.with_suffix(".log").write_text(says, encoding="utf-8")
    return path


def set_there(windows, one, when):
    """Somebody sets other times in Windows Task Scheduler."""
    windows._again(replace(one, when=when), a_launch(one.id))


def wrote(path="C:/Reports/a.html", id="s"):
    return {"do": "wrote", "id": id, "label": "Save", "path": path,
            "report": True}


def failed(label="Read stock", says="There is no folder S:/Stock."):
    return {"do": "failed", "id": "r", "label": label, "says": says,
            "trace": ""}


def report(flow, body="Sales went up."):
    page = flow.page(body, title="Weekly sales")
    return page, flow.report(page, label="Save weekly sales",
                             path=str(flow.folder / "{page} {date}"))


@contextmanager
def late(where, name):
    """The answer to this question comes once what is in here is done. How
    many have asked for it."""
    asked, go, answer = [], threading.Event(), getattr(where, name)

    def later(*args):
        asked.append(1)
        assert go.wait(60)
        return answer(*args)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(where, name, later)
        try:
            yield asked
        finally:
            go.set()


class Line(QLabel):
    """The labels of the window, counted: how many were made, and how often one
    of them was asked how high it is."""

    made = measured = 0

    def __init__(self, *args):
        super().__init__(*args)
        Line.made += 1

    def heightForWidth(self, width):
        Line.measured += 1
        return super().heightForWidth(width)


@contextmanager
def counted(qtbot, window):
    """[made, measured] of all the labels, for what is done in here."""
    settle(qtbot, window)
    before, spent = (Line.made, Line.measured), []
    yield spent
    settle(qtbot, window)
    spent += Line.made - before[0], Line.measured - before[1]


# ------------------------------------------------------------------ this flow

def test_a_flow_is_scheduled(qtbot, window, windows, flow, show):
    _page, step = report(flow)
    flow.text_file("Write summary", path=str(flow.folder / "summary.txt"))
    dialog = show(flow)
    assert "Weekly Sales is not scheduled." in texts(dialog)
    makes = shown(dialog, "schedule_makes")
    assert ("Save weekly sales: the report page Weekly sales, as HTML"
            in makes)
    due = schedules.next_due(When("weekdays", 7, 30), datetime.now())
    assert f"Weekly sales {due:%Y-%m-%d}.html, a new file each time" in makes
    assert "summary.txt, written over at every run" in makes
    assert windows.did == [] and schedules.here() == []

    dialog._this._when.at.setTime(QTime(6, 5))
    click(qtbot, window, "start")
    # the name before the task: without it Windows shows nothing
    assert windows.did == ["name", "put"]
    one, = schedules.here()
    assert one.when == When("weekdays", 6, 5)
    assert step.id in one.promised and len(one.promised) == 2
    assert (one.catch_up, one.wake, one.note, one.limit_minutes) == (
        True, False, True, 240)
    assert "Weekly Sales runs by itself on this PC." in texts(dialog)
    assert "Weekly Sales runs by itself now: every weekday at 06:05" in (
        say(dialog))
    assert not button(dialog, "start").isEnabled()
    # and then it can be tried out, through Windows
    click(qtbot, window, "run")
    assert windows.did[-1] == "run"


def test_nothing_says_scheduled_when_windows_refuses(
        qtbot, window, windows, flow, show, tmp_path):
    report(flow)
    dialog = show(flow)
    windows.refuses = "Windows refused: Access is denied. (0x80070005)"
    click(qtbot, window, "start")
    assert "Access is denied" in say(dialog)
    assert schedules.here() == [] and windows.did[-1] == "no name"
    assert "is not scheduled." in texts(dialog)

    assert "So nothing has changed." in say(dialog)

    file = tmp_path / "task.xml"
    window_dialog = schedule_dialog.QFileDialog
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(window_dialog, "getSaveFileName",
                      lambda *args: (str(file), ""))
        click(qtbot, window, "save_task")
    one, = schedules.here()             # the task needs its file
    task = schedules.read_task(file.read_text(encoding="utf-16"))
    assert schedules.same_times(task.when, one.when)
    assert str(schedules.path_of(one.id)) in task.program[1]
    assert "Import Task" in say(dialog)

    # nothing has gone wrong: it was never there
    page = texts(dialog)
    assert "Weekly Sales does not run by itself yet." in page
    assert "Its task isn't in Windows yet" in page
    assert "any more" not in page and "no longer" not in page
    assert window._title_bar._schedule_light == "grey"
    assert rows(dialog) == {"Weekly Sales": "Not in Windows yet"}
    windows._again(one, a_launch(one.id))       # somebody imports it
    look(qtbot, window)
    assert "Weekly Sales runs by itself on this PC." in texts(dialog)
    # and when it is taken out again, that is news
    windows.held.clear()
    look(qtbot, window)
    assert "Its task isn't in Windows" in texts(dialog)
    windows.refuses = ""
    click(qtbot, window, "mend")
    assert "runs by itself again" in say(dialog)
    windows.held.clear()
    look(qtbot, window)
    assert "It is no longer in Windows" in texts(dialog)


def test_a_change_that_waits_for_somebody_to_import_it(
        qtbot, window, windows, flow, show, tmp_path, monkeypatch):
    report(flow)
    scheduled(flow, windows)
    dialog = show(flow)
    dialog._this._when.at.setTime(QTime(9, 0))
    settle(qtbot, window)
    windows.refuses = "Windows refused: Access is denied. (0x80070005)"
    click(qtbot, window, "start")
    monkeypatch.setattr(schedule_dialog.QFileDialog, "getSaveFileName",
                        lambda *_args: (str(tmp_path / "task.xml"), ""))
    click(qtbot, window, "save_task")
    page = texts(dialog)
    assert "Until the task that was saved as a file is imported" in page
    assert "it runs every day at 07:30" in page
    assert "were changed in Windows" not in page


def test_a_task_that_windows_keeps_all_the_same(
        qtbot, window, windows, flow, show, monkeypatch):
    report(flow)
    dialog = show(flow)

    def put(_schedule, _launch):
        raise windows_tasks.Refused("It could not be taken back.", left=True)

    monkeypatch.setattr(windows_tasks, "put", put)
    click(qtbot, window, "start")
    assert "It could not be taken back." in say(dialog)
    assert "nothing has changed" not in say(dialog)


def test_a_change_that_windows_refuses_leaves_the_old_schedule(
        qtbot, window, windows, flow, show):
    report(flow)
    one = scheduled(flow, windows)
    before = schedules.path_of(one.id).read_bytes()
    dialog = show(flow)
    assert not button(dialog, "start").isEnabled()
    dialog._this._when.at.setTime(QTime(9, 0))
    settle(qtbot, window)
    windows.refuses = "Windows refused: no."
    click(qtbot, window, "start")
    assert schedules.path_of(one.id).read_bytes() == before
    assert "no name" not in windows.did


def test_a_value_changes_without_the_task(qtbot, window, windows, flow, show):
    flow.variables("region = North\nmonth = 2026-12\nname = Weekly")
    report(flow)
    scheduled(flow, windows)
    dialog = show(flow)
    edits = dialog._this._values.edits
    assert list(edits) == ["region", "month", "name"]
    assert "month stays 2026-12 at every run." in texts(dialog)
    edits["region"].setText("South")
    edits["month"].setText("last")
    settle(qtbot, window)
    assert "month stays" not in texts(dialog)
    click(qtbot, window, "start")
    one, = schedules.here()
    assert one.values == {"region": "South", "month": "last"}
    assert windows.did == []
    # empty is as in the flow, and nothing is passed on for it
    edits["region"].setText("")
    settle(qtbot, window)
    click(qtbot, window, "start")
    assert schedules.here()[0].values == {"month": "last"}


def test_the_reports_that_keep_their_name_are_written_down(
        qtbot, window, windows, flow, show):
    """For the note beside one, when the first run already fails."""
    flow.variables("region = North")
    _page, dated = report(flow)
    page = flow.page("Down.", title="Stock")
    same = flow.report(page, label="Save stock",
                       path=str(flow.folder / "Stock ${region}"))
    letter = flow.text_file("Letter", path=str(flow.folder / "letter.txt"))
    dialog = show(flow)
    dialog._this._values.edits["region"].setText("South")
    settle(qtbot, window)
    click(qtbot, window, "start")
    one, = schedules.here()
    assert set(one.promised) == {dated.id, same.id, letter.id}
    assert one.reports == {same.id: str(flow.folder / "Stock South.html")}
    assert one.promised_at


def test_a_password_is_not_taken(qtbot, window, windows, flow, show):
    flow.variables("password = \nregion = North")
    report(flow)
    dialog = show(flow)
    dialog._this._values.edits["password"].setText("hunter2-Zq81")
    settle(qtbot, window)
    click(qtbot, window, "start")
    assert "Tools > Secrets" in say(dialog)
    assert schedules.here() == [] and "put" not in windows.did


def test_a_value_that_a_wire_hands_over_cannot_be_set(
        qtbot, window, windows, flow, show):
    given = flow.step("From a file", text="region = East")
    settings = flow.variables("region = North")
    port = settings.spec.inputs[0].name
    flow.graph.connect(given.id, "out", settings.id, port)
    report(flow)
    dialog = show(flow)
    assert not dialog._this._values.edits["region"].isEnabled()
    assert "comes from From a file" in texts(dialog)


def test_a_variable_that_has_gone_is_pointed_out(
        qtbot, window, windows, flow, show):
    report(flow)
    scheduled(flow, windows, values={"region": "South"})
    dialog = show(flow)
    assert "no variable named region" in shown(dialog, "schedule_notices").lower()
    assert "not in the flow any more" in texts(dialog)
    dialog._this._values.edits["region"].setText("")
    settle(qtbot, window)
    assert "no variable" not in shown(dialog, "schedule_notices").lower()
    click(qtbot, window, "start")
    assert schedules.here()[0].values == {}


def test_what_does_not_run_as_usual(qtbot, window, windows, flow, show,
                                    monkeypatch):
    data = flow.folder / "sales.csv"
    data.write_text("a\n1\n")
    read = flow.add("flograph.io.read_csv", "Read CSV", path=str(data))
    report(flow, "![[Read CSV]]")
    letter = flow.text_file("Letter", path=str(flow.folder / "letter.txt"))
    window.open_path(str(flow.save()))
    window.engine.run_all()
    qtbot.waitUntil(lambda: not window.engine.active, timeout=60000)
    window.graph.set_frozen(read.id, True)
    window.graph.set_active(letter.id, False)
    window._save()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=60000)
    dialog = show()
    held = shown(dialog, "schedule_held")
    assert "Read CSV is frozen" in held
    assert "The report goes on using what it read today." in held
    assert "Letter is switched off\nIt is left out. Not made: Letter." in held


def test_steps_that_send_or_need_somebody_are_named(
        qtbot, window, windows, flow, show, tmp_path):
    flow.add("flograph.automation.notify", "Tell them", channel="slack")
    flow.add("flograph.automation.draft_emails", "Drafts",
             mode="Open drafts in the mail app")
    flow.add("flograph.io.watch_folder", "Inbox", folder=str(tmp_path))
    flow.step("Mine")
    flow.text_file("Letter", path="letter.txt")
    makes = shown(show(flow), "schedule_makes")
    assert "Tell them sends a message to Slack" in makes
    assert "It does so at every run, Run Now included." in makes
    assert "Drafts opens draft emails on the screen" in makes
    assert "With nobody at the PC they stay there" in makes
    assert "Mine runs your own code" in makes
    assert "Inbox looks for new files\nThe files this run takes count as " \
           "seen" in makes
    # where a name without a folder ends up, in a run and in the window
    assert str(flow.folder / "letter.txt") in makes
    assert "No folder is set for it, so it goes beside the flow" in makes


def test_a_report_page_that_nothing_saves(qtbot, window, windows, flow, show):
    page = flow.page("Sales went up.", title="Weekly sales")
    dialog = show(flow)
    assert "No step saves the report page Weekly sales" in texts(dialog)
    assert not button(dialog, "start").isEnabled()
    click(qtbot, window, "add_report")
    step, = (node for node in window.graph.nodes.values()
             if node.type_id == "flograph.io.save_report")
    assert step.params["page"] == page.id
    assert step.params["path"] == str(flow.folder / "{page}")
    assert "You have changes that aren't saved" in texts(dialog)
    window.undo_stack.undo()
    assert step.id not in window.graph.nodes
    window.undo_stack.redo()
    settle(qtbot, window)
    click(qtbot, window, "save_flow")
    makes = shown(dialog, "schedule_makes")
    assert str(flow.folder / "Weekly sales.html") in makes
    assert "aren't saved" not in texts(dialog)
    assert button(dialog, "start").isEnabled()


def test_the_field_that_is_typed_in_stays_in_view(
        qtbot, window, windows, flow, show):
    """The line about unsaved changes takes some of the page's room."""
    flow.variables("\n".join(f"v{n} = {n}" for n in range(12)))
    scheduled(flow, windows)
    window.show()
    dialog = show(flow)
    dialog.resize(760, 480)
    QApplication.processEvents()
    area = dialog._this.area
    covered = []
    for name, edit in dialog._this._values.edits.items():
        edit.setFocus()
        area.ensureWidgetVisible(edit, 0, 0)
        assert dialog._unsaved.isHidden()
        qtbot.keyClicks(edit, "x")
        settle(qtbot, window)
        assert not dialog._unsaved.isHidden()
        top = edit.mapTo(area.viewport(), QPoint(0, 0)).y()
        if not 0 <= top <= area.viewport().height() - edit.height():
            covered.append(name)
        edit.clear()
        settle(qtbot, window)
    assert covered == []


def test_the_window_is_as_wide_as_its_page(qtbot, window, windows, flow, show):
    report(flow)
    scheduled(flow, windows, in_days(2))
    windows.held.clear()                    # a button beside a long line
    window.show()
    dialog = show(flow)
    dialog.resize(300, 660)
    QApplication.processEvents()
    area = dialog._this.area
    assert area.widget().width() <= area.viewport().width()
    # where letters are larger still, nothing is out of reach
    dialog._this._when.setMinimumWidth(900)
    bar = area.horizontalScrollBar()
    qtbot.waitUntil(lambda: bar.isVisible() and (
        area.widget().width() > area.viewport().width()), timeout=60000)


def test_the_button_for_a_page_goes_and_comes_with_it(
        qtbot, window, windows, flow, show):
    page = flow.page("Sales went up.", title="Weekly sales")
    dialog, offer = show(flow), "Add a Save Report Step"
    window._add_node_at_view_center("flograph.input.text")
    click(qtbot, window, "add_report")
    assert offer not in texts(dialog)
    window.undo_stack.undo()            # and the file is still not the same
    assert offer in texts(dialog)
    window.undo_stack.push(RemovePageCommand(window.graph, page.id))
    assert offer not in texts(dialog)
    window.undo_stack.undo()
    assert offer in texts(dialog)


def test_a_folder_of_parquet_files(qtbot, window, windows, flow, show):
    flow.add("flograph.io.write_parquet", "Keep", partition_cols="month",
             path=str(flow.folder / "sales"))
    makes = shown(show(flow), "schedule_makes")
    assert "Keep: a folder of Parquet files" in makes
    assert (f"{flow.folder / 'sales'}. Only the folders for the values in its "
            f"table are replaced" in makes)
    assert "written over" not in makes


def test_a_save_leaves_the_form_as_it_is(qtbot, window, windows, flow, show):
    report(flow)
    dialog = show(flow)
    dialog._this._when.at.setTime(QTime(9, 15))
    window._add_node_at_view_center("flograph.input.text")
    window._save()
    # it is being read again, and somebody may be typing in here
    assert not dialog._this.ready and not dialog._this._form.isHidden()
    settle(qtbot, window)
    assert dialog._this.ready and dialog._this.said().when.minute == 15


def test_a_flow_that_was_never_saved(qtbot, window, windows, show):
    dialog = show()
    assert "Save this flow first." in texts(dialog)
    assert "What it makes" not in texts(dialog)
    button(dialog, "save_as")
    for name in ("run", "start"):
        assert not button(dialog, name).isEnabled()


def test_saving_puts_other_times_in_windows_right(
        qtbot, window, windows, flow, show):
    """Windows goes by the times that somebody has set there, until the
    schedule is saved again. No place names the others meanwhile."""
    flow.variables("region = North")
    report(flow)
    one = scheduled(flow, windows, When("daily", 7, 30))
    set_there(windows, one, When("daily", 23, 59))
    dialog = show(flow)
    page = texts(dialog)
    assert ("Its times were changed in Windows Task Scheduler, to every day at "
            "23:59. They count until you save the schedule again." in page)
    assert "When you save it: every day at 07:30, next " in page
    assert button(dialog, "start").isEnabled()  # with nothing else to save
    dialog._this._values.edits["region"].setText("South")
    settle(qtbot, window)
    click(qtbot, window, "start")
    assert windows.did[-1] == "put"
    assert schedules.read_task(windows.held[one.id].xml).when == one.when
    assert "Saved. Weekly Sales runs every day at 07:30, next " in say(dialog)
    page = texts(dialog)
    assert "Task Scheduler" not in page and "When you save it" not in page
    assert not button(dialog, "start").isEnabled()


def test_a_later_start_in_windows(qtbot, window, windows, flow, show):
    """Somebody has set it there, for the holidays say."""
    report(flow)
    one = scheduled(flow, windows)
    a_run(one, 30, wrote())
    windows._again(one, a_launch(one.id), first="2099")
    due = schedules.next_due(one.when, datetime.now()).replace(year=2099)
    dialog = show(flow)
    page = texts(dialog)
    assert (f"Windows Task Scheduler has a later start date for it, so it runs "
            f"next {schedules.moment_in_words(due, datetime.now())}. That "
            f"counts until you save the schedule again." in page)
    assert "When you save it: every day at 07:30, next " in page
    assert "Did not run" not in page
    assert "Runs every day" not in window._title_bar._schedule_btn.toolTip()
    dialog._this._wake.setChecked(True)
    assert texts(dialog._unsaved) == "These changes aren't saved yet."
    assert dialog._all.list.topLevelItem(0).text(NEXT) == (
        f"{due.day} {schedules.MONTHS[due.month - 1]} 2099 07:30")
    click(qtbot, window, "start")
    assert windows.did == ["name", "put"]
    page = texts(dialog)
    assert "start date" not in page and "When you save it" not in page


def test_what_is_switched_off_in_windows_runs_again_when_saved(
        qtbot, window, windows, flow, show):
    report(flow)
    one = scheduled(flow, windows)
    windows._again(replace(one, paused=True), a_launch(one.id))
    dialog = show(flow)
    dialog._this._note.setChecked(False)
    settle(qtbot, window)
    click(qtbot, window, "start")
    assert "Saved. Weekly Sales runs every day at 07:30" in say(dialog)
    assert schedules.read_task(windows.held[one.id].xml).enabled


def test_a_paused_one_does_not_run_for_being_saved(
        qtbot, window, windows, flow, show):
    report(flow)
    scheduled(flow, windows, paused=True)
    dialog = show(flow)
    dialog._this._note.setChecked(False)
    settle(qtbot, window)
    click(qtbot, window, "start")
    assert "Saved. It is still paused." in say(dialog)


def test_it_counts_from_when_windows_has_it(qtbot, window, windows, flow,
                                            show, monkeypatch):
    """One that is started a moment before its time can be in Windows a moment
    after it. The first time is the next one then, and none was missed."""
    answered, put = [], windows.put

    def slow(schedule, launch):
        time.sleep(0.05)
        task = put(schedule, launch)
        answered.append(datetime.now())
        return task

    monkeypatch.setattr(windows_tasks, "put", slow)
    monkeypatch.setattr(windows_tasks, "pause", lambda schedule, paused, launch:
                        None if paused else slow(schedule, launch))
    report(flow)
    show(flow)
    click(qtbot, window, "start")
    for again in (False, True):
        one, = schedules.here()
        assert datetime.fromisoformat(one.made) >= answered[-1]
        if not again:
            click(qtbot, window, "pause")
            click(qtbot, window, "pause")
            assert len(answered) == 2
    # a change of something else leaves it: what was missed was missed
    window.schedules._dialog._this._wake.setChecked(True)
    settle(qtbot, window)
    click(qtbot, window, "start")
    assert len(answered) == 3 and schedules.here()[0].made == one.made


def test_letters_stay_while_the_flow_is_worked_out(
        qtbot, window, windows, flow, show):
    flow.variables("region = North")
    report(flow)
    scheduled(flow, windows, values={"region": "East"})
    dialog = show(flow)
    edit = dialog._this._values.edits["region"]
    edit.clear()
    with late(schedule_dialog, "_plan") as asked:
        qtbot.keyClicks(edit, "New")
        qtbot.waitUntil(lambda: bool(asked), timeout=10000)
        qtbot.keyClicks(edit, " Zeal")
    qtbot.keyClicks(edit, "and")
    settle(qtbot, window)
    assert dialog._this._values.edits["region"] is edit
    assert edit.text() == "New Zealand"
    click(qtbot, window, "start")
    assert schedules.here()[0].values == {"region": "New Zealand"}


def test_letters_stay_while_the_schedules_are_read(
        qtbot, window, windows, flow, show):
    """Another window has saved it meanwhile. What nobody has touched in this
    form is as it was saved there."""
    flow.variables("region = North\nyear = 2026")
    report(flow)
    one = scheduled(flow, windows, When("daily", 7, 30))
    dialog = show(flow)
    edit = dialog._this._values.edits["region"]
    schedules.save(replace(one, wake=True, when=When("daily", 5, 0), values={
        "region": "West", "year": "2025"}))
    with late(schedule_watch, "read_standings"):
        window.schedules.look()
        qtbot.keyClicks(edit, "New Zeal")
    qtbot.keyClicks(edit, "and")
    settle(qtbot, window)
    said = dialog._this.said()
    assert said.values == {"region": "New Zealand", "year": "2025"}
    assert said.wake and said.when.hour == 5
    click(qtbot, window, "start")
    assert schedules.here()[0].values == said.values


def test_letters_stay_when_the_flow_gets_another_variable(
        qtbot, window, windows, flow, show):
    settings = flow.variables("region = North")
    report(flow)
    dialog = show(flow)
    edit = dialog._this._values.edits["region"]
    settings.params["assignments"] = "area = 1\nregion = North"
    with late(schedule_dialog, "_read_flow"):
        flow.save()
        dialog.follow()
        qtbot.keyClicks(edit, "New Zealand")
    settle(qtbot, window)
    edits = dialog._this._values.edits
    assert list(edits) == ["area", "region"]
    assert edits["region"] is edit and edit.text() == "New Zealand"
    # and the next flow has values of its own
    window._new_project()
    settle(qtbot, window)
    assert dialog._this._values.edits == {}


def test_what_is_changed_while_it_is_saved_is_not_lost(
        qtbot, window, windows, flow, show):
    report(flow)
    scheduled(flow, windows, When("daily", 7, 30))
    dialog = show(flow)
    at = dialog._this._when.at
    at.setTime(QTime(8, 0))
    settle(qtbot, window)
    with late(windows_tasks, "put"):
        button(dialog, "start").click()
        at.setTime(QTime(9, 0))
    settle(qtbot, window)
    assert "Saved. Weekly Sales runs every day at 08:00" in say(dialog)
    assert schedules.here()[0].when.hour == 8
    assert at.time() == QTime(9, 0) and button(dialog, "start").isEnabled()


def test_what_was_saved_is_known_as_soon_as_it_is_said(
        qtbot, window, windows, flow, show, monkeypatch):
    """Not once Windows has been looked at, which can take seconds."""
    report(flow)
    dialog = show(flow)
    seen, say_it = [], ScheduleDialog._say

    def said(self, words, light="grey", do=None):
        say_it(self, words, light, do)
        if light == "green":
            QTimer.singleShot(0, lambda: seen.append((
                words, texts(dialog._this.area), dialog._go.isEnabled(),
                window._title_bar._schedule_light)))

    monkeypatch.setattr(ScheduleDialog, "_say", said)
    with late(schedule_watch, "read_standings") as asked:
        button(dialog, "start").click()
        qtbot.waitUntil(lambda: bool(asked), timeout=10000)
        assert say(dialog) == "Asking Windows…"
    settle(qtbot, window)
    (words, page, can_start, light), = seen
    assert "Weekly Sales runs by itself now" in words
    assert "Weekly Sales runs by itself on this PC." in page
    assert not can_start and light == "grey"
    # nor is the old one shown if the window is opened again meanwhile
    dialog._this._when.at.setTime(QTime(9, 0))
    settle(qtbot, window)
    with late(schedule_watch, "read_standings") as asked:
        button(dialog, "start").click()
        dialog.close()
        qtbot.waitUntil(lambda: bool(asked), timeout=10000)
        assert schedules.here()[0].when.hour == 9
        window.schedules.show()
        assert dialog._this._when.at.time() == QTime(9, 0)
    settle(qtbot, window)
    assert dialog._this._when.at.time() == QTime(9, 0)
    assert not button(dialog, "start").isEnabled()


def test_saved_and_put_back_at_once(qtbot, window, windows, flow, show):
    """Before the window has read what the first save made of it."""
    report(flow)
    scheduled(flow, windows, When("daily", 7, 30))
    dialog = show(flow)
    at = dialog._this._when.at
    with late(schedule_watch, "read_standings") as asked:
        at.setTime(QTime(9, 30))
        button(dialog, "start").click()
        qtbot.waitUntil(lambda: bool(asked), timeout=10000)
        at.setTime(QTime(7, 30))
    settle(qtbot, window)
    assert at.time() == QTime(7, 30) and schedules.here()[0].when.hour == 9
    click(qtbot, window, "start")
    assert schedules.here()[0].when.hour == 7
    assert not button(dialog, "start").isEnabled()


def test_nothing_new_is_nothing_made(qtbot, window, windows, flow, show,
                                     monkeypatch):
    """A look comes each second of a run. Two hundred steps that are switched
    off held the window for seconds each time."""
    monkeypatch.setattr(schedule_dialog, "QLabel", Line)
    flow.variables("region = North")
    for number in range(200):
        step = flow.text_file(f"File {number}",
                              path=str(flow.folder / f"{number}.txt"))
        flow.graph.set_active(step.id, number % 2 == 0)
    scheduled(flow, windows)
    with counted(qtbot, window) as opening:
        dialog = show(flow)
    page = texts(dialog)
    assert "File 38: a text file" in page and "File 40: a text" not in page
    assert "File 39 is switched off" in page and "File 41 is" not in page
    assert page.count("and 80 more") == 2
    made, measured = opening
    assert made < 200 and measured < 40 * made

    with counted(qtbot, window) as looking:
        window.schedules.look()
        qtbot.waitUntil(lambda: not window.schedules.looking, timeout=60000)
        dialog.follow()
    assert looking == [0, 0]
    with counted(qtbot, window) as typing:
        qtbot.keyClicks(dialog._this._values.edits["region"], "So")
    assert typing[0] == 0
    # one line that is new is the only one that is made
    with counted(qtbot, window) as switching:
        flow.graph.set_active(step.id, True)
        flow.save()
        dialog.follow()
    assert "and 81 more" in texts(dialog) and switching[0] <= 4


def test_a_run_that_left_much_out(qtbot, window, windows, flow, show,
                                  monkeypatch):
    monkeypatch.setattr(schedule_dialog, "QLabel", Line)
    one = scheduled(flow, windows)
    a_run(one, 0, wrote(), *(
        {"do": "lost", "id": f"n{n}", "label": f"Step {n}", "says": "2 rows."}
        for n in range(400)))
    dialog = show(all_of_them=True)
    details = shown(dialog, "schedule_details")
    assert "Step 19 left something out" in details
    assert "and 380 more\nOpen Log names them all." in details
    assert "Made C:/Reports/a.html" in details
    with counted(qtbot, window) as looking:
        window.schedules.look()
        dialog._all._chosen()
    assert looking == [0, 0]


def test_the_button_of_a_line_that_stays_does_the_newer_thing(
        qtbot, window, windows, flow, show, monkeypatch):
    """The line about two lost tasks reads the same."""
    one = scheduled(flow, windows)
    other, = others(flow.registry, flow.folder, "Another")
    two = scheduled(other, windows)
    windows.held.clear()
    show(all_of_them=True)
    for name, id in (("Weekly Sales", one.id), ("Another", two.id)):
        dialog = choose(qtbot, window, name)
        again = button(dialog, "mend")
        assert name != "Another" or again is before
        before = again
    click(qtbot, window, "mend")
    assert list(windows.held) == [two.id]


def test_a_file_that_cannot_be_read_says_so(qtbot, window, windows, flow, show):
    report(flow)
    dialog = show(flow)
    flow.path.write_bytes(b"nothing of the sort")
    dialog.follow()
    settle(qtbot, window)
    assert "The saved flow can't be read" in texts(dialog)
    assert not button(dialog, "start").isEnabled()


def test_a_step_the_schedule_counts_on_has_gone(
        qtbot, window, windows, flow, show):
    _page, step = report(flow)
    letter = flow.text_file("Letter", path=str(flow.folder / "letter.txt"))
    scheduled(flow, windows, promised=[step.id, letter.id])
    flow.graph.set_active(letter.id, False)
    dialog = show(flow)
    assert "The schedule counts on Letter, and" in texts(dialog)
    click(qtbot, window, "expect_less")
    assert schedules.here()[0].promised == [step.id]
    assert "counts on" not in texts(dialog)


def test_a_report_with_the_date_in_its_name_from_another_step(
        qtbot, window, windows, flow, show):
    """The one it counts on was deleted, and put back."""
    page, step = report(flow)
    one = scheduled(flow, windows, promised=[step.id])
    a_run(one, 1, wrote(str(flow.folder / "Weekly 2026-12-19.html"), step.id))
    flow.graph.remove_node(step.id)
    again = flow.report(page, path=str(flow.folder / "Weekly {date}.html"))
    dialog = show(flow)
    assert "counts on" not in texts(dialog)
    flow.graph.set_param(again.id, "path",
                         str(flow.folder / "Monthly {date}.html"))
    flow.save()
    dialog.follow()
    settle(qtbot, window)
    assert "The schedule counts on Save, and" in texts(dialog)


def test_a_step_added_since_is_counted_on_as_well(
        qtbot, window, windows, flow, show):
    """Its runs know that it made something, and the schedule does not."""
    first, second, was = (flow.text_file(
        name, path=str(flow.folder / f"{name}.txt")) for name in (
        "Letter", "Second", "Old"))
    one = scheduled(flow, windows, promised=[first.id])
    a_run(one, 1, *({**wrote(step.params["path"], step.id),
                     "label": step.label} for step in (first, second, was)))
    flow.graph.set_active(second.id, False)
    flow.graph.remove_node(was.id)
    dialog = show(flow)
    assert "The schedule counts on Old and Second, and" in texts(dialog)
    # another one in its place writes the same file
    flow.text_file("New", path=was.params["path"])
    flow.save()
    dialog.follow()
    settle(qtbot, window)
    assert "The schedule counts on Second, and" in texts(dialog)
    click(qtbot, window, "expect_less")
    assert "counts on" not in texts(dialog)
    # what was made before that is no longer asked for
    assert set(schedules.here()[0].promised) == {first.id, next(
        id for id, node in flow.graph.nodes.items() if node.label == "New")}


def test_what_is_not_saved_yet_says_so(qtbot, window, windows, flow, show):
    flow.variables("region = North")
    report(flow)
    scheduled(flow, windows)
    dialog = show(flow)
    not_yet = ("These changes aren't saved yet. Until then it runs as it was "
               "saved.")
    assert not_yet not in texts(dialog)
    dialog._this._values.edits["region"].setText("South")
    dialog._this._when.at.setTime(QTime(9, 0))
    settle(qtbot, window)
    assert not_yet in texts(dialog) and button(dialog, "run").isEnabled()
    dialog.close()
    dialog = show()
    assert dialog._this._when.at.time() == QTime(9, 0)
    page = texts(dialog)
    assert not_yet in page and "When you save it: every day at 09:00" in page
    dialog._tabs.setCurrentIndex(1)     # it is about the other page
    assert not_yet not in texts(dialog)
    dialog._tabs.setCurrentIndex(0)
    click(qtbot, window, "start")
    page = texts(dialog)
    assert not_yet not in page and "When you save it" not in page


def test_nothing_says_that_a_paused_one_runs(
        qtbot, window, windows, flow, show):
    report(flow)
    scheduled(flow, windows, paused=True)
    dialog = show(flow)
    echo = dialog.findChild(QLabel, "schedule_echo")
    assert echo.text() == "Every day at 07:30."
    assert window._title_bar._schedule_btn.toolTip() == "Paused."
    dialog._this._when.at.setTime(QTime(9, 0))
    settle(qtbot, window)
    assert echo.text() == "When you save it: every day at 09:00."
    assert texts(dialog._unsaved) == "These changes aren't saved yet."
    assert not dialog._unsaved.isHidden()
    # nor does one that is no longer in Windows
    click(qtbot, window, "pause")
    windows.held.clear()
    look(qtbot, window)
    assert "When you save it: every day at 09:00, next " in echo.text()
    assert texts(dialog._unsaved) == "These changes aren't saved yet."


def test_changes_that_another_flow_took_the_place_of(
        qtbot, window, windows, registry, tmp_path, flow, show):
    flow.variables("region = North")
    report(flow)
    other, last = others(registry, tmp_path, "Stock Levels", "Month End")
    for one in (other, last):
        one.save()
    dialog = show(flow)
    words = "Your changes to the schedule of {} weren't saved."
    window.open_path(str(other.path))       # nothing was changed so far
    settle(qtbot, window)
    assert say(dialog) == ""
    window.open_path(str(flow.path))
    settle(qtbot, window)
    dialog._this._values.edits["region"].setText("South")
    settle(qtbot, window)
    window.open_path(str(other.path))
    settle(qtbot, window)
    assert say(dialog) == words.format("Weekly Sales")
    window.open_path(str(flow.path))
    settle(qtbot, window)
    assert say(dialog) == ""
    # one that is being saved just now is not lost
    dialog._this._wake.setChecked(True)
    settle(qtbot, window)
    with late(schedule_dialog, "_keep"):
        button(dialog, "start").click()
        window.open_path(str(other.path))
        assert dialog._this.let_go == "" and say(dialog) == "Asking Windows…"
    settle(qtbot, window)
    assert say(dialog).startswith("Weekly Sales runs by itself now")
    # a schedule that is there, from the list, which closes the window
    scheduled(other, windows)
    scheduled(last, windows)
    dialog = show(other)
    dialog._this._wake.setChecked(True)
    settle(qtbot, window)
    dialog._tabs.setCurrentIndex(1)
    choose(qtbot, window, "Month End")
    click(qtbot, window, "open")
    assert not dialog.isVisible()
    assert window.status_message() == words.format("Stock Levels")


def test_a_refusal_after_the_window_was_closed(
        qtbot, at_the_window, windows, flow, show):
    window = at_the_window
    report(flow)
    dialog = show(flow)
    windows.refuses = "Windows refused: Access is denied. (0x80070005)"
    with late(windows_tasks, "put"):
        button(dialog, "start").click()
        dialog.close()
    settle(qtbot, window)
    told, = notices(window)
    assert "Access is denied" in told and "Click to see more." in told
    window.schedules._notice._on_click()
    settle(qtbot, window)
    assert "Access is denied" in say(dialog) and notices(window) == []
    # and what went well is said as well
    windows.refuses = ""
    with late(windows_tasks, "put"):
        button(dialog, "start").click()
        dialog.close()
    settle(qtbot, window)
    assert "Weekly Sales runs by itself now" in window.status_message()
    assert notices(window) == []


def test_only_the_other_thread_asks_the_drive(
        qtbot, window, windows, flow, show, monkeypatch):
    """The one the flow is on can be asleep, or gone."""
    asked, stat = [], schedule_dialog.os.stat

    def ask(path, *args, **rest):
        if str(path) == str(flow.path) and (
                threading.current_thread() is threading.main_thread()):
            asked.append(path)
        return stat(path, *args, **rest)

    report(flow)
    scheduled(flow, windows)
    dialog = show(flow)
    monkeypatch.setattr(schedule_dialog.os, "stat", ask)
    window._add_node_at_view_center("flograph.input.text")
    settle(qtbot, window)
    assert "as it was last saved, today at " in texts(dialog)
    dialog.close()
    dialog = show()
    window.schedules.look()
    settle(qtbot, window)
    assert asked == []


def test_opened_again_the_next_day(qtbot, window, windows, flow, show,
                                   monkeypatch):
    """The file that the next run makes has the day in its name."""
    later, when = [timedelta()], When("daily", 7, 30)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + later[0]

    def next_day():
        return f"{schedules.next_due(when, Clock.now()):%Y-%m-%d}"

    monkeypatch.setattr(schedule_dialog, "datetime", Clock)
    report(flow)
    scheduled(flow, windows, when)
    dialog = show(flow)
    assert next_day() in shown(dialog, "schedule_makes")
    dialog.close()
    later[0] = timedelta(days=1)
    show()
    assert next_day() in shown(dialog, "schedule_makes")


def test_the_last_word_is_about_the_flow_that_is_open(
        qtbot, window, windows, registry, tmp_path, flow, show):
    other, = others(registry, tmp_path, "Stock Levels")
    other.save()
    report(flow)
    dialog = show(flow)
    click(qtbot, window, "start")
    assert "Weekly Sales runs by itself now" in say(dialog)
    look(qtbot, window)
    assert "Weekly Sales runs by itself now" in say(dialog)
    window.open_path(str(other.path))
    settle(qtbot, window)
    assert say(dialog) == ""
    # nor is it news any more when the window is opened again
    window.open_path(str(flow.path))
    settle(qtbot, window)
    click(qtbot, window, "pause")
    assert "is paused" in say(dialog)
    dialog.close()
    show()
    assert say(dialog) == ""


def test_a_name_that_windows_does_not_take(qtbot, window, windows, flow, show,
                                           monkeypatch):
    """Without it Windows shows no notice, and the schedule runs all the same."""
    monkeypatch.setattr(schedule_dialog.notifications, "register_name",
                        lambda icon="": False)
    report(flow)
    dialog = show(flow)
    assert "Windows shows a notice, and this window says" in texts(dialog)
    click(qtbot, window, "start")
    assert "Weekly Sales runs by itself now: every weekday" in say(dialog)
    assert "Windows won't show a notice if a run fails" in say(dialog)
    page = texts(dialog._this.area)
    assert "Windows shows a notice" not in page
    assert "This window says which step stopped and why." in page


def test_one_schedule_for_a_flow(qtbot, window, windows, flow, show,
                                 monkeypatch):
    """Another flograph has given it one since this window looked."""
    report(flow)
    dialog = show(flow)
    one = scheduled(flow, windows, When("daily", 6, 0))
    click(qtbot, window, "start")
    assert ("Weekly Sales has a schedule already, every day at 06:00. Nothing "
            "has changed." in say(dialog))
    assert schedules.here() == [schedules.load(schedules.path_of(one.id))]
    # nor by pointing a lost one at it
    other, = others(flow.registry, flow.folder, "Another")
    two = scheduled(other, windows)
    other.path.unlink()
    show(all_of_them=True)
    choose(qtbot, window, "Another")
    monkeypatch.setattr(schedule_dialog.QFileDialog, "getOpenFileName",
                        lambda *_args: (str(flow.path), ""))
    click(qtbot, window, "mend")
    assert "Weekly Sales has a schedule already" in say(dialog)
    assert schedules.load(schedules.path_of(two.id)).flow == str(other.path)


def test_what_another_window_saved_since_stays(
        qtbot, window, windows, flow, show):
    report(flow)
    one = scheduled(flow, windows, When("daily", 7, 30))
    dialog = show(flow)
    schedules.save(replace(one, when=When("daily", 5, 0)))
    click(qtbot, window, "pause")
    now, = schedules.here()
    assert now.paused and now.when.hour == 5
    schedules.save(replace(now, when=When("daily", 4, 0)))
    dialog._this._wake.setChecked(True)
    settle(qtbot, window)
    click(qtbot, window, "start")
    now, = schedules.here()
    assert now.wake and now.when.hour == 4


def test_one_made_by_a_newer_flograph(qtbot, window, windows, flow, show,
                                      monkeypatch):
    report(flow)
    one = scheduled(flow, windows)
    path = schedules.path_of(one.id)
    kept = json.dumps({**json.loads(path.read_text(encoding="utf-8")),
                       "format": schedules.FORMAT + 1, "retries": 3})
    path.write_text(kept, encoding="utf-8")
    dialog = show(flow)
    page = texts(dialog)
    assert "Weekly Sales has a schedule." in page
    assert "Made by a newer flograph. Update this one to change it." in page
    assert "What it makes" not in page and "Remove it" not in page
    for name in ("run", "pause", "start"):
        assert not button(dialog, name).isEnabled()
    assert button(dialog, "remove").isEnabled()
    dialog = show(all_of_them=True)
    assert rows(dialog) == {"Weekly Sales": "Made by a newer flograph"}
    window._save()
    assert path.read_text(encoding="utf-8") == kept
    assert window.status_message().startswith("Saved")
    assert "·" not in window.status_message()


# ---------------------------------------------------- pausing and taking out

def test_pause_resume_and_remove(qtbot, window, windows, flow, show,
                                 monkeypatch):
    report(flow)
    scheduled(flow, windows)
    dialog = show(flow)
    click(qtbot, window, "pause")
    assert schedules.here()[0].paused and windows.did == ["pause"]
    assert "Weekly Sales is paused." in texts(dialog)
    assert button(dialog, "pause").text() == "Resume"
    click(qtbot, window, "pause")
    assert not schedules.here()[0].paused and windows.did[-1] == "resume"

    asked, answer = [], [False]
    monkeypatch.setattr(ScheduleDialog, "_may_remove", lambda self, one: (
        asked.append(one.schedule.name), answer[0])[1])
    click(qtbot, window, "remove")
    assert schedules.here() and asked == ["Weekly Sales"]
    answer[0] = True
    click(qtbot, window, "remove")
    assert schedules.here() == [] and windows.held == {}
    assert windows.did[-2:] == ["remove", "no name"]
    assert flow.path.exists() and len(asked) == 2
    assert "is not scheduled." in texts(dialog)


def test_pause_while_it_runs(qtbot, window, windows, flow, show):
    report(flow)
    one = scheduled(flow, windows)
    record = runlog.Writer(runlog.new_path(one.flow))   # this process has it
    record.start(one.flow, "1", "schedule", one.id)
    dialog = show(flow)
    assert button(dialog, "run").text() == "Stop"
    remove = button(dialog, "remove")
    assert not remove.isEnabled() and "It is running now" in remove.toolTip()
    click(qtbot, window, "pause")
    assert "The run that is going on now still ends by itself." in say(dialog)
    record.finish(0, "It worked.")
    record.close()
    look(qtbot, window)
    assert remove.isEnabled() and remove.toolTip() == ""


def test_a_run_that_does_not_end(qtbot, window, windows, flow, show, ahead):
    """It has no time limit. Windows starts no second beside it."""
    report(flow)
    now = datetime.now()
    one = scheduled(flow, windows, When("daily", now.hour, now.minute),
                    limit_minutes=0)
    record = runlog.Writer(runlog.new_path(one.flow))   # this process has it
    record.start(one.flow, "1", "schedule", one.id)
    window.settings.setValue("recent_files", [str(flow.path)])
    show(flow)
    assert window._title_bar._schedule_light == "grey"
    assert not window.schedules.known[0].needs_a_look
    dialog = window.schedules._dialog
    later = ahead(days=1, minutes=30)       # two dates on, late in the evening
    look(qtbot, window)
    began = schedules.since_in_words(runlog.last(one.flow).started, later)
    due = schedules.moment_in_words(
        schedules.last_due(one.when, later), later)
    words = f"unning since {began}, so it was not started again {due}."
    assert f"R{words}" in texts(dialog)
    assert window._title_bar._schedule_light == "amber"
    assert words in window._title_bar._schedule_btn.toolTip()
    assert button(dialog, "run").text() == "Stop"
    dialog._tabs.setCurrentIndex(1)
    assert "1 needs a look." in texts(dialog)
    assert "still running\nNo step of it has started yet." in texts(dialog)
    window.show_start_screen()
    settle(qtbot, window)
    assert "needs a look: Weekly Sales" in (
        window._start_screen.schedule_link.text())
    record.finish(0, "It worked.")
    record.close()
    look(qtbot, window)


def test_a_task_that_has_gone_is_started_again_not_paused(
        qtbot, window, windows, flow, show):
    one = scheduled(flow, windows, paused=True)
    windows.held.clear()
    dialog = show(flow)
    assert not button(dialog, "pause").isEnabled()
    click(qtbot, window, "mend")
    assert windows.held[one.id].enabled and not schedules.here()[0].paused
    assert button(dialog, "pause").text() == "Pause"


def test_the_name_stays_as_long_as_there_is_a_schedule(
        qtbot, window, windows, flow, show, monkeypatch):
    report(flow)
    one = scheduled(flow, windows)
    schedules.save(schedules.new(flow.folder / "other.flograph",
                                 When("daily", 1, 0)))
    monkeypatch.setattr(ScheduleDialog, "_may_remove", lambda *_args: True)
    show(flow)
    click(qtbot, window, "remove")
    assert one.id not in windows.held and "no name" not in windows.did


# ------------------------------------------------------------ all on this PC

def rows(dialog):
    tree = dialog._all.list
    return {tree.topLevelItem(i).text(FLOW): tree.topLevelItem(i).text(RESULT)
            for i in range(tree.topLevelItemCount())}


def choose(qtbot, window, name):
    dialog = window.schedules._dialog
    one = next(one for one in window.schedules.known
               if one.schedule.name == name)
    dialog._all.choose(one.schedule.id)
    settle(qtbot, window)
    return dialog


def others(registry, tmp_path, *names):
    for name in names:
        one = Flow(registry, tmp_path)
        one.path = tmp_path / f"{name}.flograph"
        yield one


def test_the_list(qtbot, window, windows, registry, tmp_path, show):
    good, bad, late, gone = others(registry, tmp_path, "Weekly Sales",
                                   "Stock Levels", "Month End", "Old Prices")
    now = datetime.now()
    soon = When("daily", *divmod((now.hour * 60 + now.minute + 90) % 1440, 60))
    one = scheduled(good, windows, soon)
    a_run(one, 0, wrote(), wrote("C:/Reports/b.csv", "t"))
    two = scheduled(bad, windows, soon)
    for days in (3, 2, 1):
        a_run(two, days, wrote())
    a_run(two, 0, failed(), code=1, not_reached=2,
          says="[Read stock] stopped: There is no folder S:/Stock.")
    long_ago = now - timedelta(hours=2)
    scheduled(late, windows, When("daily", long_ago.hour, long_ago.minute))
    scheduled(gone, windows, soon)
    gone.path.unlink()

    dialog = show(all_of_them=True)
    assert dialog._tabs.tabText(1) == "All on This PC (4)"
    assert ("3 flows run by themselves on this PC. 3 need a look."
            in texts(dialog))
    found = rows(dialog)
    assert found["Weekly Sales"] == "Worked, 2 files"
    assert found["Stock Levels"].startswith("[Read stock] stopped")
    assert found["Month End"].startswith("Did not run")
    assert found["Old Prices"] == "The flow is gone"

    dialog = choose(qtbot, window, "Stock Levels")
    assert re.search(r"Stock Levels, .* at \d\d:\d\d: failed after 14 seconds",
                     texts(dialog))
    details = shown(dialog, "schedule_details")
    assert "Read stock stopped: There is no folder S:/Stock." in details
    assert "2 steps after it were not reached." in details
    assert "Before that it worked 3 times in a row, last " in details
    assert dialog._all.earlier.topLevelItemCount() == 3


def test_the_list_on_another_day(qtbot, window, windows, flow, show, ahead):
    """Nothing has happened since but the night."""
    path = a_run(scheduled(flow, windows, in_days(3)), 0, wrote())
    ran = runlog.read(path).started
    dialog = show(all_of_them=True)
    row = dialog._all.list.topLevelItem
    assert row(0).text(LAST) == schedule_watch.short_moment(
        ran, datetime.now())
    dialog.close()
    now = ahead(days=1)
    show(all_of_them=True)
    assert row(0).text(LAST) == schedule_watch.short_moment(ran, now)
    words = f"Weekly Sales, {schedules.moment_in_words(ran, now)}: worked"
    assert words in texts(dialog)


def test_the_list_stays_where_it_was_scrolled_to(
        qtbot, window, windows, registry, tmp_path, show):
    """It is filled anew each second in which a step of a run ends."""
    flows = list(others(registry, tmp_path, *(
        f"Flow {n:02}" for n in range(14))))
    ones = [scheduled(one, windows) for one in flows]
    flows[11].path.unlink()
    window.show()
    dialog = show(all_of_them=True)
    tree = dialog._all.list
    bar = tree.verticalScrollBar()
    # the first to need a look is in view when the window opens
    a_run(ones[0], 0, wrote())
    for id in (ones[0].id, ones[11].id):
        dialog._all.choose(id)
        assert tree.viewport().rect().contains(
            tree.visualItemRect(tree.currentItem()))
    dialog._all.choose(ones[0].id)
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())
    a_run(ones[3], 0, wrote())
    look(qtbot, window)
    assert tree.topLevelItem(3).text(RESULT) == "Worked, 1 file"
    assert bar.value() == bar.maximum()
    assert dialog.chosen().schedule.id == ones[0].id


def test_the_list_opens_at_the_one_that_needs_a_look(
        qtbot, window, windows, registry, tmp_path, show):
    flows = list(others(registry, tmp_path, *(
        f"Flow {n:02}" for n in range(14))))
    for one in flows:
        a_run(scheduled(one, windows), 0, wrote())
    flows[12].path.unlink()
    window.show()
    dialog = show(all_of_them=True)
    tree = dialog._all.list
    assert dialog.chosen().schedule.name == "Flow 12"
    assert tree.viewport().rect().contains(
        tree.visualItemRect(tree.currentItem()))


def test_the_details_are_those_of_the_one_selected(
        qtbot, window, windows, registry, tmp_path, show):
    """Its runs may take a while to come."""
    alpha, beta = others(registry, tmp_path, "Alpha", "Beta")
    one, two = scheduled(alpha, windows), scheduled(beta, windows)
    for days in (1, 0):
        a_run(one, days, wrote("C:/Reports/alpha.html"))
        a_run(two, days, wrote("C:/Reports/beta.html"))
    del windows.held[one.id]
    dialog = show(all_of_them=True)
    choose(qtbot, window, "Alpha")
    assert button(dialog, "log").isEnabled() and button(dialog, "mend")
    with late(schedule_dialog, "_history"):
        dialog._all.choose(two.id)
        page = texts(dialog._all.area)
        assert "Beta" in page and "alpha.html" not in page
        assert "Alpha" not in page and "has not run yet" not in page
        assert "Earlier runs" not in page
        assert not any(one.isVisibleTo(dialog) for one in dialog.findChildren(
            QPushButton, "schedule_mend_button"))
        assert not button(dialog, "log").isEnabled()
    settle(qtbot, window)
    assert "Made C:/Reports/beta.html" in texts(dialog)
    assert button(dialog, "log").isEnabled()


def test_what_does_not_run_is_not_counted_as_running(
        qtbot, window, windows, registry, tmp_path, show):
    names = ("Paused", "Taken out", "Gone")
    paused, out, gone = others(registry, tmp_path, *names)
    scheduled(paused, windows, paused=True)
    dialog = show(all_of_them=True)

    def headline():
        return dialog.findChild(QLabel, "schedules_headline").text()

    assert headline() == "No flow runs by itself on this PC. 1 is paused."
    windows.held.pop(scheduled(out, windows).id)
    scheduled(gone, windows)
    gone.path.unlink()
    look(qtbot, window)
    assert headline() == ("No flow runs by itself on this PC. 1 is paused. "
                          "2 need a look.")
    fine, = others(registry, tmp_path, "Fine")
    a_run(scheduled(fine, windows), 0, wrote())
    look(qtbot, window)
    assert headline() == ("1 flow runs by itself on this PC. 1 is paused. "
                          "2 need a look.")


@pytest.mark.parametrize("width", [560, 760])
def test_a_long_name_leaves_room_for_the_result(
        qtbot, window, windows, registry, tmp_path, show, width):
    long, short = others(registry, tmp_path, "Monthly revenue per region, "
                         "customer and product group, for the board", "Stock")
    a_run(scheduled(long, windows, When("days", 7, 30, (0, 2, 4))), 0,
          failed(), code=1, says="[Read stock] stopped: There is no folder.")
    scheduled(short, windows)
    dialog = show(all_of_them=True)
    dialog.resize(width, 500)
    QApplication.processEvents()
    tree = dialog._all.list
    assert tree.columnWidth(RESULT) > tree.fontMetrics().horizontalAdvance(
        "Did not run")
    assert not tree.horizontalScrollBar().maximum()
    row = tree.topLevelItem(0)
    assert row.text(FLOW).startswith("Monthly")
    for column in (FLOW, RUNS):         # the whole of it is in the tip
        assert tree.columnWidth(column) > 40
        assert row.text(column) in row.toolTip(column)


def test_a_report_for_each_of_forty_customers(window, windows, flow, show):
    one = scheduled(flow, windows)
    a_run(one, 0, *(wrote(f"C:/Reports/{n}.pdf") for n in range(1, 41)))
    dialog = show(all_of_them=True)
    assert rows(dialog)["Weekly Sales"] == "Worked, 40 files"
    details = shown(dialog, "schedule_details")
    assert "7.pdf" in details and "8.pdf" not in details
    assert "Made 33 more files" in details


def test_a_log_is_opened(qtbot, window, windows, flow, show, monkeypatch):
    one = scheduled(flow, windows)
    old, new = a_run(one, 1), a_run(one, 0)
    opened = []
    monkeypatch.setattr(schedule_dialog, "_open_file", opened.append)
    dialog = show(all_of_them=True)
    click(qtbot, window, "log")
    row = dialog._all.earlier.topLevelItem(0)
    dialog._all.earlier.setCurrentItem(row)
    dialog._all.earlier.itemActivated.emit(row, 0)
    assert opened == [new.with_suffix(".log"), old.with_suffix(".log")]
    old.with_suffix(".log").unlink()
    click(qtbot, window, "log")
    assert "That log is gone" in say(dialog)


def test_an_earlier_run_stays_selected_while_another_goes_on(
        qtbot, window, windows, flow, show):
    one = scheduled(flow, windows)
    old, *_newer = [a_run(one, days) for days in (3, 2, 1)]
    record = runlog.Writer(runlog.new_path(one.flow))
    record.start(one.flow, "1", "schedule", one.id)
    record.begins("r", "Read stock")
    dialog = show(all_of_them=True)
    earlier = dialog._all.earlier
    earlier.setCurrentItem(earlier.topLevelItem(2))
    assert dialog._all.log() == old.with_suffix(".log")
    details = shown(dialog, "schedule_details")
    assert "still running" in texts(dialog) and "It worked" not in details
    assert "[Read stock] is at work." in details
    record.ends("r", "Read stock", "ran", 1)
    look(qtbot, window)
    assert "1 step done." in shown(dialog, "schedule_details")
    assert dialog._all.log() == old.with_suffix(".log")
    record.finish(0, "It worked.")
    record.close()
    a_run(one, -0.0001)                 # and it is one further down now
    look(qtbot, window)
    assert earlier.topLevelItemCount() == 4
    assert dialog._all.log() == old.with_suffix(".log")


def test_the_flow_is_opened(qtbot, window, windows, flow, show):
    scheduled(flow, windows)
    dialog = show(all_of_them=True)
    click(qtbot, window, "open")
    assert window._project_path == str(flow.path)
    assert not dialog.isVisible()


def test_a_task_that_has_gone_is_made_again(qtbot, window, windows, flow,
                                            show):
    one = scheduled(flow, windows)
    del windows.held[one.id]
    dialog = show(all_of_them=True)
    assert rows(dialog) == {"Weekly Sales": "No longer in Windows"}
    click(qtbot, window, "mend")
    assert one.id in windows.held
    assert "No longer" not in rows(dialog)["Weekly Sales"]


@pytest.mark.parametrize("onefile", [False, True])
def test_a_task_that_runs_another_flograph(qtbot, window, windows, flow, show,
                                           tmp_path, onefile):
    one = scheduled(flow, windows)
    python, bundle = tmp_path / "pythonw", tmp_path / "flograph 0.1.32.py"
    for file in (python, bundle):
        file.write_text("")
    windows._again(one, Launch([str(python), "-P", *(
        [str(bundle)] if onefile else ["-m", "flograph"]), "run"], "", "", ""))
    dialog = show(all_of_them=True)
    assert (f"This schedule runs another flograph, at "
            f"{bundle if onefile else python}." in texts(dialog))
    click(qtbot, window, "mend")
    assert schedules.difference(one, a_launch(one.id),
                                windows.held[one.id].xml) is None


@pytest.mark.parametrize("gone", ["pythonw", "flograph 0.1.32.py"])
def test_a_task_whose_flograph_has_gone(qtbot, window, windows, flow, show,
                                        tmp_path, gone):
    """The one-file build of a new version, and the old one deleted. Seen at
    the first look, before a run has been missed."""
    now = datetime.now()
    soon = When("daily", *divmod((now.hour * 60 + now.minute + 90) % 1440, 60))
    one = scheduled(flow, windows, soon)
    a_run(one, 0, wrote())
    files = [tmp_path / "pythonw", tmp_path / "flograph 0.1.32.py"]
    for file in files:
        file.write_text("")
    windows._again(one, Launch([str(files[0]), "-P", str(files[1]), "run"], "",
                               "", ""))
    window.open_path(str(flow.path))
    look(qtbot, window)
    assert window._title_bar._schedule_light == "green"
    (tmp_path / gone).unlink()
    look(qtbot, window)
    assert window._title_bar._schedule_light == "red"
    assert "Runs " not in window._title_bar._schedule_btn.toolTip()
    assert window.schedules.says_after_save() == ""
    dialog = show(all_of_them=True)
    assert rows(dialog) == {"Weekly Sales": "Its flograph is gone"}
    assert (f"The flograph that this schedule starts is no longer there: "
            f"{tmp_path / gone}" in texts(dialog))
    assert not button(dialog, "run").isEnabled()
    click(qtbot, window, "mend")
    assert rows(dialog) == {"Weekly Sales": "Worked, 1 file"}
    assert "runs by itself again: every day at " in say(dialog)


def test_a_task_that_looks_in_a_folder_that_has_gone(
        qtbot, at_the_window, windows, flow, show, tmp_path, monkeypatch):
    """flograph's user folder has another name now, and its schedules with
    it."""
    window, one = at_the_window, scheduled(flow, windows)
    a_run(one, 0, wrote())
    window.open_path(str(flow.path))
    look(qtbot, window, tell=True)
    assert window._title_bar._schedule_light == "green"
    was = schedules.path_of(one.id)
    (tmp_path / "user").rename(tmp_path / "new user")
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "new user"))
    look(qtbot, window, tell=True)
    assert window._title_bar._schedule_light == "red"
    told, = notices(window)
    assert "Weekly Sales no longer runs by itself" in told
    assert "flograph's folder has moved." in told
    dialog = show(all_of_them=True)
    assert rows(dialog) == {"Weekly Sales": "Its schedule has moved"}
    assert (f"Windows looks for this schedule where it is no longer: {was}"
            in texts(dialog))
    assert not button(dialog, "run").isEnabled()
    click(qtbot, window, "mend")
    assert "runs by itself again: every day at 07:30" in say(dialog)
    assert rows(dialog) == {"Weekly Sales": "Worked, 1 file"}
    assert str(schedules.path_of(one.id)) in windows.held[one.id].xml


def test_other_times_in_windows_are_left_alone(qtbot, window, windows, flow,
                                               show):
    one = scheduled(flow, windows)
    windows._again(schedules.Schedule(**{**vars(one), "when": When(
        "daily", 23, 59)}), a_launch(one.id))
    dialog = show(all_of_them=True)
    assert "Its times were changed in Windows Task Scheduler" in texts(dialog)
    assert not dialog.findChildren(QPushButton, "schedule_mend_button")
    assert dialog._all.list.topLevelItem(0).text(1) == "Every day at 23:59"
    click(qtbot, window, "pause")
    click(qtbot, window, "pause")
    assert windows.did == ["pause", "resume"]
    assert say(dialog) == "Weekly Sales runs again, at the times set in Windows."


def test_a_flow_that_moved_is_found(qtbot, window, windows, flow, show,
                                    monkeypatch):
    one = scheduled(flow, windows)
    there = flow.path.rename(flow.folder / "Sales by week.flograph")
    dialog = show(all_of_them=True)
    monkeypatch.setattr(schedule_dialog.QFileDialog, "getOpenFileName",
                        lambda *_args: (str(there), ""))
    click(qtbot, window, "mend")
    assert schedules.load(schedules.path_of(one.id)).flow == str(there)
    assert "Sales by week" in rows(dialog)


def test_its_reports_are_found_as_well(qtbot, window, windows, flow, show,
                                       monkeypatch):
    """A run that fails leaves its note beside the report that is there."""
    page = flow.page("Sales went up.", title="Weekly")
    step = flow.report(page, path="Weekly.html")
    dialog = show(flow)
    click(qtbot, window, "start")
    one, = schedules.here()
    assert one.reports == {step.id: str(flow.folder / "Weekly.html")}
    # another step has come to it since
    letter = flow.text_file("Letter", path="letter.txt")
    flow.save()
    there = flow.folder.rename(flow.folder.with_name("New place"))
    look(qtbot, window)
    chosen = [there / "Weekly Sales.flograph"]
    monkeypatch.setattr(schedule_dialog.QFileDialog, "getOpenFileName",
                        lambda *_args: (str(chosen[0]), ""))
    dialog = show(all_of_them=True)
    click(qtbot, window, "mend")
    now, = schedules.here()
    assert now.reports == {step.id: str(there / "Weekly.html")}
    assert set(now.promised) == {step.id, letter.id}
    # one that can't be read is not taken
    chosen[0].unlink()
    chosen[0] = there / "Notes.flograph"
    chosen[0].write_text("nothing of the sort", encoding="utf-8")
    look(qtbot, window)
    click(qtbot, window, "mend")
    assert "The saved flow can't be read" in say(dialog)
    assert schedules.here() == [now]


def test_one_that_is_found_and_would_not_start(
        qtbot, window, windows, flow, show, monkeypatch):
    """It has a value for a variable that has gone. The window says so once
    it is found, and there it can be taken out."""
    report(flow)
    scheduled(flow, windows, values={"region": "South"})
    there = flow.path.rename(flow.folder / "Sales by week.flograph")
    dialog = show(all_of_them=True)
    monkeypatch.setattr(schedule_dialog.QFileDialog, "getOpenFileName",
                        lambda *_args: (str(there), ""))
    click(qtbot, window, "mend")
    assert schedules.here()[0].flow == str(there)
    assert window.open_path(str(there))
    dialog = show()
    assert "As it is, no run would start." in texts(dialog)


def test_the_file_of_the_open_flow_has_gone(
        qtbot, window, windows, flow, show, monkeypatch):
    one = scheduled(flow, windows)
    dialog = show(flow)
    there = flow.path.rename(flow.folder / "Sales by week.flograph")
    look(qtbot, window)
    page = texts(dialog)
    assert "Weekly Sales can't run by itself just now." in page
    assert page.count("The flow is not there any more, or the drive") == 1
    assert "Errno" not in page
    monkeypatch.setattr(schedule_dialog.QFileDialog, "getOpenFileName",
                        lambda *_args: (str(there), ""))
    click(qtbot, window, "mend")
    assert schedules.load(schedules.path_of(one.id)).flow == str(there)
    # and the same words where it has no schedule
    page = texts(dialog)
    assert "Weekly Sales is not scheduled." in page
    assert "The flow is not there any more, or the drive" in page


def test_what_another_computer_has(qtbot, window, windows, flow, show,
                                   monkeypatch):
    scheduled(flow, computer="OFFICE")
    dialog = show(all_of_them=True)
    assert rows(dialog) == {
        "Weekly Sales": "Belongs to another computer, OFFICE"}
    assert "No flow runs by itself on this PC." in texts(dialog)
    details = shown(dialog, "schedule_details")
    assert "Its runs can be seen there." in details
    assert "never" not in texts(dialog)
    assert "has not run yet" not in texts(dialog)
    assert not button(dialog, "run").isEnabled()
    assert not button(dialog, "pause").isEnabled()
    assert window.schedules.of(flow.path) is None
    assert not dialog.findChildren(QPushButton, "schedule_mend_button")
    monkeypatch.setattr(ScheduleDialog, "_may_remove", lambda *_args: True)
    click(qtbot, window, "remove")
    assert "remove" not in windows.did and schedules.here() == []


def test_a_pc_with_another_name(qtbot, window, windows, flow, show,
                                monkeypatch):
    """Its tasks are still in Windows, and each of their runs is refused."""
    report(flow)
    one = scheduled(flow, windows)
    a_run(one, 0, wrote())
    renamed(monkeypatch)
    window.open_path(str(flow.path))
    look(qtbot, window)
    assert window._title_bar._schedule_light == "red"
    assert window.schedules.says_after_save() == ""
    says = (f"This PC was called {one.computer} when this schedule was made, "
            f"so it does not run.")
    dialog = show()
    page = texts(dialog)
    assert "Weekly Sales does not run by itself any more." in page
    assert says in page
    assert not button(dialog, "run").isEnabled()
    dialog = show(all_of_them=True)
    assert rows(dialog) == {"Weekly Sales": "This PC has another name now"}
    assert "No flow runs by itself on this PC. 1 needs a look." in texts(dialog)
    assert says in texts(dialog)
    click(qtbot, window, "mend")
    kept, = schedules.here()
    assert kept.computer == "NEW-NAME" and windows.did == ["name", "put"]
    assert "Weekly Sales runs by itself again: every day" in say(dialog)
    # and what it missed under the old name is no news any more
    assert rows(dialog) == {"Weekly Sales": "Worked, 1 file"}
    assert button(dialog, "run").isEnabled()


def test_the_one_that_runs_comes_before_one_under_the_old_name(
        qtbot, window, windows, registry, tmp_path, show, monkeypatch):
    """Each flow has one made under the old name, and one made since."""
    flows = list(others(registry, tmp_path, *"ABCDEFGH"))
    for one in flows:
        scheduled(one, windows, When("daily", 6, 0))
    renamed(monkeypatch)
    new = {scheduled(one, windows, When("daily", 9, 0)).id for one in flows}
    look(qtbot, window)
    assert {window.schedules.of(one.path).schedule.id for one in flows} == new
    # with the new one gone, the old one says what is wrong
    for id in new:
        schedules.remove(id)
        del windows.held[id]
    look(qtbot, window)
    assert {window.schedules.of(one.path).trouble for one in flows} == {
        "renamed"}


def test_saving_takes_it_over_as_well(qtbot, window, windows, flow, show,
                                      monkeypatch):
    report(flow)
    scheduled(flow, windows)
    renamed(monkeypatch)
    dialog = show(flow)
    dialog._this._when.at.setTime(QTime(9, 0))
    settle(qtbot, window)
    click(qtbot, window, "start")
    assert schedules.here()[0].computer == "NEW-NAME"
    assert "Saved. Weekly Sales runs every day at 09:00" in say(dialog)


def test_removing_the_one_under_the_old_name(qtbot, window, windows, flow,
                                             show, monkeypatch, registry,
                                             tmp_path):
    other, = others(registry, tmp_path, "Stock Levels")
    for one in (flow, other):
        scheduled(one, windows)
    renamed(monkeypatch)
    asked = []
    monkeypatch.setattr(schedule_dialog.QMessageBox, "exec", lambda self: (
        asked.append(self.text()), self.buttons()[0].click()))
    dialog = show(all_of_them=True)
    for name in ("Weekly Sales", "Stock Levels"):
        # the name that the other's run is told by stays with the other
        assert "no name" not in windows.did
        choose(qtbot, window, name)
        click(qtbot, window, "remove")
    assert windows.held == {} and rows(dialog) == {}
    assert windows.did[-1] == "no name"
    assert "It won't run by itself any more." in asked[0]


def test_a_schedule_that_cannot_be_read(qtbot, window, windows, flow, show,
                                        monkeypatch):
    """Each of its runs fails and says to look here, so here it has to be."""
    one = scheduled(flow, windows)
    schedules.path_of(one.id).write_text("{", encoding="utf-8")
    dialog = show(all_of_them=True)
    assert rows(dialog) == {"Weekly Sales": "Can't be read"}
    monkeypatch.setattr(ScheduleDialog, "_may_remove", lambda *_args: True)
    click(qtbot, window, "remove")
    assert windows.held == {} and rows(dialog) == {}


def test_the_folder_of_the_schedules_has_gone(qtbot, window, windows, flow,
                                              show, monkeypatch):
    """Windows goes on starting them, and each run says to look here."""
    one = scheduled(flow, windows)
    look(qtbot, window)
    schedules.path_of(one.id).unlink()
    schedules.folder().rmdir()
    look(qtbot, window)
    assert [one.trouble for one in window.schedules.known] == ["lost"]
    dialog = show(all_of_them=True)
    assert rows(dialog) == {"Weekly Sales": "Can't be read"}
    monkeypatch.setattr(ScheduleDialog, "_may_remove", lambda *_args: True)
    click(qtbot, window, "remove")
    assert windows.held == {} and rows(dialog) == {}
    assert "is gone" in say(dialog)


def test_one_that_is_odd_hides_no_other(qtbot, window, windows, registry,
                                         tmp_path, show):
    good, odd, half = others(registry, tmp_path, "Good", "Odd", "Half")
    a_run(scheduled(good, windows), 0, wrote())
    one, two = scheduled(odd, windows), scheduled(half, windows)
    windows.held[one.id] = replace(windows.held[one.id], xml="")
    xml = windows.held[two.id].xml
    windows.held[two.id] = replace(windows.held[two.id], xml=xml.replace(
        "<DaysInterval>1</DaysInterval>", ""))
    dialog = show(all_of_them=True)
    found = rows(dialog)
    assert found["Odd"] == "Can't be read in Windows"
    assert found["Good"] == "Worked, 1 file" and len(found) == 3
    choose(qtbot, window, "Odd")
    assert "can't be read, so it doesn't run by itself" in texts(dialog)
    click(qtbot, window, "mend")
    assert "Odd runs by itself again: every day at 07:30" in say(dialog)
    assert rows(dialog)["Odd"] != "Can't be read in Windows"


def test_a_look_that_failed_says_so(qtbot, window, windows, flow, show,
                                    monkeypatch):
    report(flow)
    scheduled(flow, windows)
    dialog = show(flow)

    def broken(_which):
        raise OSError("the disk is away")

    with monkeypatch.context() as patch:
        patch.setattr(schedule_watch, "read_standings", broken)
        look(qtbot, window)
        for tab in (0, 1):
            dialog._tabs.setCurrentIndex(tab)
            assert "may be out of date: OSError: the disk is away" in (
                texts(dialog))
        assert "Weekly Sales" in rows(dialog)       # what was known stays
    look(qtbot, window)
    assert "out of date" not in texts(dialog)


def test_windows_cannot_be_asked(qtbot, window, windows, flow, show,
                                  monkeypatch):
    """What it had before may be there or not. Nothing is green then."""
    report(flow)
    one = scheduled(flow, windows)
    a_run(one, 0, wrote())
    window.settings.setValue("recent_files", [str(flow.path)])

    def no():
        raise windows_tasks.Refused("Windows Task Scheduler does not answer.")

    with monkeypatch.context() as patch:
        patch.setattr(windows_tasks, "tasks", no)
        dialog = show(flow)
        why = ("Windows can't be asked just now whether it still runs by "
               "itself. Windows Task Scheduler does not answer.")
        page = texts(dialog)
        assert "Weekly Sales has a schedule." in page and why in page
        assert window._title_bar._schedule_light == "grey"
        tip = window._title_bar._schedule_btn.toolTip()
        assert "can't be asked just now" in tip and "Runs every" not in tip
        assert window.schedules.says_after_save() == ""
        dialog._tabs.setCurrentIndex(1)
        settle(qtbot, window)
        page = texts(dialog)
        assert "Windows can't be asked just now which flows run by" in page
        assert why in page and rows(dialog) == {"Weekly Sales": "Worked, 1 file"}
        window.show_start_screen()
        settle(qtbot, window)
        assert window._start_screen.schedule_link.isHidden()
    look(qtbot, window)
    assert window._title_bar._schedule_light == "green"
    assert "can't be asked" not in texts(dialog)


def test_nothing_is_said_before_windows_has_answered(
        qtbot, window, windows, flow, show, monkeypatch):
    monkeypatch.setattr(schedule_dialog, "PATIENCE_MS", 50)
    report(flow)
    a_run(scheduled(flow, windows), 0, failed(), code=1, says="It stopped.")
    assert window.open_path(str(flow.path))
    with late(windows_tasks, "tasks"):
        window.schedules.show()
        dialog = window.schedules._dialog
        for tab in (0, 1):
            dialog._tabs.setCurrentIndex(tab)
            page = texts(dialog)
            assert "Asking Windows" in page
            assert "not scheduled" not in page and "No flow runs" not in page
            assert not button(dialog, "run").isEnabled()
        still = "There is no answer yet. Until it comes, nothing can be changed"
        qtbot.waitUntil(lambda: still in texts(dialog), timeout=10000)
    settle(qtbot, window)
    dialog._tabs.setCurrentIndex(0)
    page = texts(dialog)
    assert "Weekly Sales runs by itself on this PC." in page
    assert still not in page and "Asking Windows" not in page
    # nor does an order leave somebody waiting without a word
    with late(windows_tasks, "pause"):
        button(dialog, "pause").click()
        assert say(dialog) == "Asking Windows…"
        qtbot.waitUntil(lambda: still in say(dialog), timeout=10000)
    settle(qtbot, window)
    assert "is paused" in say(dialog) and still not in texts(dialog)


def test_the_trigger_is_switched_off_in_windows(
        qtbot, window, windows, registry, tmp_path, show):
    flow, = others(registry, tmp_path, "Weekly Sales")
    report(flow)
    one = scheduled(flow, windows)
    a_run(one, 30, wrote())
    task = windows.held[one.id]
    windows.held[one.id] = replace(task, next_run=None, xml=re.sub(
        r"(?s)(<CalendarTrigger>.*?<Enabled>)true", r"\1false", task.xml))
    assert schedules.read_task(windows.held[one.id].xml).when is None
    dialog = show(flow)
    page = texts(dialog)
    assert "Weekly Sales does not run by itself any more." in page
    assert "has no next time for it" in page
    assert window._title_bar._schedule_light == "amber"
    assert schedule_watch.note_of(dialog.standing_here(), datetime.now()) == (
        "no longer runs by itself")
    click(qtbot, window, "mend")
    assert windows.did == ["resume"]
    assert "Weekly Sales runs by itself on this PC." in texts(dialog)


# ---------------------------------------------------------------- one run now

def test_run_now_goes_through_windows(qtbot, window, windows, flow, show):
    report(flow)
    one = scheduled(flow, windows)
    a_run(one, 1)
    dialog = show(flow)
    click(qtbot, window, "run")
    assert windows.did == ["run"]
    assert button(dialog, "run").text() == "Stop"
    record = runlog.Writer(runlog.new_path(one.flow))
    record.start(one.flow, "1", "hand", one.id)
    record.begins("r", "Read stock")
    qtbot.waitUntil(lambda: "[Read stock] is at work" in say(dialog),
                    timeout=30000)
    record.ends("r", "Read stock", "ran", 1)
    record.wrote("s", "Save", "a.html")
    record.finish(0, "It worked.")
    record.close()
    qtbot.waitUntil(lambda: "Worked, 1 file." in say(dialog), timeout=30000)
    settle(qtbot, window)
    assert button(dialog, "run").text() == "Run Now"


def test_how_a_run_went_is_said_with_its_time(
        qtbot, window, windows, flow, show, ahead):
    """The window may have been closed, and opened again the next day."""
    report(flow)
    one = scheduled(flow, windows)
    dialog = show(flow)
    click(qtbot, window, "run")
    dialog.close()
    ran = runlog.read(a_run(one, 0, wrote())).started
    now = ahead(days=1)
    show()
    qtbot.waitUntil(lambda: "Worked, 1 file." in say(dialog), timeout=30000)
    assert (f"Weekly Sales, run {schedules.moment_in_words(ran, now)}: Worked, "
            f"1 file." in say(dialog))


def test_a_run_that_windows_starts_is_seen_in_the_open_window(
        qtbot, window, windows, flow, show, monkeypatch):
    """Somebody tries it out: a time in five minutes, and the window left open
    to see it happen. Windows tells nobody that it has started it."""
    report(flow)
    one = scheduled(flow, windows, in_days(2))
    dialog = show(flow)
    assert "Did not run" in texts(dialog)
    timer = dialog._timer
    assert timer.isActive() and timer.interval() == schedule_dialog.SEE_MS
    # just after it is due, if that is sooner
    windows.next_run = datetime.now() + timedelta(seconds=10)
    monkeypatch.setattr(windows_tasks, "tasks", lambda: [
        replace(task, next_run=windows.next_run)
        for task in windows.held.values()])
    window.schedules.look()
    settle(qtbot, window)
    assert 5000 < timer.interval() < 10_000 + schedule_dialog.BEGUN_MS
    a_run(one)
    windows.next_run = datetime.now() + timedelta(days=7)
    timer.timeout.emit()
    settle(qtbot, window)
    assert "Did not run" not in texts(dialog)
    assert "Worked" in texts(dialog)
    assert timer.interval() == schedule_dialog.SEE_MS
    dialog.hide()
    timer.timeout.emit()
    assert not timer.isActive()


def test_a_run_that_takes_long_to_begin(qtbot, window, windows, flow, show,
                                        monkeypatch):
    """Windows has started it, and it has written nothing yet: an old PC."""
    report(flow)
    scheduled(flow, windows, in_days(2))
    dialog = show(flow)
    assert dialog._timer.interval() == schedule_dialog.SEE_MS
    monkeypatch.setattr(windows_tasks, "tasks", lambda: [
        replace(task, running=True) for task in windows.held.values()])
    window.schedules.look()
    settle(qtbot, window)
    assert dialog._timer.interval() == schedule_dialog.POLL_MS


def test_the_window_looks_when_somebody_comes_back_to_it(
        qtbot, window, windows, flow, show, monkeypatch):
    """To the Schedule window, that is, and not to the one behind it."""
    report(flow)
    one = scheduled(flow, windows, in_days(2))
    dialog = show(flow)
    monkeypatch.setattr(window, "isActiveWindow", lambda: False)
    a_run(one)
    window.schedules._looked_at -= 2 * schedule_watch.STALE_S
    monkeypatch.setattr(dialog, "isActiveWindow", lambda: False)
    window.schedules._on_focus()
    settle(qtbot, window)
    assert "Did not run" in texts(dialog)
    monkeypatch.setattr(dialog, "isActiveWindow", lambda: True)
    window.schedules._on_focus()
    settle(qtbot, window)
    assert "Worked" in texts(dialog)


def test_no_look_is_asked_for_while_one_is_out(
        qtbot, window, windows, flow, show):
    """Only the newest answer counts, so a slow one would never do."""
    report(flow)
    one = scheduled(flow, windows)
    dialog = show(flow)
    with late(schedule_watch, "read_standings"):
        window.schedules.look()
        waiting = len(windows_tasks._waiting)
        for _second in range(5):
            dialog._poll()
        assert len(windows_tasks._waiting) == waiting
        a_run(one, 0, wrote())
    qtbot.waitUntil(lambda: "Worked, 1 file." in texts(dialog), timeout=10000)
    settle(qtbot, window)


def test_windows_is_asked_why_no_run_came_of_it(
        qtbot, window, windows, flow, show, monkeypatch):
    monkeypatch.setattr(schedule_dialog, "STARTS_WITHIN_S", 0)
    report(flow)
    scheduled(flow, windows)
    dialog = show(flow)
    click(qtbot, window, "run")
    qtbot.waitUntil(lambda: "Windows says: It has not run yet." in say(dialog),
                    timeout=30000)


def test_a_flow_without_a_schedule_is_run_all_the_same(
        qtbot, window, windows, flow, show):
    flow.variables("who = nobody")
    flow.text_file("Letter", "to ${who}", "letter.txt")
    dialog = show(flow)
    # which is where a schedule puts it as well
    assert str(flow.folder / "letter.txt") in shown(dialog, "schedule_makes")
    dialog._this._values.edits["who"].setText("Ann")
    settle(qtbot, window)
    click(qtbot, window, "run")
    qtbot.waitUntil(lambda: "Worked, 1 file." in say(dialog), timeout=120000)
    assert (flow.folder / "letter.txt").read_text() == "to Ann"
    assert windows.did == [] and schedules.here() == []


def test_stop_ends_the_run(qtbot, window, windows, flow, show):
    flow.step("Nap", script=NAPS)
    flow.text_file("Letter", path=str(flow.folder / "letter.txt"))
    dialog = show(flow)
    click(qtbot, window, "run")
    qtbot.waitUntil(lambda: "[Nap] is at work" in say(dialog), timeout=120000)
    click(qtbot, window, "run")
    qtbot.waitUntil(lambda: "It was stopped by hand, at [Nap]." in say(dialog),
                    timeout=60000)
    run = runlog.last(str(flow.path))
    assert run.outcome == "failed"
    assert not any(runlog._going(*one) for one in run.processes[:-1])
    assert button(dialog, "run").text() == "Run Now"


@pytest.mark.parametrize("begun", [False, True])
def test_stop_right_after_run_now(qtbot, window, windows, flow, show,
                                  monkeypatch, begun):
    """The window has not seen the record of the run, or there is none yet."""
    monkeypatch.setattr(schedule_dialog, "POLL_MS", 1_000_000)
    flow.step("Nap", script=NAPS)
    flow.text_file("Letter", path=str(flow.folder / "letter.txt"))
    dialog = show(flow)
    click(qtbot, window, "run")
    if begun:
        qtbot.waitUntil(lambda: runlog.last(str(flow.path)) is not None,
                        timeout=60000)
    click(qtbot, window, "run")

    def said():
        dialog._poll()
        settle(qtbot, window)
        return "stopped by hand" in say(dialog)

    qtbot.waitUntil(said, timeout=60000)
    assert say(dialog).startswith(
        "Weekly Sales, run " if begun else "Weekly Sales")
    run = runlog.last(str(flow.path))
    assert run is None and not begun or run.sentence.startswith(
        "It was stopped by hand")


def test_stop_as_its_record_begins(outside, flow):
    """For a moment there is a record that says nothing, not even whose it is."""
    flow.save()
    path = runlog.new_path(str(flow.path))
    path.parent.mkdir(parents=True)
    path.touch()
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        one = schedules.new(flow.path, When("daily", 7, 30))
        schedule_dialog._end(one, None, process, "")
        process.wait(10)
    finally:
        process.kill()
    assert runlog.read(path).sentence == "It was stopped by hand."


def test_a_stop_that_windows_refuses(qtbot, window, windows, flow, show):
    report(flow)
    scheduled(flow, windows)
    dialog = show(flow)
    click(qtbot, window, "run")
    windows.refuses = "Windows does not answer."
    click(qtbot, window, "run")
    assert say(dialog) == "Windows does not answer."
    dialog._poll()
    settle(qtbot, window)
    assert "stopped by hand" not in say(dialog)
    assert button(dialog, "run").text() == "Stop"
    dialog._started.clear()


def test_two_runs_at_once(qtbot, window, windows, registry, tmp_path, show,
                          monkeypatch):
    """Each can be stopped, whichever was started last."""
    class Going:
        def poll(self):
            return None

    ended = []
    monkeypatch.setattr(schedule_dialog, "_begin", lambda *_a: ("", Going()))
    monkeypatch.setattr(schedule_dialog, "_end",
                        lambda schedule, *_rest: ended.append(schedule.name))
    alpha, beta = others(registry, tmp_path, "Alpha", "Beta")
    for one in (alpha, beta):
        one.text_file("Letter", path=str(tmp_path / f"{one.path.stem}.txt"))
        one.save()

    def at(one):
        assert window.open_path(str(one.path))
        settle(qtbot, window)
        return button(dialog, "run").text()

    dialog = show(alpha)
    click(qtbot, window, "run")
    assert button(dialog, "run").text() == "Stop"
    assert at(beta) == "Run Now"
    click(qtbot, window, "run")
    assert "Beta is starting" in say(dialog)
    assert at(alpha) == "Stop"
    click(qtbot, window, "run")
    assert ended == ["Alpha"]
    assert at(beta) == "Stop"
    dialog._started.clear()


# ---------------------------------------------------------- in the main window

def look(qtbot, window, **how):
    window.schedules.look(**how)
    settle(qtbot, window)


def test_a_flow_without_a_schedule_shows_nothing(qtbot, window, flow):
    window.open_path(str(flow.save()))
    look(qtbot, window, tell=True)
    assert window._title_bar._schedule_btn.isHidden()
    assert window.schedules.says_after_save() == ""
    window._save()
    assert "·" not in window.status_message()


def test_the_clock_and_the_words_after_a_save(qtbot, window, windows, flow,
                                              monkeypatch):
    one = scheduled(flow, windows)
    a_run(one, 0, wrote())
    window.open_path(str(flow.path))
    look(qtbot, window)
    clock = window._title_bar._schedule_btn
    assert not clock.isHidden()
    assert window._title_bar._schedule_light == "green"
    assert "Runs every day at 07:30." in clock.toolTip()
    assert "worked, 1 file." in clock.toolTip()
    window._save()
    assert re.search(r"the schedule uses this version from \w+ at 07:30",
                     window.status_message())

    a_run(one, -0.0001, failed(), code=1, says="[Read stock] stopped.")
    look(qtbot, window)
    assert window._title_bar._schedule_light == "red"

    monkeypatch.setattr(mainwindow.QFileDialog, "getSaveFileName", lambda *_a: (
        str(flow.folder / "Another.flograph"), ""))
    window._save_as()
    assert "The schedule still runs Weekly Sales." in window.status_message()
    assert clock.isHidden()
    window._save()
    assert "still runs" not in window.status_message()
    window._new_project()
    assert clock.isHidden()


def test_a_save_as_that_failed(qtbot, window, windows, flow, monkeypatch):
    scheduled(flow, windows)
    window.open_path(str(flow.path))
    look(qtbot, window)
    told = []
    monkeypatch.setattr(keeping, "choose", lambda _window, _title, text, *_:
                        told.append(text) or -1)        # and then Cancel
    for path in (flow.folder / "not there" / "Another.flograph", flow.path):
        monkeypatch.setattr(mainwindow.QFileDialog, "getSaveFileName",
                            lambda *_args, path=path: (str(path), ""))
        window._save_as()
    assert len(told) == 1
    assert "still runs" not in window.status_message()
    assert "the schedule uses this version from" in window.status_message()


def test_the_clock_opens_the_window(qtbot, window, windows, flow):
    scheduled(flow, windows)
    window.open_path(str(flow.path))
    look(qtbot, window)
    window._title_bar._schedule_btn.click()
    assert window.schedules._dialog.isVisible()
    settle(qtbot, window)


def test_the_menu_and_the_report_page(qtbot, window, windows, flow):
    page = flow.page("Sales went up.", title="Weekly sales")
    window.open_path(str(flow.save()))
    window.action_schedule.trigger()
    dialog = window.schedules._dialog
    assert dialog.isVisible() and dialog._tabs.currentIndex() == 0
    dialog.close()
    window._dashboard_pages[page.id]._schedule_btn.click()
    assert dialog.isVisible() and dialog._this.asked_page == page.id
    settle(qtbot, window)


def test_the_start_screen(qtbot, window, windows, registry, tmp_path):
    good, bad, plain = others(registry, tmp_path, "Good", "R&D", "Plain")
    a_run(scheduled(good, windows, When("weekdays", 7, 30)), 0, wrote())
    a_run(scheduled(bad, windows), 0, failed(), code=1, says="It stopped.")
    plain.save()
    window.settings.setValue("recent_files", [
        str(one.path) for one in (good, bad, plain)])
    window.show_start_screen()
    settle(qtbot, window)
    screen = window._start_screen
    qtbot.waitUntil(lambda: all(row.detail_label.text()
                                for row in screen.rows()), timeout=20000)
    notes = {Path(row._path).stem: row.detail_label.text()
             for row in screen.rows()}
    assert notes["Good"] == "runs every weekday at 07:30"
    assert re.fullmatch(r"last run failed \w+ at \d\d:\d\d", notes["R&D"])
    assert notes["Plain"].startswith("edited")
    # on a button one & alone would underline the letter after it
    assert screen.schedule_link.text() == "A scheduled flow needs a look: R&&D"
    assert not screen.schedule_link.isHidden()
    screen.schedule_link.click()
    dialog = window.schedules._dialog
    assert dialog._tabs.currentIndex() == 1
    settle(qtbot, window)
    assert dialog.chosen().schedule.name == "R&D"


def test_the_start_screen_names_no_time_that_is_not_so(
        qtbot, window, windows, registry, tmp_path, monkeypatch):
    moved, other = others(registry, tmp_path, "Moved", "Other PC")
    for one in (moved, other):
        scheduled(one, windows)
    set_there(windows, schedules.for_flow(moved.path), When("daily", 23, 59))
    window.settings.setValue("recent_files", [
        str(one.path) for one in (moved, other)])

    def notes():
        window.show_start_screen()
        settle(qtbot, window)
        look(qtbot, window)
        return {Path(row._path).stem: row.detail_label.text()
                for row in window._start_screen.rows()}

    assert notes()["Moved"] == "its times were changed in Windows"
    window.open_path(str(moved.path))
    tip = window._title_bar._schedule_btn.toolTip()
    assert "07:30" not in tip and "to every day at 23:59" in tip
    renamed(monkeypatch)
    assert set(notes().values()) == {"no longer runs by itself"}
    link = window._start_screen.schedule_link
    assert link.text() == "2 scheduled flows need a look: Moved, Other PC"


def test_the_start_screen_says_which_report_was_not_made(
        qtbot, window, windows, flow):
    a_run(scheduled(flow, windows), 0, wrote(), not_made=[
        ["t", "Save weekly report"]])
    window.settings.setValue("recent_files", [str(flow.path)])
    window.show_start_screen()
    settle(qtbot, window)
    screen = window._start_screen
    assert screen.rows()[0].detail_label.text() == (
        "not made: Save weekly report")
    assert screen.schedule_link.text() == (
        "A scheduled flow needs a look: Weekly Sales")


def test_without_schedules_the_start_screen_is_as_it_was(
        qtbot, window, flow):
    window.settings.setValue("recent_files", [str(flow.save())])
    window.show_start_screen()
    settle(qtbot, window)
    screen = window._start_screen
    assert screen.schedule_link.isHidden()
    label = screen.rows()[0].detail_label
    qtbot.waitUntil(lambda: label.text().startswith("edited"), timeout=20000)


# ----------------------------------------------------------- when flograph opens

@pytest.fixture
def at_the_window(window, monkeypatch):
    monkeypatch.setattr(window, "isActiveWindow", lambda: True)
    window.show()
    return window


def notices(window):
    return [texts(one) for one in window.findChildren(
        NoticeToast, "schedule_toast") if not one.isHidden()]


def test_a_failure_is_told_once(qtbot, at_the_window, windows, flow):
    window, one = at_the_window, scheduled(flow, windows)
    a_run(one, 0, failed(), {
        "do": "news", "title": "Weekly Sales was not made",
        "says": "[Read stock] stopped. Click to see why."},
        code=1, says="It stopped.")
    look(qtbot, window, tell=True)
    told, = notices(window)
    assert "Weekly Sales was not made" in told
    window.schedules._notice.close()
    look(qtbot, window, tell=True)
    assert notices(window) == []
    # the next failure is another one
    a_run(one, -0.0001, failed(), code=1, says="It stopped again.")
    look(qtbot, window, tell=True)
    assert "It stopped again." in notices(window)[0]
    window.schedules._notice._on_click()
    settle(qtbot, window)
    assert window.schedules._dialog._tabs.currentIndex() == 1
    assert notices(window) == []


def test_the_notice_opens_the_one_it_is_about(
        qtbot, at_the_window, windows, registry, tmp_path):
    """And not the first in the list that needs a look, for another reason."""
    window = at_the_window
    alpha, beta = others(registry, tmp_path, "Alpha", "Beta")
    a_run(scheduled(alpha, windows), 0, wrote())
    alpha.path.unlink()
    a_run(scheduled(beta, windows), 0, failed(), code=1, says="It stopped.")
    look(qtbot, window, tell=True)
    told, = notices(window)
    assert "Beta was not made" in told
    window.schedules._notice._on_click()
    settle(qtbot, window)
    assert window.schedules._dialog.chosen().schedule.name == "Beta"


def test_each_run_that_was_missed_is_told(qtbot, at_the_window, windows, flow,
                                          monkeypatch):
    """Also today's, when yesterday's was on show as today's was due."""
    window, today = at_the_window, datetime.now().replace(hour=7, minute=25)
    at = [today]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at[0]

    monkeypatch.setattr(schedule_watch, "datetime", Clock)
    scheduled(flow, windows, When("daily", 7, 30), catch_up=False)
    look(qtbot, window)
    at[0] = today.replace(minute=35)
    window.schedules.seen(window.schedules.known)
    at[0] = today.replace(minute=45)
    look(qtbot, window, tell=True)
    assert notices(window) == []
    at[0] = today.replace(hour=12)
    look(qtbot, window, tell=True)
    assert "did not run today at 07:30" in notices(window)[0]


def test_a_run_that_stopped_in_the_middle_is_told(qtbot, at_the_window,
                                                  windows, flow):
    """Nobody else could: what looks after a run had gone with it."""
    a_run(scheduled(flow, windows), 0,
          {"do": "begins", "id": "r", "label": "Read stock"}, code=None)
    look(qtbot, at_the_window, tell=True)
    assert "stopped in the middle, at [Read stock]" in notices(at_the_window)[0]


def test_one_that_cannot_start_is_told_before_it_is_missed(
        qtbot, at_the_window, windows, flow, monkeypatch):
    window, now = at_the_window, datetime.now() - timedelta(hours=2)
    one = scheduled(flow, windows, When("daily", now.hour, now.minute))
    renamed(monkeypatch)
    look(qtbot, window, tell=True)
    told, = notices(window)
    assert "Weekly Sales no longer runs by itself" in told
    assert "This PC has another name now." in told
    window.schedules._notice.close()
    look(qtbot, window, tell=True)
    assert notices(window) == []
    # something else that keeps it from starting is news again
    renamed(monkeypatch, one.computer)
    windows._again(one, Launch([str(flow.path.parent / "gone" / "pythonw"),
                                "-P"], "", "", ""))
    look(qtbot, window, tell=True)
    assert "The flograph it starts is no longer there." in notices(window)[0]


@pytest.mark.parametrize("name", ["renamed", "gone"])
def test_what_keeps_it_from_starting_is_told_as_long_as_it_does(
        qtbot, at_the_window, windows, flow, monkeypatch, ahead, name):
    window = at_the_window
    one = scheduled(flow, windows, When("daily", 7, 30))
    if name == "renamed":
        renamed(monkeypatch)
    else:
        windows._again(one, Launch([str(flow.folder / "gone" / "pythonw"),
                                    "-P"], "", "", ""))
    for day in range(3):
        ahead(days=day)
        for told in (1, 0):             # once for each time that was due
            look(qtbot, window, tell=True)
            assert len(notices(window)) == told
            if told:
                window.schedules._notice.close()
    ahead(days=9)
    window.schedules.seen(window.schedules.known)       # as of the third day
    look(qtbot, window, tell=True)
    assert "Weekly Sales no longer runs by itself" in notices(window)[0]


def test_a_paused_one_that_could_not_start_is_no_news(
        qtbot, at_the_window, windows, flow, monkeypatch):
    scheduled(flow, windows, paused=True)
    renamed(monkeypatch)
    look(qtbot, at_the_window, tell=True)
    assert notices(at_the_window) == []


def test_windows_gets_its_time_to_catch_up(qtbot, at_the_window, windows,
                                           flow):
    window, now = at_the_window, datetime.now() - timedelta(hours=2)
    scheduled(flow, windows, When("daily", now.hour, now.minute))
    look(qtbot, window, tell=True)
    assert notices(window) == []
    assert window.schedules._timer.isActive()
    window.schedules._look_again()
    settle(qtbot, window)
    assert "Weekly Sales did not run" in notices(window)[0]


def test_one_that_is_not_to_catch_up_did_not_run(qtbot, at_the_window, windows,
                                                 flow):
    now = datetime.now() - timedelta(hours=2)
    scheduled(flow, windows, When("daily", now.hour, now.minute),
              catch_up=False)
    look(qtbot, at_the_window, tell=True)
    assert "did not run" in notices(at_the_window)[0]


def test_the_notice_waits_for_somebody(qtbot, window, windows, flow,
                                       monkeypatch):
    a_run(scheduled(flow, windows), 0, failed(), code=1, says="It stopped.")
    monkeypatch.setattr(window, "isActiveWindow", lambda: False)
    window.show()
    look(qtbot, window, tell=True)
    assert notices(window) == []
    monkeypatch.setattr(window, "isActiveWindow", lambda: True)
    window.schedules._on_focus()
    assert len(notices(window)) == 1


def test_the_window_closed_before_the_look(qtbot, window, windows, flow, show):
    """The look when flograph opens comes a few seconds later."""
    scheduled(flow, windows)
    dialog, watch = show(flow), window.schedules
    shiboken6.delete(dialog)
    shiboken6.delete(watch)
    watch.look(tell=True)


def test_who_has_seen_it_is_not_told(qtbot, at_the_window, windows, flow,
                                     show):
    window = at_the_window
    a_run(scheduled(flow, windows), 0, failed(), code=1, says="It stopped.")
    show(all_of_them=True).close()
    look(qtbot, window, tell=True)
    assert notices(window) == []


# ------------------------------------------------------------ Linux and macOS

def test_where_cron_makes_the_schedule(qtbot, window, outside, flow, show):
    pretend(outside, False)
    report(flow)
    dialog = show(flow)
    page = texts(dialog)
    assert "On this system cron makes the schedule. Add this line:" in page
    for not_here in ("Windows", "Wake the PC", "asleep then", "Start Schedule"):
        assert not_here not in page
    line = dialog._this.cron_line
    assert line.startswith("30 7 * * 1-5 pythonw")
    assert schedules.here() == []
    click(qtbot, window, "copy")
    one, = schedules.here()             # what the line starts
    assert str(schedules.path_of(one.id)) in line.replace("'", "")
    assert QApplication.clipboard().text() == line
    assert "crontab -e" in say(dialog)
    assert "Weekly Sales has a schedule." in texts(dialog)
    # somebody copies it by hand, and the window looks in the meantime
    dialog._this._cron_line.selectAll()
    window.schedules.look()
    settle(qtbot, window)
    assert dialog._this._cron_line.selectedText() == dialog._this.cron_line

    # cron goes on by the line it has, until somebody puts in the new one
    dialog._this._when.at.setTime(QTime(9, 0))
    settle(qtbot, window)
    click(qtbot, window, "start")
    assert "Now put the new line in your crontab" in say(dialog)
    hint = "Put this one in place of the old one:"
    assert hint in texts(dialog)
    dialog._this._note.setChecked(False)
    click(qtbot, window, "start")
    assert "The line that cron has stays as it is." in say(dialog)
    assert hint in texts(dialog)
    click(qtbot, window, "copy")
    assert QApplication.clipboard().text().startswith("0 9 * * 1-5 ")
    assert hint not in texts(dialog)

    dialog._this._when.day.setCurrentIndex(28)
    dialog._this._when.kind.setCurrentIndex(3)
    settle(qtbot, window)
    assert "cron has no way to say the last day of a month" in texts(dialog)
    assert not button(dialog, "copy").isEnabled()
    click(qtbot, window, "start")
    assert "cron has no way" in say(dialog)
    assert schedules.here()[0].when == When("weekdays", 9, 0)


def test_cron_on_a_pc_with_another_name(qtbot, at_the_window, outside, flow,
                                        show, monkeypatch):
    """Its line still starts the schedule, and each of the runs is refused."""
    window = at_the_window
    pretend(outside, False)
    report(flow)
    one = scheduled(flow)
    a_run(one, 0, wrote())
    renamed(monkeypatch)
    look(qtbot, window, tell=True)
    assert "This PC has another name now." in notices(window)[0]
    dialog = show(flow)
    assert window._title_bar._schedule_light == "red"
    page = texts(dialog)
    assert "Weekly Sales does not run by itself any more." in page
    assert (f"This PC was called {one.computer} when this schedule was made, "
            f"so it does not run." in page)
    dialog._tabs.setCurrentIndex(1)
    assert rows(dialog) == {"Weekly Sales": "This PC has another name now"}
    click(qtbot, window, "mend")
    assert schedules.here()[0].computer == "NEW-NAME"
    assert "Weekly Sales runs by itself again: every day at 07:30" in (
        say(dialog))
    assert "If cron here has no line for it, copy the one in This Flow." in (
        say(dialog))
    assert rows(dialog) == {"Weekly Sales": "Worked, 1 file"}
    # and its line has to go with it, under whatever name
    renamed(monkeypatch, "THIRD-NAME")
    look(qtbot, window)
    monkeypatch.setattr(ScheduleDialog, "_may_remove", lambda *_args: True)
    click(qtbot, window, "remove")
    assert "Take its line out of the list that crontab -e opens." in say(dialog)


# -------------------------------------------------------------- the small parts

@pytest.mark.parametrize("when", [
    When("daily", 0, 0), When("weekdays", 23, 59), When("days", 7, 5, (0, 6)),
    When("monthly", 8, 30, day=1), When("monthly", 8, 30, day=28),
    When("monthly", 8, 30, day=0)])
def test_the_form_holds_every_time(qtbot, when):
    changed = []
    row = schedule_dialog._WhenRow(lambda: changed.append(1))
    qtbot.addWidget(row)
    row.fill(when)
    assert row.when() == when


def test_the_words_for_a_column():
    now = datetime(2026, 12, 26, 14, 5)
    assert [schedule_watch.short_moment(datetime(*at), now) for at in (
        (2026, 12, 26, 6, 0), (2026, 12, 25, 7, 30), (2026, 12, 28, 7, 30),
        (2026, 12, 1, 8, 2), (2027, 1, 4, 8, 0))] == [
        "today 06:00", "yesterday 07:30", "Monday 07:30", "1 December 08:02",
        "4 January 2027 08:00"]


def test_the_limit(qtbot, window, windows, flow, show):
    report(flow)
    scheduled(flow, windows, limit_minutes=90)
    dialog = show(flow)
    this = dialog._this
    assert this._hours.value() == 2 and not this.changed
    this._hours.setValue(3)
    assert this.said().limit_minutes == 180 and this.changed
    this._limited.setChecked(False)
    assert this.said().limit_minutes == 0
    settle(qtbot, window)


# ------------------------------------------------------------- off, by default

class TestOffByDefault:
    """A schedule makes a task in Windows, which nobody is to be offered who
    hasn't asked for it in the settings."""

    @staticmethod
    def ways_in(window):
        """Every place that leads to the Schedule window, or speaks of it."""
        window.show_start_screen()
        screen = window._start_screen
        window._show_settings()
        settings = window._settings_dialog
        settings.show_page("Keyboard Shortcuts")
        QApplication.processEvents()        # Settings follows a moment later
        return {
            "shortcuts": any(
                item.text(0) == "Schedule…" and not item.isHidden() for item, *_
                in settings._grids["Keyboard Shortcuts"].settings),
            "menu": window.action_schedule.isVisible(),
            "keys": window.action_schedule.isEnabled(),
            "report page": any(not page._schedule_btn.isHidden()
                               for page in window._dashboard_pages.values()),
            "clock": not window._title_bar._schedule_btn.isHidden(),
            "start screen": not screen.schedule_link.isHidden() or any(
                row.detail_label.property("light") for row in screen.rows())}

    @staticmethod
    def check(window):
        from PySide6.QtWidgets import QCheckBox
        window._show_settings()
        return window._settings_dialog.findChild(
            QCheckBox, "schedules_enabled_checkbox")

    def test_nothing_shows_and_windows_is_not_asked(self, qtbot, unasked,
                                                    windows, flow):
        report(flow)
        assert unasked.open_path(str(flow.save()))
        # one that another computer has put there changes nothing here
        other = schedules.new(flow.path, When("daily", 7, 30))
        other.computer = "ANOTHER-PC"
        schedules.save(other)
        look(qtbot, unasked, tell=True)
        unasked.schedules.show()
        unasked.schedules.show(all_of_them=True)
        unasked._show_schedule()
        unasked._save()
        settle(qtbot, unasked)
        assert not unasked.schedules_enabled()
        assert not any(self.ways_in(unasked).values())
        assert unasked.schedules._dialog is None
        assert windows.on == set() and windows.did == []
        assert "schedule" not in unasked.status_message()

    def test_the_setting_brings_every_way_in(self, qtbot, unasked, windows,
                                             flow):
        report(flow)
        assert unasked.open_path(str(flow.save()))
        check = self.check(unasked)
        assert not check.isChecked()
        check.click()
        assert unasked.schedules_enabled()
        shows = self.ways_in(unasked)
        assert shows["menu"] and shows["keys"] and shows["report page"]
        assert shows["shortcuts"]
        assert not shows["clock"] and not shows["start screen"]
        page, = unasked._dashboard_pages.values()
        page._schedule_btn.click()
        settle(qtbot, unasked)
        assert unasked.schedules._is_open()
        assert windows.held == {}           # and still there is no task
        # off again, and all of it goes, the window as well
        check.click()
        assert not unasked.schedules_enabled()
        assert not any(self.ways_in(unasked).values())
        assert not unasked.schedules._is_open()

    def test_a_page_that_comes_later(self, window, flow):
        report(flow)
        assert window.open_path(str(flow.save()))
        page, = window._dashboard_pages.values()
        assert not page._schedule_btn.isHidden()

    def test_not_off_while_a_flow_still_runs_by_itself(
            self, qtbot, window, windows, flow, monkeypatch):
        told = []
        monkeypatch.setattr(QMessageBox, "information",
                            lambda parent, title, text: told.append(text))
        monkeypatch.setattr(ScheduleDialog, "_may_remove",
                            lambda *_args: True)
        one = scheduled(flow, windows)
        window.open_path(str(flow.path))
        check = self.check(window)
        assert check.isChecked()
        check.click()
        settle(qtbot, window)
        assert "Weekly Sales still has a schedule on this PC" in told[0]
        assert window.schedules_enabled() and check.isChecked()
        assert one.id in windows.held
        # the list is in front, and there it can be removed
        dialog = window.schedules._dialog
        assert window.schedules._is_open() and (
            dialog._tabs.currentIndex() == 1)
        click(qtbot, window, "remove")
        assert windows.held == {}
        check.click()
        assert len(told) == 1 and not window.schedules_enabled()
        assert not any(self.ways_in(window).values())

    def test_one_from_before_is_not_hidden(self, qtbot, registry, outside,
                                           windows, flow):
        """The settings were lost, or are those of another flograph."""
        scheduled(flow, windows)
        win = a_window(qtbot, registry)
        assert win.schedules_enabled() and win.action_schedule.isVisible()
        # so that the next start need not find it again
        assert win.settings.value(schedule_watch.ON, type=bool)

    def test_a_reset_of_the_settings(self, qtbot, window, windows, flow):
        window.reset_settings()
        assert not window.schedules_enabled()
        assert not window.action_schedule.isVisible()
        window.set_schedules_enabled(True)
        scheduled(flow, windows)
        window.reset_settings()
        settle(qtbot, window)
        assert window.schedules_enabled()

    def test_what_was_being_read_is_not_shown(self, qtbot, window, windows,
                                              flow):
        """Turned off while Windows is still being asked."""
        one = scheduled(flow, windows)
        window.open_path(str(flow.path))
        with late(schedule_watch, "read_standings") as asked:
            window.schedules.look(tell=True)
            qtbot.waitUntil(lambda: bool(asked), timeout=60000)
            schedules.remove(one.id)
            windows.held.clear()
            window.set_schedules_enabled(False)
        settle(qtbot, window)
        assert not window.schedules_enabled()
        assert not any(self.ways_in(window).values())
        assert notices(window) == []

    @staticmethod
    def spoil(how, one, windows, monkeypatch):
        """What can be wrong with a schedule that Windows goes on starting."""
        path = schedules.path_of(one.id)
        if how == "damaged":
            path.write_text("{", encoding="utf-8")
        elif how == "newer":
            path.write_text(json.dumps({
                **json.loads(path.read_text(encoding="utf-8")),
                "format": schedules.FORMAT + 1}), encoding="utf-8")
        elif how == "renamed":
            renamed(monkeypatch)
        elif how == "gone":
            path.unlink()
        elif how == "all gone":         # somebody has cleared the user folder
            path.unlink()
            path.parent.rmdir()

    @pytest.mark.parametrize("how", ["damaged", "newer", "renamed", "gone",
                                     "all gone"])
    def test_one_that_is_odd_keeps_them_on_as_well(
            self, qtbot, window, windows, flow, monkeypatch, registry, how):
        told = []
        monkeypatch.setattr(QMessageBox, "information",
                            lambda parent, title, text: told.append(text))
        self.spoil(how, scheduled(flow, windows), windows, monkeypatch)
        look(qtbot, window)
        window.set_schedules_enabled(False)
        assert len(told) == 1 and window.schedules_enabled()
        # by the name that it has in the list
        assert told[0].startswith("Weekly Sales still has a schedule")
        window.reset_settings()
        settle(qtbot, window)
        assert window.schedules_enabled() and window.schedules.known
        # the next one goes by what this one has left in the settings
        assert a_window(qtbot, registry).schedules_enabled()

    @pytest.mark.parametrize("how", ["renamed", "gone", "all gone"])
    @pytest.mark.parametrize("asked", [False, True])
    def test_turned_off_before_windows_has_answered(
            self, qtbot, window, windows, flow, monkeypatch, how, asked):
        """Only its answer says that there is one."""
        self.spoil(how, scheduled(flow, windows), windows, monkeypatch)
        if asked:
            window.schedules.look()
        window.set_schedules_enabled(False)
        assert not window.schedules_enabled()
        settle(qtbot, window)
        assert window.schedules_enabled() and window.schedules.known
        assert self.check(window).isChecked()
        assert len(notices(window)) == 1

    def test_turned_off_at_once_and_there_is_none(self, qtbot, window, windows):
        window.set_schedules_enabled(False)
        settle(qtbot, window)
        assert not window.schedules_enabled() and notices(window) == []
        window.set_schedules_enabled(False)
        settle(qtbot, window)
        assert not any(self.ways_in(window).values())

    def test_a_newer_one_from_before_the_pc_was_renamed(
            self, qtbot, window, windows, flow, show, monkeypatch):
        """Only this PC can have put its task there."""
        one = scheduled(flow, windows)
        self.spoil("newer", one, windows, monkeypatch)
        self.spoil("renamed", one, windows, monkeypatch)
        look(qtbot, window)
        assert window.schedules.still_here() == ["Weekly Sales"]
        show(all_of_them=True)
        monkeypatch.setattr(ScheduleDialog, "_may_remove",
                            lambda *_args: True)
        click(qtbot, window, "remove")
        assert windows.held == {} and schedules.files() == []

    @pytest.mark.parametrize("how", ["damaged", "newer"])
    def test_an_odd_one_is_seen_without_asking_windows(
            self, qtbot, registry, outside, windows, flow, monkeypatch, how):
        self.spoil(how, scheduled(flow, windows), windows, monkeypatch)
        assert a_window(qtbot, registry).schedules_enabled()
        assert windows.on == set()

    def test_one_that_is_being_read_does_not_turn_them_on(
            self, qtbot, registry, outside, windows, flow, monkeypatch):
        """By a backup, say. It may be another computer's."""
        scheduled(flow, computer="ANOTHER-PC")

        def in_use(path, patience=0):
            raise container.FileInUse(13, "in use", str(path))
        monkeypatch.setattr(container, "open_to_read", in_use)
        win = a_window(qtbot, registry)
        assert not win.schedules_enabled()
        assert not win.settings.value(schedule_watch.ON, False, type=bool)

    def test_removed_and_turned_off_in_another_window(
            self, qtbot, registry, window, windows, flow, monkeypatch):
        """What this one knew of it a moment ago doesn't count."""
        one, second = scheduled(flow, windows), a_window(qtbot, registry)
        for each in (window, second):
            look(qtbot, each)
        schedules.remove(one.id)
        windows.held.clear()
        window.set_schedules_enabled(False)
        second.set_schedules_enabled(False)
        assert not second.schedules_enabled()
        assert not second.settings.value(schedule_watch.ON, type=bool)

    def test_settings_stay_at_the_page_of_the_tick(self, qtbot, unasked):
        """Whatever is in the search box: that has hits on other pages."""
        box = self.check(unasked)
        settings = unasked._settings_dialog
        settings._search.setText("report")
        general = settings.page_names().index("General")
        settings._nav.setCurrentItem(settings._nav.topLevelItem(general))
        assert box.isVisible()
        for on in (True, False):
            box.click()
            QApplication.processEvents()
            assert unasked.schedules_enabled() is on
            assert settings._scope()[0] == "General" and box.isVisible()

    def test_one_of_another_computer_does_not_turn_them_on(
            self, qtbot, registry, outside, windows, flow):
        scheduled(flow, computer="ANOTHER-PC")
        assert not a_window(qtbot, registry).schedules_enabled()

    def test_nor_does_it_keep_them_on_without_a_task_scheduler(
            self, qtbot, window, flow, monkeypatch):
        """There every one of another computer may be this one's by an old
        name, for all anybody knows, and it is not for this one to remove."""
        pretend(monkeypatch, False)
        scheduled(flow, computer="ANOTHER-PC")
        look(qtbot, window)
        assert window.schedules.known
        window.set_schedules_enabled(False)
        assert not window.schedules_enabled()

    def test_turned_off_while_an_order_is_under_way(self, qtbot, window,
                                                    windows, flow, show):
        """The task is made all the same, so it has to be on show."""
        report(flow)
        dialog = show(flow)
        with late(schedule_dialog, "_keep"):
            button(dialog, "start").click()
            window.set_schedules_enabled(False)
            assert not window.schedules_enabled()
        settle(qtbot, window)
        assert len(windows.held) == 1 and window.schedules_enabled()
        said, = notices(window)
        assert "Weekly Sales still has a schedule on this PC. Click" in said
        shows = self.ways_in(window)
        assert shows["menu"] and shows["clock"]

    def test_one_that_is_made_just_as_they_are_turned_off(
            self, qtbot, window, windows, flow, monkeypatch):
        """Its file was not there at the first look, and is at the second."""
        told, first = [], [[]]
        monkeypatch.setattr(QMessageBox, "information",
                            lambda parent, title, text: told.append(text))
        scheduled(flow, windows)
        there = window.schedules.still_here
        monkeypatch.setattr(window.schedules, "still_here",
                            lambda: first.pop() if first else there())
        window.set_schedules_enabled(False)
        settle(qtbot, window)
        assert window.schedules_enabled() and window.schedules._is_open()
        assert len(told) == 1 and told[0].startswith("Weekly Sales still has")

    def test_a_notice_goes_with_them(self, qtbot, at_the_window, windows,
                                     flow):
        window, one = at_the_window, scheduled(flow, windows)
        a_run(one, 0, failed(), code=1, says="It stopped.")
        look(qtbot, window, tell=True)
        assert len(notices(window)) == 1
        schedules.remove(one.id)
        windows.held.clear()
        look(qtbot, window)
        window.set_schedules_enabled(False)
        assert not window.schedules_enabled() and notices(window) == []

    def test_another_window_has_turned_them_on(self, qtbot, registry, outside,
                                               windows, flow, monkeypatch):
        window = a_window(qtbot, registry)
        scheduled(flow, windows)
        monkeypatch.setattr(window, "isActiveWindow", lambda: True)
        window.schedules._on_focus()
        settle(qtbot, window)
        assert window.schedules_enabled() and window.schedules.known

    def test_where_windows_can_not_be_asked(self, qtbot, window, windows, flow,
                                            show, tmp_path, monkeypatch):
        """The task was saved as a file, as on a PC that allows none. The one
        that is still here can be removed, or they could never be turned off."""
        report(flow)
        dialog = show(flow)
        windows.refuses = "Access is denied."
        click(qtbot, window, "start")
        file = tmp_path / "task.xml"
        monkeypatch.setattr(schedule_dialog.QFileDialog, "getSaveFileName",
                            lambda *_args: (str(file), ""))
        windows.did.clear()
        click(qtbot, window, "save_task")
        assert file.exists() and "Import Task…" in say(dialog)
        assert "name" in windows.did        # or its runs would tell nobody

        self.no_answer(monkeypatch)
        look(qtbot, window)
        self.removed(qtbot, window, monkeypatch)

    @staticmethod
    def no_answer(monkeypatch):
        def refuse(*_args):
            raise windows_tasks.Refused("Windows can't be reached from here.")
        for verb in ("tasks", "remove"):
            monkeypatch.setattr(windows_tasks, verb, refuse)

    @staticmethod
    def removed(qtbot, window, monkeypatch):
        monkeypatch.setattr(ScheduleDialog, "_may_remove",
                            lambda *_args: True)
        click(qtbot, window, "remove")
        dialog = window.schedules._dialog
        assert "is gone. Windows can't be asked about its task." in say(dialog)
        assert schedules.files() == []
        window.set_schedules_enabled(False)
        assert not window.schedules_enabled()

    @pytest.mark.parametrize("how", ["damaged", "newer"])
    def test_an_odd_one_where_windows_can_not_be_asked(
            self, qtbot, window, windows, flow, show, monkeypatch, how):
        self.spoil(how, scheduled(flow, as_file=True), windows, monkeypatch)
        self.no_answer(monkeypatch)
        show(all_of_them=True)
        self.removed(qtbot, window, monkeypatch)

    def test_a_task_that_windows_will_not_give_up(
            self, qtbot, window, windows, flow, show, monkeypatch):
        """Imported since the list was read, by somebody who may do more."""
        report(flow)
        one = scheduled(flow, as_file=True)
        dialog = show(flow)
        windows._again(one, a_launch(one.id))
        windows.refuses = "Access is denied."
        monkeypatch.setattr(ScheduleDialog, "_may_remove",
                            lambda *_args: True)
        click(qtbot, window, "remove")
        assert "Access is denied." in say(dialog)
        assert len(schedules.files()) == 1 and len(windows.held) == 1


def test_names_in_the_words_for_what_keeps_them_on(window, flow):
    for names, words in (
            (["A"], "A still has a schedule on this PC.\n\nRemove it "),
            (["A", "B"], "A and B still have schedules on this PC."),
            (list("ABC"), "A, B and C still have schedules"),
            (list("ABCDE"), "A, B, C and 2 more still have schedules")):
        window.schedules.still_here = lambda names=names: names
        assert window.schedules.why_not_off().startswith(words)
