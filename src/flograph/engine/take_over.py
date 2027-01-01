"""The results that somebody else saved in the file of an open flow, taken
over into this window (flograph issue #239).

They are hung on the steps as opening the file would hang them: each step
only learns where its result lies, and nothing is loaded or run. Whose result
a step has from then on is `whose`, and nothing else decides about that:

* the only one there is, or the one that is up to date: made from what stands
  above the step now;
* where that is so of both, or of none, the newer one.

What stays although it stands below another result now is out of date, and so
is everything below that, down to the last step. Only a step that waits
(frozen, or run when asked) hands on its last result as it is. So no newer
figure is replaced by an older one, no step that had a result is left without,
nothing is run, and nothing counts as up to date that was made from something
else than what is above it.

Which of two is the newer one, the clocks of the two PCs say. That mine is
still the one I saved, and theirs another one, is no sign of it: a flograph
from before this puts what it had from the morning back over mine.

It is done twice. For the file before it is written, on a copy: if that save
fails, nothing in the window is different. And in the window once the file is
there.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from math import inf
from typing import TYPE_CHECKING, Callable, Collection, Iterable, Optional

from flograph import places, sources
from flograph.core import container
from flograph.core.drop_output import settled_on_open
from flograph.core.graph import Graph
from flograph.core.node import NodeStatus

from . import cache_persistence
from .aside import _copy_of
from .cache import CacheEntry, OutputCache, Stored
from .cache_persistence import node_fingerprint
from .check_steps import _ASKS

if TYPE_CHECKING:
    from flograph.core.container import ProjectFile

    from .page_run import Flow
    from .scheduler import ExecutionEngine, RunFlags


@dataclass(eq=False)
class InFile:
    """The flow of this window with the results that a file has for it. A step
    without one, or with one that is out of date, is marked so."""

    graph: Graph
    cache: OutputCache
    #: of the results of this window, those that can't be read any more
    gone: "frozenset[tuple[str, Stored]]" = frozenset()


@dataclass(eq=False)
class Found:
    """The steps for which anything is different, in the order of the flow."""

    #: {step that has the result in the file from now on: is it up to date}
    taken: dict[str, bool] = field(default_factory=dict)
    #: those of them that had another one, or none
    news: list[str] = field(default_factory=list)
    #: steps that keep their own, which is out of date from now on
    behind: list[str] = field(default_factory=list)
    #: steps whose result is neither here nor there
    lost: list[str] = field(default_factory=list)
    #: steps that have the one in the file, now or before
    same: list[str] = field(default_factory=list)

    def out_of_date(self) -> list[str]:
        return [*(n for n, current in self.taken.items() if not current),
                *self.behind, *self.lost]


def in_file(graph: Graph, file: "Optional[ProjectFile]", flags: "RunFlags",
            gone: "Iterable[tuple[str, Stored]]" = ()) -> InFile:
    """What `file` has for this flow. Nothing, without a file."""
    flow, cache = _copy_of(graph), OutputCache()
    others = set() if file is None else _of_other_files(graph, file)
    registered = [] if file is None else cache_persistence.register_cache(
        flow, cache, file, before_update=True,
        only=graph.nodes.keys() - others if others else None)
    current = set(cache_persistence.up_to_date(
        flow, cache, registered)) - others
    late: set[str] = set()      # and handing on what they have all the same
    for node_id in flow.topo_order():
        node = flow.nodes[node_id]
        # One that waits over there need not wait here. Then what was made
        # from its last result is as much out of date as that is.
        node.dirty = node_id not in current or not (
            node.frozen or late.isdisjoint(flow.predecessors(node_id)))
        if node.dirty and cache.get(node_id) is not None and not (
                node.frozen or flags.manual(node_id)):
            late.add(node_id)
    return InFile(flow, cache, frozenset(gone))


def _of_other_files(graph: Graph, file: "ProjectFile") -> set[str]:
    """The steps whose results in `file` are of another file than they would
    read here, as names without a folder start from another one over there,
    and what hangs on them. None, if one of the two isn't known."""
    flow = container.flow_in(container.flow_and_results(file)[0] or b"")
    starts = (flow or {}).get("starts_from"), places.start_to_note(graph)
    own = graph.place.folder if graph.place is not None else ""
    if None in starts or places._key(starts[0] or own) == (
            places._key(starts[1] or own)):
        return set()
    found = {*places.by_name(graph), *(
        step for step, record in cache_persistence.last_reads(
            graph, file).items() for read in sources.files(record)
        if not places.says_where(sources.called(read)))}
    for node_id in graph.topo_order():
        if not graph.nodes[node_id].frozen and not found.isdisjoint(
                graph.predecessors(node_id)):
            found.add(node_id)
    return found


