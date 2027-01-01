"""Execution scheduling: dirty subgraph -> topo-ordered plan -> concurrent
execution on the shared thread pool, with per-node caching.

ExecutionEngine lives on the GUI thread. Workers hand results back via queued
signals; all graph/cache mutation happens here, never on pool threads.

Several nodes run at once when the graph allows it: a node starts as soon as
every predecessor *in this plan* has finished, up to a worker limit. The plan
is still built in topological order, so what changes is only how many of its
nodes may be in flight together — a wide graph runs its branches side by side
instead of one after another, and a chain still runs in order because each
link waits on the one before it.
"""
from __future__ import annotations

import functools
import operator
import os
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Mapping, NamedTuple, Optional

from PySide6.QtCore import SIGNAL, QObject, QThreadPool, QTimer, Signal

from flograph.core import dates, perf
from flograph.core.bypass import bypass_outputs, passthrough
from flograph.core.control_apply import required_problem
from flograph.core.graph import Graph
from flograph.core.drop_output import readers, settled_on_open
from flograph.core.links import from_problem
from flograph.core.losses import Lost
from flograph.core.node import NodeInstance, NodeStatus
from flograph.core.reportlinks import is_reader, report_problem, saves_anyway
from flograph.core.varlinks import VariableError, uses_env, var_problem
from flograph import places, sources
from flograph.sources import runs_every_time

from . import data_read, pressure, varsubst
from .cache import OutputCache
from .cache_persistence import _made_here, _unmarked, can_be_compared
from .cache_worker import CacheWarmRunnable, CacheWarmSignals
from .check_steps import hands_on
from .context import CancellationToken
from .errors import NodeError
from .missing import MissingFiles
from .runstats import (SAMPLE_MS, NodeRun, ProcessSampler, RunHistory,
                       RunRecord)
from .worker import NodeRunnable, Said, WorkerSignals, start_job


# How long after the last reactive edit its re-run starts. Long enough that a
# burst — typing across a row, dragging a slider — pays for one run instead of
# one per commit, short enough that it still reads as the flow answering.
REACTIVE_DELAY_MS = 300

# Ceiling on the automatic worker count. Cores are not the binding constraint
# on a flow of any size — memory is: every branch in flight holds its own
# intermediates, and eight large frames at once is already a lot to ask of a
# laptop. Someone who knows their machine and their data can raise it in
# Settings; the default is chosen to not surprise anyone.
MAX_AUTO_WORKERS = 8

# How often a run re-reads how full the machine is. Reading it is a /proc
# scrape on Linux and one call on Windows, so this could be far more often;
# once a second is simply as fine-grained as the answer is useful.
PRESSURE_POLL_MS = 1000

# How often the window looks how far the running steps say they are. Told each
# time instead, beside a step that said so in an inner loop it did nothing but
# hear it: the next one was there before the last was drawn, and neither the
# mouse nor Stop got a turn.
PROGRESS_LOOK_MS = 200


def default_workers() -> int:
    """How many nodes run at once when nobody has said."""
    return max(1, min(os.cpu_count() or 1, MAX_AUTO_WORKERS))


# How long pressing Run waits, on the spot, for the look at the source files
# (see _FileCheck). Local files answer in well under this, so a run starts as
# it always did; a network drive that has gone away can take half a minute,
# and that wait must not be the window's. The test suite raises it, so that a
# busy machine cannot turn "at once" into "in a moment".
CHECK_PATIENCE_S = float(os.environ.get("FLOGRAPH_CHECK_PATIENCE", "0.05"))


# How many files that look asks the disk about at a time.
LOOK_AT_ONCE = 8


def _memory_adapt_default() -> bool:
    """Whether new engines throttle themselves under memory pressure.

    Off via FLOGRAPH_MEMORY_ADAPT=0, which the test suite sets: several tests
    prove that nodes *do* run side by side, and a throttle that halves the
    limit because the machine running the tests happens to be busy would fail
    them for a reason that has nothing to do with what they test.
    """
    return os.environ.get("FLOGRAPH_MEMORY_ADAPT", "1") != "0"


def is_exclusive(node: NodeInstance) -> bool:
    """Must this node run on its own, with nothing else in flight?

    For the work that is not safe beside anything else: matplotlib, which is
    not thread-safe from a worker, and any node reaching for a resource that
    only tolerates one user — a file it writes, a device, a library with
    global state. The node's script declares it with NODE["exclusive"], and
    an instance may override that either way for code the user has forked.
    """
    if node.bypassed:
        return False    # nothing of its own runs, so there is nothing to guard
    if node.exclusive_override is not None:
        return node.exclusive_override
    return node.spec.exclusive


@dataclass
class _InFlight:
    """One node currently running, and what its completion will need.

    Per node rather than per engine: with several in flight, the alias map
    and the run record belong to the node they describe, and the one that
    finishes first must not take another's with it.
    """
    node_id: str
    # id(shallow copy handed to this node) -> (src_node, src_port, token),
    # so a pass-through node returning its input is still recognised as
    # serving the upstream value rather than one of its own — and the token
    # (see _input_token) tells it from a node that wrote into that input.
    handed_in: dict[int, tuple[str, str, object]] = field(default_factory=dict)
    run: Optional[NodeRun] = None
    # NodeInstance.changes as it was dispatched. Compared with the node's own
    # when it finishes: a slicer ticked or a slider dragged *while it was
    # running*, here or anywhere above, means the result coming back answers
    # a question nobody is asking any more. See _answered_the_question.
    changes: int = 0
    # The step itself. See _still_there.
    node: Optional[NodeInstance] = None
    # What the run is reading from disk, filled in on the worker thread.
    reading: "Optional[sources.Reading]" = None
    # What the step says its result leaves out. The same: only ours to read
    # once it has finished.
    lost: Lost = field(default_factory=Lost)
    # How far the step last said it was, until it is looked at. Room for one:
    # of what is not shown yet only the newest is worth showing.
    reached: deque = field(default_factory=lambda: deque(maxlen=1))
    # A Table's: the columns that come in by its wire. Kept with the result,
    # for a grid that must show it again with nothing above it to ask
    # (introspect.linked_table_source).
    wired_columns: list = field(default_factory=list)


def _files_written(inflight: _InFlight, outputs: dict) -> list[str]:
    """Where a step that has run says it wrote, as full paths: what it hands
    on as `path`, since only it knows what date stands in the name of a
    report, or else what its settings say. Its own code may have written
    other files as well. Doesn't look at the disk."""
    spec, reading = inflight.node.spec, inflight.reading
    if reading is not None and reading.made:
        return list(dict.fromkeys(reading.made))
    if (not sources.writes_files(spec)
            or spec.type_id == "flograph.io.watch_folder"):     # a list of its own
        return []
    said = ([outputs["path"]] if "path" in outputs
            else reading.written if reading is not None else [])
    return [os.path.abspath(os.path.expanduser(path)) for path in said
            if isinstance(path, str) and path.strip()]


@dataclass
class SourceCheck:
    """What a look at the source files found before a run."""
    #: nodes whose files are not what they read last time
    changed: list[str] = field(default_factory=list)
    #: those of them whose files are the same, at another place: they are run
    #: to hand that on (sources.hands_on_paths)
    elsewhere: list[str] = field(default_factory=list)
    #: those of them whose files are the same, and only the date is not
    dated: list[str] = field(default_factory=list)
    #: those of these that did only part of their work last time
    in_part: list[str] = field(default_factory=list)
    #: those of them where nothing says so: they are run to be sure
    unsure: list[str] = field(default_factory=list)
    #: (node id, path) for a file that is not there; the last result stands
    missing: list[tuple[str, str]] = field(default_factory=list)
    #: (node id, path as the flow has it, where that leads) for a file there
    #: is something to say of: sources.to_say
    found: list[tuple[str, str, places.Found]] = field(default_factory=list)
    #: records for results saved before nodes kept one, to go on with
    adopted: dict[str, dict] = field(default_factory=dict)
    #: and for those whose files are the same, at another place
    moved: dict[str, dict] = field(default_factory=dict)
    #: every node whose files were looked at, whatever came of it
    looked: list[str] = field(default_factory=list)


@dataclass
class NothingToRun:
    """Run was pressed and there was nothing to do. Why, for the status line.

    Silence here was read as "it ran" (flograph issue #144).
    """
    #: nothing the run covers is waiting to be run
    up_to_date: bool = True
    #: what it was aimed at, by name; empty for the whole flow
    aimed: list[str] = field(default_factory=list)
    #: The nodes in it that a run leaves alone, whether or not they have work
    #: to do: whoever is told "up to date" ought to know what was not asked.
    switched_off: int = 0
    waiting_to_be_asked: int = 0
    #: proposed by the Flo Assistant, and neither kept nor discarded yet
    proposed: int = 0
    #: frozen on a result its settings or inputs have moved on from
    frozen_behind: int = 0
    #: nodes with work to do that sat it out for what is above them
    below: int = 0
    #: when the oldest of the sources was read, as a clock time
    last_read: Optional[float] = None
    missing: list[tuple[str, str]] = field(default_factory=list)


class _FileCheck:
    """One look at the files behind some nodes' results, on a thread of its
    own.

    A plain daemon thread rather than a job in the pool: a stat on a drive
    that is not answering cannot be interrupted, and in the pool it would
    hold up closing the app for as long as the drive took. `notify` is only
    called if whoever asked has stopped waiting.
    """

    def __init__(self, request: tuple, ask: list, notify,
                 place: Optional[places.Place] = None) -> None:
        self.request = request
        self._place = place
        #: runs asked for while this look was going on
        self.queued: list[tuple] = []
        self.result = SourceCheck(looked=[node_id for node_id, *_ in ask])
        self.late = False
        self._ask = ask
        self._notify = notify
        self._lock = threading.Lock()
        self._done = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._look, daemon=True,
                         name="flograph-source-check").start()

    def settle(self, patience: float) -> bool:
        """Wait up to `patience`. False means `notify` will be called."""
        if self._done.wait(patience):
            return True
        with self._lock:
            if self._done.is_set():
                return True
            self.late = True
        return False

    def _look(self) -> None:
        memo = sources.Look(self._place)
        self._look_ahead(memo)
        found = self.result
        for node_id, node, record, ran, wired in self._ask:
            try:
                if record is None:
                    state, adopt = sources.from_before(node, ran, memo, wired)
                    missing = (_paths_of(node) if state == sources.MISSING
                               else [])
                    # not a missing one: with nothing written down, it would
                    # never be looked for again
                    if state == sources.SAME:
                        found.adopted[node_id] = adopt
                else:
                    state, missing = sources.compare(record, memo)
                    if state == sources.SAME and (
                            now := sources.moved(record, memo)):
                        if sources.hands_on_paths(node):
                            state = sources.CHANGED
                            found.elsewhere.append(node_id)
                        else:
                            found.moved[node_id] = now
                    # where it leads is only news if that is read
                    found.found.extend(
                        (node_id, named, each) for named, each
                        in sources.to_say(record, memo).items()
                        if state == sources.SAME or not each.how)
                dated = (state == sources.CHANGED and record is not None
                         and node_id not in found.elsewhere
                         and sources.only_the_date(record, memo))
            except Exception:
                # Could not tell. Running it again is the safe answer, and
                # the node itself will say what is wrong with the file.
                state, missing, dated = sources.UNSURE, [], False
            if state in (sources.CHANGED, sources.UNSURE):
                found.changed.append(node_id)
                if dated:
                    found.dated.append(node_id)
                    if sources.in_part(record):
                        found.in_part.append(node_id)
                if state == sources.UNSURE:
                    found.unsure.append(node_id)
            else:
                found.missing.extend((node_id, path) for path in missing)
        with self._lock:
            self._done.set()
            late = self.late
        if late:
            try:
                self._notify(self)
            except RuntimeError:
                pass        # the engine went away while the drive slept


    def _look_ahead(self, memo: dict) -> None:
        """Ask the disk about several files at a time, into `memo`: all that
        `_look` is going to ask.

        A drive that takes a second to answer takes it for each file, and a
        flow can read dozens. Each file once, however many nodes read it.
        """
        def look(read: dict) -> None:
            sources.state(read, memo)
            sources.to_say({"reads": [read]}, memo)

        asks: dict = {}
        for node_id, node, record, ran, wired in self._ask:
            if record is None:
                asks[node_id] = functools.partial(
                    sources.from_before, node, ran, memo, wired)
            for read in sources.outside(record):
                asks.setdefault(
                    (sources.question(read), read.get("as"),
                     repr(read.get("in"))), functools.partial(look, read))
        if len(asks) < 2:
            return
        waiting = deque(asks.values())

        def work() -> None:
            while True:
                try:
                    ask = waiting.popleft()
                except IndexError:
                    return
                try:
                    ask()
                except Exception:
                    pass        # asked again, and dealt with, one at a time

        threads = [threading.Thread(target=work, daemon=True,
                                    name="flograph-source-check")
                   for _ in range(min(LOOK_AT_ONCE, len(asks)) - 1)]
        for thread in threads:
            thread.start()
        work()
        for thread in threads:
            thread.join()


def _paths_of(node) -> list[str]:
    return [read["path"] for read in sources.planned(node, node.params, {})]


# Values a node cannot change in place at all, so there is nothing to guard.
_IMMUTABLE = frozenset({str, bytes, int, float, bool, complex, type(None),
                        frozenset})


def _read_only_view(value, _nested: bool = False):
    """What a node actually receives on an input port.

    Cached outputs are handed downstream by reference, so the node contract
    has always been "treat your inputs as read-only". Nothing enforced it,
    and a node that wrote to its input instead reached back into the entry
    cached against the node *upstream* — silently rewriting a value other
    branches had already been served, or were about to be. A step that adds
    an item to a list has to show up after that step, not before it and not
    in the branch beside it, and that has to hold for whatever a node passes
    along, not only for frames.

    What each kind of value gets, and what it costs:

    - pandas: a copy-on-write shallow copy. It shares every block with the
      original (fifty of them over a 16 MB frame cost 0.09 MB), and the first
      write through it copies only the block being touched. Free, and silent
      — writing to a frame input just works. pandas 2 has to be told to
      (worker.guard_tables).
    - list, dict, set, bytearray: the container itself is rebuilt, so append,
      pop, sort, `d[k] = v` and friends land on the node's own copy. The
      items inside are the same objects, not copies; rebuilding those too
      would mean allocating a dict per row of a 100k-row record list on every
      hop, which is real memory spent behind the user's back for a much rarer
      mistake. Reaching *through* an input to write — `rows[0]["x"] = 1` —
      is therefore still read-only by contract.
    - a pandas value held directly in one of those containers is guarded, so
      a list of frames is protected item by item; that one is free.
    - numpy: a read-only view. numpy has no copy-on-write, so the choice is
      between duplicating an array that may be gigabytes or refusing the
      write, and refusing is the only one that is both correct and free. The
      node raises where the mistake is instead of corrupting a branch it
      cannot see; `arr = arr.copy()` is the fix, and errors.py says so.
    - anything else — a matplotlib figure, a connection, a custom object — is
      passed through untouched. There is no general way to copy those cheaply
      or safely, so the contract remains the only guard.

    Cost per hop, measured: 0.08 ms for a 16 MB frame, 0.04 ms for a 16 MB
    array, 13 ms for a 200k-row list of dicts — that last one being the worst
    realistic case, and nearly all of it the per-item type test below.
    """
    # Dispatch on the exact type, cheapest first: every item of a container
    # comes back through here, so a 200k-row record list pays this test 200k
    # times and anything clever costs more than the guard is worth.
    #
    # Exact types only. A defaultdict rebuilt as a dict would lose its
    # factory and a Counter its methods, and reconstructing an arbitrary
    # subclass from its contents is not something that can be got right in
    # general — better an unguarded value than a changed one.
    cls = type(value)
    if cls in _IMMUTABLE:
        return value
    if cls is list:
        return value if _nested else [_read_only_view(i, True) for i in value]
    if cls is dict:
        return value if _nested else {k: _read_only_view(v, True)
                                      for k, v in value.items()}
    if cls is set:
        return value if _nested else set(value)
    if cls is bytearray:
        return value if _nested else bytearray(value)
    if cls is tuple:
        # Immutable in shape, so it only needs rebuilding if guarding an item
        # actually produced something different; keeping the original object
        # otherwise leaves pass-through aliasing alone.
        if _nested:
            return value
        items = tuple(_read_only_view(item, True) for item in value)
        return items if any(new is not old
                            for new, old in zip(items, value)) else value

    copy = getattr(value, "copy", None)
    if copy is not None and any(c.__module__.startswith("pandas.")
                                for c in cls.__mro__):
        try:
            return copy(deep=False)
        except (TypeError, ValueError):
            return value

    # numpy is read out of sys.modules rather than imported: holding an
    # ndarray means numpy is already loaded, so a miss here is a definitive
    # "not an array" and costs nothing on flows that never touch one.
    np = sys.modules.get("numpy")
    if np is not None and isinstance(value, np.ndarray):
        try:
            view = value.view()
            view.flags.writeable = False
            return view
        except (ValueError, AttributeError, TypeError):
            return value
    return value


