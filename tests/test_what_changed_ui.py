"""Tools > What Changed: after an update the window has the open flow checked
in a process of its own, and says which results change (flograph issue #156).

The update is played by saving a flow with an older Constant step than the
one that is here. Tests about the process start a real one; what the window
shows is tested with made-up findings.
"""
import re
import shutil
import threading
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

import psutil
import pytest
from PySide6.QtCore import QRect, QSettings, QSize, Qt
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QLabel, QPushButton, QTreeWidget)

from flograph.core import NodeRegistry, Page, corrections, parse_spec
from flograph.core.graph import Tile
from flograph.engine import ExecutionEngine, cache_persistence
from flograph.engine.check import ALL_CURRENT, SAVED_OVER, TOO_LATE, Finding
from flograph.engine.check_steps import OWN_CODE
from flograph.ui import mainwindow, what_changed
from flograph.ui.settings_dialog import SettingsDialog
from flograph.ui.update_check import NoticeToast
from flograph.ui.what_changed import Child
from tests.test_check import OWN, Flow

CONSTANT = "flograph.util.constant"
#: Below a Constant that was 150 before the update and is 250 now, it is done
#: at once for whoever saves the flow, and never for the check. It lets nothing
#: else in its process have a turn, so it can only be ended from outside.
ENDLESS = """
NODE = {"label": "Mine", "category": "Test", "version": "1.0",
        "inputs": [("a", "any")], "outputs": [("value", "any")]}
def run(ctx, a):
    import re
    re.match("(a+)+b", "a" * (60 if a > 200 else 1))
    return a
"""


@pytest.fixture(scope="module")
def registry():
    registry = NodeRegistry()
    registry.load_builtins()
    return registry


@pytest.fixture(scope="module")
def before(registry):
    """The steps of a flograph in which a Constant was a hundred short."""
    older = NodeRegistry()
    older.load_builtins()
    source = registry.get(CONSTANT).source
    assert "return int(raw)" in source and '"version": "1.0"' in source
    older.register(parse_spec(
        source.replace("return int(raw)", "return int(raw) - 100")
        .replace('"version": "1.0"', '"version": "0.9"'), CONSTANT,
        builtin=True))
    return older


@pytest.fixture
def make(qtbot, before, tmp_path, monkeypatch):
    """A saved flow with a Constant on a page. The update changes a number,
    and no text."""
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    monkeypatch.chdir(tmp_path)

    def one(name="budget", kind="int", code=None, change=None):
        flow = Flow(qtbot, before, tmp_path / f"{name}.flograph", monkeypatch)
        flow.add("Budget", CONSTANT, kind=kind, value="250")
        if code:
            flow.add("Mine", OWN, "Budget", code=code)
        if change:
            flow.add("Other", CONSTANT, kind="int", value="7")
            flow.save()
            change(flow.graph)
        page = flow.graph.add_page(Page(id="page", title="Overview"))
        flow.graph.add_tile(page.id, Tile(id="tile", node_id="Budget",
                                          port="value"))
        flow.save()
        return str(flow.path)
    return one


@pytest.fixture
def window(qtbot, registry, tmp_path, monkeypatch):
    # what a window remembers goes in a file of its own: on Windows the rest
    # of it is in the registry, where conftest cannot move it from
    monkeypatch.setattr(mainwindow, "QSettings", lambda *_args: QSettings(
        str(tmp_path / "settings.ini"), QSettings.IniFormat))
    monkeypatch.setattr(what_changed, "START_MS", 0)
    monkeypatch.setattr(what_changed, "REFILL_MS", 0)
    win = mainwindow.MainWindow(registry)
    # without a screen the focus is not given back to a window that lost it
    monkeypatch.setattr(win, "isActiveWindow", lambda: True)
    win.confirm_close = False
    qtbot.addWidget(win)
    win.resize(1500, 900)
    win.show()
    yield win
    win.what_changed.forget(wait=True)


def finding(name, state="same", **said):
    return Finding(name, name, CONSTANT, state, **said)


def moved(name, *starts, old="1", new="2", **said):
    return finding(name, "moved", because=list(starts), began=name in starts,
                   **{"what": "amount, added up", "old": old, "new": new,
                      "change": "+1", **said})


def notices(window):
    """What the notices say that are in the corner."""
    return [[label.text() for label in notice.findChildren(QLabel)]
            for notice in window.findChildren(NoticeToast)
            if not notice.isHidden()]


def checked(qtbot, window, path):
    """Open it, and wait for what comes of it."""
    assert window.open_path(path, confirm=False)
    check = window.what_changed
    qtbot.waitUntil(lambda: check.report is not None and not check.running,
                    timeout=60000)
    return check


# --------------------------------------------------------- after an update

def test_a_figure_that_changes(qtbot, window, make, tmp_path, monkeypatch):
    path = make()
    # flograph is started in some folder, and what lies there does not run
    (tmp_path / "json.py").write_text("raise SystemExit('not this one')")
    # nor does another flograph that Python would find
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "flograph.py").write_text("raise SystemExit()")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "other"))
    window.open_path(path, confirm=False)
    assert window.status_message().startswith(
        "Opened budget: 1 result is from before the update, checking what "
        "changes")
    check = checked(qtbot, window, path)
    assert notices(window) == [[
        "1 figure on your pages changes with the update.",
        "Budget: 150 becomes 250 on the same data. Run the flow to update "
        "your pages."]]
    assert window.status_message() == ""
    # it is still what the page shows, and out of date
    engine = window.engine
    assert engine.cache.outputs_for("Budget") == {"value": 150}
    assert window.graph.nodes["Budget"].dirty
    # whoever does as it says is not told to do it again
    engine.run_all()
    qtbot.waitUntil(lambda: not engine.active, timeout=20000)
    assert notices(window)[0][1] == "Budget: 150 becomes 250 on the same data."

    qtbot.mouseClick(check._notice, Qt.LeftButton)
    assert check._dialog.isVisible() and notices(window) == []
    assert rows(check._dialog)[-2:] == [
        "On your pages (1)", ["Budget", "Overview", "", "150", "250", "+100"]]


