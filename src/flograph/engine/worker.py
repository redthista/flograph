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

import ast
import functools
import io
import re
import sys
import threading
import time
import weakref
from collections import deque
from typing import Any, Callable, Mapping, Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from flograph import places
from flograph.core.datatypes import validate_value
from flograph.core.losses import Lost
from flograph.core.ports import PortSpec
from flograph.core.script import NodeScriptError, compile_run, node_filename
from flograph.sources import Reading

from .context import CancellationToken, NodeCancelled, RunContext, leaving
from .errors import NodeError, build_node_error, build_script_error


class WorkerSignals(QObject):
    finished = Signal(str, object, float)  # node_id, outputs: dict, wall_time
    failed = Signal(str, object)           # node_id, NodeError
    logged = Signal(str, object)           # node_id, Said: lines are waiting


class Said:
    """The lines a step has said and nobody has taken yet.

    Each line used to be a signal of its own, and a step that printed 50,000 of
    them held the window for three and a half seconds. The step puts them in
    here, and sends word only when none were waiting: whoever hears it takes
    all there are by then.
    """

    def __init__(self) -> None:
        self._lines: list[tuple[str, str]] = []
        self._lock = threading.Lock()       # a step may have threads of its own

    def add(self, line: str, stream: str) -> bool:
        """Put a line in. True if none was waiting, so word must be sent."""
        with self._lock:
            self._lines.append((line, stream))
            return len(self._lines) == 1

    def take(self) -> list[tuple[str, str]]:
        """Every (line, stream) there is, in the order they were said."""
        with self._lock:
            lines, self._lines = self._lines, []
            return lines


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


class _Stopped(NodeCancelled, RecursionError):
    """A step ended at something it said. Python's `logging` takes any other
    error in a write for a fault of its own, prints it at length and goes on:
    after Stop the Log would end in twenty lines of that."""


class _LineWriter(io.TextIOBase):
    """Buffers writes and hands off complete lines. `written` is called after
    each write, whether it ended a line or not, and may end the step."""

    def __init__(self, emit: Callable[[str], None],
                 written: Callable[[], None] = lambda: None) -> None:
        super().__init__()
        self._emit = emit
        self._written = written
        self._half: list[str] = []      # what there is of a line so far

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        # Nothing is copied twice: a table printed as one text of 20,000 lines
        # was, for each of them, and so was a line that comes dot by dot.
        *lines, rest = str(text).split("\n")
        if lines:
            lines[0] = "".join(self._half) + lines[0]
            self._half.clear()
        if rest:
            self._half.append(rest)
        for line in lines:
            self._emit(line)
        try:
            self._written()
        except NodeCancelled:
            self.flush_remainder()      # the rest of this line won't come
            raise
        return len(text)

    def flush_remainder(self) -> None:
        if self._half:
            self._emit("".join(self._half))
            self._half.clear()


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


