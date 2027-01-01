"""Run a .flograph project without the GUI:

    flograph run project.flograph
    flograph run project.flograph --var region=North
    python -m flograph.engine.headless project.flograph   # same thing, longhand

The internal ``--capture-output NAME --capture-file PATH`` options return
the value from the named Flow Output node to a Run Flow parent node. They
use a current saved result when available; ``--always-run`` bypasses it.
What the value was read from goes beside it, in ``PATH.reads``, and what the
steps behind it left out, in ``PATH.lost``. ``--date-order day`` (or month) is
the parent's order, for a project that doesn't say. ``--rows FILE`` is how a
Run Flow with a table wired to it has the flow run for each row (``rows_run``).

``--record PATH`` is internal too: whoever looks after a run with nobody there
(``flograph.unattended``) has it written down there as it goes (``runlog``).

`--var name=value` overrides what the project's Variables node declares, so
one flow becomes a parameterisable job: the same canvas, run per region or
per date by a scheduler, with nothing edited in between. Repeat the flag for
each variable. A name the flow does not declare is refused rather than
ignored — a typo that silently ran the default would be worse than a stop.
So is one whose step is frozen, switched off or waiting to be asked. And if
the step then gives something else, because of what is wired into it or of a
slider's limits, the run stops there and says both values.

Every node runs, except the ones the app would not run either (flograph
issue #145): a node or a frame that is switched off, and what is frozen or
runs only when asked, which is served from its saved result.

A step that worked and still left something out, such as a date it couldn't
read, says so in a line of its own, and the last line counts them. That is no
failure. Dates like 03/04/2026 are read day first or month first as the file
says; one saved before files did is read as this PC writes its dates, or as
the flow that runs it does.

Reports are saved as the window saves them, with nothing on the screen. A file
whose name has no folder is read from, and saved in, the folder that the run
was started in.

``--unattended`` is for a run with nobody there. It keeps a record and a log
of the run, and leaves a note beside a report that could not be made again
(``--no-note``: it doesn't).
``--timeout 2h`` (or 90m, or 1h30m) ends it when it takes longer than that.

Exit code 0 if everything that should run ran, 1 if something failed, 2 if
nothing was started. Useful for debugging and for treating a canvas project
as a batch script.
"""
from __future__ import annotations

import atexit
import json
import math
import os
import sys
import weakref
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Callable, Iterable, Optional

from PySide6.QtCore import QCoreApplication, QEventLoop

from flograph import secrets, sources
from flograph.core import (
    GraphError, NodeRegistry, app_facts, dates, losses, serialization,
)
from flograph.core.container import is_project_name
from flograph.core.controls import (
    ALL_LABEL, RANGE_PRESETS, as_moment, as_number, as_offered, colour_value,
    is_range, lines_to_values, selected_values, time_value,
)
from flograph.core.headings import some
from flograph.core.reportlinks import is_reader
from flograph.core.varlinks import (
    ASSIGNMENTS_PARAM, BINDABLE, VariableError, coerce_bound, is_vars,
    parse_assignments, provided_values, published_name,
)
from flograph.paths import user_data_dir, user_nodes_dir

from . import data_read, date_order, report_export, runlog
from .cache import OutputCache
from .cache_persistence import (
    KeepOut, _dump, last_reads, load_cached_outputs, lost_for_a_file,
    reads_behind, reads_by_name, register_cache, resolve_entries,
    restore_report, saved_lost, saved_reads, stale_frozen,
)
from .introspect import control_upstream
from .scheduler import (
    ExecutionEngine, RunFlags, build_plan, runs_every_time, taken_along,
)
from .worker import see_steps_out


class _NoRecord:
    """The record of a run that nobody wants one of."""

    works = False

    def __getattr__(self, _name: str) -> Callable[..., None]:
        return lambda *_args, **_said: None


class _Telling:
    """All that a run says: on the two streams it was started with, and in its
    record if it keeps one. No key gets into either, a character that a
    console doesn't have costs no more than itself, and each line is out
    before the next step can end the process."""

    def __init__(self) -> None:
        # Held on to: while a step runs, something of its own has their place.
        self._streams = sys.stdout, sys.stderr
        self._known: Iterable[str] = ()
        self.record: Any = _NoRecord()
        #: how it went, for the last line of the record
        self.sentence, self.not_reached = "", 0
        self.not_made: list[tuple[str, str]] = []

    def in_utf8(self) -> None:
        """What Run Flow reads the output of its child as, whatever this PC
        writes on a console."""
        for stream in self._streams:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")

    def hide_keys_of(self, graph, given: dict[str, str] = {},
                     also: Iterable[str] = ()) -> frozenset[str]:
        """`given`: the values that came with --var, or are in a row of a
        table, and aren't in it yet. `also`: other secrets in that row. What
        is hidden comes back, as `secrets.spelt` has it."""
        known = secrets.of_a_run(graph, given, also)
        self._known = secrets.spelt(known)
        self.record.hide(known)
        return self._known

    def say(self, text: str, error: bool = True) -> None:
        """Print this, on stderr or on stdout."""
        self._print(secrets.hide_cut(text, self._known), error)

    def pass_on(self, line: str) -> None:
        """A line that the record can't take, for `flograph.unattended`."""
        self._print(line, error=False)

    def _print(self, line: str, error: bool) -> None:
        stream, line = self._streams[error], line + "\n"
        try:
            try:
                stream.write(line)
            except UnicodeEncodeError:
                stream.write(line.encode(stream.encoding, "replace")
                             .decode(stream.encoding))
            stream.flush()
        except (AttributeError, OSError, ValueError):
            pass    # nobody is listening, as under pythonw. The run goes on

    def remark(self, text: str) -> None:
        """Print this, and put it in the log of the run."""
        self.say(text)
        self.record.remark(text)

    def refuse(self, text: str) -> int:
        """Nothing is started, and this is why."""
        self.say(text)
        self.sentence = text
        return 2

    def finish(self, code: int) -> int:
        self.record.finish(code, self.sentence, self.not_reached,
                           self.not_made)
        self.record.close()
        return code


