"""The recent and favourite flows are listed at once and looked for while the
list is up, on a thread for each. What isn't there goes grey where it stands
(ui/recent_files.py)."""
import os
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidgetAction

from flograph.core import Graph, NodeRegistry
from flograph.core.serialization import save
from flograph.ui import mainwindow, recent_files
from flograph.ui.mainwindow import MainWindow
from flograph.ui.recent_files import AWAY, GONE, Found, look_for

PATIENCE = 20000


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def make_window(qtbot, registry, tmp_path, monkeypatch):
    """A window whose settings remember these files."""
    ini = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mainwindow, "QSettings",
                        lambda *a, **k: QSettings(ini, QSettings.IniFormat))

    def make(recent=(), favourites=()):
        settings = QSettings(ini, QSettings.IniFormat)
        settings.setValue("recent_files", list(recent))
        settings.setValue("favorite_workflows", list(favourites))
        settings.sync()
        win = MainWindow(registry)
        win.confirm_close = False
        qtbot.addWidget(win)
        return win
    return make


@pytest.fixture
def flows(tmp_path):
    """The path of a flow by this name; False for one that isn't there."""
    def flow(name, there=True):
        path = tmp_path / f"{name}.flograph"
        if there:
            save(Graph(), str(path))
        return str(path)
    return flow


@pytest.fixture
def away(monkeypatch):
    """The files on a drive that doesn't answer until `answers` is set."""
    class Away:
        paths, answers, asked = set(), threading.Event(), []

    def look(path):
        Away.asked.append((path, threading.current_thread()))
        if path in Away.paths:
            Away.answers.wait(60)
            return Found(why_not=AWAY)
        return look_for(path)

    Away.paths, Away.answers, Away.asked = set(), threading.Event(), []
    monkeypatch.setattr(recent_files, "look_for", look)
    yield Away
    Away.answers.set()


def known(qtbot, window, *paths):
    qtbot.waitUntil(lambda: all(
        window.recent_files.found(path) for path in paths), timeout=PATIENCE)


def looked(qtbot, window):
    """Until every look that has begun is over."""
    qtbot.waitUntil(lambda: not any(
        look.looking for look in window.recent_files._looks.values()),
        timeout=PATIENCE)


def rows(window):
    window.show_start_screen()
    return {Path(row._path).stem: row
            for row in window._start_screen.rows()}


def click(widget):
    widget.resize(400, 40)
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(20, 20))


# ------------------------------------------------------------ a look at one

def test_a_file_that_is_there(flows):
    path = flows("Sales")
    os.utime(path, (1_600_000_000, 1_600_000_000))
    assert look_for(path) == Found(1_600_000_000)


def test_a_file_that_is_not(flows, tmp_path):
    assert look_for(flows("Sales", there=False)).why_not == GONE
    assert look_for(str(tmp_path / "no folder" / "x.flograph")).why_not == GONE
    assert look_for("nonsense\0.flograph").why_not


def test_a_file_on_a_drive_that_is_away(flows, monkeypatch):
    path = flows("Sales", there=False)

    def nothing_there(asked):
        raise FileNotFoundError(asked)

    with monkeypatch.context() as patch:
        patch.setattr(recent_files.os, "stat", nothing_there)
        found = look_for(path)
    assert found.why_not == AWAY


def test_a_file_that_may_not_be_read(monkeypatch):
    """Opening it says what is wrong, so it can be tried."""
    def refused(asked):
        raise PermissionError(asked)

    with monkeypatch.context() as patch:
        patch.setattr(recent_files.os, "stat", refused)
        found = look_for("Sales.flograph")
    assert found == Found()


# ------------------------------------------------------------ the lists

def test_the_window_never_asks_the_disk_itself(
        qtbot, make_window, flows, monkeypatch):
    paths = [flows("Sales"), flows("Gone", there=False)]
    here, asked = threading.get_ident(), []

    def spy(of, name):
        real = getattr(of, name)

        def ask(path, *args, **kwargs):
            if threading.get_ident() == here and str(path) in paths:
                asked.append(name)
            return real(path, *args, **kwargs)
        monkeypatch.setattr(of, name, ask)

    for of, name in ((os, "stat"), (os.path, "exists"), (Path, "exists"),
                     (os.path, "isfile"), (Path, "is_file"), (Path, "stat")):
        spy(of, name)
    window = make_window(paths, paths[:1])
    rows(window)
    window._title_bar._project_menu.aboutToShow.emit()
    looked(qtbot, window)
    window._start_screen._note_schedules()
    rows(window)
    window._title_bar._project_menu.aboutToShow.emit()
    assert not asked


