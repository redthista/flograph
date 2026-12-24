"""Executes one node on a pool thread.

The worker never touches Qt widgets or the graph: it receives plain data,
runs the node, and hands results back to the GUI thread through queued
signals. WorkerSignals must be created on the GUI thread (QRunnable itself
can't carry signals).

Several nodes may be in flight at once (see scheduler._dispatch), so anything
process-wide a node touches has to be routed back to the node that touched
it. `print()` is the one that matters: see _StreamRouter.
"""
from __future__ import annotations

import contextlib
import io
import re
import sys
import threading
import time
import weakref
from typing import Any, Callable, Mapping, Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from flograph.core.datatypes import validate_value
from flograph.core.losses import Lost
from flograph.core.ports import PortSpec
from flograph.core.script import NodeScriptError, compile_run
from flograph.sources import Reading

from .context import CancellationToken, NodeCancelled, RunContext, leaving
from .errors import NodeError, build_node_error


class WorkerSignals(QObject):
    finished = Signal(str, object, float)  # node_id, outputs: dict, wall_time
    failed = Signal(str, object)           # node_id, NodeError
    logged = Signal(str, str, str)         # node_id, line, stream
    progressed = Signal(str, float)        # node_id, fraction 0..1


#: What `start_job` holds: a weak reference to the job, its messenger, and the
#: pool. A list per thread that starts jobs, so that each messenger is let go
#: on the thread it was made on: the GUI thread, but for a step that runs a
#: flow itself.
_held = threading.local()


def start_job(pool: QThreadPool, job: QRunnable, signals: QObject) -> None:
    """Give `job` to `pool`, and keep `signals`, its messenger, until the job
    is over. Then let it go on this thread, which must be the one it was made
    on. The job sets its own `signals` to None at the end of its `run`.

    Qt deletes a finished job on the pool thread, and a messenger nobody else
    held went with it there. An engine deleted at that moment tells every
    object that was sending to it, that messenger among them: two threads were
    taking one object apart, and the process ended (flograph issue #168).

    The pool's Python object is kept too: PySide hangs a waiting job on it, and
    when it was collected along with an engine, the job ran emptied.

    What is over is let go when the next job starts, so the messengers of the
    last ones started stay until then.
    """
    _held.messengers = [
        held for held in getattr(_held, "messengers", ())
        if getattr(held[0](), "signals", None) is not None]
    _held.messengers.append((weakref.ref(job), signals, pool))
    pool.start(job)


def see_steps_out() -> None:
    """Tell every step to stop, and wait until they have: for leaving the
    process.

    A step stops at the next thing it says, or at its check_cancelled(). One
    in the middle of a single long call is waited for, as Qt would do itself a
    moment later. By then PySide's clearing up at exit has deleted the
    messenger the step reports through, which now and then ended the process
    with an error (flograph issue #168).
    """
    leaving.set()
    try:
        QThreadPool.globalInstance().waitForDone()
    finally:
        leaving.clear()


class _LineWriter(io.TextIOBase):
    """Buffers writes and hands off complete lines."""

    def __init__(self, emit: Callable[[str], None]) -> None:
        super().__init__()
        self._emit = emit
        self._buffer = ""

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self._buffer += str(text)
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._emit(line)
        return len(text)

    def flush_remainder(self) -> None:
        if self._buffer:
            self._emit(self._buffer)
            self._buffer = ""


class _StreamRouter(io.TextIOBase):
    """One process-wide stdout (or stderr) that hands each thread its own sink.

    `contextlib.redirect_stdout` rebinds `sys.stdout` for the whole process,
    which was exactly right while one node ran at a time and is exactly wrong
    now that several can: two nodes printing at once would each land wherever
    the other most recently pointed the global, so a line would surface under
    a node that never wrote it. Interleaved output is bad; misattributed
    output is worse, because it reads as a bug in the wrong node.

    Routing by thread id fixes it at the only place that knows the answer.
    A thread with no sink registered — the GUI thread, a thread some library
    spawned inside a node — writes to whatever `sys.stdout` was when the
    router was installed, so output nobody claims still goes where it always
    went, pytest's capture included.
    """

    def __init__(self, fallback) -> None:
        super().__init__()
        self._fallback = fallback
        self._sinks: dict[int, Any] = {}

    def register(self, sink) -> None:
        self._sinks[threading.get_ident()] = sink

    def unregister(self) -> None:
        self._sinks.pop(threading.get_ident(), None)

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        sink = self._sinks.get(threading.get_ident(), self._fallback)
        if sink is None:
            return len(text)
        return sink.write(text) or len(text)

    def flush(self) -> None:
        # Only the fallback: a _LineWriter buffers a partial line on purpose
        # and flushes it once, when its node finishes.
        if self._fallback is not None:
            try:
                self._fallback.flush()
            except Exception:
                pass