def parse_args(
        argv: list[str]
        ) -> tuple[str, dict[str, str], str | None, str | None, bool]:
    """`(project, vars, output name, output file, always run) or ValueError."""
    project = None
    overrides: dict[str, str] = {}
    output_name = output_file = None
    always_run = False
    rest = list(argv)
    while rest:
        arg = rest.pop(0)
        if arg == "--var":
            if not rest:
                raise ValueError("--var needs a name=value")
            arg = "--var=" + rest.pop(0)
        if arg.startswith("--var="):
            name, sep, value = arg[len("--var="):].partition("=")
            if not sep or not name.isidentifier():
                raise ValueError(f"expected --var name=value, got {arg!r}")
            overrides[name] = value
            continue
        if arg in ("--capture-output", "--capture-file"):
            if not rest:
                raise ValueError(f"{arg} needs a value")
            value = rest.pop(0)
            if not value or value.startswith("-"):
                raise ValueError(f"{arg} needs a value")
            if arg == "--capture-output":
                output_name = value
            else:
                output_file = value
            continue
        if arg.startswith("--capture-output="):
            output_name = arg.partition("=")[2]
            if not output_name:
                raise ValueError("--capture-output needs a value")
            continue
        if arg.startswith("--capture-file="):
            output_file = arg.partition("=")[2]
            if not output_file:
                raise ValueError("--capture-file needs a value")
            continue
        if arg == "--always-run":
            always_run = True
            continue
        if arg.startswith("-"):
            raise ValueError(f"unknown option {arg!r}")
        if project is not None:
            raise ValueError("only one project file at a time")
        project = arg
    if project is None:
        raise ValueError("no project file given")
    if (output_name is None) != (output_file is None):
        raise ValueError("--capture-output and --capture-file must be used together")
    if always_run and output_name is None:
        raise ValueError("--always-run requires output capture")
    return project, overrides, output_name, output_file, always_run


def _take(argv: list[str], option: str) -> tuple[list[str], Optional[str]]:
    """`(the rest of the arguments, what follows this option)`, None if it is
    not among them. For the options that only flograph itself gives."""
    if option not in argv:
        return argv, None
    at = argv.index(option)
    return argv[:at] + argv[at + 2:], "".join(argv[at + 1:at + 2])


def _parents_order(argv: list[str]) -> tuple[list[str], str]:
    """`(the rest of the arguments, the date order of the flow that runs this
    one)`, "" if there is none."""
    argv, order = _take(argv, "--date-order")
    if order not in (None, dates.DAY, dates.MONTH):
        raise ValueError("--date-order is day or month")
    return argv, order or ""


def apply_overrides(graph, overrides: dict[str, str]
                    ) -> tuple[dict[str, str], set[str]]:
    """Rewrite the Variables nodes' text so the overrides take effect.

    Editing the declaration, rather than injecting values further down, is
    what keeps a --var run identical to opening the project and typing the
    value in: same edges, same fingerprints, same everything. So a value the
    project has already is left alone, text and all: anything else would make
    the results saved for it look out of date.

    Returns `({name: the node that sets it}, the nodes this changed)`.
    """
    named: dict[str, str] = {}
    changed: set[str] = set()
    remaining = dict(overrides)
    for node_id, node in graph.nodes.items():
        if not is_vars(node):
            continue
        declared, _ = parse_assignments(node.params.get(ASSIGNMENTS_PARAM))
        applied = {name: remaining.pop(name) for name in list(remaining)
                   if name in declared}
        for name, value in applied.items():
            if len(f"{value}.".splitlines()) > 1:
                # one variable is one line there: the rest would be another
                raise ValueError(f"the variable {name} can't be set: its "
                                 f"value has a line break in it")
        named.update(dict.fromkeys(applied, node_id))
        if all(declared[name] == value for name, value in applied.items()):
            continue
        declared.update(applied)
        changed.add(node_id)
        graph.set_param(node_id, ASSIGNMENTS_PARAM,
                        "\n".join(f"{k} = {v}" for k, v in declared.items()))
    # A named input control is set the way moving it would set it: its
    # value param, in that param's own type — and any held change is
    # dropped, since a command line has no Apply button to press.
    for node_id, node in graph.nodes.items():
        name = published_name(node)
        if not name or name not in remaining or len(node.spec.outputs) != 1:
            continue
        spec = node.spec.param("value")
        raw = remaining.pop(name)
        if raw == ALL_LABEL and node.params.get("all_option"):
            raw = ""        # as when it is picked on the card
        try:
            value = coerce_bound(spec, raw) if spec.type in BINDABLE else raw
            _check_moment(node, raw)
        except VariableError as exc:
            raise ValueError(f"the variable {name} can't be set: {exc}") from None
        named[name] = node_id
        if node.params.get("value") == value:
            continue
        changed.add(node_id)
        graph.set_param(node_id, "value", value)
        if node.params.get("draft"):
            graph.set_param(node_id, "draft", "")
    if remaining:
        names = ", ".join(sorted(remaining))
        raise ValueError(f"no variable named {names} in this project")
    return named, changed


def _check_moment(node, raw: str) -> None:
    """Refuse a date that a control would quietly take for today, a time that
    it would take for midnight and a colour that it would take for blue: on
    the canvas nothing else can be put in one, and here anything can be
    typed."""
    shape = node.spec.control if node.spec.card == "control" else ""
    text = str(raw or "").strip()
    if shape == "datetime" and text and as_moment(text) is None:
        raise VariableError(f"{text!r} is not a date and time (like "
                            "2026-12-31 09:00)")
    if (shape == "time" and text and time_value(text) == "00:00"
            and text.strip("0:")):
        raise VariableError(f"{text!r} is not a time (like 09:30)")
    if shape == "colour" and text and not colour_value(text, ""):
        raise VariableError(f"{text!r} is not a colour (like #3b82f6)")
    if shape == "date_range" and text and not is_range(text):
        raise VariableError(
            f"{text!r} is not a range of dates. Use one of "
            f"{', '.join(RANGE_PRESETS)}, or "
            '["2026-01-01", "2026-12-31"]')


def _why_not_opened(exc: Exception) -> str:
    """What is wrong with a project file, as one plain sentence."""
    if isinstance(exc, FileNotFoundError):
        return "There is no such file."
    if isinstance(exc, OSError):
        return f"{exc.strerror or exc}."
    if isinstance(exc, GraphError):
        words = str(exc)
        return words[:1].upper() + words[1:].rstrip(".") + "."
    return (f"It is not a flograph project, or it is damaged "
            f"({type(exc).__name__}: {exc}).")


class _Stored(dict):
    """What the project has saved, `{node id: its manifest entry}`, with the
    one question a plan asks of a cache."""

    has = dict.__contains__