@pytest.mark.parametrize("at_once", [True, False])
def test_whoever_runs_the_flow_first_is_told_all_the_same(
        qtbot, window, make, at_once):
    """Before the check has started, or while it is going on. The figure on
    the page is the new one then. Once that is saved, the old one is nowhere
    but in the list, and checking again does not take it away."""
    window.open_path(make(), confirm=False)
    check, engine = window.what_changed, window.engine
    if not at_once:
        qtbot.waitUntil(lambda: check.running, timeout=10000)
    engine.run_all()
    qtbot.waitUntil(lambda: not engine.active, timeout=20000)
    assert engine.cache.outputs_for("Budget") == {"value": 250}
    assert notices(window) == []
    qtbot.waitUntil(lambda: check.report is not None and not check.running,
                    timeout=60000)
    assert notices(window) == [["1 figure on your pages changes with the "
                                "update.", "Budget: 150 becomes 250 on the "
                                "same data."]]
    window._save()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)
    check.start()
    qtbot.waitUntil(lambda: not check.running, timeout=60000)
    check.show()
    assert text(check._dialog, "changed_headline") == ALL_CURRENT
    assert rows(check._dialog)[-1] == [
        "Budget", "Overview", "", "150", "250", "+100"]


@pytest.mark.parametrize("corrected", [True, False])
def test_saved_before_the_check_had_read_the_file(
        qtbot, window, make, monkeypatch, corrected):
    """Then the old figures are gone, and it is too late to say which of them
    were others. Not that they may have been."""
    now = window.registry.get(CONSTANT).version
    monkeypatch.setattr(corrections, "CORRECTIONS", corrected * (
        corrections.Correction(CONSTANT, now, "0.1.32", "It was short."),))
    monkeypatch.setattr(what_changed, "START_MS", 600_000)
    window.open_path(make(), confirm=False)
    check, engine = window.what_changed, window.engine
    engine.run_all()
    qtbot.waitUntil(lambda: not engine.active, timeout=20000)
    window._save()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)
    check._start_quick()
    qtbot.waitUntil(lambda: not check.running, timeout=60000)
    if not corrected:
        assert notices(window) == [] and check.report.current
        return
    assert notices(window) == [[
        "The update corrects Constant in this flow, but the check did not "
        "finish, so figures may differ from the ones you had.",
        "Click to see more."]]
    qtbot.mouseClick(check._notice, Qt.LeftButton)
    listed = ["What was corrected", "Constant (1 step): It was short."]
    assert rows(check._dialog) == listed
    assert text(check._dialog, "changed_headline") == (
        "The check did not finish. The file was saved with new results before "
        "the check had read it. The update corrects Constant in this flow, so "
        "figures may differ from the ones you had.")
    # there is nothing more to be had from it, and what there is stays
    assert button(check._dialog, "changed_check_button").text() == "Check Again"
    for _ in range(2):
        qtbot.mouseClick(button(check._dialog, "changed_check_button"),
                         Qt.LeftButton)
        qtbot.waitUntil(lambda: not check.running, timeout=60000)
        check._dialog.refresh()
        assert rows(check._dialog) == listed
        assert text(check._dialog, "changed_headline") == ALL_CURRENT
        assert text(check._dialog, "changed_about").startswith(
            "The list below is from the check of ")


@pytest.fixture
def hurry(qtbot, window, make, monkeypatch):
    """A flow with two Constants, opened after a correction of that step, and
    a check that starts when it is told to."""
    monkeypatch.setattr(corrections, "CORRECTIONS", (corrections.Correction(
        CONSTANT, window.registry.get(CONSTANT).version, "0.1.32",
        "It was short."),))
    monkeypatch.setattr(what_changed, "START_MS", 600_000)

    class Hurry:
        check = window.what_changed

        def open(self, change=lambda graph: None):
            window.open_path(make(change=change), confirm=False)

        def save(self):
            window._save()
            self.wait_for_the_save()

        def wait_for_the_save(self):
            qtbot.waitUntil(lambda: window._cache_save_signals is None,
                            timeout=20000)

        def run(self, *ids):
            window.engine.run_to(*ids) if ids else window.engine.run_all()
            qtbot.waitUntil(lambda: not window.engine.active, timeout=20000)

        def look(self):
            self.check._start_quick()
            self.wait_for_the_check()

        def wait_for_the_check(self):
            qtbot.waitUntil(lambda: not self.check.running, timeout=60000)
    return Hurry()


MAY_DIFFER = [["The update corrects Constant in this flow, but the check did "
               "not finish, so figures may differ from the ones you had.",
               "Click to see more."]]
A_FIGURE = [["1 figure on your pages changes with the update.",
             "Budget: 150 becomes 250 on the same data. Run the flow to update "
             "your pages."]]


def test_saved_while_the_check_was_starting(window, hurry, monkeypatch):
    """It takes a second until it reads the file."""
    hurry.open()
    waiting = []
    with monkeypatch.context() as patched:
        patched.setattr(Child, "start", lambda *args: waiting.append(args))
        hurry.check._start_quick()
    hurry.run()
    hurry.save()
    (child, *args), = waiting
    child.start(*args)
    hurry.wait_for_the_check()
    assert notices(window) == MAY_DIFFER


def test_a_part_of_it_run_and_saved_before(window, hurry):
    """What is left is the same with the update, and so the check can say of
    this flow that the update makes no difference. It has made one."""
    hurry.open(lambda graph: [graph.set_param("Other", name, value) for
                              name, value in (("kind", "string"),
                                              ("value", "abc"))])
    hurry.run("Budget")
    hurry.save()
    hurry.look()
    assert notices(window) == MAY_DIFFER
    assert sorted(n for kind in hurry.check.report.updated
                  for n in kind["steps"]) == ["Budget", "Other"]
    # and what it did find the same does count
    assert not window.graph.nodes["Other"].dirty