class NoValue(Exception):
    """A node is down as having a result, and there is none to be had."""


class Prepared(NamedTuple):
    """What a node is given to run on: see `prepare`."""
    #: its settings, every `${name}` filled in
    params: dict
    #: what those names stood for, for the ones in its code
    variables: dict
    #: {port: a guarded view of what is wired to it, or None}
    inputs: dict
    #: {port: (the node it came from, its port there, the value itself)}
    sources: dict


def prepare(graph: Graph, node_id: str, cache: OutputCache) -> Prepared:
    """Get a node's settings and inputs together, from the results in `cache`.

    The one place that is done, for a run and for a check of what an update
    changed (engine.check): prepared in two ways, a step could come out
    different for no other reason. `cache` needs nothing but `outputs_for`.

    The `${name}` substitution happens here because this is the one place a
    node's params are handed to a worker: below this line nothing knows a
    variable was ever involved, which is what keeps the node contract
    unchanged. Raises VariableError for a name that cannot be filled in, and
    NoValue when what is above can no longer be read: run on nothing, a total
    would leave it out and show green.
    """
    node = graph.nodes[node_id]
    params, variables = varsubst.resolve(graph, node_id, cache)
    inputs: dict = {}
    came_from: dict = {}
    for port in node.spec.inputs:
        conn = graph.input_connection(node_id, port.name)
        if conn is None:
            inputs[port.name] = None
            continue
        held = cache.outputs_for(conn.src_node)
        if conn.src_port not in held:
            raise NoValue(conn.src_node)
        value = held[conn.src_port]
        inputs[port.name] = _read_only_view(value)
        came_from[port.name] = (conn.src_node, conn.src_port, value)
    return Prepared(params, variables, inputs, came_from)


def _frame_token(value) -> tuple:
    """The identity of a pandas value's storage and labels, as handed in.

    Under copy-on-write any write through the shallow copy — a new column, a
    changed cell, an in-place sort, rename, drop or reset_index — replaces
    the manager or one of its blocks or axes; a new index or column name or
    an `attrs` entry changes the labels. Reading changes none of them, so
    comparing afterwards says whether the node wrote into it, in a fraction
    of a millisecond whatever the frame's size.
    """
    mgr = value._mgr
    return (mgr, tuple(mgr.blocks), tuple(mgr.axes),
            tuple(getattr(axis, "name", None) for axis in mgr.axes),
            getattr(value, "name", None), dict(value.attrs))


def _same_frame(value, token: tuple) -> bool:
    now = _frame_token(value)
    return (now[0] is token[0]
            and len(now[1]) == len(token[1])
            and all(map(operator.is_, now[1], token[1]))
            and len(now[2]) == len(token[2])
            and all(map(operator.is_, now[2], token[2]))
            and now[3:] == token[3:])


def _input_token(guarded, original):
    """What `_untouched` needs, recorded as `guarded` is handed to a node.

    A pass-through is recognised by identity — the node gave back the very
    copy it was handed — and identity alone cannot tell a Reroute from a
    script that did `df["year"] = ...` and returned `df`. Taken for an
    alias, that script's result was never saved: a reopen rebuilt it from
    the node upstream, without the column (issue 8). None when nothing can
    be recorded, which `_untouched` reads as "written".
    """
    try:
        if type(guarded) is dict:
            # a frame inside is a copy of its own, so each one is recorded
            return ("dict", original, {key: (item, _frame_token(item))
                                       for key, item in guarded.items()
                                       if item is not original.get(key)})
        if type(guarded) in (list, set, bytearray):
            return ("items", original)
        np = sys.modules.get("numpy")
        if np is not None and isinstance(guarded, np.ndarray):
            return ("array",)
        return ("pandas", _frame_token(guarded))
    except Exception:
        return None


def _untouched(value, token) -> bool:
    """Did the node hand back its guarded input exactly as it received it?

    False whenever it cannot tell: a pass-through that goes unrecognised
    costs a second copy in the cache file, and one recognised wrongly brings
    back the wrong value.
    """
    if token is None:
        return False
    try:
        kind = token[0]
        if kind == "pandas":
            return _same_frame(value, token[1])
        if kind == "array":
            # handed over read-only; written only if it was made writable
            return not value.flags.writeable
        original = token[1]
        if kind == "dict":
            if type(value) is not dict or value.keys() != original.keys():
                return False
            guarded = token[2]
            for key, item in value.items():
                if key in guarded:
                    handed, frame = guarded[key]
                    if item is not handed or not _same_frame(item, frame):
                        return False
                elif item is not original[key]:
                    return False
            return True
        if type(value) is list:
            return (len(value) == len(original)
                    and all(map(operator.is_, value, original)))
        return value == original
    except Exception:
        return False


def _aimed_at(targets: Iterable[str],
              asked: "Optional[Iterable[str]]") -> set:
    """Which of a run's targets the user actually pointed at.

    Every run carries a list of targets, but they are arrived at two
    different ways and a manual node has to tell them apart. Run All hands
    over the whole graph because that is what "all" is, not because anyone
    named those nodes; Run To This Node, Run Selected and an Action Button's
    named list are somebody aiming.

    `asked=None` — the default, and every caller that existed before manual
    nodes did — means the targets *are* the aim, which is true of all of
    them. Run All and the reactive re-run pass an explicit empty set to say
    otherwise.
    """
    return set(targets) if asked is None else set(asked)


class RunFlags:
    """A node's `active` and `manual` once the frames holding it have had
    their say.

    A frame carries the same two flags on behalf of its contents, and they
    are state on the frame rather than a bulk edit of the nodes inside it —
    so the answer for a given node has to be worked out at the moment a run
    is built, not written down when the frame was set. That way a node
    dragged into a held frame is held, and one dragged out is not, with
    nothing to keep in step.

    `frame_members` is `{frame_id: node_ids}`, supplied by whoever knows
    which nodes a frame holds. That is the canvas, not the graph: frames do
    not own their contents, they sit behind them, and the containment rule
    has to cope with folded frames whose members are nowhere near the
    rectangle (see MainWindow._nodes_of). Left out — the default, and every
    caller that has no frames in play — nothing is held and each node
    answers for itself.
    """

    def __init__(self, graph: Graph, frame_members=None) -> None:
        self._graph = graph
        off: set = set()
        held: set = set()
        for frame_id, node_ids in (frame_members or {}).items():
            frame = graph.frames.get(frame_id)
            if frame is None:
                continue
            if not frame.active:
                off |= set(node_ids)
            if frame.manual:
                held |= set(node_ids)
        self.off = off
        self.held = held

    def active(self, node_id: str) -> bool:
        """A node proposed by the Flo Assistant and not yet kept counts as
        off, like a deactivated one: neither it nor what it feeds runs."""
        node = self._graph.nodes.get(node_id)
        return (bool(node and node.active) and node_id not in self.off
                and node_id not in getattr(self._graph, "proposed_new", ()))

    def manual(self, node_id: str) -> bool:
        """A frozen node without a result runs once, to get one. Not where it
        had one that was refused: then it waits to be asked as well."""
        node = self._graph.nodes.get(node_id)
        return (bool(node and (node.manual or node.frozen and node.refused))
                or node_id in self.held)


# Builtins that give the same answer whenever they are asked, so running one
# only because its result could not be saved is no reason to run what is below
# it. LLM Config above all: with its key in the .env file it is never saved, so
# it runs on the first Run after every open, and what hangs below it is paid
# for by the call. See ExecutionEngine._out_of_step.
_SAME_EVERY_TIME = ("flograph.ai.llm_config", "flograph.input.",
                    "flograph.io.table", "flograph.transform.",
                    "flograph.util.", "flograph.viz.")


def _same_every_time(node: NodeInstance) -> bool:
    """See `_SAME_EVERY_TIME`. Not once its code has been edited, which can
    ask anything of anybody, nor when an `${env:...}` is part of its answer.
    One in a password box is a way in, and not what is found there."""
    return (node.type_id.startswith(_SAME_EVERY_TIME)
            and not node.code_override
            and not uses_env(node, passwords=False))


def _closure(graph: Graph, targets: Iterable[str]) -> set:
    """The targets and everything above them."""
    seen = {t for t in targets if t in graph.nodes}
    stack = list(seen)
    while stack:
        for above in graph.predecessors(stack.pop()):
            if above not in seen:
                seen.add(above)
                stack.append(above)
    return seen


def touch_always_run(graph: Graph, targets: Iterable[str],
                     cache: "Optional[OutputCache]" = None,
                     asked: "Optional[Iterable[str]]" = None,
                     flags: "Optional[RunFlags]" = None,
                     but: "Iterable[str]" = (),
                     mark: "Optional[Callable[[str], None]]" = None
                     ) -> list[str]:
    """Dirty each node this run would reach that is to run every time (see
    `runs_every_time`), so it and everything below it run again. Returns the
    ids it dirtied. `but` names nodes to leave: the ones that have had their
    turn already in a run that is being added to. `mark` is what to dirty one
    with, `graph.mark_dirty` unless the caller has its own.

    Such a node reads something outside the flow -- a folder on disk -- so
    nothing in the graph can say it changed, and a clean one would otherwise
    hand back the cached list from its last run forever. It is dirtied the
    way an edit dirties a node, before the plan is built, because build_plan
    is a pure question about the graph and the readers below it have to be
    dirty too. The nodes a run leaves out stay left out: a deactivated or
    bypassed one, a manual one nobody aimed at, and a frozen one with a value
    to serve -- a pin that a run could knock loose would not be a pin.
    """
    flags = flags if flags is not None else RunFlags(graph)
    aimed = _aimed_at(targets, asked)
    wanted = graph.with_upstream(targets)
    touched = []
    for node_id in graph.topo_order():
        node = graph.nodes[node_id]
        if (node_id not in wanted or node.dirty or node_id in but
                or not runs_every_time(node)):
            continue
        if not flags.active(node_id) or node.bypassed:
            continue
        if flags.manual(node_id) and node_id not in aimed:
            continue
        if node.frozen and cache is not None and cache.has(node_id):
            continue
        (mark or graph.mark_dirty)(node_id)
        touched.append(node_id)
    return touched


def taken_along(graph: Graph, node_id: str, cache: "Optional[OutputCache]",
                aimed: set, flags: RunFlags) -> set:
    """A node waiting to be asked that has nothing to serve, and what can't
    run without it.

    That is everything below it, up to any node that answers with a result
    it already has: up to date, frozen, or waiting to be asked itself. A held
    frame is where that shows. Its first step reads a password, so its result
    is never saved, while its last step's is, and that last one is all the
    rest of the flow needs.
    """
    taken = {node_id}
    stack = [node_id]
    while stack:
        for below in graph.successors(stack.pop()):
            if below in taken:
                continue
            node = graph.nodes[below]
            if (cache is not None and cache.has(below)
                    and flags.active(below)
                    and (not node.dirty or not node.bypassed
                         and (node.frozen or (flags.manual(below)
                                              and below not in aimed)))):
                continue
            taken.add(below)
            stack.append(below)
    return taken


def build_plan(graph: Graph, targets: Iterable[str],
               cache: "Optional[OutputCache]" = None,
               asked: "Optional[Iterable[str]]" = None,
               flags: "Optional[RunFlags]" = None) -> list[str]:
    """The nodes that must execute to satisfy `targets`: every *dirty* node
    among the targets and their ancestors, in topological order. Clean nodes
    are skipped — their outputs come from the cache.

    `cache` is consulted only to tell a frozen or manual node that has
    something to serve from one that does not; None means "nothing is
    cached". `asked` is the subset of targets the user aimed at, and only
    manual nodes read it — see `_aimed_at`. `flags` resolves each node's
    `active` and `manual` against the frames holding it — see `RunFlags`.
    """
    flags = flags if flags is not None else RunFlags(graph)
    aimed = _aimed_at(targets, asked)
    wanted = graph.with_upstream(targets)
    # A deactivated node never runs, and nor does anything that would have
    # consumed its output. Dropping the descendants here rather than letting
    # them start and fail matters: they would each report a missing upstream
    # value, which reads as a broken graph instead of the deliberate choice
    # it is. A node deactivated *downstream* of the targets is not in
    # `wanted` to begin with, so this only ever removes.
    for node_id, node in graph.nodes.items():
        if not flags.active(node_id):
            wanted -= {node_id} | graph.downstream(node_id)
        elif node.bypassed:
            # Stays in the plan like any other node: passing its inputs on is
            # its run, and it is cheap. Neither a pin nor a hold applies to a
            # node whose script is not being run in the first place.
            pass
        elif flags.manual(node_id) and node_id not in aimed:
            # Nobody asked for this one, so it does not fire. What happens
            # below it depends on whether it has anything to give: with a
            # cached value it behaves exactly like a frozen node, and the
            # branch runs off the last result it produced. With nothing
            # cached it behaves like a deactivated one, because there is
            # nothing for the branch to run on and a row of nodes each
            # reporting a missing input reads as a broken graph rather than
            # the deliberate choice it is.
            if cache is not None and cache.has(node_id):
                wanted.discard(node_id)
            else:
                wanted -= taken_along(graph, node_id, cache, aimed, flags)
        elif node.frozen and cache is not None and cache.has(node_id):
            # The opposite of deactivating: the node itself is skipped but
            # everything below it stays, running off the value it is
            # pinning. Dirtiness does not get a say — a pin that a stray
            # edit could knock loose would not be worth setting.
            #
            # A frozen node with nothing cached is left in on purpose. You
            # cannot pause something that has not produced anything yet, so
            # it runs once to fill the pin and is skipped from then on.
            wanted.discard(node_id)
    order = graph.topo_order()
    plan = [nid for nid in order if nid in wanted and graph.nodes[nid].dirty]
    if cache is None:
        return plan
    return _with_released(graph, order, plan, wanted, aimed, cache)


def _with_released(graph: Graph, order: list[str], plan: list[str],
                   wanted: set, aimed: set, cache) -> list[str]:
    """Add back the clean nodes whose value Drop Output dropped, where this
    run needs it.

    Clean, because nothing about them changed — which is why Run All walks
    past them and nothing below them re-runs for their sake. But a node in
    the plan that reads one needs the value, so it runs again first; and so
    does one somebody aimed at directly, since looking at its output is the
    usual reason to. Walked bottom-up so a chain of them comes back whole.
    """
    needed = set(plan)
    added = False
    for nid in reversed(order):
        if nid in needed or nid not in wanted:
            continue
        node = graph.nodes[nid]
        if not node.released or cache.has(nid):
            continue
        if nid in aimed or readers(graph, nid) & needed:
            needed.add(nid)
            added = True
    if not added:
        return plan
    return [nid for nid in order if nid in needed]


def _held_back(graph: Graph, cache: "Optional[OutputCache]", aimed: set,
               flags: RunFlags) -> tuple[set, set]:
    """`(blocked, held)`: the nodes a run leaves out because one is switched
    off, and because one is waiting to be asked. Each with what goes with it.
    """
    blocked: set = set()
    held: set = set()
    for node_id, node in graph.nodes.items():
        if not flags.active(node_id):
            blocked |= {node_id} | graph.downstream(node_id)
        elif node.bypassed:
            pass        # see build_plan: a bypassed node is never held
        elif flags.manual(node_id) and node_id not in aimed:
            # The same split build_plan makes: a manual node with nothing to
            # serve takes its branch with it, and those descendants were
            # left out on its authority, not their own.
            if cache is not None and cache.has(node_id):
                held.add(node_id)
            else:
                held |= taken_along(graph, node_id, cache, aimed, flags)
    return blocked, held


def skipped_summary(graph: Graph, targets: Iterable[str],
                    cache: "Optional[OutputCache]",
                    plan: Iterable[str],
                    asked: "Optional[Iterable[str]]" = None,
                    flags: "Optional[RunFlags]" = None) -> tuple:
    """`(clean, frozen, inactive, manual)` — why the nodes this run left out
    were left out.

    Walks the same closure build_plan does rather than having build_plan
    hand the numbers back: the plan is what the engine needs and this is
    what the stats panel needs, and keeping them apart leaves build_plan a
    function that returns one thing.
    """
    flags = flags if flags is not None else RunFlags(graph)
    aimed = _aimed_at(targets, asked)
    considered = _closure(graph, targets)
    blocked, held = _held_back(graph, cache, aimed, flags)
    running = set(plan)
    clean = frozen = inactive = manual = 0
    for node_id in considered - running:
        node = graph.nodes.get(node_id)
        if node is None:
            continue
        if node_id in blocked:
            inactive += 1
        elif node_id in held:
            manual += 1
        elif node.frozen and cache is not None and cache.has(node_id):
            frozen += 1
        else:
            clean += 1
    return clean, frozen, inactive, manual