def test_a_drive_that_does_not_answer_keeps_nobody_waiting(
        qtbot, make_window, flows, away):
    far, near = flows("Far"), flows("Near")
    away.paths.add(far)
    window = make_window([far, near])
    known(qtbot, window, near)
    shown = rows(window)
    assert list(shown) == ["Far", "Near"]
    assert window.recent_files.found(far) is None
    for _ in range(3):
        rows(window)                # it isn't asked again meanwhile
    assert [path for path, _ in away.asked].count(far) == 1
    assert threading.main_thread() not in [who for _, who in away.asked]
    away.answers.set()
    known(qtbot, window, far)
    assert window._start_screen.rows()[0].detail_label.text() == AWAY


def test_a_file_that_has_gone_is_grey_and_then_left_out(
        qtbot, make_window, flows):
    here, gone = flows("Here"), flows("Gone", there=False)
    window = make_window()
    window.settings.setValue("recent_files", [gone, here])
    shown = rows(window)                    # nobody has looked before
    known(qtbot, window, gone, here)
    assert shown["Gone"].detail_label.text() == GONE
    opened = []
    for row in shown.values():
        row._on_open = opened.append
        click(row)
    assert opened == [here]
    assert list(rows(window)) == ["Here"]
    assert window._recent_files() == [gone, here], "the settings keep it"

    flows("Gone")                           # and when it is back
    rows(window)
    looked(qtbot, window)
    assert list(rows(window)) == ["Gone", "Here"]


def test_a_drive_that_is_away_keeps_its_rows(
        qtbot, make_window, flows, away):
    path = flows("Far")
    away.paths.add(path)
    away.answers.set()
    window = make_window([path], [path])
    for _ in range(2):
        shown = rows(window)
        looked(qtbot, window)
        assert shown["Far"].detail_label.text() == AWAY
    away.paths.clear()
    # somebody comes back to the window, and the drive is there again
    screen = window._start_screen
    screen.isVisible = screen.isActiveWindow = lambda: True
    QApplication.sendEvent(screen, QEvent(QEvent.ActivationChange))
    looked(qtbot, window)
    assert shown["Far"].detail_label.text().startswith("edited")
    opened = []
    shown["Far"]._on_open = opened.append
    click(shown["Far"])
    assert opened == [path]


def test_the_open_recent_menu(qtbot, make_window, flows, away):
    far, near, gone = flows("R&D"), flows("Near"), flows("Gone", there=False)
    away.paths.add(far)
    window = make_window([far, near, gone])
    menu = window._recent_menu
    assert menu.isEnabled()
    assert [a.data() for a in menu.actions()] == [far, near, gone]
    assert menu.actions()[0].text() == "R&&D.flograph"
    away.answers.set()
    known(qtbot, window, far, near, gone)
    assert [a.isEnabled() for a in menu.actions()] == [False, True, False]
    assert menu.actions()[0].text() == f"R&&D.flograph  ({AWAY})"
    window._rebuild_recent_menu()
    assert [a.data() for a in menu.actions()] == [far, near]


def test_nothing_in_the_menu_is_there(qtbot, make_window, flows, away):
    path = flows("Far")
    away.paths.add(path)
    away.answers.set()
    window = make_window([path])
    known(qtbot, window, path)
    assert not window._recent_menu.isEnabled()
    away.paths.clear()
    window._rebuild_recent_menu()           # as when File is opened
    looked(qtbot, window)
    assert window._recent_menu.isEnabled()


def test_the_project_switcher_while_it_is_open(
        qtbot, make_window, flows, away):
    path = flows("Far")
    away.paths.add(path)
    window = make_window([path])
    menu = window._title_bar._project_menu
    menu.aboutToShow.emit()
    [row] = [action.defaultWidget() for action in menu.actions()
             if isinstance(action, QWidgetAction)
             and action.defaultWidget().objectName() == "recent_row"]
    assert row.detail_label.isHidden()
    away.answers.set()
    known(qtbot, window, path)
    assert row.detail_label.text() == AWAY
    opened = []
    row._on_open = opened.append
    click(row)
    assert not opened


def test_a_flow_that_was_gone_and_is_saved_again(
        qtbot, make_window, flows):
    path = flows("Sales", there=False)
    window = make_window([path])
    known(qtbot, window, path)
    assert window.recent_files.found(path).why_not == GONE
    flows("Sales")
    window._push_recent(path)
    assert [a.data() for a in window._recent_menu.actions()] == [path]