# Installed on first use and removed when the last node finishes, rather than
# at import: this module is imported to be read as much as to be run — the
# registry loads it, tests import it — and a module that rebinds sys.stdout on
# import would be capturing output from processes that never execute a node.
_stream_lock = threading.Lock()
_routers: Optional[tuple[_StreamRouter, _StreamRouter]] = None
_saved_streams: Optional[tuple[Any, Any]] = None
_router_users = 0


def _acquire_streams(stdout, stderr) -> None:
    """Point this thread's `print()` at `stdout`/`stderr`, installing the
    process-wide routers if this is the first node in flight."""
    global _routers, _saved_streams, _router_users
    with _stream_lock:
        if _routers is None:
            _saved_streams = (sys.stdout, sys.stderr)
            _routers = (_StreamRouter(sys.stdout), _StreamRouter(sys.stderr))
            sys.stdout, sys.stderr = _routers
        _router_users += 1
        out_router, err_router = _routers
    out_router.register(stdout)
    err_router.register(stderr)


def _release_streams() -> None:
    """Give up this thread's sinks, restoring the real streams once no node
    is running."""
    global _routers, _saved_streams, _router_users
    with _stream_lock:
        if _routers is None:
            return
        out_router, err_router = _routers
        out_router.unregister()
        err_router.unregister()
        _router_users -= 1
        if _router_users > 0:
            return
        # Only if nothing has been swapped in over us meanwhile — a debugger
        # or a test's capture is entitled to the global, and stamping our
        # saved value back over theirs would be the same bug one level up.
        if _saved_streams is not None:
            if sys.stdout is out_router:
                sys.stdout = _saved_streams[0]
            if sys.stderr is err_router:
                sys.stderr = _saved_streams[1]
        _routers = None
        _saved_streams = None


_tables_lock = threading.Lock()
_tables_guarded = False


def guard_tables() -> None:
    """Have pandas 2 copy a table on the first write to it, as pandas 3
    always does.

    A step is handed a shallow copy of the table above it, and what keeps
    the two apart is that rule (scheduler._read_only_view). pandas 2 has it
    switched off: `df["price"] *= 0.9` in one step changed the table every
    other branch was reading. Set from in here, not through the environment
    variable pandas also reads, which every program a step starts would
    inherit.
    """
    global _tables_guarded
    if _tables_guarded:
        return
    with _tables_lock:
        if _tables_guarded:
            return
        from importlib.metadata import PackageNotFoundError, version
        try:
            old = int(version("pandas").split(".")[0]) < 3
        except (PackageNotFoundError, ValueError):
            old = False
        if old:
            import pandas as pd
            pd.options.mode.copy_on_write = True
        _tables_guarded = True


_excel_lock = threading.Lock()
_excel_loaded = False
_USES_EXCEL = re.compile(r"openpyxl|ExcelWriter|read_excel|to_excel")


def _load_excel_library(source: str) -> None:
    """Import openpyxl, whole, before a node that uses it starts.

    Its modules import one another, and two nodes that reach it first by
    different names at the same moment can each be handed a half-loaded one:
    "cannot import name ... from partially initialized module". The next run
    then works, which is no help to a scheduled `flograph run`, where every
    run is the first (flograph issue #146). One node loads it here and any
    other waits; after that this is one test of a flag.
    """
    global _excel_loaded
    if _excel_loaded or not _USES_EXCEL.search(source):
        return
    with _excel_lock:
        if _excel_loaded:
            return
        try:
            import openpyxl  # noqa: F401
            import openpyxl.styles  # noqa: F401
            import openpyxl.utils  # noqa: F401
        except ImportError:
            return      # not installed: the node says so better than we can
        _excel_loaded = True


