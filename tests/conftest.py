from __future__ import annotations

import gc
import os

# Before flograph is imported, so every engine built in the suite reads it.
# The engine halves its worker limit when the machine is short of memory,
# which is right in the app and wrong here: several tests prove that nodes
# *do* run side by side, and they would fail on a busy machine for a reason
# that has nothing to do with what they are testing. Tests that want the
# throttle set engine.memory_adapt = True and drive engine.memory_probe.
os.environ.setdefault("FLOGRAPH_MEMORY_ADAPT", "0")
# Run looks at the source files first, and only waits on the spot for a moment
# before it lets the window carry on. On a busy machine that moment can pass,
# and a test that asks "has the run started?" on the next line would fail for
# it. Tests about the slow path set scheduler.CHECK_PATIENCE_S themselves.
os.environ.setdefault("FLOGRAPH_CHECK_PATIENCE", "20")
# Nothing in the suite may put a task into Windows, take one out or start one,
# show a Windows notification or register a name for them. Set, not defaulted:
# there is no reason to run the tests without it.
os.environ["FLOGRAPH_SCHEDULER"] = "off"
# No question before a flow is opened: nearly every test opens one that no
# flograph has saved here. The tests of the question itself take this away.
os.environ["FLOGRAPH_ASK"] = "off"

import atexit
import shutil
import tempfile

import sys
from pathlib import Path

import pytest
import shiboken6
from PySide6 import QtCore, QtGui
from PySide6.QtCore import (
    QCoreApplication, QEvent, QSettings, Qt, QThreadPool,
)


class _UndoStack(QtGui.QUndoStack):
    """An undo list that empties itself before Python's collector takes it.

    Most tests make one with no parent, so it goes when the collector finds
    it. Collecting one that still held steps could corrupt memory and kill the
    process: every time in one test with some versions of Python and PySide,
    never with others (flograph issue #154). The app's own lists belong to a
    window and are deleted with it, long before that.
    """

    def __del__(self):
        if shiboken6.isValid(self):
            self.blockSignals(True)     # whoever listens is going too
            self.clear()


# before any test or flograph module takes the name from QtGui
QtGui.QUndoStack = _UndoStack

# A window that closes while `headless.main` is in `app.exec()` may be the last
# one there is. Qt then asks the application to quit, and when that arrives
# after exec() has ended, every later wait in this process is over at once and
# nothing that was posted is ever delivered: the tests after it all time out.
# `flograph run` turns this off for itself (ui/report/no_window.py).
QtGui.QGuiApplication.setQuitOnLastWindowClosed(False)

# Also before any window exists: every QSettings the suite opens lands in a
# throwaway folder, one per worker, never in the developer's real settings.
# Most tests patch mainwindow.QSettings themselves. The ones that forgot —
# test_project_lifecycle's saves, for one — were writing their pytest tmp
# paths into the real recent-files list on every run, and the start screen
# then offered those as the user's own recent work. The class is swapped
# because QSettings.setPath, which did this before, moves a file: on Windows
# the settings are in the registry and stayed the real ones.
_SETTINGS_DIR = tempfile.mkdtemp(prefix="flograph-test-settings-")


class _Settings(QSettings):
    def __init__(self, *args):
        if any(isinstance(arg, QSettings.Format) for arg in args):
            super().__init__(*args)     # a file the test named itself
        else:
            name = "-".join(str(arg) for arg in args) or "default"
            super().__init__(os.path.join(_SETTINGS_DIR, name + ".ini"),
                             QSettings.IniFormat)


QtCore.QSettings = _Settings
atexit.register(shutil.rmtree, _SETTINGS_DIR, ignore_errors=True)

# Qt's offscreen platform finds no fonts at all on Windows: every glyph is a
# box twice as wide as a letter, so anything measured from text comes out
# wrong and the tests about fitting fail. Hand it the ones the app really
# uses. A folder of its own rather than C:/Windows/Fonts, because the default
# is the first family by name, which there is a narrow display face. One folder
# for every run, filled once and left there: Qt has the files open until the
# process is gone, so a run can't clear up its own, and 7,000 of them had taken
# 90 GB.
if sys.platform == "win32" and "QT_QPA_FONTDIR" not in os.environ:
    _FONT_DIR = Path(tempfile.gettempdir()) / "flograph-test-fonts"
    _FONT_DIR.mkdir(exist_ok=True)
    _FONTS = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
    for _name in ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf",
                  "segoeuiz.ttf", "seguisym.ttf", "seguiemj.ttf"):
        _font, _copy = _FONTS / _name, _FONT_DIR / _name
        if _font.is_file() and not (
                _copy.is_file()
                and _copy.stat().st_size == _font.stat().st_size):
            _part = _FONT_DIR / f"{_name}.{os.getpid()}"
            shutil.copy(_font, _part)
            try:
                os.replace(_part, _copy)        # whole, or not there at all
            except OSError:                     # another run has it open
                _part.unlink(missing_ok=True)
    os.environ["QT_QPA_FONTDIR"] = str(_FONT_DIR)