def frame_members(graph) -> tuple[dict[str, list[str]], list]:
    """`({frame id: node ids}, frames that can't be answered for)`, for the
    frames that are switched off or run only when asked.

    Which nodes a frame reaches is for the canvas to say, and there is none
    here, so the window writes its answer in the file as it saves. A file
    from before it did, or one a script has moved things in since, still
    names what is inside a *folded* frame, noted as it folded, and what is on
    the canvas of a frame turned into a model canvas. For an open one nothing
    does, and going by positions would run, or leave out, the wrong nodes:
    how big a node is drawn is part of the rule.
    """
    known: dict[str, list[str]] = {}
    unknown = []
    for frame in graph.frames.values():
        if frame.active and not frame.manual:
            continue
        if frame.id in graph.frame_holds:
            known[frame.id] = graph.frame_holds[frame.id]
        elif frame.collapsed or frame.own_canvas:
            known[frame.id] = _put_away(graph, frame)
        else:
            unknown.append(frame)
    return known, unknown


def _put_away(graph, frame) -> list[str]:
    """Everything a folded frame or a model canvas stands for, the frames
    inside it included. The window's rule is `scene.frame_reach`."""
    nodes: dict[str, None] = {}
    seen: set[str] = set()
    stack = [frame]
    while stack:
        current = stack.pop()
        if current.id in seen:
            continue
        seen.add(current.id)
        if current.own_canvas:
            nodes.update((node_id, None) for node_id, node in
                         graph.nodes.items()
                         if node.canvas == current.own_canvas)
            stack.extend(inner for inner in graph.frames.values()
                         if inner.canvas == current.own_canvas)
            continue
        nodes.update(dict.fromkeys(current.members))
        stack.extend(graph.frames[inner] for inner in current.member_frames
                     if inner in graph.frames)
    return [node_id for node_id in nodes if node_id in graph.nodes]


def _kept_back(graph, flags: RunFlags) -> set[str]:
    """The nodes a run answers for with a saved result: frozen, or waiting
    to be asked."""
    return {node_id for node_id, node in graph.nodes.items()
            if flags.active(node_id) and not node.bypassed
            and (node.frozen or flags.manual(node_id))}


def serve_saved(graph, cache: OutputCache, project: str, stored: _Stored,
                flags: RunFlags, wanted: Iterable[str] = ()) -> dict[str, str]:
    """Put the saved result of every node that is kept back into `cache`.

    Returns `{node id: why not}` for the ones waiting to be asked that have
    none to give. (A frozen node without one runs once, as in the app, unless
    the one it had isn't what was saved.)
    `wanted` names nodes whose value will be read after the run.

    A result counts as long as the flow above it is as it was saved. Newer
    data above does not spoil it: like the app, a run goes on using the last
    result of a node nobody asked for.
    """
    kept_back = _kept_back(graph, flags)
    if not kept_back:
        return {}
    registered = set(register_cache(graph, cache, project,
                                    only=kept_back & set(stored)))
    kept = kept_back & registered

    unreadable = set()

    def load(node_ids: Iterable[str]) -> bool:
        """Read these back now. A result that turns out to be damaged has to
        be found before the run is planned: afterwards the nodes below it
        would only be passed over."""
        bad = {n for n in node_ids if not cache.materialize(n)}
        for node_id in bad:
            entry = cache.get(cache.blob_source(node_id) or node_id)
            graph.nodes[node_id].refused = bool(entry and entry.refused)
        for node_id in bad:
            cache.forget(node_id)
        kept.difference_update(bad)
        unreadable.update(bad)
        return not bad

    # One that only hands on another node's value takes hold of it now, and
    # that other node's entry goes: it is about to run like the rest.
    load([n for n in kept if cache.get(n).alias_of is not None])
    for node_id in registered - kept:
        cache.forget(node_id)
    while True:
        running = set(build_plan(graph, list(graph.nodes), cache, (), flags))
        if load([n for n in kept if n in wanted
                 or not running.isdisjoint(graph.successors(n))]):
            break

    without = {n for n in kept_back - kept if flags.manual(n)}
    changed = (set(restore_report(graph, project, stored).stale)
               if without else set())
    return {n: ("its result in the file isn't the one that was saved there"
                if graph.nodes[n].refused else
                "its saved result can't be read" if n in unreadable else
                "its settings, or something above it, have changed since its "
                "result was saved" if n in changed else
                "it has no saved result to use")
            for n in without}


def left_out(graph, cache, flags: RunFlags
             ) -> tuple[set[str], dict[str, set[str]]]:
    """`(every node this run leaves out, {a waiting one: what it takes with
    it})`: what is switched off, with all that hangs below it, and what waits
    to be asked with nothing to serve, with what can't run for want of it. Of
    a chain of waiting nodes only the first is named."""
    out: set[str] = set()
    causes: dict[str, set[str]] = {}
    for node_id in graph.topo_order():
        if not flags.active(node_id):
            out |= {node_id, *graph.downstream(node_id)}
        elif (flags.manual(node_id) and not graph.nodes[node_id].bypassed
                and not cache.has(node_id)):
            taken = taken_along(graph, node_id, cache, set(), flags)
            if node_id not in out:
                causes[node_id] = taken
            out |= taken
    return out, causes


def switched_off(graph, flags: RunFlags) -> dict[str, set[str]]:
    """`{a step that is switched off: what goes with it}`: itself and all that
    hangs below it. Of a chain of them only the first is named."""
    causes: dict[str, set[str]] = {}
    gone: set[str] = set()
    for node_id in graph.topo_order():
        if not flags.active(node_id) and node_id not in gone:
            causes[node_id] = {node_id, *graph.downstream(node_id)}
            gone |= causes[node_id]
    return causes


def _held_by(graph, holds: dict[str, list[str]], node_id: str,
             flag: str) -> str:
    """Why a node is switched off, or waits to be asked: `flag` says which."""
    asked = flag == "manual"
    state = "runs only when asked" if asked else "is switched off"
    if graph.nodes[node_id].manual if asked else not graph.nodes[node_id].active:
        return state
    frame = next((graph.frames[f] for f, inside in holds.items()
                  if node_id in inside and (
                      graph.frames[f].manual if asked
                      else not graph.frames[f].active)), None)
    return (state if frame is None else
            f'is in the frame "{frame.title}", which {state}')