class NodeRunnable(QRunnable):
    def __init__(
        self,
        node_id: str,
        source: str,
        params: dict[str, Any],
        inputs: dict[str, Any],
        output_ports: list[PortSpec],
        token: CancellationToken,
        signals: WorkerSignals,
        variables: Optional[Mapping[str, Any]] = None,
        reading: Optional[Reading] = None,
        lost: Optional[Lost] = None,
    ) -> None:
        super().__init__()
        self.node_id = node_id
        self.source = source
        self.params = params
        self.variables = variables
        self.inputs = inputs
        self.output_ports = output_ports
        self.token = token
        self.signals = signals
        # What this run reads from disk, filled in here and picked up by the
        # engine once `finished` lands: the two never touch it at once.
        self.reading = reading if reading is not None else Reading([])
        # The same for what the step says its result leaves out (ctx.lost).
        self.lost = lost if lost is not None else Lost()

    def run(self) -> None:  # executes on a pool thread
        node_id = self.node_id
        stdout = _LineWriter(lambda line: self._log(node_id, line, "stdout"))
        stderr = _LineWriter(lambda line: self._log(node_id, line, "stderr"))
        _acquire_streams(stdout, stderr)
        try:
            run_fn = compile_run(self.source, node_id)
            ctx = RunContext(
                node_id=node_id,
                params=self.params,
                variables=self.variables,
                token=self.token,
                log=self._log,
                progress=self._progress,
                lost=self.lost,
            )
            guard_tables()
            _load_excel_library(self.source)
            with self.reading:
                started = time.perf_counter()
                result = run_fn(ctx, **self.inputs)
                wall_time = time.perf_counter() - started
                self.reading.finish()
            outputs = self._normalize(result)
            self.signals.finished.emit(node_id, outputs, wall_time)
        except NodeCancelled as exc:
            self.signals.failed.emit(node_id, NodeError(
                node_id=node_id, message="cancelled",
                exc_type="NodeCancelled", formatted_tb="", script_line=None,
            ))
        except NodeScriptError as exc:
            self.signals.failed.emit(node_id, NodeError(
                node_id=node_id, message=str(exc),
                exc_type="NodeScriptError", formatted_tb=str(exc), script_line=None,
            ))
        except BaseException as exc:
            self.signals.failed.emit(node_id, build_node_error(
                node_id, self.source, exc, self.inputs))
        finally:
            # Order matters: the buffered partial lines are flushed while this
            # thread still owns its sinks, or the last line of a node that did
            # not end in a newline would be routed to the fallback instead.
            for stream in (stdout, stderr):
                with contextlib.suppress(NodeCancelled):
                    stream.flush_remainder()
            _release_streams()
            # Given up before the job itself goes, so that this thread is not
            # the last to hold it (see start_job).
            self.signals = None
            # PySide never lets go of a job that is over before `pool.start`
            # has returned, a few in every hundred quick ones. Each kept its
            # input tables for as long as the engine lived.
            self.inputs = self.reading = None

    def _log(self, node_id: str, line: str, stream: str) -> None:
        self._say("logged", node_id, line, stream)

    def _progress(self, node_id: str, fraction: float) -> None:
        self._say("progressed", node_id, fraction)

    def _say(self, signal: str, *what: Any) -> None:
        """Hand on what the step says. While flograph is leaving, stop the
        step here instead: one that never calls check_cancelled() has no other
        place to be stopped at.

        Once the step is over this raises, and must: Watch Folder's warning
        that files will come again takes another way out on hearing it, and a
        thread the step left behind ends by it."""
        signals = self.signals
        if signals is None:
            raise RuntimeError("this step is over, and its log is closed")
        if leaving.is_set():
            raise NodeCancelled()
        getattr(signals, signal).emit(*what)

    def _normalize(self, result: Any) -> dict[str, Any]:
        """Map run()'s return value onto the declared output ports, validating
        types. Raises ValueError (caught above as a node failure)."""
        names = [p.name for p in self.output_ports]
        if not names:
            return {}
        if len(names) == 1 and not (isinstance(result, dict) and set(result) == set(names)):
            outputs = {names[0]: result}
        elif isinstance(result, dict):
            missing = set(names) - set(result)
            extra = set(result) - set(names)
            if missing or extra:
                raise ValueError(
                    f"run() must return a dict keyed by the output ports "
                    f"{names}; missing {sorted(missing)}, unexpected {sorted(extra)}"
                )
            outputs = dict(result)
        else:
            raise ValueError(
                f"run() must return a dict keyed by the output ports {names}, "
                f"got {type(result).__name__}"
            )
        for port in self.output_ports:
            problem = validate_value(outputs[port.name], port.type)
            if problem:
                raise ValueError(f"output {port.name!r}: {problem}")
        return outputs
