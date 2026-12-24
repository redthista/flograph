"""Run a .flograph project without the GUI:

    flograph run project.flograph
    flograph run project.flograph --var region=North
    python -m flograph.engine.headless project.flograph   # same thing, longhand

The internal ``--capture-output NAME --capture-file PATH`` options return
the value from the named Flow Output node to a Run Flow parent node. They
use a current saved result when available; ``--always-run`` bypasses it.
What the value was read from goes beside it, in ``PATH.reads``, and what the
steps behind it left out, in ``PATH.lost``. ``--date-order day`` (or month) is
the parent's order, for a project that doesn't say.

`--var name=value` overrides what the project's Variables node declares, so
one flow becomes a parameterisable job: the same canvas, run per region or
per date by a scheduler, with nothing edited in between. Repeat the flag for
each variable. A name the flow does not declare is refused rather than
ignored — a typo that silently ran the default would be worse than a stop.
So is one whose step is frozen, switched off or waiting to be asked.

Every node runs, except the ones the app would not run either (flograph
issue #145): a node or a frame that is switched off, and what is frozen or
runs only when asked, which is served from its saved result.

A step that worked and still left something out, such as a date it couldn't
read, says so in a line of its own, and the last line counts them. That is no
failure. Dates like 03/04/2026 are read day first or month first as the file
says; one saved before files did is read as this PC writes its dates, or as
the flow that runs it does.

Exit code 0 if everything that should run ran, 1 if something failed, 2 if
nothing was started. Useful for debugging and for treating a canvas project
as a batch script.
"""
from __future__ import annotations

import json
import sys
from typing import Iterable

from PySide6.QtCore import QCoreApplication

from flograph import sources
from flograph.core import GraphError, NodeRegistry, dates, losses, serialization
from flograph.core.controls import RANGE_PRESETS, as_moment, is_range
from flograph.core.varlinks import (
    ASSIGNMENTS_PARAM, BINDABLE, VariableError, coerce_bound, is_vars,
    parse_assignments, published_name,
)
from flograph.paths import user_data_dir, user_nodes_dir

from . import date_order
from .cache import OutputCache
from .cache_persistence import (
    KeepOut, _dump, load_cached_outputs, lost_for_a_file, reads_behind,
    register_cache, resolve_entries, restore_report, saved_lost, saved_reads,
    stale_frozen,
)
from .scheduler import (
    ExecutionEngine, RunFlags, build_plan, runs_every_time, taken_along,
)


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