def _why_left_out(graph, holds: dict[str, list[str]], node_id: str,
                  reason: str, taken: set[str]) -> str:
    """To go after its name. `reason`: why it has no saved result to give, for
    one that waits to be asked."""
    below = len(graph.downstream(node_id))
    gone = len(taken) - 1
    nodes = f"{below} node{'' if below == 1 else 's'} below it"
    what = ("it is" if not gone else f"it and the {nodes} are" if gone == below
            else f"it and {gone} of the {nodes} are")
    why = _held_by(graph, holds, node_id, "manual" if reason else "active")
    return (f"{why}, and {reason}, so {what} left out" if reason else
            f"{why}, so {what} left out")


def why_not_run(graph, holds: dict[str, list[str]], flags: RunFlags,
                causes: dict[str, set[str]], node_id: str) -> str:
    """Why a run leaves this step out, or takes its saved result, to go after
    its name. `causes` as `left_out` has them."""
    if graph.nodes[node_id].bypassed:
        return "is bypassed"
    due_to = next(
        (n for n in (node_id, *graph.topo_order())
         if node_id in causes.get(n, ()) or not flags.active(n)
         and node_id in {n, *graph.downstream(n)}), node_id)
    why = ("is frozen" if graph.nodes[due_to].frozen
           and flags.active(due_to) and due_to not in causes else
           _held_by(graph, holds, due_to,
                    "manual" if flags.active(due_to) else "active"))
    return (why if due_to == node_id else
            f"comes after [{graph.nodes[due_to].label}], which {why}")


def _not_settable(graph, project: str, stored: _Stored, flags: RunFlags,
                  holds: dict[str, list[str]], named: dict[str, str],
                  changed: set[str]) -> list[str]:
    """A line for each variable this run was given that it would not use,
    because of what its step is set to. Running regardless would answer for
    the value the step had last, and look as if it had worked."""
    out, causes = left_out(graph, stored, flags)
    # what a pinned result says is not what the settings say any more
    pinned = changed.union(stale_frozen(graph))
    lines = []
    for name, node_id in named.items():
        node = graph.nodes[node_id]
        why = ""
        if node_id in out:
            why = why_not_run(graph, holds, flags, causes, node_id)
        elif node.bypassed:
            why = "is bypassed"
        elif flags.manual(node_id):
            if stored[node_id].get("behind"):
                why = _held_by(graph, holds, node_id, "manual")
        elif (node.frozen and node_id in pinned
                # with nothing to serve it runs, and takes the value
                and load_cached_outputs(graph, project, node_id) is not None):
            why = "is frozen"
        if why:
            lines.append(f"The variable {name} can't be set: [{node.label}] "
                         f"{why}.")
    return lines


def _not_as_asked(graph, cache: OutputCache, node_id: str,
                  asked: dict[str, str], outputs: dict) -> list[str]:
    """A line for each variable that this step was given one value for and
    gives another: what is wired into it comes first, or a slider goes no
    further. All that is below would answer for the other one."""
    node = graph.nodes[node_id]
    if not asked or sources.own_code(node):
        return []       # what its own code makes of a value is its own affair
    given = provided_values(node, outputs)
    lines = []
    for name, value in asked.items():
        why = (_wired_over(graph, node, value, given[name]) if is_vars(node)
               else _beyond_control(graph, cache, node, value, given[name])
               if value.strip() else "")    # blank: the control's own default
        if why:
            lines.append(f"The variable {name} was to be {value}, but "
                         f"[{node.label}] {why}")
    return lines


def _wired_over(graph, node, asked: str, given: Any) -> str:
    if asked.strip() == str(given).strip() or _same_number(asked, given):
        return ""
    wires = [graph.input_connection(node.id, port.name)
             for port in node.spec.inputs]
    above = runlog.names_in_words(graph.nodes[wire.src_node].label
                                  for wire in wires if wire is not None)
    return f"gives {given}" + (f": what {above} hands to it comes first."
                               if above else ".")


def _beyond_control(graph, cache: OutputCache, node, asked: str,
                    given: Any) -> str:
    shape, value = node.spec.control, node.params.get("value")
    if shape in ("slider", "number") and not _same_number(value, given):
        return f"gives {given}: its limits and decimals go no further."
    if shape == "date" and str(value) != str(given):
        return f"gives {given}: it has an earliest and a latest date."
    if shape in ("choice", "multi", "list"):
        # wired ones can have been let go of by now (Drop Output)
        options = (control_upstream(graph, cache, node.id).get("options")
                   if graph.input_connection(node.id, "options") else
                   lines_to_values(node.params.get("items")))
        picks = [value] if shape == "choice" else selected_values(asked)
        unknown = [pick for pick in picks if pick and options
                   and as_offered(pick, options) not in options]
        if unknown:
            return (f"has no option {', '.join(unknown)}. It has "
                    f"{some(options)}.")
    return ""


def _same_number(one: Any, other: Any) -> bool:
    return math.isclose(as_number(one, math.nan), as_number(other, math.nan),
                        rel_tol=1e-12)


def _saved_output(graph, project: str, stored: _Stored, flags: RunFlags,
                  node_id: str, name: str, order: bool,
                  say: Callable[[str], None] = lambda _line: None,
                  ) -> "tuple[dict, dict] | None":
    """`(its saved outputs, what they were read from)` for a flow output that
    is still what a run would give, or None if the flow has to run. `order`
    as in `reads_behind`."""
    served = _kept_back(graph, flags) & set(stored)
    behind = {n for n, meta in stored.items() if meta.get("behind")} - served
    if node_id not in stored or node_id in behind:
        return None
    out, _causes = left_out(graph, stored, flags)
    # What a run would not look at again can't make the answer out of date.
    idle = served | out
    above = graph.upstream(node_id) - idle
    missing: list[str] = []
    look = sources.Look(graph.place)
    reads = _without(reads_by_name(graph, saved_reads(project)), idle)
    record, complete = reads_behind(graph, reads, node_id, order)
    if node_id in idle:
        # A run would leave it as it is, whatever has changed above it.
        record = {**record, "reads": []}
    elif (not complete or not above.isdisjoint(behind)
            or any(sources.other_order(reads.get(n), graph.date_order)
                   for n in {node_id, *above} if not graph.nodes[n].bypassed)
            or any(runs_every_time(graph.nodes[n]) for n in above)):
        return None
    else:
        try:
            state, missing = sources.compare(record, look)
        except Exception:
            return None         # could not tell
        if state == sources.CHANGED:
            changed = (f"the files behind {name!r} have changed since it"
                       if not sources.only_the_date(record, look) else
                       f"some rows had failed when {name!r}"
                       if sources.in_part(record) else
                       f"the date has changed since {name!r}")
            say(f"{changed} was saved, so the flow runs again")
            return None
        if any(sources.hands_on_paths(graph.nodes[n])
               and sources.moved(reads.get(n) or {}, look) for n in above):
            say(f"{name!r} may be a path from where this flow was before, so "
                "the flow runs again")
            return None
    outputs = load_cached_outputs(graph, project, node_id)
    if outputs is None or "value" not in outputs:
        return None
    if missing:
        say(f"{name!r} was read from a file that isn't there now, so its "
            f"saved value stands: {', '.join(missing)}")
    record = sources.moved(record, look) or record
    made = {n: meta["timestamp"] for n, meta in stored.items()
            if meta.get("timestamp")}
    return outputs, _read_at(graph, record, data_read.behind_saved(
        graph, saved_reads(project), made, [node_id]))