@pytest.mark.parametrize("budget, listed", [
    # how it is now says nothing, but a figure that was found stays
    (finding("Budget"), ["Other"]),
    (moved("Budget", "Budget"), ["Budget", "Other"]),
])
def test_what_was_missed_goes_with_the_rest_of_its_kind(
        window, hurry, budget, listed):
    hurry.open()
    hurry.save()
    kind = {"type_id": CONSTANT, "label": "Constant", "from": "0.9",
            "to": "1.0", "says": ["It was short."], "steps": ["Other"]}
    dialog = feed(window, budget, moved("Other", "Other"), updated=[kind],
                  quick=True)
    assert rows(dialog)[:2] == [
        "What was corrected", "Constant (2 steps): It was short."]
    assert list(hurry.check.report.findings) == listed
    assert hurry.check.report.stopped == TOO_LATE


@pytest.mark.parametrize("change, told", [
    (lambda graph: None, A_FIGURE),
    # what is switched off gives nothing, and what is frozen keeps what it has
    # (the process doesn't know of the correction these tests have made up)
    (lambda graph: [graph.set_active(n, False) for n in ("Budget", "Other")],
     []),
    (lambda graph: [graph.set_frozen(n, True) for n in ("Budget", "Other")],
     []),
])
def test_saved_without_a_run(window, hurry, change, told):
    """The old figures are still in the file, and it is not too late."""
    hurry.open(change)
    hurry.save()
    hurry.look()
    assert notices(window) == told
    assert hurry.check.report.complete


def test_a_step_that_is_gone_is_not_missed(window, hurry):
    hurry.open()
    for n in ("Budget", "Other"):
        window.graph.remove_node(n)
    hurry.save()
    hurry.look()
    assert notices(window) == []


def test_saved_under_another_name_before_it_starts(
        qtbot, window, hurry, monkeypatch, tmp_path):
    """The check waits until the copy is there, or it would find no file and
    take that for one with new results."""
    hurry.open()
    go_on, write = threading.Event(), cache_persistence.write_project

    def slowly(*args, **kwargs):
        go_on.wait(20)
        return write(*args, **kwargs)
    monkeypatch.setattr(cache_persistence, "write_project", slowly)
    monkeypatch.setattr(mainwindow.QFileDialog, "getSaveFileName",
                        lambda *_args: (str(tmp_path / "copy.flograph"), ""))
    try:
        window._save_as()
        assert window._cache_save_signals is not None
        hurry.check._start_quick()
        assert not hurry.check.running and hurry.check._timer.isActive()
    finally:
        go_on.set()
    hurry.wait_for_the_save()
    hurry.look()
    assert hurry.check.report.path == str(tmp_path / "copy.flograph")
    assert notices(window) == A_FIGURE


@pytest.mark.parametrize("busy", ["a run", "a save"])
def test_what_is_the_same_counts_after_that(window, make, monkeypatch, busy):
    """A check can end while something is being run, or saved under another
    name. Then the results that are the same have to wait for that, and are
    not forgotten."""
    window.settings.setValue(what_changed.SETTING, False)
    window.open_path(make(kind="string"), confirm=False)
    with monkeypatch.context() as patched:
        if busy == "a run":
            patched.setattr(ExecutionEngine, "active", True)
        else:
            patched.setattr(window, "_cache_save_signals", object())
        feed(window, finding("Budget"), quick=True)
        assert window.graph.nodes["Budget"].dirty
    if busy == "a run":
        window.engine.run_finished.emit(True)
    else:
        window._on_cache_save_finished("")
    assert not window.graph.nodes["Budget"].dirty


def test_the_notice_waits_for_somebody_to_see_it(window, monkeypatch):
    """It goes after 20 seconds, and comes once."""
    with monkeypatch.context() as patched:
        patched.setattr(window, "isActiveWindow", lambda: False)
        feed(window, moved("Total", "Total"), quick=True, show=False)
        QApplication.instance().focusWindowChanged.emit(None)
        assert notices(window) == []
        assert window.settings.value(what_changed.TOLD) is None
    QApplication.instance().focusWindowChanged.emit(window.windowHandle())
    assert len(notices(window)) == 1
    assert window.settings.value(what_changed.TOLD)


def test_no_notice_of_what_is_in_the_list(window, monkeypatch):
    """That is open already, and the window behind it is not the active one."""
    monkeypatch.setattr(window, "isActiveWindow", lambda: False)
    feed(window, finding("Same"))
    feed(window, moved("Total", "Total"), quick=True)
    assert window.settings.value(what_changed.TOLD)
    window.what_changed._dialog.close()
    monkeypatch.setattr(window, "isActiveWindow", lambda: True)
    QApplication.instance().focusWindowChanged.emit(window.windowHandle())
    assert notices(window) == []


def test_the_notice_comes_once(qtbot, window, make, monkeypatch):
    """Once for a file and a flograph, however often the file is opened. What
    is kept to know that does not say which files somebody works on."""
    path = make()
    checked(qtbot, window, path)
    assert len(notices(window)) == 1
    [kept] = [window.settings.value(what_changed.TOLD)]
    assert "budget" not in str(kept)
    checked(qtbot, window, path)
    assert notices(window) == []
    assert window.status_message() == (
        "1 figure on your pages changes with the update. "
        "See Tools ▸ What Changed.")
    monkeypatch.setattr(what_changed, "FLOGRAPH_VERSION", "9.0")
    checked(qtbot, window, path)
    assert len(notices(window)) == 1


def test_what_is_kept_for_that_stays_short(window, monkeypatch):
    monkeypatch.setattr(what_changed, "TOLD_MOST", 3)
    for n, shown in ((0, 1), (1, 1), (2, 1), (3, 1), (3, 0)):
        window.what_changed.forget()
        window._project_path = f"C:/{n}.flograph"
        feed(window, moved("Total", "Total"), quick=True, show=False)
        assert len(notices(window)) == shown
    assert len(window.settings.value(what_changed.TOLD)) == 3


