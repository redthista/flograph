"""The start of the program: a small picture is up before the slow part, and
then the window with the flow that was asked for, or with the start screen
(app.main, ui/splash.py).

In a process of its own each time, because the start makes the application."""
import json
import os
import subprocess
import sys
import time

import pytest

from flograph.core import Graph
from flograph.core.serialization import save
from flograph.ui import splash

WATCH = '''
import json, os, sys, time
from PySide6 import QtCore

class Settings(QtCore.QSettings):       # never the ones of this PC
    def __init__(self, *args):
        super().__init__(os.path.join(os.environ["FLOGRAPH_USER_DIR"], "s.ini"),
                         QtCore.QSettings.IniFormat)
QtCore.QSettings = Settings

from flograph import app
from flograph.ui import splash
from PySide6.QtWidgets import QApplication, QMessageBox

seen, timers = {"told": []}, []
shows, end = splash.show_splash, time.monotonic() + 120

def show_splash(file):
    seen["window module read"] = "flograph.ui.mainwindow" in sys.modules
    up = shows(file)
    seen["picture"] = [up.isVisible(), splash.words(file)]
    timers.append(QtCore.QTimer())
    timers[0].timeout.connect(look)
    timers[0].start(20)
    return up

def look():
    box = QApplication.activeModalWidget()
    if isinstance(box, QMessageBox):
        seen["told"].append(box.text())
        seen["picture over the message"] = picture_is_up()
        box.accept()
        return
    window = next((w for w in QApplication.topLevelWidgets()
                   if type(w).__name__ == "MainWindow"), None)
    ready = window and not picture_is_up() and (
        window.start_screen_visible or window._project_path)
    if ready or time.monotonic() > end:
        seen["start screen"] = bool(window and window.start_screen_visible)
        seen["open"] = window and window._project_path
        timers[0].stop()
        window.confirm_close = False
        window.close()

def picture_is_up():
    return any(isinstance(w, splash.QSplashScreen) and w.isVisible()
               for w in QApplication.topLevelWidgets())

splash.show_splash = show_splash
seen["code"] = app.main()
print("SEEN" + json.dumps(seen))
'''


@pytest.fixture
def start(tmp_path):
    def start(*args):
        user = tmp_path / "user"
        user.mkdir()
        done = subprocess.run(
            [sys.executable, "-c", WATCH, *args], capture_output=True,
            text=True, encoding="utf-8", cwd=tmp_path, timeout=240, env={
                **os.environ, "QT_QPA_PLATFORM": "offscreen",
                "PYTHONIOENCODING": "utf-8",
                "FLOGRAPH_USER_DIR": str(user), "FLOGRAPH_KEYS": "file",
                "FLOGRAPH_SCHEDULER": "off"})
        said = [line for line in done.stdout.splitlines()
                if line.startswith("SEEN")]
        assert said, done.stdout + done.stderr
        seen = json.loads(said[0][len("SEEN"):])
        assert seen["code"] == 0
        assert not seen["window module read"], "the picture comes first"
        return seen
    return start


def test_a_flow_by_its_name(start, tmp_path):
    save(Graph(), str(tmp_path / "Übersicht.FLOGRAPH"))
    seen = start("open", "Übersicht.FLOGRAPH")
    assert seen["picture"] == [True, "Opening Übersicht.FLOGRAPH…"]
    assert seen["open"] == str(tmp_path / "Übersicht.FLOGRAPH")
    assert not seen["start screen"] and not seen["told"]


def test_no_flow(start):
    seen = start()
    assert seen["picture"] == [True, "Starting flograph…"]
    assert seen["start screen"] and not seen["told"]


def test_a_flow_that_is_not_there(start):
    """Said once the picture is out of the way, and the start screen is next."""
    seen = start("open", "Sales.flograph")
    [told] = seen["told"]
    assert told.startswith("Sales.flograph isn't there")
    assert not seen["picture over the message"]
    assert seen["start screen"] and not seen["open"]


def test_the_picture_is_there_at_once(qapp):
    """Qt's own way is to wait a full second before it puts it there. The
    quickest of three, for a machine that is busy with something else."""
    took = []
    for _ in range(3):
        began = time.monotonic()
        up = splash.show_splash("Sales.flograph")
        took.append(time.monotonic() - began)
        assert up.drawn and up.windowHandle().isExposed()
        up.close()
    assert min(took) < 0.9


def test_a_long_name_fits_the_picture(qapp):
    """It is cut in the middle, where a name says least."""
    short = splash.picture(splash.words("Sales.flograph"))
    long = splash.picture(splash.words("Sales " * 60 + ".flograph"))
    assert long.size() == short.size()
    ratio = long.devicePixelRatio()
    image, edge = long.toImage(), long.width() - round(6 * ratio)
    ground = image.pixelColor(edge, round(6 * ratio))
    assert all(image.pixelColor(edge, y) == ground
               for y in range(round(6 * ratio), long.height() - round(6 * ratio)))