def whose(graph: Graph, cache: OutputCache, there: InFile,
          flags: "RunFlags") -> Found:
    """Whose result each step has from now on, by the rule at the top."""
    results, found = _for_these_settings(graph, cache, there), Found()
    # steps that hand on another one from now on, or one that is out of date
    moved: set[str] = set()
    # {step: when what it hands on from now on was made}, or `inf` if what
    # the file has was made from another one, or if it is out of date itself
    since: dict[str, float] = {}
    for node_id in graph.topo_order():
        node, above = graph.nodes[node_id], graph.predecessors(node_id)
        # then its last result stands, whatever is above it by now
        waits = node.frozen or flags.manual(node_id)
        if node.frozen:
            above = set()       # whatever is there, it is made from none of it
        had, theirs = cache.get(node_id), results.get(node_id)
        mine = None if _is_gone(had, there, node) else had
        follows = not moved.isdisjoint(above)
        clean = node_id in there.graph.nodes and (
            not there.graph.nodes[node_id].dirty)
        fits = theirs is not None and clean and all(
            since[each] <= theirs.timestamp for each in above)
        same = None not in (mine, theirs) and (
            mine.timestamp == theirs.timestamp)
        # It was run and kept no result, but what stands below it did.
        let_go = had is None and not node.dirty
        if theirs is not None and not same and (
                mine is None or (fits, theirs.timestamp)
                > (not node.dirty and not follows, mine.timestamp)):
            found.taken[node_id] = fits
            found.same.append(node_id)
            is_news = not let_go and (
                had is None or had.timestamp != theirs.timestamp)
            if is_news:
                found.news.append(node_id)
            if is_news or follows or not (fits or waits or let_go):
                moved.add(node_id)
            since[node_id] = (theirs.timestamp if fits
                              or waits and not let_go else inf)
            continue
        if had is not None and mine is None and not had.stale:
            found.lost.append(node_id)
        behind = not node.dirty and (
            same and not clean or follows and (
                mine is not None or not clean))
        if behind:
            found.behind.append(node_id)
        if (follows or behind) and not (mine is not None and waits):
            moved.add(node_id)
        if same:
            found.same.append(node_id)
            since[node_id] = (inf if clean and not waits
                              and (node.dirty or behind) else theirs.timestamp)
        elif theirs is not None:
            since[node_id] = inf
        else:
            since[node_id] = max((_made(cache, node_id),
                                  *(since[each] for each in above)))
    _run_there_too(graph, cache, results, found)
    return found


def _for_these_settings(graph: Graph, cache: OutputCache,
                        there: InFile) -> dict[str, CacheEntry]:
    """The results in the file for the steps as they are set here. One that is
    to keep none (Drop Output) isn't given one."""
    # a step this PC doesn't have goes by what the file says it is
    here = {node_id: node.saved_mark
            for node_id, node in there.graph.nodes.items() if node.saved_mark}
    other = dict(here)
    return {node_id: entry for node_id, node in graph.nodes.items()
            if (entry := there.cache.get(node_id)) is not None
            and not (node.drop_output and cache.get(node_id) is None)
            and node_fingerprint(graph, node_id, here)
            == node_fingerprint(there.graph, node_id, other)}


def _is_gone(had: Optional[CacheEntry], there: InFile, node) -> bool:
    """Whether there is nothing to go by in what a step has: it can't be read
    any more, or it is on show until the run that is going has a new one."""
    return had is None or had.stale and not node.frozen or (
        not had.resident and (node.id, had.stored) in there.gone)


def _made(cache: OutputCache, node_id: str) -> float:
    entry = cache.get(node_id)
    if entry is not None:
        return entry.timestamp
    return float((cache.reads.get(node_id) or {}).get("when") or 0.0)


def _run_there_too(graph: Graph, cache: OutputCache,
                   results: dict[str, CacheEntry], found: Found) -> None:
    """A step that reads a password is never saved, but what was made from it
    is. If all of that is news here, the step was run there as well, and what
    it gave here is the older one."""
    below = [node_id for node_id in found.news if found.taken[node_id]]
    seen = set(below)
    stay = {node_id for node_id, node in graph.nodes.items()
            if not (node.dirty or node.frozen or node_id in found.behind
                    or node_id in found.taken)}
    while below:
        for node_id in graph.predecessors(below.pop()):
            if node_id in seen or node_id in results:
                continue
            seen.add(node_id)
            below.append(node_id)
            if (cache.get(node_id) is not None and node_id not in found.behind
                    and not graph.nodes[node_id].dirty
                    and stay.isdisjoint(graph.successors(node_id))):
                found.behind.append(node_id)


# ---------------------------------------------------------------- done with it

def merged(graph: Graph, cache: OutputCache, there: InFile,
           flags: "RunFlags") -> InFile:
    """The flow as a save is to write it. A copy: here nothing is different
    for it."""
    found = whose(graph, cache, there, flags)
    flow, results = _copy_of(graph), cache.copy()

    def put(node_id: str, entry: Optional[CacheEntry], *shares) -> None:
        if entry is not None:
            entry.alias_of, entry.alias_port = shares
        results.look_at(node_id, entry)

    for node_id in graph.nodes:     # not by what is another value there now
        entry = cache.get(node_id)
        if entry is not None and (entry.alias_of in found.news
                                  or entry.alias_of in found.lost):
            results.look_at(node_id, replace(entry, alias_of=None,
                                             alias_port=None))
    _hang(flow, results, there, found, put)
    return InFile(flow, results, there.gone)