def test_nothing_changes(qtbot, window, make):
    """Then the results count as current again, and there is no notice."""
    path = make(kind="string")
    window.open_path(path, confirm=False)
    assert window.graph.nodes["Budget"].dirty
    checked(qtbot, window, path)
    assert not window.graph.nodes["Budget"].dirty
    assert not window.engine.cache.before
    assert notices(window) == []
    assert window.status_message() == (
        "The update makes no difference to this flow's results.")


def test_when_not_to_start(qtbot, window, make, monkeypatch):
    path = make()
    assert window.open_path(path, confirm=False)
    check = window.what_changed
    assert check.wanted(path)
    with monkeypatch.context() as patch:
        patch.setattr(what_changed, "_far_away", lambda _path: True)
        assert not check.wanted(path)
    with monkeypatch.context() as patch:
        patch.setattr(what_changed, "FLOGRAPH_VERSION", "0.1.30")
        assert not check.wanted(path)       # saved by a newer one
    window.settings.setValue(what_changed.SETTING, False)
    assert not check.wanted(path)
    assert window.open_path(path, confirm=False)
    assert "checking" not in window.status_message()
    qtbot.wait(100)
    assert not check.running
    # but it can be asked for
    check.start()
    assert check.running


def test_asked_for_before_it_starts_by_itself(window, make, monkeypatch):
    """One check is enough, and the one that was asked for has no limits."""
    monkeypatch.setattr(what_changed, "START_MS", 60000)
    window.open_path(make(), confirm=False)
    check = window.what_changed
    assert check._timer.isActive()
    check.start()
    assert check.running and not check._timer.isActive()


def test_a_flow_with_nothing_from_before(window, make):
    path = make(kind="string")
    window.open_path(path, confirm=False)
    window.adopt_checked(["Budget"])
    assert not window.what_changed.wanted(path)


@pytest.mark.parametrize("how", ["run", "another file", "stop", "closing"])
def test_the_process_ends(qtbot, window, make, how):
    """At once, and with everything it started, whatever the step in it is
    doing. On Windows the Python of a venv starts another."""
    path, other = make("endless", code=ENDLESS), make("other", kind="string")
    window.settings.setValue(what_changed.SETTING, False)
    window.open_path(path, confirm=False)
    check = window.what_changed
    check.start(own_code=True)
    qtbot.waitUntil(lambda: check.report is not None
                    and "Budget" in check.report.findings, timeout=60000)
    process = psutil.Process(check._child._process.processId())
    family = [process, *process.children(recursive=True)]
    if how == "run":
        window.engine.run_started.emit()
    elif how == "another file":
        window.open_path(other, confirm=False)
    elif how == "stop":
        check.stop()
    else:
        window.close()
    assert not check.running
    _gone, left = psutil.wait_procs(family, timeout=10)
    for one in left:
        one.kill()
    assert left == []
    # what was found stays, unless it is about another flow
    assert (check.report is None) == (how in ("another file", "closing"))
    assert notices(window) == []


def test_a_process_that_does_not_get_to_the_end(qtbot, window, make):
    path = make("endless", code=ENDLESS)
    window.settings.setValue(what_changed.SETTING, False)
    window.open_path(path, confirm=False)
    check = window.what_changed
    check.start(own_code=True)
    qtbot.waitUntil(lambda: check.report is not None
                    and "Budget" in check.report.findings, timeout=60000)
    what_changed.end_process_tree(check._child._process.processId())
    qtbot.waitUntil(lambda: not check.running, timeout=10000)
    assert not check.report.complete
    assert window.status_message().startswith(
        "The check did not finish. It ended before it was done. At least 1 "
        "figure on your pages changes")


def test_what_lies_beside_flograph_is_not_taken_for_python_s_own(
        qtbot, tmp_path, monkeypatch):
    """Installed with pip it is in site-packages, where an old package can
    have left a module with the name of one of Python's."""
    for name in ("uuid", "typing", "enum", "functools"):
        (tmp_path / f"{name}.py").write_text("print 'Python 2'")
    (tmp_path / "flograph").mkdir()
    (tmp_path / "flograph" / "__init__.py").write_text("")
    shutil.copy(Path(what_changed.flograph.__file__).with_name("__main__.py"),
                tmp_path / "flograph")
    (tmp_path / "flograph" / "cli.py").write_text(
        "import enum, functools, json, sys, typing, uuid\n"
        "def main(): print(json.dumps({'argv': sys.argv[1:]}))\n")
    monkeypatch.setattr(what_changed.flograph, "__file__",
                        str(tmp_path / "flograph" / "__init__.py"))
    child, said = Child(), []
    child.event.connect(said.append)
    with qtbot.waitSignal(child.ended, timeout=30000):
        child.start("a flow.flograph", ["--quick"])
    assert said == [{"argv": ["check", "--events", "--quick",
                              "a flow.flograph"]}]


# --------------------------------------------------------- what the window says

def feed(window, *findings, quick=False, own_code=False, end=True, show=True,
         **head):
    """What the check of an open flow finds, without a process."""
    check = window.what_changed
    window._project_path = window._project_path or "C:/flow.flograph"
    # not a Mock: PySide6 6.11.0 crashes on a class that has one
    with patch.object(Child, "start", lambda *_args: None):
        check.start(quick, own_code)
    check.when = "22 Dec 09:12"
    stopped = head.pop("stopped", "")
    check._on_event({
        "event": "start", "path": window._project_path, "saved_by": "0.1.31",
        "version": "0.1.32", "newer": False, "updated": [], "own_copies": [],
        "notes": [], "steps": head.pop("steps", len(findings)), **head})
    for found in findings:
        check._on_event({"event": "step", **asdict(found)})
    if end:
        check._on_event({"event": "end", "complete": not stopped,
                         "stopped": stopped})
    if show:
        check.show()
        check._dialog.refresh()
    return check._dialog