def _read_at(graph, record: dict, data: data_read.DataRead) -> dict:
    """The record of a flow output, with the time of the oldest thing behind
    it: a database is among them, and says when it was read by its result.
    And with where this flow stands: the one that runs it looks for its files
    as well (`sources`)."""
    base = graph.place.base
    return {**record, "when": data.first or 0.0, "was": list(graph.saved_in),
            **({"start": base} if base != graph.place.folder else {})}


def _without(reads: dict[str, dict], node_ids: set[str]) -> dict[str, dict]:
    """These records, with nothing read by the nodes named."""
    return {**reads, **{n: {**reads.get(n, {}), "reads": []}
                        for n in node_ids}}


def _write_reads(record: dict, output_file: str,
                 say: Callable[[str], None]) -> None:
    """Leave what a captured value was read from beside it, so that a parent
    flow can tell when to ask for it again. The value is good without."""
    try:
        with open(output_file + ".reads", "w", encoding="utf-8") as stream:
            json.dump(record, stream)
    except (OSError, TypeError, ValueError) as exc:
        say(f"couldn't note which files the output was read from: {exc}")


def _write_lost(graph, node_id: str, output_file: str,
                say: Callable[[str], None], moved_on: set[str]) -> None:
    """Leave what the steps behind a captured value left out beside it, so
    that the parent flow can say it as well, and which of them (`moved_on`)
    answered with a saved result that belongs to other settings. Nobody reads
    what this run says of that."""
    # It ends up in the parent's file, and is as this flow's own may have it.
    keep_out = KeepOut.of(graph)
    lines = [f"{graph.nodes[n].label}: {line}"
             for n in losses.above(graph).get(node_id, ())
             for line in lost_for_a_file(graph, n, keep_out)]
    for n in sorted(moved_on & graph.with_upstream([node_id]),
                    key=lambda n: graph.nodes[n].label):
        why, do = (("is frozen", "Unfreeze it there to have it run")
                   if graph.nodes[n].frozen else
                   ("runs only when asked", "Run it there to renew that"))
        lines.append(f"{graph.nodes[n].label}: it {why}, and its saved result "
                     f"belongs to other settings than this run has. {do}")
    try:
        with open(output_file + ".lost", "w", encoding="utf-8") as stream:
            json.dump(lines, stream)
    except OSError as exc:
        say(f"couldn't note what the output leaves out: {exc}")


def _say_lost(graph, tell: _Telling, node_ids: Iterable[str]) -> None:
    """What saved results leave out, as their steps said when they ran."""
    for node_id in node_ids:
        node = graph.nodes[node_id]
        for line in node.lost:
            tell.say(f"[{node.label}] {_LEFT_OUT}: {line}")
            tell.record.lost(node_id, node.label, line)


def _say_served(graph, tell: _Telling, cache: OutputCache, project: str,
                stored: _Stored, holds: dict[str, list[str]], served: set[str],
                planned: set[str]) -> None:
    """Name each step that a saved result answers for, with the day it is
    from, and say if a file it came from has changed since. Not one that only
    steps which don't run either would have asked."""
    moved_on = {*stale_frozen(graph), *cache.behind}
    reads, looked = saved_reads(project), sources.Look(graph.place)
    for node_id in filter(served.__contains__, graph.topo_order()):
        node, below = graph.nodes[node_id], graph.successors(node_id)
        if below and planned.isdisjoint(below) and node_id not in moved_on:
            continue
        made = stored.get(node_id, {}).get("timestamp")
        newer = _newer_file(graph, reads, node_id, made, looked)
        why = ("is frozen" if node.frozen else
               _held_by(graph, holds, node_id, "manual"))
        line = f"[{node.label}] {why}, so its saved result is used"
        if node_id in moved_on:
            line += (" although its settings, or something above it, have "
                     "changed since")
        if made:
            line += (". It is from "
                     f"{runlog.moment_in_words(datetime.fromtimestamp(made))}")
        if newer:
            line += (", and" if made else ", and by now") + (
                " a file it came from has changed since")
        tell.say(line)
        tell.record.used_saved(node_id, node.label, made, newer,
                               node_id in moved_on)


def _newer_file(graph, reads: dict[str, dict], node_id: str,
                made: Optional[float], looked: dict) -> bool:
    """Whether a file that this saved result came from has changed since. For
    a frozen one the steps above it may have read it again already."""
    record, _complete = reads_behind(graph, reads, node_id)
    try:
        state, _missing = sources.compare(
            {"reads": sources.files(record)}, looked)
    except Exception:
        return False            # could not tell
    return state == sources.CHANGED or any(
        saved and made and saved > made for saved in sources.saved_at(record))


def _summary(total: int, ran: int, served: int, out: int, failed: int,
             missed: int, lost: int = 0) -> str:
    """One line that accounts for every node."""
    parts = [f"{ran}/{total} nodes completed"]
    if served:
        parts.append(f"{served} served from "
                     f"{'its saved result' if served == 1 else 'their saved results'}")
    if out:
        parts.append(f"{out} left out")
    if failed:
        parts.append(f"{failed} failed")
    if missed:
        parts.append(f"{missed} not reached")
    if lost:
        parts.append(losses.in_words(lost))
    return ", ".join(parts)


#: before what a step says with ctx.lost
_LEFT_OUT = "left something out"


# ------------------------------------------------------- what Qt is needed for

#: The application that draws, once this process has one: see `_application`.
_drawing: Optional[QCoreApplication] = None