def hang(engine: "ExecutionEngine", there: InFile) -> Found:
    """The window has these results from now on. Not during a run, which
    reads what is in the cache."""
    graph, cache = engine.graph, engine.cache
    found = whose(graph, cache, there, engine.run_flags())

    def put(node_id: str, entry: Optional[CacheEntry], *shares) -> None:
        if entry is None:
            cache.evict(node_id)
        else:
            cache.put_back(node_id, entry, *shares)

    with engine._refreshing():
        _hang(graph, cache, there, found, put)
    for node_id in found.taken if engine.aside is not None else ():
        engine.aside.came_in(node_id)
    for node_id in found.taken:
        engine.node_succeeded.emit(node_id)
    return found


def steps_to_run(flow: "Flow", cache: OutputCache, node_id: str,
                 own: "Collection[str]" = ()) -> set[str]:
    """What to run to work out a step from the results there are: itself, and
    what is out of date above it. Nothing at all if one of them reads a source
    or writes to one, is paid for, or does nothing until it is asked. Nor if
    something below one of them counts as up to date: that would come along.
    One of the user's `own` may ask a source: they have changed or refreshed
    what is above it."""
    graph, seen, stack = flow.graph, {node_id}, [node_id]
    found: set[str] = set()
    while stack:
        step = stack.pop()
        node = graph.nodes[step]
        has_one = cache.get(step) is not None
        if flow.stays(step):
            if step == node_id or not has_one:
                return set()
            continue
        if step != node_id and has_one and not node.dirty:
            continue
        if not node.bypassed and (flow.writes(step) or step not in own and (
                flow.leaves_no_file(step) or flow._read(step)
                or node.type_id in _ASKS)):
            return set()
        if node.dirty and any(not graph.nodes[below].dirty
                              for below in graph.successors(step)):
            return set()
        found.add(step)
        above = graph.predecessors(step) - seen
        seen |= above
        stack.extend(above)
    return found


def _hang(graph: Graph, cache: OutputCache, there: InFile, found: Found,
          put: Callable) -> None:
    """All of them are in the cache before anybody hears of one: a view of
    one step looks at others too."""
    for node_id in found.lost:
        put(node_id, None)
    for node_id in found.taken:
        put(node_id, there.cache.get(node_id),
            *_shares(cache, there.cache, node_id))
        _note(cache, there.cache, node_id)
    for node_id in found.same:      # and is read from there from now on
        if (stored := there.cache.get(node_id).stored) is not None:
            cache.get(node_id).stored = stored
    for node_id, node in graph.nodes.items():
        if node_id in there.graph.nodes:
            node.saved_mark = there.graph.nodes[node_id].saved_mark
    for node_id, current in found.taken.items():
        graph.nodes[node_id].refused = False
        graph.set_released(node_id, False)
        graph.set_lost(node_id, there.graph.nodes[node_id].lost)
        if current:
            graph.mark_clean(node_id)
        # one that failed here, and has no newer result by this, still failed
        if current or graph.nodes[node_id].status is not NodeStatus.ERROR:
            graph.set_status(node_id, NodeStatus.DONE)
    for node_id in found.out_of_date():
        if not graph.nodes[node_id].dirty:
            graph.mark_behind(node_id)
    _vouch(graph, cache, there, found)


def _shares(cache: OutputCache, theirs: OutputCache,
            node_id: str) -> tuple[Optional[str], Optional[str]]:
    """The (step, port) whose value this one is, if that is here as well."""
    entry = theirs.get(node_id)
    here, there = cache.get(entry.alias_of), theirs.get(entry.alias_of)
    if None in (here, there) or here.timestamp != there.timestamp:
        return None, None
    return entry.alias_of, entry.alias_port


def _note(cache: OutputCache, theirs: OutputCache, node_id: str) -> None:
    """What goes with a result, beside the entry itself."""
    for store, said in ((cache.reads, theirs.reads),
                        (cache.before, theirs.before)):
        if node_id in said:
            store[node_id] = said[node_id]
        else:
            store.pop(node_id, None)
    cache.unkept.pop(node_id, None)
    if node_id in theirs.behind:
        cache.behind.add(node_id)
    else:
        cache.behind.discard(node_id)


def _vouch(graph: Graph, cache: OutputCache, there: InFile,
           found: Found) -> None:
    """A step that keeps no result (Drop Output) is as it is in the file, if
    all that is made from it is."""
    for node_id in settled_on_open(graph, [
            n for n in found.same if not graph.nodes[n].dirty],
            there.cache.behind) if found.taken else ():
        if cache.get(node_id) is not None:
            continue
        if node_id in there.cache.reads:
            cache.reads[node_id] = there.cache.reads[node_id]
        cache.behind.discard(node_id)
        graph.mark_clean(node_id)
        graph.set_status(node_id, NodeStatus.DONE)
        graph.set_released(node_id, True)