def rows(dialog, item=None, opened=True):
    """The list as it is seen: a row's cells, or its text if that goes across
    all of them."""
    tree = dialog.findChild(QTreeWidget)
    item = item or tree.invisibleRootItem()
    seen = []
    for row in map(item.child, range(item.childCount())):
        seen.append(row.text(0) if row.isFirstColumnSpanned() else
                    [row.text(column) for column in range(6)])
        if row.isExpanded() or not opened:
            seen += rows(dialog, row, opened)
    return seen


def text(dialog, name):
    return dialog.findChild(QLabel, name).text()


def button(dialog, name):
    return dialog.findChild(QPushButton, name)


JOIN = {"type_id": "flograph.transform.join", "label": "Join", "from": "1.1",
        "to": "1.2", "steps": ["Join"], "says": ["Blank keys were paired."]}


@pytest.fixture
def paged(window):
    """Two of the steps are on pages, one of them on both."""
    for page_id, title, shown in (("a", "Overview", ["Total", "Chart"]),
                                  ("b", "Month end", ["Chart"])):
        page = window.graph.add_page(Page(id=page_id, title=title))
        for name in shown:
            window.graph.add_tile(page.id, Tile(
                id=f"{page_id}-{name}", node_id=name, port="value"))
    return window


def test_what_is_in_the_list(paged):
    dialog = feed(
        paged, moved("Chart", "Join"), moved("Join", "Join", what="rows"),
        moved("Total", "Join", what="", old="9,783,100.56", new="9,030,156.08",
              change="-752,944.48"),
        moved("By month", "Join"), moved("Both", "Join", "Rates"),
        finding("Stops", "stops", reason="now stops with an error: 'vat' is "
                                         "text"),
        finding("Mine", "unchecked", kind="own-code",
                reason="runs your own code"),
        finding("Pinned", "frozen", reason="is frozen, so it keeps the result "
                                           "that Join 1.1 gave"),
        finding("Same"), updated=[JOIN])
    assert rows(dialog, opened=False) == [
        "What was corrected", "Join (1 step): Blank keys were paired.",
        # in the order of the pages, each once
        "On your pages (2)",
        ["Total", "Overview", "", "9,783,100.56", "9,030,156.08",
         "-752,944.48"],
        ["Chart", "Overview +1", "amount, added up", "1", "2", "+1"],
        "Other results that change (3), by the step where the change begins",
        ["Join, and 1 step after it", "", "rows", "1", "2", "+1"],
        ["By month", "", "amount, added up", "1", "2", "+1"],
        ["Both", "", "amount, added up", "1", "2", "+1"],
        "Now stops with an error (1)", "Stops: 'vat' is text",
        "Not checked (1)", "Mine: runs your own code",
        "Also",
        "Pinned is frozen, so it keeps the result that Join 1.1 gave."]
    assert text(dialog, "changed_headline") == (
        "At least 2 figures on your pages and 3 other results change with "
        "the update. 1 step now stops with an error. 1 result could not be "
        "checked.")
    assert text(dialog, "changed_about") == (
        "Checked 22 Dec 09:12.\nSaved: worked out by flograph 0.1.31. Now: "
        "what 0.1.32 gives on the same data.\nA Run reads your files again, so "
        "its figures are different if those have changed.")
    # what is not on a page is there for whoever wants it
    assert ["By month", "", "amount, added up", "1", "2", "+1"] not in rows(
        dialog)


def test_whose_figures_they_are(window):
    """The file can have been saved since by this flograph, before a run."""
    dialog = feed(window, moved("Total", "Total"), saved_by="0.1.32",
                  made_by="0.1.30, 0.1.31")
    assert ("Saved: worked out by flograph 0.1.30, 0.1.31. Now: what 0.1.32 "
            "gives") in text(dialog, "changed_about")
    # run from its source, with a step corrected between two releases
    dialog = feed(window, moved("Total", "Total"), saved_by="0.1.32",
                  made_by="0.1.32")
    assert ("Saved: worked out by flograph 0.1.32. Now: what a later edition "
            "of 0.1.32 gives") in text(dialog, "changed_about")
    # nothing changes, so there is nothing under Saved and Now
    window.what_changed.forget()
    window.undo_stack.resetClean()
    dialog = feed(window, finding("Same"), own_code=True)
    assert text(dialog, "changed_about") == (
        "Checked 22 Dec 09:12. Your own code was run for it.")


def test_what_is_not_saved_is_not_in_it(qtbot, window):
    """The check goes by the file, and the canvas can be ahead of that."""
    dialog = feed(window, moved("Total", "Total"))
    more = "What you have changed since the last save is not in it."
    assert more not in text(dialog, "changed_about")
    window.undo_stack.resetClean()
    qtbot.waitUntil(
        lambda: more in text(dialog, "changed_about"), timeout=5000)
    window.undo_stack.setClean()
    qtbot.waitUntil(
        lambda: more not in text(dialog, "changed_about"), timeout=5000)


@pytest.mark.parametrize("findings, more, said, over", [
    ([], {"current": True, "stopped": ALL_CURRENT}, ALL_CURRENT, True),
    ([], {"stopped": "You stopped it."},
     "The check did not finish. You stopped it.", False),
    # a step that waits to be asked is still from before the update
    (["same"], {}, "Nothing in the file changes with the update any more.",
     True),
    (["unchecked"], {}, "Nothing that could be checked has changed; 1 result "
                        "could not be.", False),
])
def test_a_check_without_changes_leaves_the_list(
        window, findings, more, said, over):
    """With a run and a save, the old figures are gone from everywhere else.
    If it is not sure that nothing changes, the headline stays as well: it
    must not say the opposite of what is below it."""
    feed(window, moved("Total", "Total"), own_code=True)
    listed = ["Results that change (1)",
              ["Total", "", "amount, added up", "1", "2", "+1"]]
    for _ in range(2):
        dialog = feed(window, *(finding("Other", state, reason="why")
                                for state in findings), **more)
        assert rows(dialog) == listed
        assert text(dialog, "changed_headline") == (
            said if over else "1 result changes with the update.")
        assert text(dialog, "changed_about").startswith(
            "The list below is from the check of 22 Dec 09:12. Your own code "
            "was run for it.\n"
            + f"The last check says: {said}\n" * (not over) + "Saved:")
    # one that finds something takes its place, and so does another flow
    dialog = feed(window, moved("New", "New"))
    assert rows(dialog)[1][0] == "New"
    assert text(dialog, "changed_headline").startswith("1 result changes")
    window.what_changed.forget()
    assert rows(feed(window, finding("Same"))) == []


