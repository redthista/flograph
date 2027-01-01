"""Which source files weren't there when Run looked, and what was made from them.

A run goes on without a file that is gone: the result from the last time it was
read stands. It is worth showing, and it is old, and so is all that was made from
it. The step itself is clean, so nothing on it says so; whoever shows a result
asks here (`core.app_facts.AppState.old`).
"""
from __future__ import annotations

import glob
import weakref
from typing import TYPE_CHECKING, Collection, Iterable, Optional

from flograph import places, sources
from flograph.core.ports import is_flow

if TYPE_CHECKING:
    from .scheduler import ExecutionEngine, SourceCheck


#: What can make other steps old, beside a look at the files and what becomes
#: of a step that lacks one: the wires, and what a step is told to do, by a
#: frame that it stands in as well (events of `GraphEvents`).
_CHANGES = ("node_removed", "connected", "disconnected", "links_changed",
            "frozen_changed", "bypassed_changed", "active_changed",
            "manual_changed", "proposed_changed", "node_moved",
            "item_canvas_changed", "frame_added", "frame_removed",
            "frame_changed")


class MissingFiles:

    def __init__(self, engine: "ExecutionEngine") -> None:
        # An engine is a Qt object: it is to go with its window, and not
        # whenever, and on whatever thread, a circle is cleared away.
        self._there = weakref.ref(engine)
        # {step: (the file, when the step had read it)}: once it has read
        # again, whatever it read is what it shows
        self._gone: dict[str, tuple[str, float]] = {}
        # The two answers, for as long as they hold: every tile of every page
        # asks, each time any step is done.
        self._now: Optional[dict[str, dict[str, str]]] = None
        self._old: Optional[frozenset[str]] = None
        events = engine.graph.events
        for name in _CHANGES:
            getattr(events, name).connect(self._ask_again)
        for event in (events.dirty_changed, events.status_changed):
            event.connect(self._step_changed)

    def _ask_again(self, *_) -> None:
        self._now = self._old = None

    def _step_changed(self, step: str, *_) -> None:
        if step in self._gone:
            self._ask_again()

    def note(self, check: "SourceCheck") -> None:
        """What a look at the files of some steps came to."""
        for step in check.looked:
            self._gone.pop(step, None)
        for step, path in check.missing:
            self._gone.setdefault(step, (path, self._read(step)))
        self._ask_again()

    def forget(self) -> None:
        """Another flow is coming."""
        self._gone.clear()
        self._ask_again()

    def now(self) -> dict[str, dict[str, str]]:
        """`{step: the file it did without, as NodeError.about has it}`, where
        the step still shows what it had before. Not one that was told to keep
        that, nor a file that this flow has put away itself."""
        if self._now is None:
            self._now = self._without() if self._gone else {}
        return self._now

    def _without(self) -> dict[str, dict[str, str]]:
        engine = self._engine
        nodes, active = engine.graph.nodes, engine.run_flags().active
        takers = _take_files_away(engine)
        return {step: self._about(step, path)
                for step, (path, when) in self._gone.items()
                if step in nodes and not nodes[step].dirty
                and not nodes[step].frozen and not nodes[step].bypassed
                and active(step) and self._read(step) == when
                and not any(ran >= when and _takes(engine.graph, node, step,
                                                   path)
                            for node, ran in takers)}

    def old(self) -> frozenset[str]:
        """The steps with a result from such a file."""
        if self._old is None:
            gone = self.now()
            self._old = frozenset(made_from(
                self._engine.graph, gone, self._engine.run_flags())
                if gone else ())
        return self._old

    @property
    def _engine(self) -> "ExecutionEngine":
        return self._there()

    def _about(self, step: str, name: str) -> dict[str, str]:
        graph = self._engine.graph
        reads = (sources.files(self._engine.cache.reads.get(step))
                 or sources.planned(graph.nodes[step],
                                    graph.nodes[step].params, {}))
        read = next((r for r in reads if sources.called(r) == name), {})
        about = {"kind": "file", "name": name,
                 "path": read.get("path", name) if graph.place is None
                 else places.full(name, graph.place)}
        if read.get("kind", sources.FILE) != sources.FILE:
            about["why"] = "empty"          # or gone: it can't be told
        return about

    def _read(self, step: str) -> float:
        return sources.read_when(self._engine.cache.reads.get(step))


#: The operations after which a file isn't there any more.
_TAKES_AWAY = ("move", "rename", "delete")


def _take_files_away(engine: "ExecutionEngine") -> list[tuple]:
    """`[(step, when it ran)]` for the File Operations that have moved or
    deleted files. A file that one of them took after it was read isn't
    missing: orders that are put into a folder "done", say, are meant to be
    gone, and there is nothing newer to read."""
    def ran(node_id: str) -> Optional[float]:
        has = engine.cache.get(node_id)     # None with Drop Output
        return has.timestamp if has else engine.history.last_started(node_id)
    return [(node, when) for node in engine.graph.nodes.values()
            if node.type_id == places._FILE_OPERATIONS
            and node.params.get("operation") in _TAKES_AWAY
            and not node.params.get("dry_run")
            and (when := ran(node.id)) is not None]


def _takes(graph, node, step: str, path: str) -> bool:
    """Whether this File Operations step takes the file that `step` read from
    `path`: by its name, or because `step` hands it on, or one that names the
    file for both."""
    wire = graph.input_connection(node.id, "source")
    if wire is not None:
        return wire.src_node == step or wire.src_node in {
            each.src_node for each in graph.in_connections(step)
            if not is_flow(each.dst_port)}
    taken = str(node.params.get("source") or "").strip()
    one, other = (places.full(each, graph.place) for each in (path, taken))
    return sources.is_path(taken) and (covers(one, other)
                                       or covers(other, one))


def covers(one: str, other: str) -> bool:
    """Whether `one` is the file `other`, or a folder or pattern it is in."""
    return sources.overlaps({
        "kind": sources.GLOB if glob.has_magic(one) else sources.FOLDER,
        "path": one}, other)


def made_from(graph, steps: Iterable[str], flags) -> set[str]:
    """These steps and all that was made from their results. A frozen step, and
    one that runs only when asked, are on the result somebody chose, and so is
    what comes after them. `flags`: engine.scheduler.RunFlags."""
    ahead = list(steps)
    found = set(ahead)
    while ahead:
        for wire in graph.out_connections(ahead.pop()):
            below = wire.dst_node
            if below not in found and not is_flow(wire.dst_port) \
                    and not _stands_alone(graph, below, flags):
                found.add(below)
                ahead.append(below)
    return found


def goes_back_to(graph, step: str, among: Collection[str], flags) -> list[str]:
    """Which of these steps the result of this one was made from, by the rule
    of `made_from`. This one is one of them if it is among them."""
    seen, ahead = {step}, [step]
    while ahead:
        node_id = ahead.pop()
        if _stands_alone(graph, node_id, flags):
            continue
        for wire in graph.in_connections(node_id):
            if wire.src_node not in seen and not is_flow(wire.dst_port):
                seen.add(wire.src_node)
                ahead.append(wire.src_node)
    return [each for each in among if each in seen]


def _stands_alone(graph, node_id: str, flags) -> bool:
    node = graph.nodes.get(node_id)     # a wire can outlast it for a moment
    return node is None or node.frozen or flags.manual(node_id)
