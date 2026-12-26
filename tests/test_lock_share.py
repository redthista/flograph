"""The window gets its turn beside steps that loop in Python: the time a
thread waits before it asks for a turn is shortened once the window has been
held up, only while it has something to do, and is always put back.

The clock is made up and stands still, so a busy machine changes nothing here.
"""
import sys
import threading
import time
from types import SimpleNamespace

import pytest
import shiboken6
from PySide6.QtCore import QObject, Signal

from flograph.core import Graph, NodeInstance, parse_spec
from flograph.engine import ExecutionEngine
from flograph.ui import lock_share
from flograph.ui.lock_share import SHORT_S, LockShare

USUAL = 0.004       # not Python's own, to see that what was there comes back


@pytest.fixture(autouse=True)
def usual():
    before = sys.getswitchinterval()
    sys.setswitchinterval(USUAL)
    yield
    sys.setswitchinterval(before)


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    clock.perf_counter = lambda: clock.now
    monkeypatch.setattr(lock_share, "time", clock)
    return clock


class Loop(QObject):
    """Qt's event loop, which says when the window has something to do."""
    awake = Signal()
    aboutToBlock = Signal()


@pytest.fixture
def loop(qapp, monkeypatch):
    loop = Loop()
    monkeypatch.setattr(lock_share, "QAbstractEventDispatcher",
                        SimpleNamespace(instance=lambda: loop))
    return loop


class Engine(QObject):
    """Just what LockShare goes by."""
    run_started = Signal()
    run_finished = Signal(bool)
    abandoned_changed = Signal()
    node_succeeded = Signal(str)
    node_failed = Signal(str, object)

    def __init__(self):
        super().__init__()
        self.running = False
        self.abandoned_nodes = frozenset()

    def start(self):
        self.running = True
        self.run_started.emit()

    def finish(self, ok=True):
        self.running = False
        self.run_finished.emit(ok)


@pytest.fixture
def engine(qapp):
    return Engine()


@pytest.fixture
def share(engine, clock, loop):
    share = LockShare(engine)
    yield share
    engine.abandoned_nodes = frozenset()
    engine.finish()


def interval():
    return pytest.approx(sys.getswitchinterval())


def watchers():
    return [thread for thread in threading.enumerate()
            if thread.name == "flograph-lock-share"]


def becomes(value):
    """Whether the wait becomes `value` while the window does nothing: this is
    its thread, and it is not given back to Qt."""
    end = time.monotonic() + 20
    while time.monotonic() < end:
        if sys.getswitchinterval() == pytest.approx(value):
            return True
        time.sleep(0.005)
    return False


def hold_up(clock):
    clock.now += 1
    assert becomes(SHORT_S)


def looks_taken():
    """Give the thread time for a few looks."""
    time.sleep(5 * lock_share.BEAT_S)


def test_never_under_a_millisecond_on_old_pythons():
    """There it made a run six times as long, or never end."""
    assert SHORT_S >= 0.001 or sys.version_info >= (3, 13)


def test_nothing_changes_while_the_window_keeps_its_beat(share, engine, clock):
    engine.start()
    assert len(watchers()) == 1
    clock.now += lock_share.HELD_UP_S * 0.9
    looks_taken()
    assert interval() == USUAL
    share._on_beat()
    clock.now += lock_share.HELD_UP_S * 0.9
    looks_taken()
    assert interval() == USUAL


def test_short_once_held_up_and_only_while_there_is_work(
        share, engine, clock, loop):
    engine.start()
    loop.awake.emit()
    assert interval() == USUAL              # work alone is no reason
    hold_up(clock)
    share._on_beat()
    loop.aboutToBlock.emit()
    assert interval() == USUAL
    loop.awake.emit()                       # known by now, so at once
    assert interval() == SHORT_S


def test_on_linux_one_missed_beat_is_enough_from_then_on(
        share, engine, clock, loop):
    """Qt says "awake" after the work there, right before "about to block"."""
    engine.start()
    hold_up(clock)
    share._on_beat()
    loop.awake.emit()
    loop.aboutToBlock.emit()
    assert interval() == USUAL
    looks_taken()
    assert interval() == USUAL
    clock.now += 3 * lock_share.BEAT_S
    assert 3 * lock_share.BEAT_S < lock_share.HELD_UP_S
    assert becomes(SHORT_S)


@pytest.mark.parametrize("ends", ["node_succeeded", "node_failed"])
def test_the_end_of_a_step_clears_it(share, engine, clock, loop, ends):
    """It may have been the one that looped, and the rest should not pay."""
    engine.start()
    hold_up(clock)
    share._on_beat()
    engine.node_failed.emit("n", None) if ends == "node_failed" else (
        engine.node_succeeded.emit("n"))
    assert interval() == USUAL
    loop.awake.emit()
    looks_taken()
    assert interval() == USUAL


@pytest.mark.parametrize("ok", [True, False])
def test_the_end_of_a_run_puts_it_back(share, engine, clock, loop, ok):
    engine.start()
    hold_up(clock)
    engine.finish(ok)
    assert interval() == USUAL and not watchers()
    loop.awake.emit()                       # nobody listens any more
    looks_taken()
    assert interval() == USUAL
    engine.start()                          # and the next run starts afresh
    loop.awake.emit()
    assert interval() == USUAL and len(watchers()) == 1


def test_a_step_that_stop_left_behind_is_still_watched(share, engine, clock):
    engine.start()
    engine.abandoned_nodes = frozenset("n")
    engine.abandoned_changed.emit()
    engine.finish(False)
    hold_up(clock)
    engine.abandoned_nodes = frozenset()
    engine.abandoned_changed.emit()
    assert interval() == USUAL and not watchers()


def test_closing_the_window_in_the_middle_puts_it_back(engine, clock, loop):
    window = QObject()
    LockShare(engine, window)
    engine.start()
    hold_up(clock)
    shiboken6.delete(window)
    assert interval() == USUAL and not watchers()


STEP = """
NODE = {{"label": "Step", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}}
def run(ctx):
    import time
    ctx.log("begun")
    {body}
    return 1
"""


@pytest.mark.parametrize("body, stop", [
    ("pass", False), ("1 / 0", False),
    ("while True: ctx.check_cancelled(); time.sleep(0.01)", True)])
def test_beside_the_real_engine(qtbot, clock, body, stop):
    """Whatever way a run ends, and with Qt's own event loop."""
    graph = Graph()
    graph.add_node(NodeInstance.create(
        parse_spec(STEP.format(body=body), "test.step")))
    window = QObject()
    engine = ExecutionEngine(graph, parent=window)
    LockShare(engine, window)
    with qtbot.waitSignal(engine.node_log, timeout=10000):
        engine.run_all()
    if engine.running:
        hold_up(clock)
    if stop:
        engine.cancel()
        assert not engine.running and len(watchers()) == 1
    qtbot.waitUntil(lambda: not engine.running and not engine.abandoned_nodes,
                    timeout=10000)
    assert interval() == USUAL and not watchers()


def test_only_the_real_app_has_it(qtbot, registry):
    """Not a test's window, and not `flograph run`."""
    from flograph.ui.mainwindow import MainWindow

    window = MainWindow(registry)
    qtbot.addWidget(window)
    window.confirm_close = False
    assert window.findChild(LockShare) is None
    window.watch_for_stalls()
    assert window.findChild(LockShare) is window.lock_share
    window.stall_watchdog.stop()