class ExecutionEngine(QObject):
    run_started = Signal()
    run_finished = Signal(bool)            # ok: no node failed
    # node_id, [(line, stream), ...]: what a step said since the last time, all
    # in one go. For a window, which can't take 50,000 signals one by one.
    node_lines = Signal(str, object)
    # The same line by line, for `flograph run`: node_id, line, stream
    node_log = Signal(str, str, str)
    # a dropping node's value was dropped (Drop Output on): what showed it
    # — the inspector, an output window — has nothing to show any more
    output_released = Signal(str)
    node_failed = Signal(str, object)      # node_id, NodeError
    node_succeeded = Signal(str)           # node_id
    # node_id, 1-based position in the plan, plan size. The size is the plan
    # as built: _prune_downstream can shorten it mid-run, so a run may stop
    # short of its own total. An upper bound is still worth showing — the
    # alternative is a counter that walks backwards.
    node_started = Signal(str, int, int)
    node_progress = Signal(str, float)     # node_id, fraction 0..1
    run_recorded = Signal(object)          # RunRecord — a finished run's cost
    # NodeRun — one step's turn is over, however it went. After node_succeeded
    # and before node_failed, with how long it took and what it wrote.
    node_closed = Signal(object)
    # The set of nodes with a reactive re-run queued has changed. Views paint
    # from it (see request_run / is_requested), so it has to say when it moves.
    request_changed = Signal()
    # A cached result could not be read back off disk. The node has been
    # dropped and marked dirty, so it will recompute — but silently losing a
    # cached value and silently recomputing it look identical from the
    # outside, and only one of them is what happened.
    cache_load_failed = Signal(str)        # node_id
    # A manual run landing while another is in flight does not wait for it:
    # its nodes join the plan and run alongside, sharing the pool. Carries
    # the node ids that joined, for a status line worth reading.
    run_joined = Signal(list)
    # Nodes Stop walked away from are still running on their thread; this
    # fires when that set grows or shrinks (see `abandoned_nodes`).
    abandoned_changed = Signal()
    # Run looked at the source files first and something is worth saying:
    # some have changed, or some are missing. A SourceCheck. Comes before
    # run_started, or before nothing_to_run.
    sources_checked = Signal(object)
    # A step has run, and some of its files are not where the flow names them,
    # or another could be meant: node id, {path as the flow has it: where that
    # leads}, a places.Found. What the look above saw of it is in its check.
    files_found = Signal(str, object)
    # That look is taking long enough to notice (True), and is over (False):
    # by then the run it was for is `active`, or there is none.
    sources_checking = Signal(bool)
    # Run was pressed and nothing needed to run. A NothingToRun. Instead of
    # run_started and run_finished, and never for a reactive re-run.
    nothing_to_run = Signal(object)
    # From the checking thread, only when nobody is still waiting for it.
    _files_looked_at = Signal(object)
    # From the confirming thread: there is something to say. See _confirm.
    _confirm_failed = Signal()
    # From whichever thread asked the cache for it: see _on_could_not_load.
    _could_not_load = Signal(str)

    def __init__(self, graph: Graph, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.graph = graph
        self.cache = OutputCache()
        # the process-wide pool, never a per-engine child: destroying a pool
        # races with its expiring workers (QThread destroyed while running,
        # fatal) whenever an engine is dropped with its window. How many nodes
        # run at once is decided by _dispatch, not by the pool's thread count
        # — the pool is only asked to be big enough not to be the limit.
        self.pool = QThreadPool.globalInstance()
        # 0 = automatic (default_workers()). The main window drives this from
        # Settings > General.
        self.max_workers = 0

        # How full the machine is, and what reads it. The probe is swappable
        # so the throttle can be tested at any pressure without a machine
        # actually being under any; `memory_adapt` is the off switch the test
        # suite uses, so a loaded CI box cannot make a concurrency test flaky
        # by throttling it halfway through.
        self.memory_probe = pressure.read_memory
        self.memory_adapt = _memory_adapt_default()
        self._pressure_level = pressure.CALM
        # Its own timer: runstats' sampler is behind a Settings toggle and
        # gives up permanently if the platform will not report memory.
        self._pressure_timer = QTimer(self)
        self._pressure_timer.setInterval(PRESSURE_POLL_MS)
        self._pressure_timer.timeout.connect(self._poll_pressure)
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(PROGRESS_LOOK_MS)
        self._progress_timer.timeout.connect(self._look_at_progress)

        # Nodes from the plan that have not started yet, and the subset of
        # those whose predecessors have all finished. Kahn's algorithm over
        # the plan, kept incrementally: _remaining_preds counts each pending
        # node's predecessors *within the plan*, and a node moves to _ready
        # when that reaches zero. Scanning the pending list for a runnable
        # node on every completion would be quadratic on a large flow, which
        # is the same reason Graph.topo_order keeps an insertion rank.
        self._pending: set[str] = set()
        self._pending_readers: set[str] = set()
        self._ready: deque = deque()
        self._remaining_preds: dict[str, int] = {}
        # node_id -> _InFlight, for every node currently running.
        self._running: dict[str, _InFlight] = {}
        # Nodes that finished this run holding an answer to a question
        # that has since changed — see _answered_the_question. Lives
        # for the run only; cleared in _finish.
        self._stale: set[str] = set()
        # Those of them that answer the question as it stands, only with
        # older data. See _work_from_what_is_there.
        self._older: set[str] = set()
        # node_id -> what to call once everything below it has finished too
        # (sources.when_finished). Asked at the end of every run until it
        # has, or until the node is to run again. See _confirm.
        self._unconfirmed: dict[str, list] = {}
        # (node_id, what went wrong) for the ones that could not be told
        self._confirm_words: deque[tuple[str, str]] = deque()
        # Two for `rows_run`, which runs a flow for one row of a table after
        # another. While there are more to come, nothing is confirmed. And a
        # step that is about to start, with its settings filled in, is asked
        # about here: what comes back is why it must not, or "".
        self.more_to_come = False
        self.objection: "Optional[Callable[[NodeInstance, dict], str]]" = None
        # The run flags of the plan in flight, and whether a frame has been
        # changed since they were taken. See _can_be_read and _stood_aside.
        self._flags_now: Optional[RunFlags] = None
        self._flags_moved = False
        # Every node the run in flight has started. See _touch.
        self._started: set[str] = set()
        #: and the ones asked for by name that have run, and are up to date
        self._answered: set[str] = set()
        #: asked again for a node that failed last time: _comes_to_nothing
        self._on_trial: set[str] = set()
        # The look at the source files a run is waiting on, if one is taking
        # its time. See _FileCheck.
        self._checking: Optional[_FileCheck] = None
        #: what such looks did not find, and what was made from it
        self.missing_files = MissingFiles(self)
        # True while a run marks nodes out of date itself. See _refreshing.
        self._keep_results = False
        # Drop Output on: node_id -> the readers still to finish this run.
        # The value is dropped when the set empties (see _hold / _consumed),
        # and anything left over when the run ends is dropped then.
        self._holding: dict[str, set[str]] = {}
        # The nodes this run was aimed at by name (Run To, Run Selected).
        # One of them with Drop Output on keeps its value after all: being
        # looked at is why it was run. See _hold.
        self._run_aimed: set[str] = set()
        # An exclusive node has the process to itself, so nothing new starts
        # while one is running.
        self._exclusive_running = False
        # Nodes Stop walked away from: still running on a pool thread, no
        # longer part of any run. A node here is not started again until
        # its old thread returns, and each one counts against the worker
        # limit, because it is still using a worker. See cancel().
        self._abandoned: set[str] = set()
        # Size of the plan as built and how many nodes have been started from
        # it, for "node 3 of 12".
        self._plan_total = 0
        self._plan_done = 0
        self._token: Optional[CancellationToken] = None
        self._had_failure = False
        self._active = False
        # A run's spilled inputs are read back off disk before anything
        # starts; while any warm is outstanding the plan is held. Counted
        # per generation because a run that gets joined mid-warm starts a
        # second warm for the additions, and the first one finishing must
        # not dispatch the plan while the second is still out.
        self._warm_remaining: dict[int, int] = {}
        # generation -> {node_id: the CacheEntry it is being read for}
        self._warm_for: dict[int, dict] = {}
        # Bumped per warm so a warm still in flight from a cancelled one
        # cannot decrement the new one's counter and dispatch it early.
        self._warm_generation = 0
        self._warm_signals: list = []
        # {blob owner -> alias node ids waiting on it}. A display warm
        # (`warm_entries`) reads a spilled *alias* through its chain root,
        # but the warm only marks the root resident — the alias entry stays
        # spilled and any card reading it (its own, or a Slicer downstream)
        # is stuck on a placeholder with a green LED. Recorded here so
        # `_on_entry_warmed` unwinds the chain once the root lands, exactly
        # as `materialize` does on the run path.
        self._warm_aliases: dict[str, set[str]] = {}

        # Where the frames' run flags get their membership from: a callable
        # returning {frame_id: node_ids} for the frames carrying one. The
        # canvas sets it, because containment is its rule and not the
        # graph's. Asked once per run — every entry point goes through
        # run_targets — so no view has to keep the engine informed as things
        # are dragged about, and a stale answer is impossible by
        # construction. None, in a headless run or a test, means no frame
        # holds anything.
        self.frame_membership = None
        # What runs cost, kept for the session (see engine.runstats).
        self.history = RunHistory()
        # Polling process memory is cheap but not free and not everyone wants
        # it; the main window drives this from Settings > Statistics.
        self.sampling_enabled = True
        self._sampler = ProcessSampler()
        self._record: Optional[RunRecord] = None
        self._run_started = 0.0
        # Polls process memory while a node holds the floor. Lives on the
        # GUI thread, which is idle during a run — the work is on the pool —
        # so it actually gets to fire.
        self._sample_timer = QTimer(self)
        self._sample_timer.setInterval(SAMPLE_MS)
        self._sample_timer.timeout.connect(self._sample)

        # Reactive re-runs (a typed cell, a dragged slider, a slicer tick)
        # collect here rather than each calling run_targets. Insertion-ordered
        # so a plan built from them is reproducible. See request_run.
        self._requested: dict[str, None] = {}
        # Those of them that somebody had asked for by name: a node waiting
        # to be asked has been. See _go_again.
        self._requested_aimed: set[str] = set()
        self._request_timer = QTimer(self)
        self._request_timer.setSingleShot(True)
        self._request_timer.setInterval(REACTIVE_DELAY_MS)
        self._request_timer.timeout.connect(self._fire_request)

        #: What was up to date until the flow's date order changed, with its
        #: NodeInstance.changes as that marked it: any more, and something
        #: else has reached it since. See _as_before_the_change.
        self._for_order: dict[str, int] = {}

        #: Keeps the results an edit replaces, until it is taken back: an
        #: `aside.Aside`, which puts itself here. None in the editing window.
        self.aside = None

        #: Steps that somebody asks for something new, whatever is stored
        #: (sources.asked_anew). ui.app_refresh sets it for a Refresh.
        self.anew: set[str] = set()
        #: Steps that have run in the Refresh that is going, which is several
        #: runs here: what runs every time does so once in it. Set there too.
        self.had_a_turn: set[str] = set()
        #: Those of them that no later part of it runs again, whatever has
        #: changed, nor what comes after them: they failed, or they write or
        #: send. And the steps that are still to come in a later part.
        self.not_again: set[str] = set()
        self.to_come: set[str] = set()
        #: What the steps read last time that have no result here. `flograph
        #: run` works out anew what the file has one for.
        self.read_before: Mapping[str, dict] = {}

        graph.events.dirty_changed.connect(self._on_dirty_changed)
        graph.events.dirtied_again.connect(self._on_dirtied_again)
        graph.events.frozen_changed.connect(self._on_frozen_changed)
        graph.events.drop_output_changed.connect(self._on_drop_output_changed)
        graph.events.node_removed.connect(self._on_node_removed)
        graph.events.disconnected.connect(self._on_disconnected)
        graph.events.frame_changed.connect(self._on_frame_changed)
        graph.events.date_order_changed.connect(self._on_date_order_changed)
        self.cache.could_not_load.connect(self._could_not_load.emit)
        self._could_not_load.connect(self._on_could_not_load)
        self._files_looked_at.connect(self._on_files_looked_at)
        self._confirm_failed.connect(self._on_confirm_failed)

    # ------------------------------------------------------------ public API

    @property
    def active(self) -> bool:
        return self._active or self._checking is not None

    @property
    def running(self) -> bool:
        """Whether nodes are being run, and not only their files looked at."""
        return self._active

    @property
    def checking(self) -> bool:
        """Whether a run is waiting to hear about its source files."""
        return self._checking is not None

    @property
    def _warming(self) -> bool:
        """True while any run's spilled inputs are still being read back."""
        return bool(self._warm_remaining)

    def run_all(self) -> None:
        # Every node is a target and none of them was asked for by name,
        # which is the whole difference between this and Run Selected over a
        # selection that happens to be everything. Manual nodes read it.
        self.run_targets(list(self.graph.nodes), asked=())

    def run_to(self, node_id: str) -> None:
        self.run_targets([node_id])

    def run_flags(self) -> RunFlags:
        """This moment's answer to "which nodes are held back, and by what".

        Rebuilt per run rather than cached: the frames' flags are fixed but
        what each frame holds is not, and a node dragged in between two runs
        has to be held by the second one.
        """
        members = self.frame_membership() if self.frame_membership else None
        return RunFlags(self.graph, members)

    def run_targets(self, targets: list[str],
                    asked: "Optional[Iterable[str]]" = None, *,
                    reactive: bool = False) -> None:
        """Bring these nodes up to date.

        A run somebody pressed first looks at the files behind the results it
        would otherwise reuse, since nothing in the graph can say that a file
        was replaced (see `flograph.sources`). `reactive` is a control moved
        or a cell typed: that answers from what the last Run read, so a
        slider neither waits for a folder nor changes numbers it has nothing
        to do with.
        """
        request = (list(targets), None if asked is None else list(asked),
                   reactive)
        if not reactive:
            self._look_again(targets)
            places.look_again(self.graph)
        ask = self._files_to_look_at(*request)
        if self._checking is not None:
            if reactive and not ask:
                # A slider has nothing to wait for on somebody's slow drive.
                # What the look is for joins this run when it is over.
                self._begin(request, SourceCheck())
            else:
                self._checking.queued.append(request)
            return
        if not ask:
            self._begin(request, SourceCheck())
            return
        check = _FileCheck(request, ask, self._files_looked_at.emit,
                           self.graph.place)
        self._checking = check
        check.start()
        if check.settle(CHECK_PATIENCE_S):
            self._on_files_looked_at(check)
        else:
            self.sources_checking.emit(True)

    def _files_to_look_at(self, targets: list[str],
                          asked: "Optional[list[str]]",
                          reactive: bool) -> list[tuple]:
        """`[(node id, node, its record or None, when it last ran, the ports
        something is wired to)]` for the clean nodes this run would reuse.
        The last two are for one with no record. Not the ones the run leaves alone
        whatever their files say: frozen, switched off, bypassed, or waiting
        to be asked.

        A reactive run only asks about a node whose value Drop Output let go
        of, because it may be about to read that file again: a new table for
        the one chart that needs it, beside charts still drawn from the old.
        """
        if reactive and self.more_to_come:
            return []           # these runs all go by what the first one read
        graph = self.graph
        nodes = graph.nodes
        # in the order they were made, which is how a message will name them
        closure = _closure(graph, targets)
        wanted = [nid for nid in nodes if nid in closure
                  and not nodes[nid].dirty
                  and (nid in self.cache.reads or sources.tracks(nodes[nid])
                       or sources.may_go_by_date(nodes[nid]))
                  and (not reactive or nodes[nid].released)]
        if not wanted:
            return []
        flags = self.run_flags()
        aimed = _aimed_at(targets, asked)
        ask = []
        for nid in wanted:
            node = nodes[nid]
            if (not flags.active(nid) or node.bypassed
                    or runs_every_time(node) or nid in self.not_again
                    or (flags.manual(nid) and nid not in aimed)
                    or (node.frozen and self.cache.has(nid))):
                continue
            record = self.cache.reads.get(nid)
            if record is not None and not sources.outside(record):
                continue
            wired = [port.name for port in node.spec.inputs
                     if record is None and self.graph.input_connection(
                         nid, port.name) is not None]
            if (record is None and not wired and not _paths_of(node)
                    and not sources.may_go_by_date(node)):
                continue
            ask.append((nid, node, record,
                        self.history.last_started(nid)
                        if record is None else None, wired))
        return ask

    def _on_files_looked_at(self, check: "_FileCheck") -> None:
        if self._checking is not check:
            return          # stopped, or already dealt with
        self._checking = None
        self._begin(check.request, check.result)
        if check.late:
            # after the run has begun, so that whoever is listening can tell
            # "over, and running" from "over, and that was all"
            self.sources_checking.emit(False)
        for request in check.queued:
            targets, asked, reactive = request
            self.run_targets(targets, asked, reactive=reactive)
        if self._requested and not self._active:
            self._request_timer.start()     # as _finish does after a run

    def refresh(self, node_ids: Iterable[str]) -> None:
        """Mark these to run again without throwing their last results away:
        somebody asked for newer data, and nothing here is wrong."""
        flags = self.run_flags()
        node_ids = [nid for nid in node_ids if nid in self.graph.nodes]
        if self.aside is not None:
            self.aside.asked_again(node_ids)
        # A frozen one goes on serving what it has, so what is below it gets
        # nothing newer.
        pinned = {nid for nid in node_ids if self.graph.nodes[nid].frozen
                  and self.cache.has(nid)}
        with self._refreshing():
            for nid in pinned:
                self.graph.mark_behind(nid)
        self._put_behind([nid for nid in node_ids if nid not in pinned], flags)

    def adopt(self, node_ids: "Iterable[str] | Mapping[str, Any]"
              ) -> list[str]:
        """These results from before an update (`OutputCache.before`) were
        worked out again and came out the same: count them as current, and
        return the ones that are now.

        Only one whose whole way up is up to date, and still as the file had
        it: what was compared was the file. Anything above that has run since
        may have read newer data, so the step below it runs again as well,
        also where the flow has been saved and opened again in between. So
        does what is below one that has been frozen on an old figure since:
        the check gave it the new one. And one that lacks an output its step
        has by now: whoever is wired to that would wait for it for good.
        One that dropped its output has nothing to go by but what is above it
        and, as on opening, the word of all that read it (settled_on_open).
        They can't speak for what an updated step writes, only for what it
        hands on: that one runs again.

        Given as `check.Report.same()`, {id: its finding}, what the steps
        said of these results in the check goes beside them as if they had
        run here: what they leave out, and the order they read dates in. One
        worked out in another order than this flow has by now is not current.

        From here on this flograph and this edition of the step stand for the
        result, as if they had given it. "was" keeps the fingerprint it had,
        and the ones before that: the results below it that are not the same
        were saved with one of those in theirs, and go by it still.
        """
        if self.active:
            return []
        graph, cache, nodes = self.graph, self.cache, self.graph.nodes
        ran: dict[str, dict] = {}
        if isinstance(node_ids, Mapping):
            for finding in node_ids.values():
                ran.update(finding.ran)
        other = {nid for nid, said in ran.items() if said["order"] not in
                 ("", graph.date_order or dates.DAY)}
        same = {nid for nid in node_ids if nid in cache.before
                and can_be_compared(cache.before[nid])
                and nid not in other
                and {port.name for port in nodes[nid].spec.outputs}.issubset(
                    cache.get(nid).ports())}
        as_saved = {nid for nid, node in nodes.items()
                    if cache.as_opened(nid) and (not node.dirty or (
                        node.frozen and cache.has(nid)
                        and nid not in cache.behind))}
        good, adopted = set(as_saved), []
        for nid in graph.topo_order():
            node = nodes[nid]
            if (nid in as_saved or node.status is NodeStatus.ERROR
                    or not good.issuperset(graph.predecessors(nid))):
                continue
            if nid in same:
                adopted.append(nid)
                good.add(nid)
            elif (node.drop_output and nid in cache.unkept
                    and nid not in cache.behind and not uses_env(node)
                    and nid not in other
                    and not (hands_on(node) and cache.unkept[nid].get("step")
                             != node.spec.version)):
                good.add(nid)
        for nid in adopted:
            entry = cache.get(nid)
            entry.made = {**_made_here(nodes[nid]), "was": [
                *entry.made.get("was", ()),
                [entry.made.get("flograph", ""),
                 _unmarked(cache.before.pop(nid))]]}
            graph.mark_clean(nid)
        current = set(adopted)
        for nid in settled_on_open(graph, as_saved.union(adopted),
                                   cache.behind | cache.before.keys()):
            if (nid in good and nid not in as_saved
                    and not as_saved.issuperset(readers(graph, nid))):
                cache.unkept[nid] = _made_here(nodes[nid])
                graph.mark_clean(nid)
                graph.set_status(nid, NodeStatus.DONE)
                graph.set_released(nid, True)
                current.add(nid)
        for nid in current & ran.keys():
            graph.set_lost(nid, ran[nid]["lost"])
            record = sources.with_order(cache.reads.get(nid),
                                        ran[nid]["order"], time.time())
            if record is not None:
                cache.reads[nid] = record
        return adopted

    def _begin(self, request: tuple, check: SourceCheck) -> None:
        """Build the plan and start it, or join the run in flight."""
        targets, asked, reactive = request
        nodes = self.graph.nodes
        # the look may have taken a while, and the flow stays open to edits
        targets = [nid for nid in targets if nid in nodes]
        for node_id, record in check.adopted.items():
            if node_id in nodes:
                self.cache.reads.setdefault(node_id, record)
        for node_id, record in check.moved.items():
            if sources.read_when(self.cache.reads.get(node_id)) == \
                    sources.read_when(record):      # not run again since
                self.cache.reads[node_id] = record
        flags = self.run_flags()
        self._read_dates_as_the_flow_does(flags)
        if self.aside is not None:
            self.aside.run_starts(targets, not reactive)
        # Not what has been frozen, switched off or set to wait meanwhile:
        # it goes on serving what it has.
        still = self._left_alone(targets, asked, flags) if check.changed else ()
        check.changed = [nid for nid in check.changed if nid in nodes
                         and not nodes[nid].dirty and nid not in still]
        check.elsewhere = [nid for nid in check.elsewhere
                           if nid in check.changed]
        for node_id in check.changed:
            reached = self._put_behind([node_id], flags)
            # Not for a new day or minute: a slider is no reason to run what
            # else reads this. It is marked, and the next Run runs it.
            if reactive and node_id not in check.dated:
                targets.extend(n for n in reached
                               if n != node_id and n not in targets)
        # What is below one of those runs as well, and reads what it is given
        # then. Where its file was tells nobody anything any more.
        check.missing[:] = [(nid, path) for nid, path in check.missing
                            if nid not in nodes or not nodes[nid].dirty]
        self.missing_files.note(check)
        if check.looked:
            # also when it found nothing: what was said before may be over
            self.sources_checked.emit(check)
        older = {(nid, path): f". {places.an_older_one(found.older)}"
                 for nid, path, found in check.found if found.older}
        for node_id, path in check.missing:
            if node_id in nodes:
                self._tell(node_id, [(
                    f"{path} is not there now, so this is still the result "
                    "from the last time it was read"
                    + older.get((node_id, path), ""), "stderr")])
        if self._active:
            # The pool already runs independent branches side by side, so a
            # second click while one run is going does not wait for it: the
            # nodes join the plan in flight, waiting only on ancestors that
            # are genuinely still to finish. Building the plan fresh here
            # means everything dirtied meanwhile is picked up too.
            self._flags_now = flags
            self._flags_moved = False
            if not reactive:
                self._touch(targets, asked)
            self._join_targets(targets, asked)
            return
        self._token = CancellationToken()
        self._flags_now = flags
        self._flags_moved = False
        self._started.clear()
        self._answered.clear()
        self._on_trial.clear()
        self._stale.clear()
        self._older.clear()
        if not reactive:
            self._touch(targets, asked)
        plan = self._plan_in_step(targets, asked, flags, reactive)
        self._run_aimed = _aimed_at(targets, asked)
        self._plan_total = len(plan)
        self._plan_done = 0
        self._had_failure = False
        if not plan:
            if not reactive:
                self.nothing_to_run.emit(
                    self._why_nothing(targets, asked, flags, check))
            return
        self._active = True
        # Read the machine before the first node starts, not a second into
        # the run: a flow launched on an already-full machine should be
        # throttled from its first dispatch rather than after it has piled
        # eight branches on.
        self._poll_pressure()
        self._pressure_timer.start()
        self._progress_timer.start()
        self._seed_readiness(plan)
        self._open_record(targets, plan, asked, flags)
        for node_id in plan:
            self.graph.set_status(node_id, NodeStatus.QUEUED)
        self.run_started.emit()
        if not self._warm_plan(plan):
            self._dispatch()

    def _touch(self, targets: list[str],
               asked: "Optional[Iterable[str]]") -> None:
        """`touch_always_run`, for a run somebody pressed. Not for a control
        that moved: a folder being watched is looked at when somebody presses
        Run, not on every step of a slider."""
        flags = self._flags_now
        touch_always_run(self.graph, targets, self.cache, asked, flags,
                         but=self._started | self.had_a_turn,
                         mark=lambda nid: self._put_behind([nid], flags))

    def _left_alone(self, targets: list[str],
                    asked: "Optional[Iterable[str]]", flags: RunFlags) -> set:
        """The nodes a run hands on the last result of, or leaves out,
        whatever has changed: frozen, bypassed, switched off, or waiting to
        be asked."""
        aimed = _aimed_at(targets, asked)
        return {nid for nid, node in self.graph.nodes.items()
                if not flags.active(nid) or node.bypassed
                or (node.frozen and self.cache.has(nid))
                or (flags.manual(nid) and nid not in aimed)}

    def _reached(self, node_ids: Iterable[str], flags: RunFlags) -> list[str]:
        """These nodes and what newer data in them gets to.

        That is everything below, as far as one that goes on serving its last
        result, frozen or waiting to be asked. What is below that one has been
        given nothing new, and may be a step that is paid for by the call.
        """
        nodes = self.graph.nodes
        stack = list(node_ids)
        start = set(stack)
        seen = dict.fromkeys(stack)
        while stack:
            nid = stack.pop()
            node = nodes[nid]
            if (nid not in start and not node.bypassed
                    and (node.frozen or flags.manual(nid))
                    and self.cache.has(nid)):
                continue
            for below in self.graph.successors(nid):
                if below not in seen:
                    seen[below] = None
                    stack.append(below)
        return list(seen)

    def _put_behind(self, node_ids: Iterable[str], flags: RunFlags,
                    but: str = "") -> list[str]:
        """Mark nodes out of date, and what is reached from them, keeping
        their results. Returns the ones that were up to date."""
        nodes = self.graph.nodes
        fresh = []
        with self._refreshing():
            for nid in self._reached(node_ids, flags):
                if nid == but:
                    continue
                if not nodes[nid].dirty:
                    fresh.append(nid)
                self.graph.mark_behind(nid)
        return fresh

    def _look_again(self, targets: list[str]) -> None:
        """Run was pressed while these were being read: what they were given
        may have been replaced since, so they look once more as they finish
        (sources.Reading). Said at once, and not when the other files have
        been looked at: one that finished meanwhile would slip between."""
        if not any(flight.reading is not None
                   for flight in self._running.values()):
            return
        for node_id in _closure(self.graph, targets) & self._running.keys():
            reading = self._running[node_id].reading
            if reading is not None:
                reading.look_again = True
                if reading.looked and reading.read_something:
                    reading.moved_on = True     # it may not have seen that

    def _work_from_what_is_there(self, targets: list[str],
                                 flags: RunFlags) -> set:
        """For a control that moved: what is above it and could not be brought
        up to date serves the result it still has.

        A file that cannot be read is read by pressing Run, not by every step
        of a slider, and the last good numbers are what is on show meanwhile.
        What is made from them stays marked out of date, and is as good for
        the next step of the slider as they are (`_older`). Returns the nodes
        the run has any business with.
        """
        nodes = self.graph.nodes
        seen = {nid for nid in targets if nid in nodes}
        stack = list(seen)
        while stack:
            for above in self.graph.predecessors(stack.pop()):
                if above in seen:
                    continue
                seen.add(above)
                node, entry = nodes[above], self.cache.get(above)
                if (node.dirty and self.cache.has(above) and not entry.stale
                        and flags.active(above) and not node.bypassed):
                    if not (node.frozen or flags.manual(above)):
                        flags.held.add(above)
                        self._stale.add(above)
                        self._older.add(above)
                    continue
                stack.append(above)
        return seen

    @contextmanager
    def _refreshing(self):
        """Nodes marked out of date in here keep their last result.

        An edit throws away what it made wrong. A refresh has made nothing
        wrong yet: the flow is as it was and somebody asked for newer data.
        Should the database be out of reach, the last good numbers are still
        what there is to show, marked out of date, and each is replaced as
        its own new one arrives.
        """
        self._keep_results = True
        try:
            yield
        finally:
            self._keep_results = False

    def _plan_in_step(self, targets: list[str],
                      asked: "Optional[Iterable[str]]", flags: RunFlags,
                      reactive: bool = False) -> list[str]:
        """`build_plan`, with whatever `_out_of_step` finds brought into it."""
        plan = self._plan_from(targets, asked, flags, reactive)
        late = self._out_of_step(plan, _aimed_at(targets, asked), flags,
                                 reactive)
        if not late:
            return plan
        with self._refreshing():
            for node_id in late:
                self.graph.mark_behind(node_id)
        if reactive:
            targets.extend(n for n in late if n not in targets)
        return self._plan_from(targets, asked, flags, reactive)

    def _plan_from(self, targets: list[str],
                   asked: "Optional[Iterable[str]]", flags: RunFlags,
                   reactive: bool) -> list[str]:
        if not reactive:
            plan = build_plan(self.graph, targets, self.cache, asked, flags)
            over = self.not_again.intersection(plan)
            over.update(*map(self._failure_reaches, over))
            return [nid for nid in plan if nid not in over] if over else plan
        wanted = self._work_from_what_is_there(targets, flags)
        return [nid for nid in build_plan(self.graph, targets, self.cache,
                                          asked, flags) if nid in wanted]

    def _out_of_step(self, plan: list[str], aimed: set, flags: RunFlags,
                     reactive: bool = False) -> list[str]:
        """The clean nodes below one that is about to run afresh.

        Editing a node dirties everything under it, so there are normally
        none. Three things make them. Opening a project: a node that reads a
        secret is never saved, while what hangs below it is. The query then
        ran again on the first Run, and the total under it kept the old figure
        with a green light. And a node that runs only when asked: it sat out
        the Run that brought in a new file, and what is below it was drawn
        from its last result, as it should be, until somebody does ask. And a
        node with Drop Output on that asks a database again for a new reader:
        the one beside it was drawn from what the database said before. Not
        when a control moved, which would leave a page out of date at every
        step of a slider.

        The first kind may be left alone when the answer can only be the same
        one: nothing above it moved, and the node only works on what it is
        given. A last result still being kept, or one that was out of date
        when it was saved, says that something did move. And a report that is
        saved with gaps in it always follows: what is about to run may be what
        was missing.
        """
        nodes = self.graph.nodes
        planned = set(plan)
        moving: set = set()
        late = []
        for nid in self.graph.topo_order():
            node = nodes[nid]
            above = self.graph.predecessors(nid)
            follows = any(p in moving for p in above) or (
                any(p in planned for p in above) and saves_anyway(node))
            if node.dirty:
                # One that is not in the plan is switched off or waiting to
                # be asked: it hands nothing new on, so the walk ends there.
                if nid in planned and (
                        follows or self.cache.has(nid)
                        or nid in self.cache.behind
                        or not _same_every_time(node)):
                    moving.add(nid)
                elif (follows and flags.active(nid) and not flags.manual(nid)
                        and not self.cache.has(nid)):
                    # Nor does one that this run has no need of. But where it
                    # keeps no result, what is below it may count as current,
                    # and was made from the older one.
                    moving.add(nid)
            elif follows:
                late.append(nid)
                serves = (node.frozen
                          or (flags.manual(nid) and nid not in aimed))
                if node.bypassed or not serves or not self.cache.has(nid):
                    moving.add(nid)
            elif (nid in planned and not reactive
                    and not _same_every_time(node)
                    and not sources.outside(self.cache.reads.get(nid))):
                # Not one whose files were just looked at. And not yet, if
                # what it comes back for could not run last time.
                if self._comes_to_nothing(nid, planned):
                    self._on_trial.add(nid)
                else:
                    moving.add(nid)
        return late

    def _comes_to_nothing(self, node_id: str, planned: set) -> bool:
        """Whether every node this one is asked again for failed last time,
        or stands below one that did, and so may well not run now either."""
        nodes = self.graph.nodes
        for reader in readers(self.graph, node_id) & planned:
            if not any(nodes[nid].status is NodeStatus.ERROR
                       for nid in {reader, *self.graph.upstream(reader)}
                       & planned):
                return False
        return True

    def _drawn_from_newer(self, node_id: str) -> None:
        """This ran on a value that was asked for again without much hope of
        it being used (`_comes_to_nothing`). It was, so what else was made
        from the older one is out of date, and joins the run."""
        used = self._on_trial.intersection(self.graph.predecessors(node_id))
        if not used:
            return
        self._on_trial -= used
        flags = self.run_flags()
        newest = self._started | self._pending | self._running.keys()
        below = [nid for nid in self._reached(used, flags)
                 if nid not in used and nid not in newest]
        with self._refreshing():
            for nid in below:
                self.graph.mark_behind(nid)
        self._join_targets([nid for nid in below if not flags.manual(nid)],
                           asked=())

    def _why_nothing(self, targets: list[str],
                     asked: "Optional[list[str]]", flags: RunFlags,
                     check: SourceCheck) -> NothingToRun:
        considered = _closure(self.graph, targets)
        blocked, held = _held_back(self.graph, self.cache,
                                   _aimed_at(targets, asked), flags)
        nodes = self.graph.nodes
        aimed = set() if asked is not None and not asked else (
            _aimed_at(targets, asked) & nodes.keys())
        why = NothingToRun(aimed=[nid for nid in nodes if nid in aimed],
                           missing=list(check.missing))
        # one from before an update is only there to be looked at
        made = {nid: when for nid, when
                in data_read.made_at(self.graph, self.cache).items()
                if self.cache.has(nid)}
        read_at = []
        for nid in considered:
            node = nodes[nid]
            if nid in self.graph.proposed_new:
                why.proposed += 1
            elif not flags.active(nid):
                why.switched_off += 1
            elif node.bypassed:
                pass
            elif flags.manual(nid) and nid not in aimed:
                why.waiting_to_be_asked += 1
            elif node.frozen:
                why.frozen_behind += node.dirty and self.cache.has(nid)
            elif node.dirty and (nid in blocked or nid in held):
                why.below += 1
            if (node.dirty and not node.frozen
                    and (nid in blocked or nid in held)):
                why.up_to_date = False
            # Nothing can say whether a database or a web address has changed,
            # so when it was read is the one thing to tell.
            at = data_read.read_at(self.graph, nid, self.cache.reads, made)
            if at is not None and at < float("inf"):
                read_at.append(at)
        why.last_read = min(read_at) if read_at else None
        return why

    def _join_targets(self, targets: list[str],
                      asked: "Optional[Iterable[str]]" = None) -> None:
        """Add these nodes to the run in flight.

        The plan is built exactly as it would have been had these been the
        original targets — same closure, same flags, same manual-node rule
        — and then everything this run already owns is taken back out: a
        node in flight or already queued stays on its existing course, and
        a node that already finished is clean, so build_plan had already
        skipped it. What is left is seeded into the same Kahn bookkeeping,
        counting predecessors across the *extended* plan, so a joined node
        whose ancestor is still in flight simply waits for it — the
        completion that releases its planned successors releases this one
        too, and a failure upstream prunes it exactly as it would have.

        What is still waiting in this run counts as a target again. The look
        at the files may have marked something above it out of date that
        nobody on this click was after, and it would find that it could not
        be read. Not a report that is saved with its gaps marked: that one
        runs whatever is missing.

        Warming joins the same way: the additions' spilled inputs are read
        back under their own generation, and dispatch stays held until
        every warm is in.
        """
        nodes = self.graph.nodes
        # What was asked for by name and has been answered was not asked for
        # again by whoever pressed Run All since.
        self._run_aimed -= self._answered
        self._run_aimed |= _aimed_at(targets, asked)
        self._answered -= self._run_aimed
        targets = list(dict.fromkeys(
            [*targets, *(nid for nid in self._pending
                         if not saves_anyway(nodes[nid]))]))
        plan = self._plan_in_step(targets, self._run_aimed, self._flags_now)
        busy = self._running.keys() | self._pending
        # Running already, and below something that is about to go again: it
        # was given the old result of that, so it has been overtaken as well.
        with self._refreshing():
            for nid in self._reached([n for n in plan if n not in busy],
                                     self._flags_now):
                if nid in self._running:
                    self.graph.mark_behind(nid)
        # Running already, but on something that has moved on since: it will
        # finish with an old answer, so it and what follows it go again.
        self._go_again([nid for nid, flight in self._running.items()
                        if nid in nodes and (
                            flight.node is not nodes[nid]
                            or flight.changes != nodes[nid].changes)],
                       set(plan) | busy)
        additions = [nid for nid in plan if nid not in busy]
        if not additions:
            return
        planned = self._pending | set(self._running) | set(additions)
        for node_id in additions:
            remaining = sum(1 for p in self.graph.predecessors(node_id)
                            if p in planned)
            self._remaining_preds[node_id] = remaining
            if remaining == 0:
                self._ready.append(node_id)
        # build_plan walked graph.topo_order(), so the additions sit after
        # everything that could release them and _ready stays ordered
        self._pending.update(additions)
        self._pending_readers.update(
            nid for nid in additions if is_reader(self.graph.nodes[nid]))
        # a value held for this run's readers is held for the newcomers too
        for held, waiting in self._holding.items():
            waiting |= readers(self.graph, held) & set(additions)
        self._plan_total += len(additions)
        for node_id in additions:
            self.graph.set_status(node_id, NodeStatus.QUEUED)
        self.run_joined.emit(list(additions))
        if not self._warm_plan(additions, planned=planned):
            self._dispatch()

    def _go_again(self, node_ids: Iterable[str], planned: set) -> None:
        """These will finish this run with an answer that is out of date, so
        they are to run once more when it is over, with whatever in `planned`
        is below them."""
        node_ids = list(node_ids)
        if not node_ids:
            return
        self._requested_aimed.update(self._run_aimed.intersection(node_ids))
        self.request_run(dict.fromkeys(
            n for nid in node_ids for n in (nid, *self.graph.downstream(nid))
            if n in planned))

    def _warm_plan(self, plan: list[str],
                   planned: "Optional[set[str]]" = None) -> bool:
        """Read back any spilled entries this plan will consume. True if that
        started, in which case _dispatch waits for it.

        A project opens without loading its cached results, so the values a
        run reads may be on disk. They have to come back before the first
        node starts, and they must not come back on this thread: _start_node
        runs on the GUI thread, and unpickling a large frame there freezes
        the window. Only inputs from *outside* the plan are warmed — anything
        inside it is about to be recomputed anyway. `planned` is the whole
        extended plan when a run has been joined mid-flight: an upstream
        node already queued or in flight is just as recomputed as one in
        `plan` itself.
        """
        planned = set(plan) if planned is None else set(planned)
        wanted: dict[str, str] = {}          # blob owner -> project path
        reads: dict[str, None] = {}
        for node_id in plan:
            node = self.graph.nodes.get(node_id)
            if node is None:
                continue
            for port in node.spec.inputs:
                conn = self.graph.input_connection(node_id, port.name)
                if conn is not None:
                    reads[conn.src_node] = None
        # a ${name} is read without a wire
        reads.update(dict.fromkeys(
            conn.src_node for conn in self.graph.var_links.values()
            if conn.dst_node in planned))
        for src in reads:
            if src in planned:
                continue
            root = self.cache.blob_source(src)
            if root is None or root in wanted:
                continue
            entry = self.cache.get(root)
            if entry is not None and entry.blob:
                wanted[root] = entry.blob
        if not wanted:
            return False
        return self._start_warm(wanted)

    def _start_warm(self, wanted: dict[str, str]) -> bool:
        """Fan a {blob owner: project path} map out to pool threads. Shared
        by the run path (_warm_plan) and the display path (warm_entries);
        both need dispatch held until every read is back, which is what the
        generation bookkeeping does."""
        # Grouped by project because that is what the runnable takes; in
        # practice one engine's cache is one project's.
        by_project: dict[str, list[str]] = {}
        for root, project in wanted.items():
            by_project.setdefault(project, []).append(root)
        self._warm_generation += 1
        generation = self._warm_generation
        # A join mid-warm starts its own generation; the flag reads the
        # dict, so dispatch stays held until every warm is in.
        self._warm_remaining[generation] = len(by_project)
        self._warm_for[generation] = {nid: self.cache.get(nid)
                                      for nid in wanted}
        for project, node_ids in by_project.items():
            signals = CacheWarmSignals()     # GUI thread, before pool.start
            signals.warmed.connect(self._on_entry_warmed)
            signals.finished.connect(self._on_warm_finished)
            self._warm_signals.append(signals)
            job = CacheWarmRunnable(
                {nid: self.cache.get(nid) for nid in node_ids},
                signals, generation)
            start_job(self.pool, job, signals)
        return True

    def warm_entries(self, node_ids: list[str]) -> bool:
        """Bring spilled entries back off-thread because something *visible*
        wants them — a canvas card or dashboard tile that reopened as a
        placeholder and is waiting for its value.

        Not the whole cache: opening stays lazy on purpose (a side-car of
        2M-row frames is gigabytes nobody has asked for). Only the entries
        named here are read, through their blob owners — an alias names its
        source's blob and resolves in memory once that is resident. True if
        a read started; completion arrives via `cache.became_resident`, on
        the GUI thread, whether this warmed for a run or for a card."""
        wanted: dict[str, str] = {}
        for node_id in node_ids:
            entry = self.cache.get(node_id)
            if entry is None or entry.resident:
                continue
            root = self.cache.blob_source(node_id)
            if root is None:
                # blob_source gives None when nothing needs reading off disk
                # — most often an alias whose chain root is already resident
                # and only wants an in-memory unwind. Cheap enough to do
                # here; materialize() fires became_resident for the alias,
                # which is what a waiting card listens on.
                if entry.alias_of is not None:
                    self.cache.materialize(node_id)
                continue
            root_entry = self.cache.get(root)
            if root_entry is None or not root_entry.blob:
                continue
            wanted.setdefault(root, root_entry.blob)
            if node_id != root:
                self._warm_aliases.setdefault(root, set()).add(node_id)
        if not wanted:
            return False
        return self._start_warm(wanted)

    def _on_entry_warmed(self, node_id: str, outputs: object,
                         generation: int) -> None:
        """One spilled entry came back — or didn't."""
        waited_for = self._warm_for.get(generation, {})
        meant_for = waited_for.pop(node_id, None)
        if not waited_for:
            self._warm_for.pop(generation, None)
        aliases = self._warm_aliases.pop(node_id, set())
        if meant_for is None or self.cache.get(node_id) is not meant_for:
            # It took its time, and the project it was read from has been
            # closed, or the node has run again since. Two projects made
            # from one another have the same node ids. One that handed the
            # old value on may hold it still, with a card waiting for it.
            self.warm_entries(list(aliases))
            return
        if outputs is None:
            self._on_could_not_load(node_id)
            # one with a copy of its own is here still, its card waiting
            self.warm_entries(list(aliases))
            return
        self.cache.mark_resident(node_id, outputs)
        # The warm only marked the blob owner; unwind the chain so each
        # spilled alias resolves in memory and its own became_resident fires.
        for alias_id in aliases:
            alias_entry = self.cache.get(alias_id)
            if alias_entry is not None and not alias_entry.resident:
                self.cache.materialize(alias_id)

    def _on_could_not_load(self, node_id: str) -> None:
        """A result is no longer where it was saved. Drop it, with those that
        went by the same copy, and have the nodes run again: the alternative
        is handing the flow a missing input and calling what comes of it an
        answer.

        Those nodes alone. What was made from the result is as good as it was,
        and is still here. `_out_of_step` says whether it has to follow.
        """
        entry = self.cache.get(node_id)
        refused = entry is not None and entry.refused
        # none, if it was dealt with already or the node has run again since
        old = {nid for nid in self.graph.nodes if self.graph.nodes[nid].dirty}
        only_shown = set(self.cache.before)
        gone = [nid for nid in self.cache.lose(node_id)
                if nid in self.graph.nodes]
        self.cache.behind.update(old.intersection(gone) - only_shown)
        for nid in gone:
            if (nid in only_shown
                    and self.graph.nodes[nid].status is NodeStatus.DONE):
                self._put_to_rest(nid)
            self.cache_load_failed.emit(nid)
        # one from before an update was never going to be handed to anybody
        gone = [nid for nid in gone if nid not in only_shown]
        # one that is running has its replacement on the way
        gone = [nid for nid in gone if nid not in self._running]
        for nid in gone:
            self.graph.mark_behind(nid)
            if refused:
                self._say_refused(nid)
        if gone and self._active:
            # whatever was about to read it is refused in this run
            self._go_again(gone, {*gone, *self._pending})

    def _say_refused(self, node_id: str) -> None:
        """The stored result of this node isn't the one that was saved, and is
        not used (cache_persistence.NotAsSaved). One that would now be run
        without anybody asking says so; the others simply run again."""
        node = self.graph.nodes[node_id]
        if not (node.frozen or self.run_flags().manual(node_id)):
            return
        node.refused = True
        self.graph.set_status(
            node_id, NodeStatus.ERROR,
            "The result of this step in the file isn't the one that was saved "
            "there, so it isn't used. The step "
            + ("is frozen" if node.frozen else "runs only when asked")
            + ", so it doesn't run by itself. Run it to get a new result.")

    def _on_warm_finished(self, generation: int) -> None:
        outstanding = self._warm_remaining.get(generation)
        if outstanding is None:
            return          # left over from a run that was already cancelled
        if outstanding > 1:
            self._warm_remaining[generation] = outstanding - 1
            return
        del self._warm_remaining[generation]
        if self._warm_remaining:
            return          # a joined warm is still out; it dispatches
        # Cancel during warming already finished the run; dispatching now
        # would start a plan nobody asked for any more.
        if self._active:
            self._dispatch()

    def _base_workers(self) -> int:
        """How many nodes would run at once if memory were no object."""
        return self.max_workers if self.max_workers > 0 else default_workers()

    def worker_limit(self) -> int:
        """How many nodes this engine will run at once, right now.

        Shrinks when the machine is running out of memory. Running eight
        branches at once is only a good idea while there is room for eight
        branches' worth of intermediates; past that point the honest thing is
        to get slower rather than to take the machine down, which is a trade
        the person on the other end of a shared flow cannot make for
        themselves and would not know how to.
        """
        return max(1, pressure.worker_cap(
            self._base_workers(), self._pressure_level,
            explicit=self.max_workers > 0))

    def _poll_pressure(self) -> None:
        """Re-read how much trouble the machine is in.

        On its own timer rather than sharing runstats' sampler: that one only
        runs when Settings > Statistics has sampling switched on, and stops
        for good if the platform will not report memory. Neither is a
        reasonable way to lose the thing that keeps a run from filling the
        machine.
        """
        if not self.memory_adapt:
            self._pressure_level = pressure.CALM
            return
        used, total, available = self.memory_probe()
        self._pressure_level = pressure.pressure_level(
            used, total, available, current=self._pressure_level)

    @property
    def running_nodes(self) -> frozenset:
        """Every node currently in flight."""
        return frozenset(self._running)

    def _seed_readiness(self, plan: list[str]) -> None:
        """Kahn bookkeeping for one plan: who is waiting on how many, and who
        can start now.

        Only predecessors *in the plan* count. Everything else the node needs
        is either cached already or missing, and _blocking_problem is what
        answers that — a clean upstream node is not something to wait for.
        """
        planned = set(plan)
        self._pending = set(plan)
        # the readers among them: all a failure has to look at to find one
        # set to save anyway (see _prune_downstream)
        self._pending_readers = {nid for nid in plan
                                 if is_reader(self.graph.nodes[nid])}
        self._remaining_preds = {
            node_id: sum(1 for p in self.graph.predecessors(node_id)
                         if p in planned)
            for node_id in plan
        }
        # Plan order, so a run with nothing to overlap behaves exactly as the
        # serial one did and the stats read the same.
        self._ready = deque(node_id for node_id in plan
                            if self._remaining_preds[node_id] == 0)
        self._running.clear()
        self._exclusive_running = False
        # The pool is shared with cache restores (engine.cache_worker), so it
        # is asked for headroom beyond the nodes rather than exactly enough:
        # a run that filled the pool would otherwise leave a project's cache
        # load queued behind it.
        # Sized from what the run *could* use, not from what it is throttled
        # to right now: the pool only ever grows, so a run that started while
        # memory was tight would otherwise fix a small pool and be unable to
        # open back up when the pressure lifted.
        wanted = self._base_workers() + 2
        if self.pool.maxThreadCount() < wanted:
            self.pool.setMaxThreadCount(wanted)

    def request_run(self, targets: Iterable[str]) -> None:
        """Ask for these nodes to run soon, coalescing with anything else
        that has been asked for meanwhile.

        The reactive counterpart to run_targets, for the edits a user makes
        continuously — cells, sliders, slicer ticks — and it differs in two
        ways that only show up on a flow big enough to take a while.

        It waits for the editing to settle, so typing across a row costs one
        run rather than one per cell. And it waits for the run in flight,
        where run_targets would join it: what was edited is as likely as not
        running at this moment, on what was there before the edit.
        """
        before = len(self._requested)
        self._requested.update(dict.fromkeys(targets))
        if self._requested:
            self._request_timer.start()
        if len(self._requested) != before:
            self.request_changed.emit()

    @property
    def pending_request(self) -> bool:
        """True while a reactive re-run is waiting for its turn — either for
        the editing to settle or for the run in flight to finish."""
        return bool(self._requested)

    def is_requested(self, node_id: str) -> bool:
        """Is this node covered by a reactive re-run that hasn't started yet?

        What a card or tile needs to tell "you changed something and nothing
        is coming" from "hold on, this is being recomputed" — the second is
        worth waiting for and the first is not, and while the request sits in
        the queue the node's own status cannot tell them apart."""
        return node_id in self._requested

    @property
    def requested_nodes(self) -> frozenset:
        """Every node a queued re-run covers, for a view that would rather
        hold the set than ask node by node."""
        return frozenset(self._requested)

    def clear_request(self) -> None:
        """Forget any pending reactive re-run."""
        self._request_timer.stop()
        self._requested_aimed.clear()
        if self._requested:
            self._requested.clear()
            self.request_changed.emit()

    def _fire_request(self) -> None:
        if self._active:
            return          # whatever ends it re-arms the timer for us
        targets = [nid for nid in self._requested if nid in self.graph.nodes]
        self._requested.clear()
        asked, self._requested_aimed = self._requested_aimed, set()
        if targets:
            # the plan takes over from here: its nodes go QUEUED, which is
            # what the views paint from once a run is actually under way.
            # A slider moved and this is the subgraph below it, so a manual
            # node in the way stays where it is rather than being fired by a
            # drag — unless it was asked for by name, and is to run again
            # because it was asked with something that then changed.
            self.run_targets(targets, asked=asked, reactive=True)
        self.request_changed.emit()

    def cancel(self) -> None:
        """Stop now: the run ends here, whatever is still running.

        Unstarted nodes leave the plan. Running ones are told through the
        token — a node stops at its next ctx.check_cancelled(), and one that
        is not flograph's own also at the next thing it prints or reports
        (NodeRunnable._end_if_stopped) — and then *walked away from*, rather
        than waited for: a thread cannot be killed, and one stuck in a
        database read or a single long pandas call used to hold the whole
        run open, Stop button and all, for as long as it took (AE5). Its result, when it comes, is thrown
        away; the node stays dirty, so the next run computes it properly.
        """
        checking, self._checking = self._checking, None
        if checking is not None:
            # The look at the files is left to finish on its own thread with
            # nobody listening; what it was for does not start.
            self.clear_request()
            if checking.late:
                self.sources_checking.emit(False)
        if not self._active or self._token is None:
            return
        # "stop" means stop: a queued reactive re-run would otherwise start
        # the moment this one gets out of the way.
        self.clear_request()
        self._token.cancel()
        if self._record is not None:
            self._record.cancelled = True
        self._stand_down()
        for node_id, inflight in list(self._running.items()):
            self._abandon(node_id, inflight)
        self._running.clear()
        self._exclusive_running = False
        self._finish()

    @property
    def abandoned_nodes(self) -> frozenset:
        """Nodes Stop walked away from that are still running."""
        return frozenset(self._abandoned)

    def _abandon(self, node_id: str, inflight: "_InFlight") -> None:
        # Its outcome no longer goes to the run: not into the cache, not
        # onto the cards. Its log lines still arrive: those from before Stop,
        # the one it ends at, and what it says while it clears up are worth
        # seeing (see NodeRunnable._end_if_stopped).
        #
        # The worker's signals stay connected on purpose, and the
        # completion slots recognise an abandoned node's result by asking
        # `_abandoned` (see _not_ours). Swapping the connection over here
        # looked equivalent and is not: Qt does not recall a queued result
        # that was already posted when a connection changes. A node that
        # finished just before Stop — routine when the window is busy and
        # results queue up — delivered to the old slot and never reached
        # the new one, so it stayed abandoned for good: holding a worker
        # slot, never startable again, and every later run that needed it
        # sat queued with no way to end.
        self._close_node_run(inflight, "cancelled", None)
        self._abandoned.add(node_id)
        if self._still_there(inflight):
            # Still running is the truth, so the light keeps saying so; the
            # message says whose run it no longer is.
            self.graph.set_status(
                node_id, NodeStatus.RUNNING,
                "stopping — still finishing in the background; its result "
                "will be thrown away")
        self.abandoned_changed.emit()

    def _on_abandoned_done(self, node_id: str,
                           message: "Optional[str]" = None) -> None:
        """An abandoned node's thread has returned, with nothing kept."""
        if node_id not in self._abandoned:
            return
        self._abandoned.discard(node_id)
        # unless a newer run has already queued it again, or it is in another
        # project by now
        node = self.graph.nodes.get(node_id)
        if (node is not None and node.status is NodeStatus.RUNNING
                and node_id not in self._running):
            if message:
                self.graph.set_status(node_id, NodeStatus.ERROR, message)
            else:
                self._put_to_rest(node_id)
        self.abandoned_changed.emit()
        # its worker slot is free, and a run may have been waiting for this
        # very node to be startable again
        self._dispatch()

    def _stand_down(self) -> None:
        """Everything still waiting leaves the plan."""
        for node_id in self._pending:
            if node_id in self.graph.nodes:
                self._put_to_rest(node_id)
        self._pending.clear()
        self._ready.clear()
        self._remaining_preds.clear()

    def _put_to_rest(self, node_id: str) -> None:
        """The light of a node this run leaves as it was. One that still has
        a result keeps the done light, which is drawn hollow while the node
        is out of date. Grey says there is nothing to see."""
        self.graph.set_status(
            node_id, NodeStatus.IDLE if self.cache.get(node_id) is None
            else NodeStatus.DONE)
        if (self.cache.get(node_id) is None
                and not self.graph.nodes[node_id].released):
            self.graph.set_lost(node_id, ())

    def _on_date_order_changed(self, _order: str) -> None:
        flags = self.run_flags()
        reached = self._read_dates_as_the_flow_does(flags)
        if not self._active:
            return
        # What this run has made of them goes on being read in it, and all of
        # that is done again when it is over: as for a slider. With whatever
        # lies above it, up to the step that read the dates, which may have
        # finished in an earlier run. What this run has no part in is only
        # marked, and waits for the next.
        mine = self._pending | self._running.keys()
        self._stale.update(set(reached) - mine)
        mine |= self._started
        above = set().union(*(self.graph.upstream(nid) for nid in reached
                              if nid in mine))
        again = [nid for nid in reached if nid in mine or nid in above]
        self._go_again(again, set(again))

    def _read_dates_as_the_flow_does(self, flags: RunFlags) -> list[str]:
        """Mark what read its dates the other way round out of date, with
        what is made from it. Returns all of these but for what goes on
        serving what it has, as in `refresh`: a frozen one, or one that waits
        to be asked, which says so itself.

        One that has no result to show for it can be out of date already while
        what was made from it is not: with Drop Output on, after opening, when
        one of its readers has nothing in the file to vouch for it."""
        nodes, order = self.graph.nodes, self.graph.date_order
        self._as_before_the_change(flags)
        other = [nid for nid, record in self.cache.reads.items()
                 if nid in nodes and not nodes[nid].bypassed
                 and not (nodes[nid].dirty and self.cache.has(nid))
                 and sources.other_order(record, order)]
        gone = {nid for nid in other if nodes[nid].dirty}
        if gone and all(nodes[nid].dirty for nid in self._reached(gone, flags)):
            other = [nid for nid in other if nid not in gone]   # all is marked
        if not other:
            return []
        asked = self._run_aimed if self._active else ()
        serve = {nid for nid in other if self.cache.has(nid) and (
            nodes[nid].frozen or flags.manual(nid) and nid not in asked)}
        with self._refreshing():
            for nid in serve:
                self.graph.mark_behind(nid)
        read = [nid for nid in other if nid not in serve]
        fresh = self._put_behind(read, flags)
        for nid in {*serve, *fresh}:
            self._for_order[nid] = nodes[nid].changes
        return self._reached(read, flags)

    def _as_before_the_change(self, flags: RunFlags) -> None:
        """A flow whose date order was changed, and is back at what it was:
        what only that had put out of date is current again. Not while a run
        is under way, which has been told that they are not."""
        if not self._for_order or self._active:
            return
        nodes, order = self.graph.nodes, self.graph.date_order
        for nid in self.graph.topo_order():
            node = nodes[nid]
            if (nid in self._for_order and node.dirty
                    and node.changes == self._for_order[nid]
                    and self.cache.has(nid)
                    and not sources.other_order(self.cache.reads.get(nid),
                                                order)
                    and not any(nodes[p].dirty and not nodes[p].frozen
                                and not flags.manual(p)
                                for p in self.graph.predecessors(nid))):
                del self._for_order[nid]
                self.graph.mark_clean(nid)

    def _on_frame_changed(self, _frame) -> None:
        self._flags_moved = True

    def _on_node_removed(self, node_id: str) -> None:
        """Deleted, which can happen while it waits its turn in a run. Left in
        the plan it would be waited for until the app was closed."""
        self.cache.forget(node_id)
        self._for_order.pop(node_id, None)
        self._unconfirmed.pop(node_id, None)
        self._requested.pop(node_id, None)
        self._requested_aimed.discard(node_id)
        self._stale.discard(node_id)
        self._older.discard(node_id)
        self._holding.pop(node_id, None)
        self._pending_readers.discard(node_id)
        if node_id in self._pending:
            self._pending.discard(node_id)
            self._remaining_preds.pop(node_id, None)
            if node_id in self._ready:
                self._ready.remove(node_id)
        self._consumed(node_id)

    def _on_disconnected(self, conn) -> None:
        """A wire gone from a node that is waiting its turn: it may have
        nothing left to wait for. The next node to finish starts it."""
        node_id = conn.dst_node
        if node_id in self._pending and node_id not in self._ready:
            waiting = self._waiting_on(node_id)
            self._remaining_preds[node_id] = waiting
            if not waiting:
                self._ready.append(node_id)

    def _waiting_on(self, node_id: str) -> int:
        """How many of the nodes right above this one the run has still to
        finish."""
        return sum(1 for p in self.graph.predecessors(node_id)
                   if p in self._pending or p in self._running)

    # ------------------------------------------------------------- dispatch

    def _dispatch(self) -> None:
        """Start whatever is ready, up to the worker limit.

        Called once when a run begins and again after every completion, so
        the free slot a finishing node leaves is filled by whichever of its
        successors it just unblocked.
        """
        if not self._active or self._warming:
            # Warming holds the plan back on purpose, and with nothing yet
            # running the tail of this function would read that as "the run
            # is over" and finish it before a single node had started.
            return
        limit = self.worker_limit()
        while self._ready and not self._exclusive_running:
            if len(self._running) + len(self._abandoned) >= limit:
                break
            if any(is_exclusive(self.graph.nodes[n]) for n in self._abandoned
                   if n in self.graph.nodes):
                # an exclusive node still has the process, run or no run
                break
            # A node whose last run Stop walked away from waits for that
            # thread: two copies of one node's body at once would race on
            # everything it touches. The others need not wait for it.
            startable = next((i for i, n in enumerate(self._ready)
                              if n not in self._abandoned), None)
            if startable is None:
                break
            if startable:
                ahead = self._ready[startable]
                del self._ready[startable]
                self._ready.appendleft(ahead)
            node_id = self._ready[0]
            node = self.graph.nodes.get(node_id)
            if node is None or node_id not in self._pending:
                self._ready.popleft()
                self._pending.discard(node_id)
                continue
            waiting = self._waiting_on(node_id)
            if waiting:
                # Ready once, and not any more. Another click has queued a
                # node above it a second time, or a wire was drawn to it from
                # one still running. There is an older result up there that it
                # could read, and it would be marked up to date on that.
                self._ready.popleft()
                self._remaining_preds[node_id] = waiting
                continue
            if is_exclusive(node) and (self._running or self._abandoned):
                # It gets the process to itself, so it waits for the floor to
                # clear. Left at the head of the queue: the completion that
                # empties _running dispatches again and finds it here.
                break

            self._ready.popleft()
            self._pending.discard(node_id)

            if self._stood_aside(node_id):
                continue
            if node_id in self._requested and any(
                    p in self._stale and p not in self._older
                    for p in self.graph.predecessors(node_id)):
                # It would work from an answer that is out of date already,
                # and it is down to run again for that reason. Once will do:
                # it may be a step that is paid for by the call. One that was
                # asked for by name still is when that comes.
                self._requested_aimed.update(
                    self._run_aimed.intersection(self._requested))
                self._refuse(node_id, "upstream has moved on")
                continue

            # _start_node can refuse too — a ${name} that cannot be resolved
            # is found there, where the values are — so both answers go
            # through the same refusal path.
            problem = self._blocking_problem(node_id)
            if problem is None and node.bypassed:
                # Done on the spot, never in the pool: there is no body to
                # run, and a slot spent on handing a reference along would
                # hold back a node that has real work to do.
                self._pass_through(node_id)
                continue
            about: dict[str, str] = {}
            if problem is None:
                try:
                    problem = self._start_node(node_id)
                except VariableError as exc:
                    problem, about = f"not configured: {exc}", exc.about
            if problem is not None:
                self._refuse(node_id, problem, about)
                continue

            if is_exclusive(node):
                break

        if self._running:
            return
        if self._ready and self._abandoned:
            # Held back by threads Stop left behind, not finished:
            # _on_abandoned_done dispatches again when one returns.
            return
        # Nothing in flight means nothing was holding the loop back — every
        # reason it breaks early needs a node already running — so _ready is
        # empty here and the run is over bar the bookkeeping.
        if self._pending:
            # The flow was rewired under the run and the counts have lost
            # touch with it. Count again: over a DAG somebody can start.
            for node_id in self._pending:
                waiting = self._waiting_on(node_id)
                self._remaining_preds[node_id] = waiting
                if not waiting:
                    self._ready.append(node_id)
            if self._ready:
                self._dispatch()
                return
            # Not over a DAG. The alternative to a wrong status here is a run
            # that never ends, with Run disabled and Stop the only way out.
            self._stand_down()
        self._finish()

    def _stood_aside(self, node_id: str) -> bool:
        """Whether a node whose turn has come sits it out after all, because
        it was switched off, frozen or set to wait after the plan was made.

        It does what it would have done had it been so when Run was pressed:
        hands on the result it has, or takes what is below it out with it.
        """
        if self._flags_moved:
            self._flags_moved = False
            self._flags_now = self.run_flags()
        flags, node = self._flags_now, self.graph.nodes[node_id]
        if not flags.active(node_id):
            self._refuse(node_id, "upstream is switched off")
            return True
        held = flags.manual(node_id) and node_id not in self._run_aimed
        if node.bypassed or not (node.frozen or held):
            return False
        if not self.cache.has(node_id):
            if held:
                self._refuse(node_id, "upstream is waiting to be asked")
            return held         # a frozen one runs once, to fill the pin
        self._put_to_rest(node_id)
        self._consumed(node_id)
        self._release_successors(node_id)
        return True

    def _refuse(self, node_id: str, problem: str,
                about: Optional[dict[str, str]] = None) -> None:
        """A node that cannot start: report it and take its subtree with it.

        "upstream ..." is not this node's fault, so it goes quiet — it did
        not fail, it never got the chance to run. `about`: see NodeError.
        """
        if problem.startswith("upstream"):
            self._put_to_rest(node_id)
        else:
            error = NodeError(node_id=node_id, message=problem,
                              exc_type="NotConfigured", formatted_tb=problem,
                              about=about or {})
            self.graph.set_status(node_id, NodeStatus.ERROR, problem, error)
            self._had_failure = True
            self.node_failed.emit(node_id, error)
        # Everything below it goes with it, so there are no successors left
        # to release — the prune is the whole bookkeeping here.
        self._prune_downstream(node_id)
        self._consumed(node_id)

    def _release_successors(self, node_id: str) -> None:
        """One node finished: whoever was waiting only on it can start."""
        for succ in self.graph.successors(node_id):
            if succ not in self._pending:
                continue        # already started, pruned, or not in this plan
            remaining = self._remaining_preds.get(succ, 0) - 1
            self._remaining_preds[succ] = remaining
            if remaining <= 0:
                self._ready.append(succ)

    def _blocking_problem(self, node_id: str) -> Optional[str]:
        """Why this node can't run: a required input is unconnected, or an
        upstream node failed / was pruned (no cached value available)."""
        node = self.graph.nodes[node_id]
        for port in node.spec.inputs:
            conn = self.graph.input_connection(node_id, port.name)
            if conn is None:
                if not port.optional:
                    # a From's input is a link the canvas doesn't draw, so the
                    # generic message would name a port the user can't see
                    return (from_problem(self.graph, node_id)
                            or f"not configured: input {port.name!r} is not connected")
                continue
            if not self._can_be_read(conn.src_node):
                return f"upstream node did not produce output"
        if node.bypassed:
            # its params, variables and report go unread, so what they lack
            # is not a reason to hold up the nodes waiting on its inputs
            return None
        problem = required_problem(node)
        if problem is not None:
            return problem
        # A ${name} is a dependency with no port, so the loop above cannot
        # see it: an unresolvable reference, and a Variables node that
        # produced nothing, both have to be asked about separately.
        problem = var_problem(self.graph, node_id)
        if problem is not None:
            return problem
        for src in self.graph.var_sources(node_id):
            if not self._can_be_read(src):
                return f"upstream node did not produce output"
        # A report's embeds are the same kind of portless dependency: saving
        # a report with a hole where a failed chart should be is worse than
        # not saving it, since nothing in the file would say why.
        # A node that failed can still hold the output of its last good
        # run, so "has output" alone would save a report showing a chart
        # the flow could no longer draw. Unless the reader says to save
        # anyway, and the render marks each gap.
        problem = report_problem(self.graph, node_id)
        if problem is not None:
            return problem
        if not saves_anyway(node):
            for src in self.graph.report_sources(node_id):
                label = self.graph.nodes[src].label
                if self.graph.nodes[src].status == NodeStatus.ERROR:
                    return f"the report embeds {label!r}, which failed"
                if not self._can_be_read(src):
                    return (f"the report embeds {label!r}, which did not "
                            f"produce output")
        return None

    def _can_be_read(self, node_id: str) -> bool:
        """Whether what this node holds may be handed on in this run.

        Having a result used to be enough. A node that failed to refresh now
        keeps its last one on show, and that is not an answer to work from:
        what read it would be marked up to date. One that is pinned is, out of
        date or not: that is what freezing it, or having it wait to be asked,
        is for.
        """
        if not self.cache.has(node_id):
            return False
        node = self.graph.nodes[node_id]
        return (not node.dirty or node_id in self._stale or node.frozen
                or (self._flags_now is not None
                    and self._flags_now.manual(node_id)))

    def _prune_downstream(self, node_id: str) -> None:
        """Drop everything below a node that failed or could not start.

        Nothing downstream can already be in flight: a node only starts once
        every predecessor in the plan has finished, so a node that is running
        has no unfinished ancestor to be pruned by.
        """
        downstream = self._failure_reaches(node_id)
        # from the failure's side, not the plan's: each failure costs what
        # it reaches, and a run where many nodes fail is not a walk of the
        # whole plan per failure
        dropped = [nid for nid in downstream if nid in self._pending]
        self._pending.difference_update(dropped)
        for nid in dropped:
            self._remaining_preds.pop(nid, None)
            self._put_to_rest(nid)
            self._consumed(nid)
        # A reader set to save anyway was spared, but it may have been
        # waiting on what just went: what it waits for now is only what is
        # still to finish.
        self._pending_readers &= self._pending
        unfinished = None
        for nid in list(self._pending_readers):
            if not saves_anyway(self.graph.nodes[nid]):
                continue
            if unfinished is None:
                unfinished = self._pending | set(self._running)
            remaining = sum(1 for p in self.graph.predecessors(nid)
                            if p in unfinished)
            if remaining == 0 and self._remaining_preds.get(nid, 0) > 0:
                self._ready.append(nid)
            self._remaining_preds[nid] = remaining
        if not dropped:
            return
        # _ready is a deque and the dropped nodes may be anywhere in it, so it
        # is rebuilt rather than picked at; it holds only what can start now,
        # which is short.
        if any(nid in self._ready for nid in dropped):
            self._ready = deque(nid for nid in self._ready
                                if nid in self._pending)

    def _failure_reaches(self, node_id: str) -> set[str]:
        """What a failure at `node_id` takes down with it: everything
        downstream, except across a report edge into a reader set to save
        anyway — that one runs, and its report marks what is missing."""
        # Asked edge by edge as the walk reaches it, never by gathering
        # every edge in the graph first: that made each failure cost the
        # whole graph, and a run where many nodes fail cost it many times.
        report_links = self.graph.report_links
        seen: set[str] = set()
        stack = [node_id]
        while stack:
            src = stack.pop()
            between: dict[str, bool] = {}   # successor -> report edges only
            for conn in self.graph.out_connections(src):
                only = conn.id in report_links
                between[conn.dst_node] = between.get(conn.dst_node, True) and only
            for nxt, report_only in between.items():
                if nxt in seen:
                    continue
                if report_only and saves_anyway(self.graph.nodes[nxt]):
                    continue
                seen.add(nxt)
                stack.append(nxt)
        return seen

    def _pass_through(self, node_id: str) -> None:
        """Run a bypassed node: each output gets the input core.bypass maps
        it to, as the very object upstream cached — no read-only copy, since
        no code of this node's ever touches it.

        With one output fed straight from upstream the entry is an alias of
        that upstream value, so the bypass costs no memory and nothing in the
        saved cache. An output nothing feeds is None, and a node below that
        needs it fails on it: loud on purpose (see core.bypass).
        """
        node = self.graph.nodes[node_id]
        values: dict = {}
        sources: dict = {}
        for port in node.spec.inputs:
            conn = self.graph.input_connection(node_id, port.name)
            if conn is None:
                continue
            values[port.name] = self.cache.outputs_for(
                conn.src_node).get(conn.src_port)
            sources[port.name] = (conn.src_node, conn.src_port)
        outputs = bypass_outputs(node, values)
        alias_of = alias_port = None
        if len(outputs) == 1:
            (src,) = passthrough(node.spec).values()
            if src in sources:
                alias_of, alias_port = sources[src]
        self._plan_done += 1
        self.node_started.emit(node_id, self._plan_done, self._plan_total)
        # nothing of its own can have moved in no time at all, but what it is
        # handing on may be out of date already
        self._keep(node_id, None, outputs, 0.0, alias_of, alias_port)
        self._keep_reads(node_id, None)
        self.graph.set_status(node_id, NodeStatus.DONE, "bypassed")
        self.node_succeeded.emit(node_id)
        self._hold(node_id)
        self._consumed(node_id)
        self._release_successors(node_id)

    def _start_node(self, node_id: str) -> Optional[str]:
        """Dispatch a node, or return why it could not be dispatched. Raises
        VariableError for a `${name}` that can't be resolved.

        `prepare` comes before any state is registered, so a refusal leaves
        nothing half-started behind.
        """
        node = self.graph.nodes[node_id]
        try:
            params, variables, inputs, came_from = prepare(
                self.graph, node_id, self.cache)
        except NoValue:
            return "upstream result could not be read"
        if self.objection is not None and (
                problem := self.objection(node, params)):
            return problem
        inflight = _InFlight(node_id=node_id, changes=node.changes, node=node)
        for name, (src_node, src_port, value) in came_from.items():
            guarded = inputs[name]
            if guarded is not value:
                inflight.handed_in[id(guarded)] = (
                    src_node, src_port, _input_token(guarded, value))

        if node.type_id == "flograph.io.table":
            inflight.wired_columns = [str(name) for name in getattr(
                inputs.get("table"), "columns", ())]
        inflight.reading = self._reading_for(node, params, inputs)
        inflight.reading.anew = node_id in self.anew
        signals = WorkerSignals()  # created on the GUI thread, before pool.start
        signals.finished.connect(self._on_node_finished)
        signals.failed.connect(self._on_node_failed)
        signals.logged.connect(self._on_node_logged)

        self._running[node_id] = inflight
        self._started.add(node_id)
        if is_exclusive(node):
            self._exclusive_running = True
        inflight.run = self._open_node_run(node_id)
        self.graph.set_status(node_id, NodeStatus.RUNNING)
        self._plan_done += 1
        self.node_started.emit(node_id, self._plan_done, self._plan_total)
        job = NodeRunnable(
            node_id=node_id,
            source=node.source,
            params=params,
            variables=variables,
            inputs=inputs,
            output_ports=list(node.spec.outputs),
            token=self._token,
            signals=signals,
            reading=inflight.reading,
            lost=inflight.lost,
            reached=inflight.reached,
            asks=node.spec.builtin and not node.forked,
            settle=functools.partial(
                places.settle, node, place=self.graph.place,
                record=self._read_last_time(node)),
        )
        start_job(self.pool, job, signals)
        return None

    def _reading_for(self, node: NodeInstance, params: dict,
                     inputs: dict) -> "sources.Reading":
        """What will keep account of the files this run reads."""
        above = [(nid, read) for nid in self.graph.upstream(node.id)
                 for read in sources.files(self.cache.reads.get(nid))
                 ] if sources.may_write(node, params) else ()
        return sources.reading_for(node, params, inputs, above,
                                   self.graph.date_order, self.graph.place)

    def _read_last_time(self, node: NodeInstance) -> Optional[dict]:
        """The record of what a step read last time. File Operations keeps
        none: the files it moves are those that other steps read."""
        if node.type_id == places._FILE_OPERATIONS:
            return {"reads": [read for node_id in self.graph.nodes for read
                              in sources.files(self._read_before(node_id))]}
        found = self._read_before(node.id)  # its own list: see _keep_reads
        return found and {**found, "reads": list(found["reads"])}

    def _read_before(self, node_id: str) -> Optional[dict]:
        return self.cache.reads.get(node_id) or self.read_before.get(node_id)

    # ------------------------------------------- worker results (GUI thread)

    def _on_node_logged(self, node_id: str, said: Said) -> None:
        lines = said.take()
        # A step that Stop left behind may belong to a flow that has been
        # closed since. Its words have no place among those of this one.
        if node_id in self.graph.nodes:
            self._tell(node_id, lines)

    def _tell(self, node_id: str, lines: list[tuple[str, str]]) -> None:
        self.node_lines.emit(node_id, lines)
        # A window doesn't listen line by line, and is not made to wait for it.
        # Asked by name: QMetaMethod.fromSignal never lets go of the engine.
        if self.receivers(SIGNAL("node_log(QString,QString,QString)")):
            for line, stream in lines:
                self.node_log.emit(node_id, line, stream)

    def _look_at_progress(self) -> None:
        for node_id, inflight in list(self._running.items()):
            self._show_progress(node_id, inflight)

    def _show_progress(self, node_id: str, inflight: "_InFlight") -> None:
        """The last ctx.progress() since the look before, if there was one.

        Onto the model for the canvas — every scene watches the graph's
        events, so a node on a page nobody is looking at costs nothing — and
        out as a signal for the status bar, which wants the run's view of it
        rather than one node's.
        """
        if inflight.reached and self._still_there(inflight):
            fraction = inflight.reached.pop()
            self.graph.set_progress(node_id, fraction)
            self.node_progress.emit(node_id, fraction)

    def _alias_source(self, node_id: str, outputs: dict,
                      handed_in: dict) -> tuple:
        """`(source_node, source_port)` if this node merely re-served a value
        that is already cached, `(None, None)` otherwise.

        Goto, From and Reroute all return their input untouched, so what they
        produce *is* the object sitting in the upstream entry. Saying so is
        worth the few lines: without it one DataFrame behind a link chain is
        counted once per hop in the memory readout, pickled once per hop into
        the side-car cache, and — the part that actually costs RAM — comes
        back as that many independent copies when the project is reopened.

        The test is object identity, not node type. Identity is the thing
        that matters: if it is the same object there is nothing extra to
        account for, whatever produced it, and anything that builds a new
        value fails the test and is cached normally. A frozen node is never
        aliased — a pin has to own what it is pinning, or it would not
        survive the upstream node being edited, which is the whole point of
        it.
        """
        node = self.graph.nodes.get(node_id)
        if node is None or node.frozen or len(outputs) != 1:
            return None, None
        (value,) = outputs.values()
        # A pandas input arrives as a copy-on-write shallow copy (see
        # _read_only_view), so a pass-through node hands back that copy rather
        # than the cached object itself — the identity to test is against
        # what was handed in. Handing it back is not enough on its own: a
        # script that writes `df["year"] = ...` into its input and returns it
        # hands back the same copy, with a column the upstream value does not
        # have. Aliased, its result was never saved and a reopen rebuilt it
        # without the column (issue 8), so it aliases only while untouched.
        handed = handed_in.get(id(value))
        if handed is not None:
            src_node, src_port, token = handed
            if _untouched(value, token):
                return src_node, src_port
            return None, None
        for port in node.spec.inputs:
            conn = self.graph.input_connection(node_id, port.name)
            if conn is None:
                continue
            entry = self.cache.get(conn.src_node)
            # `resident` explicitly: a spilled entry holds no outputs, so it
            # cannot be the identity source of a value in hand. Saying so
            # here keeps this from ever being "fixed" into a load — it runs
            # on every completion of every node, and reading a blob back to
            # answer an identity test would be the most expensive question
            # in the engine.
            if (entry is not None and entry.resident
                    and entry.outputs.get(conn.src_port) is value):
                return conn.src_node, conn.src_port
        return None, None

    def _on_node_finished(self, node_id: str, outputs: dict, wall_time: float) -> None:
        if self._not_ours(node_id):
            return
        # timed in the body, not by decorator: this is a slot on a worker
        # signal, and the engine's connections stay plain bound methods
        with perf.timed("engine: node finished"):
            inflight = self._retire(node_id)
            try:
                if self._still_there(inflight):
                    alias_of, alias_port = self._alias_source(
                        node_id, outputs,
                        inflight.handed_in if inflight is not None else {})
                    self._read_again(node_id, inflight)
                    dropped = self.graph.nodes[node_id].released
                    before = self.cache.reads.get(node_id, {}).get("reads")
                    self._say_where(node_id, inflight)
                    if inflight is not None and inflight.wired_columns:
                        getattr(outputs.get("table"), "attrs", {})[
                            "from_input"] = inflight.wired_columns
                    self._keep(node_id, inflight, outputs, wall_time,
                               alias_of, alias_port)
                    self._keep_reads(node_id, inflight)
                    if (dropped and before != self.cache.reads.get(
                            node_id, {}).get("reads")):
                        # It only ran to have its value back, for a new
                        # reader, and the file moved on after it was looked
                        # at. The other readers were given the older one.
                        self._put_behind([node_id], self.run_flags(),
                                         but=node_id)
                    self.graph.set_status(node_id, NodeStatus.DONE)
                    self.node_succeeded.emit(node_id)
                    self._hold(node_id)
                    if self._on_trial:
                        self._drawn_from_newer(node_id)
                self._close_node_run(inflight, "ok", wall_time, outputs)
            except Exception as exc:
                # The body ran; keeping what it returned is what failed. Its
                # light would otherwise stay blue with nothing to say why.
                self._had_failure = True
                node = self.graph.nodes.get(node_id)
                if node is not None and node.status is NodeStatus.RUNNING:
                    self.graph.set_status(
                        node_id, NodeStatus.ERROR,
                        f"finished, but its result could not be kept: {exc}")
                raise
            finally:
                # Whatever went wrong above, the run moves on. This is a
                # queued slot, so an exception out of it is printed and
                # dropped: skipping these two left the node after this one
                # QUEUED for good and the run with no way to end but Stop.
                # A successor whose input never made it into the cache is
                # refused by _blocking_problem, with a reason. A value held
                # for this node to read (Drop Output) is let go either way.
                self._consumed(node_id)
                self._release_successors(node_id)
                self._dispatch()

    def _keep(self, node_id: str, inflight: "Optional[_InFlight]",
              outputs: dict, wall_time: float, alias_of: "Optional[str]",
              alias_port: "Optional[str]") -> None:
        """Store what a node produced, and say what it is worth."""
        answered = self._answered_the_question(inflight, node_id)
        from_stale = {src for src in self.graph.predecessors(node_id)
                      if src in self._stale}
        with perf.timed("engine: cache set"):
            self.cache.set(node_id, outputs, wall_time,
                           alias_of=alias_of, alias_port=alias_port,
                           stale=not answered or not from_stale <= self._older)
        self.graph.set_released(node_id, False)
        self.graph.nodes[node_id].refused = False
        # a bypassed node has nothing of its own to say
        self.graph.set_lost(node_id,
                            inflight.lost.lines() if inflight else ())
        if self._for_order:     # what is made of this is not as it was
            for nid in (node_id, *self.graph.downstream(node_id)):
                self._for_order.pop(nid, None)
        # it may have run twice in this run, and the first time on something
        # that then moved
        self._stale.discard(node_id)
        self._older.discard(node_id)
        if answered and not from_stale:
            self.graph.mark_clean(node_id)
            if node_id in self._run_aimed:
                self._answered.add(node_id)
            return
        self._stale.add(node_id)
        if answered and from_stale <= self._older:
            self._older.add(node_id)

    def _read_again(self, node_id: str,
                    inflight: "Optional[_InFlight]") -> None:
        """Have a node run once more, if somebody pressed Run while it was
        reading its file and that has been replaced (_look_again), or the
        flow's dates are to be read the other way round by now."""
        reading = inflight.reading if inflight is not None else None
        if reading is not None and sources.other_order(
                reading.record(), self.graph.date_order):
            reading.moved_on = True
        if reading is not None and reading.moved_on:
            self._go_again([node_id], {node_id} | self._pending
                           | self._started | self._running.keys())

    def _say_where(self, node_id: str,
                   inflight: "Optional[_InFlight]") -> None:
        """Before `_keep_reads`: the last record says what is known."""
        if inflight is None or inflight.reading is None:
            return
        known = [read["path"] for read
                 in sources.files(self.cache.reads.get(node_id))]
        found = {named: each for named, each in inflight.reading.led.items()
                 if each.is_news(known)}
        if found:
            self.files_found.emit(node_id, found)

    def _keep_reads(self, node_id: str,
                    inflight: "Optional[_InFlight]") -> None:
        """Take over what the run noted on its worker thread."""
        reading = inflight.reading if inflight is not None else None
        record = reading.record() if reading is not None else None
        if record is None:
            self.cache.reads.pop(node_id, None)
        else:
            self.cache.reads[node_id] = record
        if self.aside is not None:
            self.aside.came_in(node_id)
        self._unconfirmed.pop(node_id, None)
        if reading is None:
            return
        if reading.confirmations:
            self._unconfirmed[node_id] = reading.confirmations
        for above, read, now in reading.written_over:
            reads = self.cache.reads.get(above, {}).get("reads", [])
            for kept in [each for each in reads if each == read]:
                if now is None:
                    reads.remove(kept)
                else:
                    kept["sig"] = now

    def _confirm(self) -> None:
        """The run is over: tell the nodes that asked (sources.when_finished)
        that everything below them got what they handed out.

        Not when anything there is still to run, because it failed, was
        stopped or lay outside this run. What an ordinary Run would leave out
        anyway, switched off or waiting to be asked, does not hold it up. One
        that has to wait is asked about again as the next run ends: a slider
        moved while the last step worked, and it was the slider's own run that
        finished the job. What it had put by for this run it lets go of now
        (sources.give_up).

        On a thread of its own, because telling them means looking at the
        folder they watch, and that may be on a drive that has gone away.
        """
        if not self._unconfirmed or self.more_to_come:
            return
        flags = self.run_flags()
        jobs = []
        for node_id in list(self._unconfirmed):
            node = self.graph.nodes.get(node_id)
            if node is None or node.dirty:
                del self._unconfirmed[node_id]      # it is to run again
                continue
            below = set(self.graph.downstream(node_id))
            if below & set(build_plan(self.graph, below, self.cache, (),
                                      flags)):
                calls = sources.give_up(self._unconfirmed[node_id])
            else:
                calls = self._unconfirmed.pop(node_id)
            jobs.extend((node_id, call) for call in calls)
        if not jobs:
            return

        def report(node_id: str, words: str) -> None:
            self._confirm_words.append((node_id, words))
            self._confirm_failed.emit()

        sources.confirm(jobs, report).wait(CHECK_PATIENCE_S)
        self._on_confirm_failed()       # before the run is called over

    def no_more_to_come(self, ok: bool) -> None:
        """That was the last of the runs that belong together. If something
        went wrong in one of them (not `ok`), what they used up is there again
        for the next."""
        self.more_to_come = False
        if ok:
            self._confirm()
            return
        sources.confirm([(node_id, call) for node_id, calls in
                         self._unconfirmed.items()
                         for call in sources.give_up(calls)],
                        lambda *_said: None)
        self._unconfirmed.clear()

    def _on_confirm_failed(self) -> None:
        while self._confirm_words:
            node_id, words = self._confirm_words.popleft()
            self._tell(node_id, [(words, "stderr")])

    def _on_node_failed(self, node_id: str, error: NodeError) -> None:
        if self._not_ours(node_id, error):
            return
        inflight = self._retire(node_id)
        try:
            self._close_node_run(
                inflight, "cancelled" if error.cancelled else "failed", None)
            if self._still_there(inflight):
                self._had_failure = self._had_failure or not error.cancelled
                self._say_where(node_id, inflight)
                self._read_again(node_id, inflight)     # it may work now
                self.graph.set_status(node_id, NodeStatus.ERROR, error.message,
                                      error)
                # Everything below it leaves the plan, so there is nothing
                # left for _release_successors to release.
                self._prune_downstream(node_id)
                self.node_failed.emit(node_id, error)
        finally:
            self._consumed(node_id)
            self._dispatch()        # as in _on_node_finished

    def _not_ours(self, node_id: str, error=None) -> bool:
        """True for a result the run must not take: an abandoned node's, or
        one that nothing is waiting for.

        A node cannot be abandoned and running at once — _dispatch will not
        start one until its abandoned thread has returned — so membership
        alone says whose result this is, whenever it was posted.
        """
        if node_id in self._abandoned:
            # One that stopped at its check_cancelled() says so, as a
            # stopped node always has; one that finished, or failed on its
            # way out, is not news.
            cancelled = getattr(error, "cancelled", False)
            self._on_abandoned_done(node_id,
                                    "cancelled" if cancelled else None)
            return True
        return node_id not in self._running

    def _answered_the_question(self, inflight: "Optional[_InFlight]",
                               node_id: str) -> bool:
        """Whether the result just handed back still answers what the node
        is being asked. If so, and nothing it was given was out of date, the
        node can be marked clean (_keep).

        **Marking clean is a claim**: "this cached value is what these
        params and these inputs produce". A node dispatched with the filter
        on *April* and finishing after the slicer moved to *May* has not
        earned that claim — and making it anyway is how a quick change
        during a run went missing. The re-run the change asked for is
        deferred until the run in flight ends (`request_run`), and by then
        `build_plan` skips the node for being clean. The chart keeps
        April's numbers, nothing is dirty, and nothing ever says so.

        Two ways to fail it. Something changed under it while it ran: its
        own params, which is the slicer, the slider, the typed cell, or
        anything above it, however far (`NodeInstance.changes` counts both).
        The node above may well have finished, been changed and even run
        again by now, so asking whether it is dirty at this moment would miss
        it. Or the file it read has been replaced, and Run was pressed again
        to say so.

        Something it read may also have been stale when it was handed over,
        which walks the staleness down the branch as each node completes:
        they finish in topological order, so a direct look at the
        predecessors is enough to carry it the whole way.

        A stale node's outputs are still cached: the nodes below it in this
        run have to read *something*, and the honest something is the value
        its inputs actually produced. It stays **dirty**, so the deferred
        re-run picks it up along with everything under it.
        """
        node = self.graph.nodes[node_id]
        if inflight is not None and (
                inflight.changes != node.changes
                or inflight.reading is not None and inflight.reading.moved_on):
            return False
        return True

    def _still_there(self, inflight: "_InFlight") -> bool:
        """Whether the step that was started is still in the flow. It may have
        been deleted, and another may stand in its place under the same id:
        an update of a component does that. That one has not run, so neither
        this result nor this failure is its own."""
        return self.graph.nodes.get(inflight.node_id) is inflight.node

    def _retire(self, node_id: str) -> "Optional[_InFlight]":
        """Take a node off the floor, whatever it finished as."""
        if node_id in self._running:        # its last word on how far it got
            self._show_progress(node_id, self._running[node_id])
        inflight = self._running.pop(node_id, None)
        if not self._running:
            self._exclusive_running = False
        return inflight

    def _finish(self) -> None:
        if not self._active:
            return
        self._active = False
        self._token = None
        self._exclusive_running = False
        # A cancel can land while inputs are still being read back. The run is
        # over either way, and leaving the flag set would make _dispatch a
        # no-op for the *next* run, which would then never start.
        self._warm_remaining.clear()
        self._warm_signals.clear()
        self._stale.clear()
        self._older.clear()
        # a reader that never came — cancelled, or pruned by a failure the
        # bookkeeping did not see — has no claim left on anything
        self.let_go_of_held()
        self._pressure_timer.stop()
        self._progress_timer.stop()
        self._confirm()
        self._close_record()
        self.run_finished.emit(not self._had_failure)
        if self._requested:
            # an edit landed while that run was in flight; now it gets its run
            self._request_timer.start()

    # ----------------------------------------------------------- recording

    def _open_record(self, targets: Iterable[str], plan: list[str],
                     asked: "Optional[Iterable[str]]" = None,
                     flags: "Optional[RunFlags]" = None) -> None:
        rss = self._sampler.rss()
        self._record = RunRecord(rss_start=rss, rss_peak=rss,
                                 workers=self.worker_limit())
        (self._record.skipped_clean, self._record.skipped_frozen,
         self._record.skipped_inactive,
         self._record.skipped_manual) = skipped_summary(
            self.graph, targets, self.cache, plan, asked, flags)
        self._run_started = time.perf_counter()
        if self.sampling_enabled:
            self._sample_timer.start()

    def so_far(self) -> "Optional[tuple[RunRecord, frozenset]]":
        """The record of the run in flight as it stands, and the steps it has
        yet to get through. None between runs."""
        if self._record is None:
            return None
        record = replace(
            self._record, ok=not self._had_failure,
            wall_time=time.perf_counter() - self._run_started)
        return record, frozenset(self._pending).union(self._running)

    def _open_node_run(self, node_id: str) -> "Optional[NodeRun]":
        if self._record is None:
            return None
        node = self.graph.nodes.get(node_id)
        rss = self._sampler.rss()
        # Counting this node itself: "ran alongside 1" would be a confusing
        # way to say "ran on its own".
        concurrent = len(self._running)
        run = NodeRun(
            node_id=node_id,
            label=node.label if node is not None else node_id,
            started=time.perf_counter() - self._run_started,
            rss_start=rss, rss_peak=rss,
            concurrent=concurrent,
        )
        # Everything already in flight is now sharing with one more.
        for other in self._running.values():
            if other.run is not None:
                other.run.concurrent = max(other.run.concurrent, concurrent)
        if self._record is not None:
            self._record.peak_concurrency = max(
                self._record.peak_concurrency, concurrent)
        return run

    def _close_node_run(self, inflight: "Optional[_InFlight]", outcome: str,
                        wall_time: "Optional[float]",
                        outputs: "Optional[dict]" = None) -> None:
        run = inflight.run if inflight is not None else None
        if run is None or self._record is None:
            return
        node_id = run.node_id
        run.outcome = outcome
        # The worker's own measurement when there is one: it brackets the
        # node's code and nothing else, where the clock here would also be
        # charging it for the queued signal that carried the result back.
        run.wall_time = (wall_time if wall_time is not None
                         else max(0.0, time.perf_counter()
                                  - self._run_started - run.started))
        if self.cache.has(node_id):
            entry = self.cache.get(node_id)
            run.output_bytes = entry.memory_bytes
            first = next(iter(entry.outputs), None)
            if first is not None:
                run.summary = entry.summary(first)
        if outputs is not None:
            run.wrote = _files_written(inflight, outputs)
            if inflight.reading is not None:
                run.reports_for = inflight.reading.reports_for
                run.no_report_for = inflight.reading.no_report_for
        self._record.nodes.append(run)
        self.node_closed.emit(run)

    def _close_record(self) -> None:
        record = self._record
        self._record = None
        self._sample_timer.stop()
        if record is None:
            return
        # Appended as they finish, which under concurrency is not the order
        # they started in. The timeline and the table both read as a sequence,
        # so they get one.
        record.nodes.sort(key=lambda run: run.started)
        record.wall_time = time.perf_counter() - self._run_started
        record.ok = not self._had_failure
        self.history.add(record)
        self.run_recorded.emit(record)

    def _sample(self) -> None:
        """One poll of process memory, charged to everyone running.

        The reading is process-wide, so with several nodes in flight there is
        no honest way to split it between them — each is charged the whole
        peak, and NodeRun.concurrent records how many were sharing it so the
        stats panel can say so rather than implying the growth was one node's.
        """
        rss = self._sampler.rss()
        if not rss:
            self._sample_timer.stop()   # unavailable here; stop asking
            return
        if self._record is not None:
            self._record.rss_peak = max(self._record.rss_peak, rss)
        for inflight in self._running.values():
            if inflight.run is not None:
                inflight.run.rss_peak = max(inflight.run.rss_peak, rss)

    # ------------------------------------------------------------ reactions

    # ------------------------------------------------------- drop output

    def _hold(self, node_id: str) -> None:
        """A node just produced its value. With Drop Output off, nothing to
        do. On, the value stays only while a reader in this run has still
        to finish — none left, and it goes at once."""
        node = self.graph.nodes.get(node_id)
        if node is None or not node.drop_output or node_id in self._run_aimed:
            return
        waiting = readers(self.graph, node_id) & (
            self._pending | set(self._running) | self.to_come)
        if waiting:
            self._holding[node_id] = waiting
        else:
            self._release(node_id)

    def _consumed(self, reader: str) -> None:
        """`reader` has finished with whatever it read — ran, failed, or
        left the plan. Any value held only for it can go."""
        for node_id, waiting in list(self._holding.items()):
            waiting.discard(reader)
            if not waiting:
                del self._holding[node_id]
                self._release(node_id)

    def let_go_of_held(self) -> None:
        """Drop what is held for nobody that is still to come."""
        for node_id, waiting in list(self._holding.items()):
            if not waiting & self.to_come:
                del self._holding[node_id]
                self._release(node_id)

    def _release(self, node_id: str) -> None:
        """Drop a not-kept node's value. The node stays clean and green; it
        is marked released so the canvas can say so, and build_plan brings
        it back when a run needs the value again."""
        node = self.graph.nodes.get(node_id)
        if node is None or not node.drop_output:
            return
        if node_id in self.cache.before:
            # Nobody was going to read that one, so it can go now. The node
            # has not run, and says so.
            self.cache.evict(node_id)
            if node.status is NodeStatus.DONE:
                self._put_to_rest(node_id)
            self.output_released.emit(node_id)
            return
        if not self.cache.has(node_id):
            return
        self._let_go(node_id)
        self.graph.set_released(node_id, True)
        self.output_released.emit(node_id)

    def _let_go(self, node_id: str) -> None:
        """Drop a result, and remember it if that was an old one: something
        moved, and what is below has yet to hear of it (_out_of_step)."""
        old = self.graph.nodes[node_id].dirty
        self.cache.evict(node_id)
        if old:
            self.cache.behind.add(node_id)

    def _on_drop_output_changed(self, node_id: str, drop: bool) -> None:
        """Turned on for a node already holding a value: drop it now, or
        after the last reader in the run in flight."""
        if not drop or node_id in self._pending or node_id in self._running:
            return
        if self._active:
            self._hold(node_id)
        else:
            self._release(node_id)

    def _on_dirty_changed(self, node_id: str, dirty: bool) -> None:
        if self.aside is not None:
            self.aside.changed(node_id, dirty, self._keep_results)
        if dirty and node_id in self.graph.nodes:
            # dirty says it all now: the next run computes it either way
            self.graph.set_released(node_id, False)
        if dirty:
            node = self.graph.nodes.get(node_id)
            if node is not None and node.frozen:
                # The pin *is* the cached value, so evicting it here would
                # destroy the thing the freeze exists to protect — and the
                # node would then quietly run again on the next pass, which
                # is the one outcome freezing is meant to rule out. Anything
                # upstream marking it dirty is exactly the case being
                # defended against, not an exception to it.
                return
            if self._keep_results:
                return      # until its replacement arrives: see _refreshing
            self.cache.evict(node_id)
            self.graph.set_lost(node_id, ())

    def _on_frozen_changed(self, node_id: str, frozen: bool) -> None:
        """A freeze keeps the figure on show and has runs work from it. One
        from before an update as well, which they would not do otherwise: from
        here on that is a last result like any other, and out of date."""
        if frozen and self.cache.before.pop(node_id, None) is not None:
            self.cache.behind.add(node_id)

    def _on_dirtied_again(self, node_id: str) -> None:
        """An edit reached a node that was out of date already.

        It may still have its last result on show, kept through a refresh that
        failed. That was the answer to the settings as they were. It goes now,
        as it would from any other node: kept, it would be saved as the answer
        to the new ones.
        """
        if self.aside is not None:
            self.aside.changed(node_id, True, self._keep_results)
        node = self.graph.nodes.get(node_id)
        entry = self.cache.get(node_id)
        if (entry is None or node is None or node.frozen or self._keep_results
                or (entry.stale and self._active)):   # the run still reads it
            return
        self.graph.events.dirty_changed.emit(node_id, True)