@functools.lru_cache(maxsize=8)
def _finally_lines(source: str) -> tuple[range, ...]:
    """The lines of a script that stand in a `finally`."""
    return tuple(range(body[0].lineno, body[-1].end_lineno + 1)
                 for node in ast.walk(ast.parse(source))
                 if (body := getattr(node, "finalbody", None)))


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
        reached: Optional[deque] = None,
        asks: bool = False,
        settle: "Optional[Callable[[Mapping, Mapping], tuple]]" = None,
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
        # The last fraction the step reported and nobody has looked at yet.
        self.reached = reached if reached is not None else deque(maxlen=1)
        self._said = Said()
        # A step of flograph's own, which Stop ends only where it asks.
        self._asks = asks
        # Where the files are that the settings and inputs name: see
        # places.settle, given this step and where its flow stands.
        self._settle = settle
        # What first told the step to stop (`by`), for each thread it talks
        # on. See _end_if_stopped.
        self._told = threading.local()

    def run(self) -> None:  # executes on a pool thread
        node_id = self.node_id
        stdout = _LineWriter(lambda line: self._say(line, "stdout"),
                             self._end_if_stopped)
        stderr = _LineWriter(lambda line: self._say(line, "stderr"),
                             self._end_if_stopped)
        _acquire_streams(stdout, stderr)
        try:
            self._find_files()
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
                try:
                    result = run_fn(ctx, **self.inputs)
                finally:
                    # Half a line comes before the end of the step, or the
                    # Log has it below "run finished".
                    stdout.flush_remainder()
                    stderr.flush_remainder()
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
            self.signals.failed.emit(node_id, build_script_error(
                node_id, self.source, exc))
        except BaseException as exc:
            self.signals.failed.emit(node_id, build_node_error(
                node_id, self.source, exc, self.inputs, self.reading.files))
        finally:
            # Order matters: the buffered partial lines are flushed while this
            # thread still owns its sinks, or the last line of a node that did
            # not end in a newline would be routed to the fallback instead.
            stdout.flush_remainder()
            stderr.flush_remainder()
            _release_streams()
            # Given up before the job itself goes, so that this thread is not
            # the last to hold it (see start_job).
            self.signals = None
            # PySide never lets go of a job that is over before `pool.start`
            # has returned, a few in every hundred quick ones. Each kept its
            # input tables for as long as the engine lived.
            # What told the step to stop holds on to them too.
            self.inputs = self.reading = self._settle = None
            self._told = threading.local()

    def _find_files(self) -> None:
        """Before the step gets its settings, and before what it reads is
        signed. It can take a while on a drive that doesn't answer."""
        if self._settle is None:
            return
        self.params, self.inputs, led = self._settle(self.params, self.inputs)
        self.reading.go_by(led, self.params)
        for found in led.values():
            if found.speaks:
                self._say(places.in_words(found), "stdout")

    def _log(self, _node_id: str, line: str, stream: str) -> None:
        self._say(line, stream)
        self._end_if_stopped()

    def _progress(self, _node_id: str, fraction: float) -> None:
        self._heard_by()
        self.reached.append(fraction)
        self._end_if_stopped()

    def _say(self, line: str, stream: str) -> None:
        signals = self._heard_by()
        # nobody is left to read it once flograph is leaving
        if not leaving.is_set() and self._said.add(line, stream):
            signals.logged.emit(self.node_id, self._said)

    def _heard_by(self) -> WorkerSignals:
        """What to hand on with what the step says.

        Once the step is over this raises, and must: Watch Folder's warning
        that files will come again takes another way out on hearing it, and a
        thread the step left behind ends by it."""
        signals = self.signals
        if signals is None:
            raise RuntimeError("this step is over, and its log is closed")
        return signals

    def _end_if_stopped(self) -> None:
        """End the step here, after what it has just said, if Stop was
        pressed or flograph is leaving. One that never calls check_cancelled()
        has no other place to be ended at.

        flograph's own steps ask where they can be stopped, and Stop leaves
        them to it. One of them may have taken the old files away, say so, and
        only then put the new one there: Dataiku Upload does.

        A step may talk while it clears up: ended there, it would leave its
        half-written file or its lock behind. It always may in a `finally`.
        Elsewhere that goes for the first time it is told only. One that takes
        this for one more failure, says so and tries again is told again, and
        then it is over.

        On leaving, flograph waits for every step. So a step of its own, or
        one in a `finally` that it came to by itself, is ended then as well.
        """
        if not self.token.cancelled:
            return
        if not leaving.is_set() and (self._asks or self._in_a_finally()):
            return
        if self._clearing_up():
            return
        if hasattr(self._told, "by"):
            raise _Stopped()
        self._told.by = _Stopped()
        raise self._told.by

    def _in_a_finally(self) -> bool:
        """Whether this thread is in a `finally` of the step's script. It may
        have got there without being told anything: its work was done, or the
        threads it waited for were ended first."""
        script, lines = node_filename(self.node_id), _finally_lines(self.source)
        frame = sys._getframe(1)
        while frame is not None:
            if frame.f_code.co_filename == script and any(
                    frame.f_lineno in part for part in lines):
                return True
            frame = frame.f_back
        return False

    def _clearing_up(self) -> bool:
        """Whether this thread is at what it does on being told to stop. The
        error in hand may be another, met on the way, such as a file that is
        gone already: then the stop lies behind it."""
        stop, error = None, sys.exc_info()[1]
        while error is not None:
            if isinstance(error, NodeCancelled):
                stop = error
            error = error.__context__
        if stop is not None and not hasattr(self._told, "by"):
            self._told.by = stop        # by its own check_cancelled()
        return stop is not None and stop is self._told.by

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