def test_a_check_that_was_not_done_gives_way_to_one_that_is(window):
    """What it could not say, the next one does. But not one that has nothing
    left to compare, because the flow has been run and saved."""
    late = dict(updated=[JOIN], quick=True, stopped=SAVED_OVER)
    dialog = feed(window, finding("Other"), **late)
    said = ("The check did not finish. The file was saved again meanwhile, "
            "with other results. The update corrects Join in this flow, so "
            "figures may differ from the ones you had.")
    assert text(dialog, "changed_headline") == said
    assert button(dialog, "changed_check_button").text() == "Check Again"
    for _ in range(2):
        feed(window, current=True, stopped=ALL_CURRENT)
        assert text(dialog, "changed_headline") == ALL_CURRENT
        assert rows(dialog) == ["What was corrected",
                                "Join (1 step): Blank keys were paired."]
    for _ in range(2):
        feed(window, finding("Join"), updated=[JOIN])
        assert text(dialog, "changed_headline") == (
            "The update makes no difference to this flow's results.")
        feed(window, current=True, stopped=ALL_CURRENT)
        assert rows(dialog) == []


def test_a_change_without_a_figure(window):
    """There is a sentence for it, and nothing under Saved and Now."""
    dialog = feed(window, moved("Page", "Page", what="", old="", new="",
                                change="", words="The page differs."),
                  moved("Gone", "Gone", what="", new="", change=""))
    assert rows(dialog) == [
        "Results that change (2)",
        ["Page", "", "The page differs.", "", "", ""],
        ["Gone", "", "", "1", "nothing", ""]]


def test_a_long_list_opens_folded_and_stays_as_it_was_left(window):
    many = [moved(name, f"Join {n}") for n in range(160)
            for name in (f"Join {n}", *(f"{n}, {k}" for k in "abc"))]
    dialog = feed(window, *many)
    assert len(rows(dialog)) == 1 + 160
    dialog.findChild(QTreeWidget).topLevelItem(0).child(3).setExpanded(True)
    assert len(rows(dialog)) == 1 + 160 + 3
    feed(window, *many)
    assert len(rows(dialog)) == 1 + 160 + 3


def test_the_place_in_the_list_is_kept(window):
    """For whoever goes through it with the arrow keys, while more comes in
    above."""
    many = [moved(name, f"Join {n}") for n in range(60)
            for name in (f"Join {n}", f"{n}, a", f"{n}, b")]
    dialog = feed(window, *many[3:])
    tree = dialog.findChild(QTreeWidget)

    def row(*path):
        item = tree.topLevelItem(0)
        for at in path:
            item = item.child(at)
        return item

    row(5).setExpanded(True)
    for path, name in (((), "Results that change (180), "),
                       ((5,), "Join 6, and 2 steps after it"),
                       ((5, 1), "6, b")):
        tree.setCurrentItem(row(*path))
        tree.verticalScrollBar().setValue(3)
        feed(window, *many)
        assert tree.currentItem().text(0).startswith(name)
        assert tree.verticalScrollBar().value() == 3
        feed(window, *many[3:])
    # what is folded away stays so, and one that is gone is not missed
    row(5).setExpanded(False)
    feed(window, *many)
    assert not row(6).isExpanded()
    tree.setCurrentItem(row(0))
    feed(window, *many[3:])
    assert tree.currentItem() is None


def test_not_checked_is_put_together_by_why(window):
    dialog = feed(
        window, *(finding(f"Mine {n}", "unchecked", kind="own-code",
                          reason="runs your own code") for n in range(7)),
        *(finding(f"Below {n}", "unchecked", kind="below",
                  reason="comes after Mine 1, which could not be checked")
          for n in range(60)))
    assert rows(dialog) == [
        "Not checked (67)",
        "Comes after Mine 1, which could not be checked (60)",
        "Runs your own code (7)"]
    assert text(dialog, "changed_headline") == (
        "Nothing that could be checked has changed; 67 results could not be.")


def test_own_code_runs_when_it_is_asked_for(window, monkeypatch):
    asked = []
    monkeypatch.setattr(Child, "start", lambda self, path, options:
                        asked.append(options))
    mine = finding("Mine", "unchecked", kind="own-code",
                   reason="runs your own code")
    dialog = feed(window, finding("Same"))
    assert button(dialog, "changed_own_code_button").isHidden()
    dialog = feed(window, mine, quick=True)
    # and what can come of that is said first
    assert "a database" in button(dialog, "changed_own_code_button").toolTip()
    button(dialog, "changed_own_code_button").click()
    # and the next check runs it as well
    button(feed(window, mine, own_code=True), "changed_check_button").click()
    assert asked == [["--allow", "--own-code"]] * 2


@pytest.mark.parametrize("quick, some, says", [
    (True, {}, "Check Again"),
    (True, {"stopped": "It took longer than 30 seconds."}, "Check Everything"),
    (False, {"stopped": "You stopped it."}, "Check Again"),
    (True, {"stopped": ALL_CURRENT, "current": True}, "Check Again"),
])
def test_what_was_left_out_can_be_checked(window, quick, some, says):
    dialog = feed(window, finding("Same"), quick=quick, **some)
    assert button(dialog, "changed_check_button").text() == says
    big = finding("Big", "unchecked", kind="size",
                  reason="is too big to check by itself")
    dialog = feed(window, big, quick=True)
    assert button(dialog, "changed_check_button").text() == "Check Everything"


def test_own_code_is_not_asked_for_when_there_is_nothing_left(window):
    mine = finding("Mine", "unchecked", kind="own-code", reason=OWN_CODE)
    dialog = feed(window, moved("Total", "Total"), mine)
    assert button(dialog, "changed_own_code_button").isVisible()
    # run and saved since: the old figures are in the list, but not in the file
    feed(window, current=True, stopped=ALL_CURRENT)
    assert not button(dialog, "changed_own_code_button").isVisible()