def main(argv: list[str] | None = None) -> int:
    # Only an app this call made is ours to tear down: flograph.run() inside
    # a program that already has a QCoreApplication must leave it alone.
    owns_app = QCoreApplication.instance() in (None, _drawing)
    with _given_back():
        tell = _Telling()
        try:
            return tell.finish(_run(argv, tell))
        finally:
            if owns_app:
                _shut_down_qt()


@contextmanager
def _given_back():
    """A run keeps matplotlib from opening a window: in a step that uses
    pyplot that ended the process without a word. And flograph's own folder is
    named in full, for a Run Flow whose flow is in another one. The program
    that `flograph.run()` is called from gets both back as they were."""
    user_dir = os.environ.get("FLOGRAPH_USER_DIR")
    before = {name: os.environ.get(name)
              for name in ("MPLBACKEND", "FLOGRAPH_USER_DIR")}
    os.environ.setdefault("MPLBACKEND", "Agg")
    if user_dir:
        os.environ["FLOGRAPH_USER_DIR"] = os.path.abspath(user_dir)
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _shut_down_qt(for_good: bool = False) -> None:
    """Destroy the QCoreApplication now, while Python is still whole.

    Left to itself, PySide destroys the app from an atexit hook during
    interpreter shutdown, walking every live Qt wrapper on the way. Now and
    then (about 1 run in 2000 under load) one of those wrappers points at a
    C++ object that has already gone, and the process segfaults after the
    flow has finished: exit code -11 for a run that worked (flograph issue
    #129). Waiting for the pool, collecting, and deleting the app here
    leaves that hook nothing to walk.

    One that draws stays until the process ends (`for_good`): the next
    `flograph.run()` can't draw with another.
    """
    import gc

    import shiboken6
    from PySide6.QtCore import QEvent, QThreadPool

    app = QCoreApplication.instance()
    if app is None:
        return
    QThreadPool.globalInstance().waitForDone()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    gc.collect()
    if app is not _drawing or for_good:
        shiboken6.delete(app)


def _application(draws: bool) -> QCoreApplication:
    """What the engine runs on. It can draw only where the run has a report to
    save: that loads all of Qt's widgets, and wants fonts and, on Linux, the
    graphics libraries."""
    global _drawing
    there = QCoreApplication.instance()
    if draws:
        from flograph.ui.report.no_window import application, delete_web_views
        app = application()
        if app is not None:     # somebody else's may be one that can't
            if there is None:
                _drawing = app
                # the last one first
                atexit.register(_shut_down_qt, for_good=True)
                atexit.register(delete_web_views)
            return app
    return there or QCoreApplication(sys.argv[:1])


def _draws(graph, project: str, stored: _Stored, flags: RunFlags) -> bool:
    """Whether a step will run that draws a report. Its Markdown needs no
    drawing."""
    out, _causes = left_out(graph, stored, flags)
    served = _kept_back(graph, flags) & set(stored)
    return any(
        is_reader(node) and node.type_id != "flograph.io.save_report_markdown"
        and node_id not in out and not node.bypassed
        # a saved result that can't be read makes a frozen step run
        and (node_id not in served
             or load_cached_outputs(graph, project, node_id) is None)
        for node_id, node in graph.nodes.items())


@contextmanager
def _saving_reports(engine: ExecutionEngine, project: str, draws: bool):
    """While this lasts, the steps of this engine that save a report can. One
    that has to be drawn says so itself if nothing here `draws`."""
    graph, there = engine.graph, weakref.ref(engine)
    app_facts.set_provider(
        graph, lambda: app_facts.of_engine(there(), project))
    if draws:
        from flograph.ui.report.node_export import ReportNodeExporter
        exporter = ReportNodeExporter(engine)
        try:
            yield
        finally:
            exporter.close()
        return
    text_only = report_export.markdown_exporter(graph)
    report_export.register(text_only)
    try:
        yield
    finally:
        report_export.unregister(text_only)


# --------------------------------------------------------------------- the run

