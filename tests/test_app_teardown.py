"""The window is destroyed by `app.main()`, not by PySide's exit sweep.

Left to the sweep, a web view could be deleted after the GL state it needs
had gone and Qt WebEngine aborted the process on close ("Failed to restore
OpenGL context after clean-up."). What can be checked headlessly is the
order: web views and the window are gone before `main()` returns.
"""
import threading
import time

import pytest
import shiboken6
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import (
    QGraphicsProxyWidget, QGraphicsScene, QGraphicsView, QVBoxLayout, QWidget,
)

from flograph.app import _tear_down
from flograph.core import Graph, NodeInstance, parse_spec
from flograph.engine import ExecutionEngine
from flograph.engine.context import CancellationToken

pytest.importorskip("PySide6.QtWebEngineWidgets")


def _window_with_card(qapp):
    """A window whose canvas holds a web view the way a Plotly card does:
    inside a QGraphicsProxyWidget, inside a scene the window owns."""
    from flograph.ui.webprofile import new_view

    window = QWidget()
    scene = QGraphicsScene(window)
    QVBoxLayout(window).addWidget(QGraphicsView(scene))
    card = QWidget()
    view = new_view(card)
    proxy = QGraphicsProxyWidget()
    proxy.setWidget(card)
    scene.addItem(proxy)
    return window, view


def test_tear_down_destroys_the_web_view_and_the_window(qapp):
    window, view = _window_with_card(qapp)
    _tear_down(window)
    assert not shiboken6.isValid(view)
    assert not shiboken6.isValid(window)


def test_a_view_already_handed_to_delete_later_is_not_deleted_twice(qapp):
    window, view = _window_with_card(qapp)
    view.deleteLater()
    _tear_down(window)
    assert not shiboken6.isValid(view)
    assert not shiboken6.isValid(window)


def test_a_window_already_gone_is_left_alone(qapp):
    window = QWidget()
    shiboken6.delete(window)
    _tear_down(window)    # must not raise


def test_no_gl_context_is_current_when_a_web_view_is_deleted(qapp, monkeypatch):
    """WebEngine switches back to whatever context was current after it frees
    a texture; on close that context's surface is gone, the switch fails,
    and Qt aborts. With none current there is nothing to switch back to."""
    from PySide6 import QtGui

    events = []

    class Context:
        def doneCurrent(self):
            events.append("released")

    class FakeOpenGLContext:
        @staticmethod
        def currentContext():
            return Context()

    monkeypatch.setattr(QtGui, "QOpenGLContext", FakeOpenGLContext)
    real_delete = shiboken6.delete
    monkeypatch.setattr(
        shiboken6, "delete",
        lambda obj: (events.append(type(obj).__name__), real_delete(obj)))
    window, view = _window_with_card(qapp)
    _tear_down(window)
    deleted = [i for i, e in enumerate(events) if e != "released"]
    assert deleted, events
    for i in deleted:
        assert i > 0 and events[i - 1] == "released", events


def test_a_step_still_running_is_seen_out(qapp):
    """A step reports through a Qt object from its own thread. Leaving while
    it does so let Python's exit delete that object under it, and the process
    ended with an error (flograph issue #168)."""
    started, over = threading.Event(), threading.Event()

    def step():
        started.set()
        time.sleep(0.3)
        over.set()

    window = QWidget()
    QThreadPool.globalInstance().start(step)
    assert started.wait(5)
    _tear_down(window)
    assert over.is_set()


@pytest.mark.parametrize("lays_out", [True, False])
def test_a_report_being_laid_out_is_waited_for(qapp, lays_out):
    """PySide deletes a document that is still being laid out with the rest,
    as the process ends, and closing flograph ended in a crash (flograph issue
    #225). A big copy makes none, and may take its time."""
    from flograph.ui.report.layout_job import LayoutJob
    begun, go_on, over = (threading.Event() for _ in range(3))

    def work(_staged):
        begun.set()
        go_on.wait(0.5 if lays_out else 20)
        over.set()
    job = LayoutJob(0, None, work, LayoutJob.release, lays_out=lays_out)
    job.start()
    assert begun.wait(10)
    _tear_down(QWidget())       # at once: a web view takes as long by itself
    assert over.is_set() == lays_out
    go_on.set()
    job.release()
    job._thread.join(10)
    assert not job._thread.is_alive()


def test_steps_are_told_before_the_window_goes(qapp, monkeypatch):
    """Taking a window apart beside steps that loop took ten seconds, and they
    were only told to stop after it."""
    told = []
    real_delete = shiboken6.delete
    monkeypatch.setattr(shiboken6, "delete", lambda obj: (
        told.append(CancellationToken().cancelled), real_delete(obj)))
    window, _view = _window_with_card(qapp)
    _tear_down(window)
    assert len(told) == 2 and all(told)
    assert not CancellationToken().cancelled


@pytest.mark.parametrize("says", [
    "ctx.log('a')", "print('a')", "ctx.progress(n % 2)",
    "ctx.check_cancelled()"])
def test_a_long_step_does_not_keep_the_process(qtbot, says):
    """Nobody can press Stop once the window has gone, so a step is told to
    stop at the next thing it says. It used to be cut off there by the crash's
    milder form, an error about a deleted signal source."""
    spec = parse_spec(f"""
NODE = {{"label": "Long", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}}
def run(ctx):
    import time
    ctx.log("begun")
    end = time.monotonic() + 30
    n = 0
    while time.monotonic() < end:
        n += 1
        {says}
        time.sleep(0.01)
    return n
""", "test.long")
    graph = Graph()
    graph.add_node(NodeInstance.create(spec))
    window = QWidget()
    engine = ExecutionEngine(graph, parent=window)
    with qtbot.waitSignal(engine.node_log, timeout=10000):
        engine.run_all()
    started = time.monotonic()
    _tear_down(window)
    assert time.monotonic() - started < 15
    assert QThreadPool.globalInstance().activeThreadCount() == 0
    # only while leaving: what runs next in this process is not told to stop
    assert not CancellationToken().cancelled