def test_while_it_is_going_on(window):
    dialog = feed(window, moved("Total", "Total"), finding("Same"), end=False,
                  steps=800)
    assert text(dialog, "changed_headline") == (
        "Checking what the update changes… 1 result so far.")
    assert text(dialog, "changed_about").startswith("2 of 800 results looked")
    assert rows(dialog)[0] == "Results that change (1)"
    assert not button(dialog, "changed_check_button").isVisible()
    button(dialog, "changed_stop_button").click()
    dialog.refresh()
    assert not window.what_changed.running
    assert text(dialog, "changed_headline") == (
        "The check did not finish. You stopped it. At least 1 result changes "
        "with the update.")
    assert rows(dialog)[0] == "Results that change (1)"
    assert button(dialog, "changed_check_button").isVisible()


def test_ended_before_it_found_anything(window):
    dialog = feed(window, end=False)
    button(dialog, "changed_stop_button").click()
    dialog.refresh()
    assert text(dialog, "changed_headline") == (
        "The check did not finish. You stopped it.")
    assert dialog.findChild(QLabel, "changed_about").isHidden()


@pytest.mark.parametrize("quick, says", [
    (True, "You can go on working."),
    (False, "You can go on working; a Run ends the check.")])
def test_what_a_run_does_to_it(window, quick, says):
    dialog = feed(window, finding("Same"), quick=quick, end=False, steps=9)
    assert text(dialog, "changed_about") == f"1 of 9 results looked at. {says}"
    window.engine.run_started.emit()
    assert window.what_changed.running == quick


def test_saved_by_a_newer_flograph(window):
    says = "This flow was saved by a newer flograph (0.2) than this one."
    dialog = feed(window, newer=True, saved_by="0.2", stopped=says)
    assert text(dialog, "changed_headline") == says
    assert not dialog.findChild(QTreeWidget).isVisible()


def test_before_there_is_anything(window, make):
    check = window.what_changed
    window.action_what_changed.trigger()
    dialog = check._dialog
    assert "Save this flow first" in text(dialog, "changed_headline")
    assert not button(dialog, "changed_check_button").isEnabled()
    window.settings.setValue(what_changed.SETTING, False)
    window.open_path(make(), confirm=False)
    dialog.refresh()
    assert text(dialog, "changed_headline") == "Not checked yet."
    assert button(dialog, "changed_check_button").isEnabled()


def test_copy(window):
    dialog = feed(window, moved("Total", "Total", what=""),
                  finding("Mine", "unchecked", kind="own-code",
                          reason="runs your own code"))
    button(dialog, "changed_copy_button").click()
    copied = QApplication.clipboard().text()
    QApplication.clipboard().clear()
    assert copied.startswith("flow: At least 1 result changes with the update")
    assert "Total: 1 is now 2 (+1)" in copied
    assert "--own-code" not in copied       # there is a button for it


@pytest.mark.parametrize("findings, says, for_instance", [
    ([moved("Total", "Total", what="", old="9.5", new="7")],
     "1 figure on your pages changes with the update.",
     "Total: 9.5 becomes 7 on the same data."),
    # a column added up says less than a figure somebody knows
    ([moved("Chart", "Chart"), moved("Total", "Chart", what=""),
      moved("Other", "Chart"), finding("Mine", "unchecked", reason="why")],
     "At least 2 figures on your pages change with the update.",
     "Total: 1 becomes 2 on the same data."),
    ([moved("Other", "Other", old="a" * 60), moved("Another", "Other")],
     "2 results change with the update.",
     f"Other, amount, added up: {'a' * 47}… becomes 2 on the same data."),
    ([moved("n" * 60, "Other", new="b" * 60)],
     "1 result changes with the update.",
     f"{'n' * 47}…: 1 becomes {'b' * 47}… on the same data."),
    ([finding("Other", "stops", reason="now stops with an error")],
     "1 step now stops with an error.", "Click to see which."),
    # it may change, and nobody knows
    ([finding("Join", "unchecked", kind="size", reason="is too big")],
     "The update corrects Join in this flow, but 1 result could not be "
     "checked, so its figures may change.", "Click to see more."),
    # nothing moves, but the figure on show is the one that was wrong
    ([finding("Total", "frozen", kind="corrected", reason="is frozen")],
     "The update changes no figure in this flow, but Total is frozen and "
     "keeps its result from before a correction.", "Click to see more."),
])
def test_the_notice(paged, findings, says, for_instance):
    feed(paged, *findings, quick=True, updated=[JOIN], show=False)
    assert notices(paged) == [[says, for_instance]]
    # and after that, the line at the bottom
    check = paged.what_changed
    check._notice.close()
    check._news = None
    feed(paged, *findings, quick=True, updated=[JOIN], show=False)
    assert paged.status_message().endswith(" See Tools ▸ What Changed.")


def test_what_was_not_updated_is_no_news(window):
    feed(window, finding("Mine", "unchecked", kind="own-code",
                         reason="runs your own code"),
         quick=True, updated=[JOIN], show=False)
    assert notices(window) == []
    assert window.status_message() == (
        "Nothing that could be checked has changed; 1 result could not be. "
        "See Tools ▸ What Changed.")