def _parents_order(argv: list[str]) -> tuple[list[str], str]:
    """`(the rest of the arguments, the date order of the flow that runs this
    one)`, "" if there is none."""
    if "--date-order" not in argv:
        return argv, ""
    at = argv.index("--date-order")
    order = "".join(argv[at + 1:at + 2])
    if order not in (dates.DAY, dates.MONTH):
        raise ValueError("--date-order is day or month")
    return argv[:at] + argv[at + 2:], order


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
    """Refuse a date that a control would quietly take for today: on the
    canvas nothing else can be put in one, and here anything can be typed."""
    shape = node.spec.control if node.spec.card == "control" else ""
    text = str(raw or "").strip()
    if shape == "datetime" and text and as_moment(text) is None:
        raise VariableError(f"{text!r} is not a date and time (like "
                            "2026-12-31 09:00)")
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
    none to give. (A frozen node without one runs once, as in the app.)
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
    return {n: ("its saved result can't be read" if n in unreadable else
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
    below = len(graph.downstream(node_id))
    gone = len(taken) - 1
    nodes = f"{below} node{'' if below == 1 else 's'} below it"
    what = ("it is" if not gone else f"it and the {nodes} are" if gone == below
            else f"it and {gone} of the {nodes} are")
    return (f"[{graph.nodes[node_id].label}] "
            f"{_held_by(graph, holds, node_id, 'manual')}, and {reason}, so "
            f"{what} left out")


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
            due_to = next(
                (n for n in (node_id, *graph.topo_order())
                 if node_id in causes.get(n, ()) or not flags.active(n)
                 and node_id in {n, *graph.downstream(n)}), node_id)
            why = _held_by(graph, holds, due_to,
                           "manual" if flags.active(due_to) else "active")
            if due_to != node_id:
                why = f"comes after [{graph.nodes[due_to].label}], which {why}"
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


def _saved_output(graph, project: str, stored: _Stored, flags: RunFlags,
                  node_id: str, name: str, order: bool,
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
    reads = _without(saved_reads(project), idle)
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
            state, missing = sources.compare(record)
        except Exception:
            return None         # could not tell
        if state == sources.CHANGED:
            changed = (f"the date has changed since {name!r}"
                       if sources.only_the_date(record) else
                       f"the files behind {name!r} have changed since it")
            print(f"{changed} was saved, so the flow runs again",
                  file=sys.stderr)
            return None
    outputs = load_cached_outputs(graph, project, node_id)
    if outputs is None or "value" not in outputs:
        return None
    if missing:
        print(f"{name!r} was read from a file that isn't there now, so its "
              f"saved value stands: {', '.join(missing)}", file=sys.stderr)
    return outputs, record


def _without(reads: dict[str, dict], node_ids: set[str]) -> dict[str, dict]:
    """These records, with nothing read by the nodes named."""
    return {**reads, **{n: {**reads.get(n, {}), "reads": []}
                        for n in node_ids}}


def _write_reads(record: dict, output_file: str) -> None:
    """Leave what a captured value was read from beside it, so that a parent
    flow can tell when to ask for it again. The value is good without."""
    try:
        with open(output_file + ".reads", "w", encoding="utf-8") as stream:
            json.dump(record, stream)
    except (OSError, TypeError, ValueError) as exc:
        print(f"couldn't note which files the output was read from: {exc}",
              file=sys.stderr)


def _write_lost(graph, node_id: str, output_file: str) -> None:
    """Leave what the steps behind a captured value left out beside it, so
    that the parent flow can say it as well."""
    # It ends up in the parent's file, and is as this flow's own may have it.
    keep_out = KeepOut.of(graph)
    lines = [f"{graph.nodes[n].label}: {line}"
             for n in losses.above(graph).get(node_id, ())
             for line in lost_for_a_file(graph, n, keep_out)]
    try:
        with open(output_file + ".lost", "w", encoding="utf-8") as stream:
            json.dump(lines, stream)
    except OSError as exc:
        print(f"couldn't note what the output leaves out: {exc}",
              file=sys.stderr)


def _say_lost(graph, node_ids: Iterable[str]) -> None:
    """What saved results leave out, as their steps said when they ran."""
    for node_id in node_ids:
        node = graph.nodes[node_id]
        for line in node.lost:
            print(f"[{node.label}] {_LEFT_OUT}: {line}", file=sys.stderr)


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


def main(argv: list[str] | None = None) -> int:
    # Only an app this call made is ours to tear down: flograph.run() inside
    # a program that already has a QCoreApplication must leave it alone.
    owns_app = QCoreApplication.instance() is None
    try:
        return _run(argv)
    finally:
        if owns_app:
            _shut_down_qt()


def _shut_down_qt() -> None:
    """Destroy the QCoreApplication now, while Python is still whole.

    Left to itself, PySide destroys the app from an atexit hook during
    interpreter shutdown, walking every live Qt wrapper on the way. Now and
    then (about 1 run in 2000 under load) one of those wrappers points at a
    C++ object that has already gone, and the process segfaults after the
    flow has finished: exit code -11 for a run that worked (flograph issue
    #129). Waiting for the pool, collecting, and deleting the app here
    leaves that hook nothing to walk.
    """
    import gc

    import shiboken6
    from PySide6.QtCore import QThreadPool

    app = QCoreApplication.instance()
    if app is None:
        return
    QThreadPool.globalInstance().waitForDone()
    gc.collect()
    shiboken6.delete(app)


def _run(argv: list[str] | None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if any(a in ("-h", "--help") for a in argv):
        print(__doc__.strip())
        print("\nInternal output capture: --capture-output NAME --capture-file PATH"
              " [--always-run] [--date-order day|month]")
        return 0
    try:
        argv, parents = _parents_order(argv)
        project, overrides, output_name, output_file, always_run = parse_args(argv)
    except ValueError as exc:
        print(f"{exc}\n\n{__doc__.strip()}", file=sys.stderr)
        return 2

    app = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    registry = NodeRegistry()
    registry.load_builtins()
    registry.load_user_nodes(user_nodes_dir())
    registry.load_installed_packs(user_data_dir())
    try:
        graph = serialization.load(project, registry)
    except Exception as exc:
        # Whatever is wrong with it, nothing was started, and a scheduler
        # must not take that for a step that failed.
        print(f"Can't open {project}. {_why_not_opened(exc)}", file=sys.stderr)
        return 2
    borrowed = bool(parents and not graph.date_order)
    if not graph.date_order:
        graph.set_date_order(parents or date_order.for_this_pc())
        first, day = (("month", "4 March") if graph.date_order == dates.MONTH
                      else ("day", "3 April"))
        by = ("in the flow that runs it" if borrowed
              else "this PC writes them")
        print(f"{project} doesn't say which way round its dates are, so they "
              f"are read {first} first, as {by}: 03/04/2026 is {day}. Open "
              f"and save it in flograph to settle it.", file=sys.stderr)
    for line in graph.dropped_connections:
        print(f"wire left off, it no longer fits its nodes: {line}",
              file=sys.stderr)
    try:
        named, changed = apply_overrides(graph, overrides)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    holds, unknown = frame_members(graph)
    flags = RunFlags(graph, holds)
    stored = _Stored(resolve_entries(graph, project))
    refused = (_not_settable(graph, project, stored, flags, holds, named,
                             changed) if named else [])
    if refused:
        print("\n".join([*refused, "Nothing was run."]), file=sys.stderr)
        return 2
    output_node_id = None
    if output_name is not None:
        matches = [node_id for node_id, node in graph.nodes.items()
                   if node.type_id == "flograph.scripting.flow_output"
                   and str(node.params.get("name", "")).strip() == output_name]
        if len(matches) != 1:
            reason = "was not found" if not matches else "is ambiguous"
            print(f"flow output {output_name!r} {reason}", file=sys.stderr)
            return 1
        output_node_id = matches[0]
        # A saved value is only as current as what fed it, and that can have
        # moved without anything in the flow doing so: a node that reads the
        # outside world every time, or a file replaced under the same name.
        saved = (None if always_run else
                 _saved_output(graph, project, stored, flags, output_node_id,
                               output_name, borrowed))
        if saved is not None:
            outputs, record = saved
            try:
                with open(output_file, "wb") as stream:
                    _dump(outputs["value"], stream)
            except Exception as exc:
                print(f"couldn't capture cached flow output: {exc}",
                      file=sys.stderr)
                return 1
            _write_reads(record, output_file)
            for node_id, lines in saved_lost(project).items():
                if node_id in graph.nodes:
                    graph.set_lost(node_id, lines)
            _write_lost(graph, output_node_id, output_file)
            _say_lost(graph, losses.above(graph).get(output_node_id, ()))
            print(f"using saved output {output_name!r}", file=sys.stderr)
            return 0
    if unknown:
        for frame in unknown:
            print(f'The frame "{frame.title}" '
                  f"{'runs only when asked' if frame.active else 'is switched off'}"
                  f", but this file doesn't say which nodes are in it.",
                  file=sys.stderr)
        # Save never writes to a workflow: it makes a project of it instead.
        save = ("save it once" if project.endswith(".flograph") else
                "export it over the same file (File > Export Workflow)")
        print(f"Nothing was run. Open {project} in flograph and {save}, "
              f"then run it again.", file=sys.stderr)
        return 2
    engine = ExecutionEngine(graph)
    engine.frame_membership = lambda: holds
    reasons = serve_saved(graph, engine.cache, project, stored, flags,
                          wanted=[output_node_id])
    out, causes = left_out(graph, engine.cache, flags)
    for node_id, taken in causes.items():
        print(_why_left_out(graph, holds, node_id, reasons[node_id], taken),
              file=sys.stderr)
    planned = set(build_plan(graph, list(graph.nodes), engine.cache, (), flags))
    served = set(graph.nodes) - planned - out
    moved_on = set(stale_frozen(graph))
    for node_id in filter(served.__contains__, graph.topo_order()):
        if node_id in moved_on:
            why = "is frozen"
        elif node_id in engine.cache.behind:
            why = ("is frozen" if graph.nodes[node_id].frozen else
                   _held_by(graph, holds, node_id, "manual"))
        else:
            continue
        print(f"[{graph.nodes[node_id].label}] {why}, so its saved result "
              f"is used although its settings, or something above it, have "
              f"changed since", file=sys.stderr)
    _say_lost(graph, filter(served.__contains__, graph.topo_order()))

    engine.node_log.connect(
        lambda nid, line, stream:
        print(f"[{graph.nodes[nid].label}] "
              + (f"{_LEFT_OUT}: {line}" if stream == "lost" else line),
              file=sys.stderr if stream in ("stderr", "lost")
              else sys.stdout)
    )
    engine.node_failed.connect(
        lambda nid, err:
        print(f"[{graph.nodes[nid].label}] FAILED: "
              f"{err.by_hand or err.message}", file=sys.stderr)
    )

    ran: set[str] = set()
    failed: set[str] = set()
    engine.node_succeeded.connect(ran.add)
    engine.node_failed.connect(lambda nid, _err: failed.add(nid))

    result: dict[str, bool] = {}

    def on_finished(ok: bool) -> None:
        result["ok"] = ok
        app.quit()

    engine.run_finished.connect(on_finished)
    engine.nothing_to_run.connect(lambda _info: on_finished(True))
    engine.run_all()
    if "ok" not in result:  # nothing to run counts as success
        if not engine.active:
            result["ok"] = True
        else:
            app.exec()
    # A step that uses something up notes down what it used once the run is
    # over, on a thread of its own. Gone before that, and the next run would
    # be given the same files again.
    sources.settle()
    app.processEvents()     # what went wrong with that comes as an event

    missed = planned - ran - failed
    print(_summary(len(graph.nodes), len(ran), len(served), len(out),
                   len(failed), len(missed),
                   sum(bool(graph.nodes[n].lost) for n in ran | served)),
          file=sys.stderr)
    if not result.get("ok") or missed:
        return 1
    if output_node_id is not None:
        if output_node_id in out:
            print(f"flow output {output_name!r} was left out of the run, so "
                  f"there is no value to return", file=sys.stderr)
            return 1
        try:
            outputs = engine.cache.outputs_for(output_node_id)
            if "value" not in outputs:
                raise ValueError("the Flow Output node produced no value")
            with open(output_file, "wb") as stream:
                _dump(outputs["value"], stream)
        except Exception as exc:
            print(f"couldn't capture flow output {output_name!r}: {exc}",
                  file=sys.stderr)
            return 1
        record, _complete = reads_behind(
            graph, _without(engine.cache.reads, served), output_node_id,
            borrowed)
        _write_reads(record, output_file)
        _write_lost(graph, output_node_id, output_file)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
