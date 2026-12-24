"""Run a Flo Assistant turn off the GUI thread, and its tools on it.

The wait for the server is the slow part and must not freeze the window,
so `Conversation.send()` runs on a plain daemon thread (a daemon, so a
server that never answers cannot hold the app open at exit). Everything it
does to the flow comes back here: `UiCall` posts the function to the GUI
thread and blocks the worker until it has run, because undo commands and
graph events are GUI-thread business.

`close()` retires the bridge — on New/Open, a profile switch, a new chat,
or when the panel it was made for goes. A worker still waiting on the server
finds every later call refused (`Retired`), so a stale turn can never write
into the next flow.

A bridge has no parent, and is kept while its worker is out: Qt must not
delete it while the worker is sending through it, and the worker must not be
the last to hold it, or the panel. Either way two threads take one object
apart, which now and then ended the process (flograph issue #178).
"""
from __future__ import annotations

import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Qt, Signal, Slot


class Retired(RuntimeError):
    """The conversation this worker belonged to has been closed."""


class _Job:
    def __init__(self, fn: Callable[[], Any]) -> None:
        self.fn = fn
        self.done = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None


#: The workers still out, and what each was given: the bridge, the panel and
#: the conversation. Let go on the GUI thread, once the worker is over.
_out: "dict[threading.Thread, tuple[TurnBridge, Callable]]" = {}
_letting_go: "_LetGo | None" = None


class _LetGo(QObject):
    """Made once, on the GUI thread, so that its slot runs there."""
    over = Signal(object)         # the worker's own thread, about to end

    def __init__(self) -> None:
        super().__init__()
        self.over.connect(self._let_go, Qt.QueuedConnection)

    @Slot(object)
    def _let_go(self, thread: threading.Thread) -> None:
        thread.join()             # it said so with its last line
        _out.pop(thread, None)


class TurnBridge(QObject):
    """One per conversation. Signals arrive on the GUI thread. `owner` is
    what the conversation belongs to: when it goes, the bridge is closed."""
    # not "event": that would hide QObject.event, and every queued call would
    # leave a reference to the bridge behind
    said = Signal(object)         # agent.Event
    finished = Signal(object)     # agent.TurnResult, or None when retired
    failed = Signal(str)          # an unexpected exception in the worker
    _post = Signal(object)

    def __init__(self, owner: QObject | None = None) -> None:
        super().__init__()
        self.closed = False
        self._post.connect(self._run_job, Qt.QueuedConnection)
        if owner is not None:
            owner.destroyed.connect(self.close)

    # -- the GUI-thread half --------------------------------------------------------

    def _run_job(self, job: _Job) -> None:
        if self.closed:
            job.error = Retired()
        else:
            try:
                job.result = job.fn()
            except BaseException as exc:      # handed back to the worker
                job.error = exc
        job.done.set()

    def close(self, *_args) -> None:
        self.closed = True

    # -- the worker half ---------------------------------------------------------------

    def on_ui(self, fn: Callable[[], Any]) -> Any:
        """Run `fn` on the GUI thread and return what it returned."""
        if QThread.currentThread() is self.thread():
            return fn()
        if self.closed:
            raise Retired()
        job = _Job(fn)
        self._post.emit(job)
        while not job.done.wait(0.25):
            if self.closed:
                raise Retired()
        # Taken out of the job, which its traceback holds: a ring of the two
        # would keep the bridge for whichever thread collects it.
        error, job.error = job.error, None
        if error is not None:
            try:
                raise error
            finally:
                del error
        return job.result

    def tell(self, event: Any) -> None:
        """Send `event` to the panel."""
        if self.closed:
            raise Retired()
        self.said.emit(event)

    def start(self, work: Callable[[], Any]) -> threading.Thread:
        global _letting_go
        if _letting_go is None:
            _letting_go = _LetGo()
        letting_go = _letting_go

        def turn() -> None:
            try:
                run()
            finally:
                try:
                    letting_go.over.emit(thread)
                except RuntimeError:
                    pass          # flograph is closing, and Qt has gone

        def run() -> None:
            try:
                result = work()
            except Retired:
                result = None
            except Exception as exc:  # noqa: BLE001 — shown in the chat
                if not self.closed:
                    self.failed.emit(f"{type(exc).__name__}: {exc}")
                return
            if not self.closed:
                self.finished.emit(result)

        thread = threading.Thread(target=turn, name="flo-turn", daemon=True)
        _out[thread] = (self, turn)
        thread.start()
        return thread