def test_a_check_that_a_save_cuts_off(qtbot, window, tmp_path):
    """It could not finish because the file is another one by now, and the
    old figures are gone from it. What it has found is told, and if it never
    got to a corrected step, that. Otherwise there is nothing to tell."""
    file = tmp_path / "flow.flograph"
    window._project_path = str(file)
    check = window.what_changed
    window.show_status("Saved flow", 0)
    for found, updated, told in (
            (finding("Total"), [], []),
            (finding("Join"), [JOIN], []),
            (finding("Total"), [JOIN], [[
                "The update corrects Join in this flow, but the check did not "
                "finish, so figures may differ from the ones you had.",
                "Click to see more."]]),
            (moved("Total", "Total"), [JOIN], [[
                "At least 1 result changes with the update.",
                "Total, amount, added up: 1 becomes 2 on the same data."]])):
        file.unlink(missing_ok=True)
        feed(window, found, quick=True, end=False, show=False, updated=updated)
        file.write_text("another")
        check._finish(SAVED_OVER)
        assert notices(window) == told
        assert window.status_message() == "Saved flow"
        check.forget()
        window.settings.remove(what_changed.TOLD)
        qtbot.waitUntil(lambda: notices(window) == [], timeout=5000)
    # nor is it, if the save was there first
    feed(window, quick=True, current=True, stopped=ALL_CURRENT, show=False)
    assert window.status_message() == "Saved flow"


@pytest.mark.parametrize("ends", [
    lambda check: check._finish("", True),
    lambda check: check._finish("It ended before it was done."),
    lambda check: check.stop()])
def test_the_line_does_not_go_on_about_it(window, ends):
    feed(window, moved("Total", "Total"), end=False, quick=True, show=False)
    window.show_status(f"Opened flow, {what_changed.CHECKING}", 8000)
    ends(window.what_changed)
    assert what_changed.CHECKING not in window.status_message()


# --------------------------------------------------------------- going there

def test_a_click_goes_to_the_step(qtbot, window, make):
    """And the step is not under the window that was clicked in."""
    window.settings.setValue(what_changed.SETTING, False)
    window.open_path(make(), confirm=False)
    dialog = feed(window, moved("Budget", "Budget"), moved("Gone", "Gone"))
    port = window.view.viewport()
    dialog.resize(400, 300)
    middle = port.mapToGlobal(port.rect().center())
    dialog.move(middle - dialog.rect().center())
    tree = dialog.findChild(QTreeWidget)
    budget, gone = (tree.topLevelItem(n).child(0) for n in (0, 1))
    tree.itemClicked.emit(budget, 0)
    [item] = window.view.scene().selectedItems()
    assert item is window.scene.node_items["Budget"]
    box = window.view.mapFromScene(item.sceneBoundingRect()).boundingRect()
    assert port.rect().contains(box)
    assert not dialog.frameGeometry().intersects(
        box.translated(port.mapToGlobal(port.rect().topLeft())))
    tree.itemClicked.emit(gone, 0)
    assert window.status_message() == "That step is no longer in the flow."


def test_a_heading_opens_and_closes(qtbot, window):
    """By a click anywhere on it, and by Enter."""
    dialog = feed(window, moved("Total", "Total"))
    qtbot.waitUntil(lambda: not dialog._timer.isActive())   # filled for good
    tree = dialog.findChild(QTreeWidget)
    heading = tree.topLevelItem(0)
    where = tree.visualItemRect(heading).center()
    qtbot.mouseClick(tree.viewport(), Qt.LeftButton, pos=where)
    assert not heading.isExpanded()
    dialog.activateWindow()
    tree.setFocus()
    qtbot.waitUntil(lambda: QApplication.focusWidget() is tree, timeout=5000)
    qtbot.keyClick(tree, Qt.Key_Return)
    assert heading.isExpanded()
    assert dialog.isVisible()


@pytest.mark.parametrize("cover, seen, part", [
    ((2000, 0, 50, 50), 100, (0, 0, 800, 600)),
    ((300, 100, 400, 400), 100, (0, 0, 300, 600)),
    ((0, 0, 800, 400), 100, (0, 400, 800, 200)),
    ((5, 0, 900, 700), 50, (0, 0, 5, 600)),     # a strip is all there is
    ((0, 0, 800, 600), 0, (0, 0, 800, 600)),
])
def test_where_a_step_can_be_seen(cover, seen, part):
    assert what_changed._beside(
        QRect(0, 0, 800, 600), QRect(*cover), QSize(10, 10)
    ) == (seen, QRect(*part))


# ----------------------------------------------------- notices, and the switch

def test_notices_do_not_cover_each_other(qtbot, window):
    first, second = (NoticeToast(window, f"{name} <b>", "Why")
                     for name in ("First", "Second"))
    first.show_in_corner()
    second.show_in_corner()
    place = first.geometry()
    assert second.geometry().bottom() < place.top()
    assert first.findChild(QLabel).textFormat() == Qt.PlainText
    first.close()
    assert second.geometry().bottomRight() == place.bottomRight()


def test_a_long_notice_fits_a_small_window(window):
    window.resize(800, 600)
    notice = NoticeToast(window, "The update corrects Join. " * 5,
                         "Total sales: 1 becomes 2. " * 9)
    notice.show_in_corner()
    assert notice.geometry().right() < window.width()
    for label in (notice.sub, notice.findChild(QLabel)):
        assert label.height() >= label.heightForWidth(label.width())
    # and when it has something else to say, once it is there
    notice = NoticeToast(window, "Join", "1 becomes 2.")
    notice.show_in_corner()
    was = notice.width()
    for more in (" Run the flow to update your pages.", " and so on" * 40):
        notice.set_sub(notice.sub.text() + more)
        assert notice.geometry().right() < window.width()
        assert notice.width() > was
        assert notice.sub.width() >= min(notice.WIDEST,
                                         notice.sub.sizeHint().width())
        assert notice.sub.height() >= notice.sub.heightForWidth(
            notice.sub.width())


def test_the_switch(qtbot, window):
    dialog = SettingsDialog(window)
    qtbot.addWidget(dialog)
    switch = dialog.findChild(QCheckBox, "check_results_checkbox")
    assert switch.isChecked()
    # Not that own code does not run: to open a flow is to read the scripts
    # in it, and Python reads one by running it.
    assert "Steps with your own code, big steps and files" in " ".join(
        re.sub("<[^>]*>", " ", switch.toolTip()).split())
    switch.click()
    assert window.settings.value(what_changed.SETTING, True, type=bool) is False
    window.settings.clear()
    dialog.refresh_from(window)
    assert switch.isChecked()