def _run(argv: list[str] | None, tell: _Telling) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if any(a in ("-h", "--help") for a in argv):
        tell.say(f"{__doc__.strip()}\n\nInternal output capture: "
                 "--capture-output NAME --capture-file PATH [--always-run] "
                 "[--date-order day|month]\nA run for each row of a table: "
                 "--rows FILE [--date-order day|month]", error=False)
        return 0
    try:
        argv, record_file = _take(argv, "--record")
        if record_file is not None:
            tell.in_utf8()
            tell.record = runlog.Writer(os.path.abspath(record_file),
                                        instead=tell.pass_on)
        argv, parents = _parents_order(argv)
        argv, rows_file = _take(argv, "--rows")
        project, overrides, output_name, output_file, always_run = parse_args(argv)
    except ValueError as exc:
        tell.say(f"{exc}\n\n{__doc__.strip()}")
        tell.sentence = str(exc)
        return 2
    if output_file is not None:
        output_file = os.path.abspath(output_file)
    if output_file is not None or rows_file is not None:
        tell.in_utf8()

    registry = NodeRegistry()
    registry.load_builtins()
    registry.load_user_nodes(user_nodes_dir())
    registry.load_installed_packs(user_data_dir())
    try:
        graph = serialization.load(project, registry)
    except Exception as exc:
        # Whatever is wrong with it, nothing was started, and a scheduler
        # must not take that for a step that failed.
        return tell.refuse(f"Can't open {project}. {_why_not_opened(exc)}")
    as_given, project = project, os.path.abspath(project)
    tell.hide_keys_of(graph, overrides)
    borrowed = bool(parents and not graph.date_order)
    if not graph.date_order:
        _settle_date_order(graph, parents, as_given, tell)
    for line in graph.dropped_connections:
        tell.remark(f"wire left off, it no longer fits its nodes: {line}")
    if rows_file is not None:
        from . import rows_run
        return rows_run.run(graph, project, rows_file, borrowed, tell)
    try:
        named, changed = apply_overrides(graph, overrides)
    except ValueError as exc:
        return tell.refuse(str(exc))
    tell.hide_keys_of(graph)    # a password box may have taken one of them
    holds, unknown = frame_members(graph)
    flags = RunFlags(graph, holds)
    stored = _Stored(resolve_entries(graph, project))
    refused = (_not_settable(graph, project, stored, flags, holds, named,
                             changed) if named else [])
    if refused:
        return tell.refuse("\n".join([*refused, "Nothing was run."]))
    #: {a step: what each of its variables was to be}
    asked: dict[str, dict[str, str]] = {}
    for name, node_id in named.items():
        asked.setdefault(node_id, {})[name] = overrides[name]
    output_node_id = None
    if output_name is not None:
        matches = [node_id for node_id, node in graph.nodes.items()
                   if node.type_id == "flograph.scripting.flow_output"
                   and str(node.params.get("name", "")).strip() == output_name]
        if len(matches) != 1:
            reason = "was not found" if not matches else "is ambiguous"
            tell.say(f"flow output {output_name!r} {reason}")
            return 1
        output_node_id = matches[0]
        # A saved value is only as current as what fed it, and that can have
        # moved without anything in the flow doing so: a node that reads the
        # outside world every time, or a file replaced under the same name.
        saved = (None if always_run
                 or _saved_for_another(graph, project, asked) else
                 _saved_output(graph, project, stored, flags, output_node_id,
                               output_name, borrowed, tell.say))
        if saved is not None:
            return _hand_out_saved(graph, tell, project, stored, flags,
                                   output_node_id, output_name, output_file,
                                   *saved)
    if unknown:
        return tell.refuse(_cant_tell_what_is_in(unknown, as_given))

    draws = _draws(graph, project, stored, flags)
    app = _application(draws)
    engine = ExecutionEngine(graph)
    engine.read_before = last_reads(graph, project)
    engine.frame_membership = lambda: holds
    reasons = serve_saved(graph, engine.cache, project, stored, flags,
                          wanted=[output_node_id])
    out, causes = left_out(graph, engine.cache, flags)
    for node_id, taken in causes.items():
        why = _why_left_out(graph, holds, node_id, reasons[node_id], taken)
        tell.say(f"[{graph.nodes[node_id].label}] {why}")
        tell.record.left_out(node_id, graph.nodes[node_id].label, f"it {why}")
    for node_id, taken in switched_off(graph, flags).items():
        why = _why_left_out(graph, holds, node_id, "", taken)
        tell.record.left_out(node_id, graph.nodes[node_id].label, f"it {why}")
    planned = set(build_plan(graph, list(graph.nodes), engine.cache, (), flags))
    served = set(graph.nodes) - planned - out
    _say_served(graph, tell, engine.cache, project, stored, holds, served,
                planned)
    _say_lost(graph, tell, filter(served.__contains__, graph.topo_order()))

    _tell_as_it_goes(engine, tell)
    ran: set[str] = set()
    failed: set[str] = set()
    engine.node_succeeded.connect(ran.add)
    engine.node_failed.connect(lambda nid, _err: failed.add(nid))

    not_as_asked: list[str] = []

    def check_variables(node_id: str) -> None:
        not_as_asked.extend(_not_as_asked(
            graph, engine.cache, node_id, asked.get(node_id, {}),
            engine.cache.outputs_for(node_id)))
        if not_as_asked:
            engine.cancel()     # before anything below it has begun

    engine.node_succeeded.connect(check_variables)

    result: dict[str, bool] = {}
    # A loop of this run's own. The application may be that of the program that
    # called us, and to quit it is to tell that program to end. It also closes
    # the web engine, and on Linux a process that quit twice died there.
    loop = QEventLoop()

    def on_finished(ok: bool) -> None:
        result["ok"] = ok
        loop.quit()

    engine.run_finished.connect(on_finished)
    engine.nothing_to_run.connect(lambda _info: on_finished(True))
    with _saving_reports(engine, project,
                         draws and app.inherits("QApplication")):
        engine.run_all()
        if "ok" not in result:  # nothing to run counts as success
            if not engine.active:
                result["ok"] = True
            else:
                loop.exec()
    if not_as_asked:
        see_steps_out()         # those that ran beside it are not wanted
        tell.say("\n".join([*not_as_asked, "Nothing below it was run."]))
    # A step that uses something up notes down what it used once the run is
    # over, on a thread of its own. Gone before that, and the next run would
    # be given the same files again.
    sources.settle()
    app.processEvents()     # what went wrong with that comes as an event

    missed = planned - ran - failed
    lost = sum(bool(graph.nodes[n].lost) for n in ran | served)
    ok = bool(result.get("ok")) and not missed
    tell.not_reached = len(missed)
    tell.sentence = " ".join(not_as_asked) or _in_a_sentence(
        graph, ran, served, out, failed, missed, lost)
    if ok and record_file is not None and not _made_something(
            graph, tell, holds, flags, causes, ran, planned):
        ok = False
        tell.say(tell.sentence)
    tell.say(_summary(len(graph.nodes), len(ran), len(served), len(out),
                      len(failed), len(missed), lost))
    if not ok:
        return 1
    if output_node_id is None:
        return 0
    if output_node_id in out:
        tell.say(f"flow output {output_name!r} was left out of the run, so "
                 f"there is no value to return")
        return 1
    try:
        outputs = engine.cache.outputs_for(output_node_id)
        if "value" not in outputs:
            raise ValueError("the Flow Output node produced no value")
        with open(output_file, "wb") as stream:
            _dump(outputs["value"], stream)
    except Exception as exc:
        tell.say(f"couldn't capture flow output {output_name!r}: {exc}")
        return 1
    reads, _complete = reads_behind(
        graph, _without(engine.cache.reads, served), output_node_id, borrowed)
    _write_reads(_read_at(graph, reads, data_read.behind(
        graph, engine.cache, [output_node_id])), output_file, tell.say)
    _write_lost(graph, output_node_id, output_file, tell.say,
                served & {*stale_frozen(graph), *engine.cache.behind})
    return 0


def _settle_date_order(graph, parents: Optional[str], project: str,
                       tell: _Telling) -> None:
    """For a project that doesn't say: as the flow that runs it reads dates,
    or else as this PC writes them."""
    graph.set_date_order(parents or date_order.for_this_pc())
    first, day = (("month", "4 March") if graph.date_order == dates.MONTH
                  else ("day", "3 April"))
    by = "in the flow that runs it" if parents else "this PC writes them"
    tell.remark(f"{project} doesn't say which way round its dates are, so "
                f"they are read {first} first, as {by}: 03/04/2026 is "
                f"{day}. Open and save it in flograph to settle it.")