# How wide the Table ribbon may be before it no longer fits the full editor
# and shows icons alone. Measured in Segoe UI on Windows. A bare Linux has only
# DejaVu Sans, which is wider than any desktop's own font (issue #154).
RIBBON_ROOM = 1100 if sys.platform == "win32" else 1150

# The same for the user folder and for secrets. AI connection profiles are
# saved in the user folder and their keys in the system keychain, and the
# first read migrates the old QSettings connection into both — so any test
# that opened the editor would otherwise write a profile into the real
# ai_profiles.json and a key into the developer's real keychain. Tests that
# want a folder of their own still monkeypatch FLOGRAPH_USER_DIR over this.
_USER_DIR = tempfile.mkdtemp(prefix="flograph-test-user-")
os.environ.setdefault("FLOGRAPH_USER_DIR", _USER_DIR)
os.environ.setdefault("FLOGRAPH_KEYS", "file")
atexit.register(shutil.rmtree, _USER_DIR, ignore_errors=True)

# Cycles are collected in one place only: _drain_qt_after_each_test, between
# tests. Left automatic, the collector ran wherever an allocation tipped its
# threshold — inside a Qt-to-Python callback (a layout's itemAt, a signal
# delivery) — and breaking a cycle there freed the Python side of a Qt
# object Qt was still using: a dropped CodeEditor mid event-filter lookup,
# an engine's WorkerSignals as its node's result arrived. Shiboken's
# getOverride → subtype_dealloc, three core dumps in one afternoon, each
# killing an xdist worker and failing whichever test it held.
gc.disable()


def _drain_qt_events(app):
    """Finish Qt cleanup even without an outer QApplication.exec().

    flograph issue #99: processEvents alone leaves DeferredDelete events
    pending. A later test's nested event loop then inherits that teardown,
    which can strand a worker result and keeps old windows in memory.
    """
    app.processEvents()
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _let_go(app, widgets):
    """QTest leaves Ctrl, Shift or Alt held after a key or a click with one of
    them, and the mouse button after a double click. The next test in the
    process that asks what is held then gets Ctrl, and dragging a step doesn't
    snap to the grid."""
    if app.keyboardModifiers() != Qt.NoModifier:
        from PySide6.QtTest import QTest
        QTest.keyRelease(widgets.QWidget(), Qt.Key_Control)
    if app.mouseButtons() != Qt.NoButton:
        from PySide6.QtTest import QTest
        QTest.mouseRelease(widgets.QWidget(), Qt.LeftButton)


def pytest_sessionfinish(session, exitstatus):
    """Hand Qt its leftovers while Python can still take them back.

    A copy test leaves a Python-made QMimeData on the clipboard, and Qt's
    own exit handler deletes it after the interpreter has gone — shiboken
    then segfaults destroying the wrapper (PyErr_Fetch with no thread
    state). Every plain `pytest` run ended in a core dump that way, after a
    green suite; xdist workers hid it. Clearing the clipboard here, then a
    last collection and drain, leaves nothing for exit to find."""
    import sys
    widgets = sys.modules.get("PySide6.QtWidgets")
    app = widgets.QApplication.instance() if widgets else None
    if app is not None:
        app.clipboard().clear()
    gc.collect()
    if app is not None:
        _drain_qt_events(app)

from flograph.core import Graph, NodeInstance, NodeRegistry, parse_spec


@pytest.fixture(autouse=True)
def _streams_go_through_post(monkeypatch):
    """A streamed AI request goes through `wire._post`, looked up when it is
    made — so a test that fakes `_post` fakes streaming too, and no test
    can open a real stream. test_llm_stream fakes `_post_stream` itself."""
    from flograph.llm import wire
    monkeypatch.setattr(wire, "_post_stream",
                        lambda *args: wire._post(*args))


