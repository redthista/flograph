"""Give the window its turn while steps loop in Python.

Python lets one thread at a time run, and one that wants a turn waits 5 ms
before it asks for it. The window gives its turn up at nearly every call into
Qt, a hundred times and more for one repaint, and then queues again. Beside a
step that goes through a table row by row, one repaint took over half a second;
beside four of them the window was gone until they had ended.

A shorter wait cures that, but every run would pay for it: ordinary flows took
a sixth longer and kept two more cores busy. So the wait is only short while
the window has something to do, and only once it has been found held up.

What this can't cure is a single call that never gives its turn up, such as
sorting one very long Python list.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Optional

from PySide6.QtCore import QAbstractEventDispatcher, QObject, QTimer

#: How often the window beats, and how often a thread looks whether it did.
BEAT_S = 0.02
#: How long the window may miss its beat before it counts as held up.
HELD_UP_S = 0.1
#: The short wait. Under 1 ms Windows doesn't wait at all, and Python 3.11 and
#: 3.12 then do little but hand the turn round: runs took six times as long
#: there, or did not end. From 3.13 on they don't.
SHORT_S = 0.0005 if sys.version_info >= (3, 13) else 0.001


class _Watch:
    """Looks out for the window from a thread of its own while steps run.

    It knows nothing of Qt: the thread may be the last to let go of it, and no
    Qt object may end on another thread (flograph issue #168)."""

    def __init__(self) -> None:
        self.held_up = False
        self.last_beat = 0.0
        self._usual = sys.getswitchinterval()
        self._over = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def on(self) -> bool:
        return self._thread is not None

    def begin(self) -> None:
        self._usual = sys.getswitchinterval()
        self.held_up = False
        self.last_beat = time.perf_counter()
        self._over.clear()
        self._thread = threading.Thread(
            target=self._look_out, name="flograph-lock-share", daemon=True)
        self._thread.start()

    def _look_out(self) -> None:
        while not self._over.wait(BEAT_S):
            silent = time.perf_counter() - self.last_beat
            # Once it has been held up, a single missed beat is enough.
            if silent > (2 * BEAT_S if self.held_up else HELD_UP_S):
                self.held_up = True
                self.shorten()

    def shorten(self) -> None:
        sys.setswitchinterval(SHORT_S)

    def put_back(self) -> None:
        sys.setswitchinterval(self._usual)

    def end(self) -> None:
        if self._thread is None:
            return
        self._over.set()
        self._thread.join()     # it might shorten the wait once more
        self._thread = None
        self.put_back()


class LockShare(QObject):
    """Watches over the window while `engine` runs steps. Made for the real
    app only (MainWindow.watch_for_stalls)."""

    def __init__(self, engine, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._watch = _Watch()
        self._beat = QTimer(self)
        self._beat.setInterval(int(BEAT_S * 1000))
        self._beat.timeout.connect(self._on_beat)
        engine.run_started.connect(self._look)
        engine.run_finished.connect(self._look)
        engine.abandoned_changed.connect(self._look)
        engine.node_succeeded.connect(self._step_over)
        engine.node_failed.connect(self._step_over)
        # the window may be closed in the middle of a run
        self.destroyed.connect(self._watch.end)

    def _look(self, *_) -> None:
        # a step that Stop walked away from takes its turns like any other
        wanted = bool(self._engine.running or self._engine.abandoned_nodes)
        if wanted == self._watch.on:
            return
        loop = QAbstractEventDispatcher.instance()
        if wanted:
            self._watch.begin()
            self._beat.start()
            loop.awake.connect(self._awake)
            loop.aboutToBlock.connect(self._at_rest)
        else:
            loop.awake.disconnect(self._awake)
            loop.aboutToBlock.disconnect(self._at_rest)
            self._beat.stop()
            self._watch.end()

    def _on_beat(self) -> None:
        self._watch.last_beat = time.perf_counter()

    def _awake(self) -> None:
        """The window has something to do. On Linux Qt only says so once it is
        done; the thread notices a little later there."""
        if self._watch.held_up:
            self._watch.shorten()

    def _at_rest(self) -> None:
        self._watch.put_back()

    def _step_over(self, *_) -> None:
        """It may have been this step that held the window up."""
        if self._watch.on:
            self._watch.held_up = False
            self._watch.put_back()