def _hand_out_saved(graph, tell: _Telling, project: str, stored: _Stored,
                    flags: RunFlags, node_id: str, name: str,
                    output_file: str, outputs: dict, record: dict) -> int:
    """Give a flow output's saved value to whoever asked, with what was read
    for it and what the steps behind it left out."""
    try:
        with open(output_file, "wb") as stream:
            _dump(outputs["value"], stream)
    except Exception as exc:
        tell.say(f"couldn't capture cached flow output: {exc}")
        return 1
    _write_reads(record, output_file, tell.say)
    for lost_by, lines in saved_lost(project).items():
        if lost_by in graph.nodes:
            graph.set_lost(lost_by, lines)
    _write_lost(graph, node_id, output_file, tell.say, _kept_back(
        graph, flags) & {*stale_frozen(graph), *(
            n for n, meta in stored.items() if meta.get("behind"))})
    _say_lost(graph, tell, losses.above(graph).get(node_id, ()))
    tell.say(f"using saved output {name!r}")
    return 0


def _cant_tell_what_is_in(frames: list, project: str) -> str:
    """Why a run with one of these can't start, and what puts it right."""
    lines = [f'The frame "{frame.title}" '
             f"{'runs only when asked' if frame.active else 'is switched off'}"
             f", but this file doesn't say which nodes are in it."
             for frame in frames]
    # Save never writes to a workflow: it makes a project of it instead.
    save = ("save it once" if is_project_name(project) else
            "export it over the same file (File > Export Workflow)")
    return "\n".join([*lines, f"Nothing was run. Open {project} in flograph "
                              f"and {save}, then run it again."])


def _saved_for_another(graph, project: str,
                       asked: dict[str, dict[str, str]]) -> bool:
    """Whether what is saved was worked out with another value of a variable
    than was asked for. The run that follows says so."""
    cache = OutputCache()
    return any(
        outputs is not None
        and _not_as_asked(graph, cache, node_id, values, outputs)
        for node_id, values in asked.items()
        for outputs in [load_cached_outputs(graph, project, node_id)])


def _tell_as_it_goes(engine: ExecutionEngine, tell: _Telling) -> None:
    """Say what the steps say, and write down what they do. What is in the log
    of a run is not printed as well: that goes into a file, for a crash, and a
    step that prints for hours would fill the disk with it."""
    graph, record = engine.graph, tell.record

    def on_log(node_id: str, line: str, stream: str) -> None:
        label = graph.nodes[node_id].label
        if stream == "lost":
            tell.say(f"[{label}] {_LEFT_OUT}: {line}")
            record.lost(node_id, label, line)
        else:
            if not record.works:
                tell.say(f"[{label}] {line}", error=stream == "stderr")
            record.says(label, line)

    def on_closed(run) -> None:
        record.ends(run.node_id, run.label, _OUTCOMES.get(
            run.outcome, run.outcome), run.wall_time)
        if run.outcome != "ok":
            return
        for read in sources.files(engine.cache.reads.get(run.node_id)):
            saved = sources.saved_at({"reads": [read]})
            record.read(run.node_id, run.label, read["path"],
                        saved[0] if saved else None, read["sig"])
        for path in run.wrote:
            record.wrote(run.node_id, run.label, path,
                         report=is_reader(graph.nodes[run.node_id])
                         or path in run.reports_for,
                         of=run.reports_for.get(path, ""))
        for of in run.no_report_for:
            record.no_report(run.node_id, run.label, of)

    def on_failed(node_id: str, error) -> None:
        node, words = graph.nodes[node_id], error.by_hand or error.message
        tell.say(f"[{node.label}] FAILED: {words}")
        code = _line_of_code(node, error)
        if code:
            tell.say(f"[{node.label}] {code}")
        record.failed(node_id, node.label, words, error.formatted_tb,
                      node.source)

    def on_started(node_id: str, _at: int, _of: int) -> None:
        if not graph.nodes[node_id].bypassed:   # nothing would end that one
            record.begins(node_id, graph.nodes[node_id].label)

    engine.node_started.connect(on_started)
    engine.node_log.connect(on_log)
    engine.node_closed.connect(on_closed)
    engine.node_failed.connect(on_failed)


#: What the record calls the outcomes of a `NodeRun`
_OUTCOMES = {"ok": "ran"}


def _line_of_code(node, error) -> str:
    """Where in its script a step with code of the user's own stopped."""
    lines = node.source.splitlines()
    at = error.script_line
    if not sources.own_code(node) or not at or at > len(lines):
        return ""
    code = secrets.without_texts(lines[at - 1].strip(), node.source, at)
    return (f"That was at line {at} of its code: "
            f"{code if len(code) <= 200 else code[:200] + '…'}")


# ------------------------------------------------------- how it went, in words

def _steps(number: int) -> str:
    return f"{number} step{'' if number == 1 else 's'}"


def _in_a_sentence(graph, ran, served, out, failed, missed, lost: int) -> str:
    """How the run went, for the end of its record. It has no cell of the data
    in it, as the reason that a step gives may: that is told on its own."""
    if failed:
        names = runlog.names_in_words(
            graph.nodes[n].label for n in graph.topo_order() if n in failed)
        after = (f", and {_steps(len(missed))} after that did not run"
                 if missed else "")
        return f"{names} failed{after}."
    if missed:
        return f"{_steps(len(missed))} did not run."
    words = f"It worked: {_steps(len(ran))} ran"
    if served:
        words += f", {len(served)} used a saved result"
    if out:
        words += f", {len(out)} left out"
    return f"{words}. {losses.in_words(lost)}." if lost else f"{words}."


def _made_something(graph, tell: _Telling, holds: dict[str, list[str]],
                    flags: RunFlags, causes: dict[str, set[str]],
                    ran: set[str], planned: set[str]) -> bool:
    """Whether a run in which nothing failed is of any use: there was nobody
    there to see it. What should have been made or sent and wasn't goes to
    `tell`. For a schedule that is what was to run, and what its maker counted
    on is looked at by `flograph.unattended`; without one it is all that the
    flow has for it."""
    from .outline import products
    makers = products(graph)
    made = {n for n in ran if not graph.nodes[n].bypassed}
    due = makers
    if runlog.read(tell.record.path).schedule:
        due = {n for n in makers & planned if not graph.nodes[n].bypassed}
    left = [n for n in graph.topo_order() if n in due - made]
    tell.not_made = [(n, graph.nodes[n].label) for n in left]
    if makers & made or (made and (not left or any(
            sources.own_code(graph.nodes[n]) for n in made))):
        return True             # with own code nobody can tell
    why = ", ".join(f"[{graph.nodes[n].label}] "
                    f"{why_not_run(graph, holds, flags, causes, n)}"
                    for n in left[:3])
    tell.sentence = f"Nothing was made: {why or 'no step ran'}."
    return False


if __name__ == "__main__":
    raise SystemExit(main())
