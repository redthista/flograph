"""Which steps the pages of a flow need: what a Refresh of them runs and asks
again, and in what order, and what a pick on one of them may run.

A page needs the steps it shows and all above them. It also needs one that
writes a file which a step above it reads, although no wire says so. That one
is run first, and the step that reads the file only when it is there.

A step that writes or sends is run by a Refresh if a page shows what comes
after it, and by a pick never. Qt-free.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional

from flograph import places, sources
from flograph.core.page_needs import shown, shown_and_above

from . import asking
from .missing import covers


class Flow:
    """A flow as it is at this moment, for the questions asked here. `flags`
    are the engine's RunFlags, `children` what `asking.look_into` found, and
    `has_result` whether a step has one to hand on."""

    def __init__(self, graph, flags,
                 children: Mapping[str, asking.Inside],
                 reads: Optional[Mapping[str, dict]] = None,
                 has_result: Callable[[str], bool] = lambda _id: False
                 ) -> None:
        self.graph, self.flags, self.reads = graph, flags, reads or {}
        self._children, self._has_result = children, has_result
        self._settings = asking.settings_of(graph)

    def stays(self, node_id: str) -> bool:
        """Whether a run hands on what this step has, or nothing, whatever
        there is above it."""
        node = self.graph.nodes[node_id]
        return not self.flags.active(node_id) or not node.bypassed and (
            self.flags.manual(node_id)
            or node.frozen and self._has_result(node_id))

    def leaves_no_file(self, node_id: str) -> bool:
        node, params, child = self._about(node_id)
        return not node.bypassed and asking.leaves_no_file(
            node, params, self.reads.get(node_id), child)

    def is_asked(self, node_id: str) -> bool:
        node, params, child = self._about(node_id)
        return (not asking.is_held(node, self.flags)
                and asking.is_to_be_asked(node, params,
                                          self.reads.get(node_id), child))

    def sends(self, node_id: str) -> bool:
        return asking.sends(*self._about(node_id))

    def writes(self, node_id: str) -> bool:
        """Whether it writes a file, or sends something."""
        node, params, child = self._about(node_id)
        return not node.bypassed and asking.writes(node, params, child)

    def _about(self, node_id: str):
        node = self.graph.nodes[node_id]
        params = self._settings(node)
        return node, params, self._children.get(
            asking.child_flow(node, params))

    # ------------------------------------------------------ files in between

    def _written(self, node_id: str) -> list[str]:
        """The files its settings say it writes."""
        node, params, _child = self._about(node_id)
        return [self._full(path)
                for path in places.written_by(node, params).values()]

    def _read(self, node_id: str) -> list[Mapping[str, Any]]:
        """The files it read last time, and those its settings name. Each of
        them where its name leads now as well: a flow that was moved since
        writes them there."""
        node, params, _child = self._about(node_id)
        found = sources.files(self.reads.get(node_id))
        named = [*found, *sources.planned(node, params, {})]
        return [*found, *({**read, "path": self._full(sources.called(read))}
                          for read in named)]

    def _full(self, path: str) -> str:
        return os.path.expanduser(places.full(path, self.graph.place))

    def writers_of(self, node_ids: Iterable[str],
                   writers: Iterable[str]) -> dict[str, set[str]]:
        """`{step that reads a file: those of the writers that write it}`.
        Not one that comes after it, and so writes back what it read."""
        written: dict[str, list[str]] = {}
        for writer in writers:
            for path in self._written(writer):
                written.setdefault(sources.one_file(path), []).append(writer)
        found: dict[str, set[str]] = {}
        for node_id in node_ids if written else ():
            wrote = {writer for read in self._read(node_id)
                     for path in sources.of_these(read, written)
                     for writer in written[path]}
            if wrote:
                wrote -= {node_id, *self.graph.downstream(node_id)}
            if wrote:
                found[node_id] = wrote
        return found


def written_by_the_flow(graph, path: str) -> list[str]:
    """The steps whose settings say that they write this file, or into this
    folder. By the text alone: the file need not be there yet."""
    spot = places.full(path, graph.place)
    return [node.id for node in graph.nodes.values() if any(
        covers(spot, places.full(written, graph.place)) for written
        in places.written_by(node, node.params).values())]


@dataclass
class Plan:
    """What a Refresh does."""

    #: the steps to bring up to date, one lot after the other. Each has those
    #: before it as well
    stages: list[list[str]] = field(default_factory=list)
    #: those of them to ask again, whether anything says there is news or not
    asked: list[str] = field(default_factory=list)
    #: every step whose news can get to a page
    near: list[str] = field(default_factory=list)
    #: {step that reads a file: the steps that write it}
    after: dict[str, set[str]] = field(default_factory=dict)

    @property
    def steps(self) -> set[str]:
        return set(self.stages[-1]) if self.stages else set()


def plan(flow: Flow, page_ids: Iterable[str]) -> Plan:
    graph = flow.graph
    start = {nid for page_id in page_ids
             for nid in shown(graph, graph.pages[page_id])}
    writers = [nid for nid in graph.nodes if not flow.stays(nid)
               and not graph.nodes[nid].bypassed]
    while True:
        near = _near(flow, start)
        after = flow.writers_of(near, writers)
        more = set().union(*after.values()) - near
        if not more:
            break
        start |= more
    order = graph.topo_order()
    return Plan(_stages(graph, order, graph.with_upstream(start), after),
                [nid for nid in order if nid in near and flow.is_asked(nid)],
                [nid for nid in order if nid in near], after)


def _near(flow: Flow, node_ids: Iterable[str]) -> set[str]:
    """These, and what is above them as far as anything new there gets to
    them: not past a step that stays on the result it has."""
    seen = set(node_ids)
    stack = list(seen)
    while stack:
        node_id = stack.pop()
        if flow.stays(node_id):
            continue
        above = flow.graph.predecessors(node_id) - seen
        seen |= above
        stack.extend(above)
    return seen


def _stages(graph, order: list[str], wanted: set[str],
            after: Mapping[str, set[str]]) -> list[list[str]]:
    """The wanted steps, so that each writer of a file is a stage before the
    step that reads it."""
    level = dict.fromkeys(wanted, 0)
    # once for each file on the longest way, and no more: two steps can each
    # read what the other writes
    for _ in range(len(after) + 1):
        before = dict(level)
        for node_id in order:
            if node_id in wanted:
                level[node_id] = max((
                    level[node_id],
                    *(level[n] for n in graph.predecessors(node_id)),
                    *(level[n] + 1 for n in after.get(node_id, ())
                      if level[n] <= len(after))))
        if level == before:
            break
    return [[nid for nid in order if nid in wanted and level[nid] <= stage]
            for stage in range(max(level.values(), default=0) + 1)]


# ---------------------------------------------------------- a pick on a page

def of_a_pick(flow: Flow, node_ids: Iterable[str], page_ids: Iterable[str],
              can_serve: Callable[[str], bool]) -> tuple[list[str], list[str]]:
    """`(the steps to run, the steps passed over)`, of those that a change on
    a page makes out of date.

    Passed over is what writes or sends, and what comes after it. So is what
    comes after one that is out of date for another reason, unless that
    `can_serve` the result it still has. Left out altogether is what no page
    shows anything of.
    """
    graph = flow.graph
    needed = shown_and_above(graph, page_ids)
    ids = [nid for nid in node_ids if nid in needed]
    changed = set(ids)
    stops = {nid for nid in graph.with_upstream(ids)
             if (nid in changed or graph.nodes[nid].dirty
                 and not can_serve(nid))
             and not flow.stays(nid) and flow.writes(nid)}
    passed = set(stops).union(*map(graph.downstream, stops))
    return ([nid for nid in ids if nid not in passed],
            [nid for nid in ids if nid in passed])


# ------------------------------------------------- for whoever makes the flow

def run_each_time(flow: Flow, page_ids: Iterable[str]) -> list[str]:
    """The steps that every Refresh runs and that somebody may mind: those it
    asks again, and after them those that send something or are paid for."""
    from .check_steps import _ASKS
    graph, found = flow.graph, plan(flow, page_ids)
    asked = set(found.asked)
    below = set().union(*map(graph.downstream, asked)) & found.steps
    return found.asked + [
        nid for nid in graph.topo_order() if nid in below - asked
        and not flow.stays(nid) and not graph.nodes[nid].bypassed
        and (graph.nodes[nid].type_id in _ASKS or flow.sends(nid))]


def never_run(flow: Flow, page_ids: Iterable[str]) -> list[str]:
    """The steps that write or send, and that no page shows anything of."""
    graph, needed = flow.graph, plan(flow, page_ids).steps
    return [nid for nid, node in graph.nodes.items()
            if nid not in needed and flow.flags.active(nid)
            and not node.frozen and flow.writes(nid)]