@pytest.fixture(autouse=True)
def _drain_qt_after_each_test():
    """Destroy each test's Qt debris deterministically, right here.

    Windows/scenes/animations dropped by a test otherwise linger until
    Python's GC runs at some arbitrary later point — typically inside a
    *later* test's event processing, where a running timer (an animation, say)
    fires into a half-deleted object and segfaults the suite. Collecting
    now, then draining deferred deletions while the interpreter state is
    coherent, keeps teardown ordered.

    A step is waited for first. Its test is over once the window has heard
    that it ended, and its thread may not have put sys.stdout back by then:
    what the next test's step prints would go to pytest instead."""
    yield
    QThreadPool.globalInstance().waitForDone(5000)
    import sys
    app_module = sys.modules.get("PySide6.QtWidgets")
    app = app_module.QApplication.instance() if app_module else None
    if app is not None:
        _let_go(app, app_module)
    gc.collect()
    if app is not None:
        _drain_qt_events(app)


@pytest.fixture(scope="module")
def plain_chart_pictures():
    """A plain box for each picture of a Plotly chart in a report.

    A hidden browser page draws them. On a busy PC that can take too long, and
    a chart without its picture is left out of the report. For tests that are
    about something else; test_report_plotly.py has the pictures themselves."""
    from flograph.ui.report import plotly_snapshot, render
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(plotly_snapshot, "snapshot",
                      lambda figure, width, height, scale: (
                          render.placeholder_png(round(width * scale),
                                                 round(height * scale))))
        yield


class FakeContext:
    """Minimal stand-in for the engine's RunContext, for direct run() calls."""

    def __init__(self, params=None, node_id="test-node", variables=None):
        self.params = params or {}
        self.vars = variables or {}
        self.node_id = node_id
        self.logs: list[str] = []
        self.losses: list[str] = []
        self.fractions: list[float] = []

    def log(self, msg: str) -> None:
        self.logs.append(str(msg))

    def lost(self, msg: str) -> None:
        self.losses.append(str(msg))

    def check_cancelled(self) -> None:
        pass

    def progress(self, fraction: float) -> None:
        # Unthrottled, unlike the real RunContext: a node test wants every
        # call it made, not the subset a GUI would have been shown.
        self.fractions.append(float(fraction))


PASSTHROUGH = """
NODE = {
    "label": "Pass",
    "category": "Test",
    "inputs": [("value", "any", {"optional": True})],
    "outputs": [("value", "any")],
}
def run(ctx, value):
    return value
"""


def make_node(source: str = PASSTHROUGH, type_id: str = "test.pass",
              pos=(0.0, 0.0)) -> NodeInstance:
    return NodeInstance.create(parse_spec(source, type_id), pos=pos)


@pytest.fixture
def fake_ctx():
    return FakeContext


@pytest.fixture(scope="session")
def registry() -> NodeRegistry:
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def chain_graph() -> tuple[Graph, list[NodeInstance]]:
    """a -> b -> c passthrough chain."""
    graph = Graph()
    nodes = [make_node() for _ in range(3)]
    for node in nodes:
        graph.add_node(node)
    graph.connect(nodes[0].id, "value", nodes[1].id, "value")
    graph.connect(nodes[1].id, "value", nodes[2].id, "value")
    return graph, nodes


def install_fake_weblib(monkeypatch, tmp_path, name="mermaid",
                        filename=None, source="/* stub */",
                        version="stub"):
    """Plant a web library in a throwaway store and return its directory.

    The suite must never reach a CDN — an install is a network call, and a
    test that needs one is a test that fails on a train. This writes what
    `weblibs.install()` would have written, so everything downstream of the
    download (resolution, markup, a node rendering) is exercised for real
    against files that were never fetched.
    """
    import json

    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path))
    from flograph import weblibs

    entry = weblibs.CATALOGUE.get(name)
    if entry is not None:
        version = entry.version
        # Every file the catalogue lists, not just the first: a library is
        # only installed when all of them are there (Leaflet is a script
        # *and* a stylesheet), so planting one would read as a half-install.
        names = [asset.filename for asset in entry.assets]
        if filename is not None:
            names = [filename]
    else:
        names = [filename or f"{name}.js"]

    directory = tmp_path / "weblibs" / name / version
    directory.mkdir(parents=True, exist_ok=True)
    for one in names:
        (directory / one).write_text(source, encoding="utf-8")
    (directory / "flograph-weblib.json").write_text(json.dumps({
        "name": name, "title": name, "version": version,
        "summary": "", "license": "", "homepage": "",
        "assets": [{"filename": one, "url": "", "sha256": "",
                    "size": len(source)} for one in names],
    }), encoding="utf-8")
    return directory
