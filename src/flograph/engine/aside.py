"""Results that an edit replaces, set aside until it is taken back.

On a page that is only read, a slicer is picked or the wrong file chosen, and
a moment later that is taken back. Either puts all that is below it out of
date, and an edit lets go of what it puts out of date. While an `Aside` is on,
the results go here first, each with what it was made of. `put_back` then gives
every step the one that fits the flow as it is now, and nothing has to run.

A result fits when its step and all above it are set as they were *and* the
steps above have the very results it was made from. So once a source has been
read again, what was set aside below it no longer fits, whatever the settings.
It is still the last good one, and comes back marked out of date.

The engine knows of it by `ExecutionEngine.aside`, which is None unless
somebody has switched this on: for the editing window and for `flograph run`
nothing is different. It lives on the window's thread, as the engine does, and
changes no setting: it only looks at how they are.
"""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Iterable, Mapping, NamedTuple, Optional

from flograph import places, sources
from flograph.core.events import GraphEvents
from flograph.core.graph import Graph
from flograph.core.node import NodeInstance, NodeStatus
from flograph.core.params import _without
from flograph.core.varlinks import env_references

from . import pressure
from .cache import CacheEntry, OutputCache
from .cache_persistence import freeze_fingerprint, node_fingerprint
from .scheduler import _same_every_time

if TYPE_CHECKING:
    from .scheduler import ExecutionEngine

#: Up to this size a result stays in memory, even with a copy in the project
#: file. A page is made of small ones, and has to have them when the drive the
#: file is on is not there.
SMALL = 1 << 20

#: What those made with something picked may take up in memory together. The
#: last one a step had without is kept whatever its size.
ROOM = 512 << 20

#: {step: {setting: its value with nothing picked}}
Settings = Mapping[str, Mapping[str, Any]]


@dataclass(eq=False)
class _Made:
    """What a result was made of."""
    settings: str       # the step and all above it, as they were set
    asked: str          # that, and which results it was given
    answer: str         # which of the possible answers to that this one is
    home: bool          # nothing was picked, on the step or above it
    current: bool       # it was up to date when it was last in its place
    #: (step, port, the result there), if it hands that one's value on
    shares: "Optional[tuple[str, Optional[str], Optional[_Made]]]"
    old: bool = False   # somebody has asked for newer data since


@dataclass(eq=False)
class _Kept:
    """A result, and what is noted beside it in the cache and on its step."""
    made: _Made
    entry: Optional[CacheEntry]         # None where Drop Output let go of it
    loaded: bool
    lost: tuple[str, ...]
    status: tuple
    reads: Optional[dict]
    before: Optional[str]
    unkept: Optional[dict]
    behind: bool


class _Found(NamedTuple):
    """What there is for a step as the flow is set now."""
    node_id: str
    kept: Optional[_Kept]
    here: bool          # it is the one the step has already
    fits: bool
    current: bool
    again: bool         # the step has to run


class AtHome(NamedTuple):
    """The flow with nothing picked, to be saved: `plan_project_save(
    home.graph, home.cache, engine.history)`."""
    graph: Graph
    cache: OutputCache
    #: steps whose result in there is an earlier one, marked out of date
    behind: list[str]
    #: steps that have none
    missing: list[str]


class Aside:
    """Making one switches it on, with the flow as it is now. `picks` is what
    is picked, {step: {setting: its value with nothing picked}}: the caller's
    own, looked at whenever a result comes in. It only decides which results
    are worth keeping longest and what `at_home` puts back."""

    def __init__(self, engine: "ExecutionEngine",
                 picks: Optional[Settings] = None) -> None:
        if engine.aside is not None:
            engine.aside.end()
        self._engine = engine
        self._graph, self._cache = engine.graph, engine.cache
        self._picks: Settings = {}      # as it is now is without, whatever it is
        #: of the results that are in their place
        self._now: dict[str, _Made] = {}
        #: the others, and what is only on show, the newest last. Never two
        #: for the same settings.
        self._kept: dict[str, list[_Kept]] = {}
        #: steps an edit has reached, that have had no result since
        self._reached: set[str] = set()
        #: what `_settings` has worked out
        self._memo: dict[str, str] = {}
        #: put back, and still being read from the project file
        self._arriving: set[str] = set()
        for node_id in self._graph.topo_order():
            self.came_in(node_id)
        if picks is not None:
            self._picks = picks
        engine.aside = self
        self._cache.became_resident.connect(self._arrived)
        self._graph.events.node_removed.connect(self._removed)
        self._graph.events.starts_from_changed.connect(self._leads_elsewhere)

    def end(self) -> None:
        """Switch it off, and let go of everything set aside."""
        if self._engine.aside is self:
            self._engine.aside = None
        self._cache.became_resident.disconnect(self._arrived)
        self._graph.events.node_removed.disconnect(self._removed)
        self._graph.events.starts_from_changed.disconnect(
            self._leads_elsewhere)
        for store in (self._now, self._kept, self._reached, self._memo,
                      self._arriving):
            store.clear()

    # ------------------------------------------------- what the engine tells

    def changed(self, node_id: str, dirty: bool, keeps: bool) -> None:
        """A step has gone out of date, and its result is about to go, or is
        up to date again. `keeps` if somebody only asked for newer data: then
        it holds on to its result."""
        made = self._now.get(node_id)
        if keeps or not dirty:
            if made is not None:
                made.current = not dirty
            if not dirty:
                self._reached.discard(node_id)
            return
        self._memo.pop(node_id, None)
        self._reached.add(node_id)
        self._arriving.discard(node_id)
        if not self._graph.nodes[node_id].frozen:
            self._set_aside(node_id)

    def came_in(self, node_id: str) -> None:
        """A step has a new result."""
        entry = self._cache.get(node_id)
        if entry is not None and entry.stale:
            self._now.pop(node_id, None)    # the question has changed since
            return
        node = self._graph.nodes[node_id]
        settings = _settings(self._graph, node_id, self._memo)
        asked = _asked(self._graph, node_id, settings, self._now)
        above = self._graph.predecessors(node_id)
        self._now[node_id] = _Made(
            settings, asked,
            _digest(asked, _own_part(node, self._cache.reads.get(node_id))),
            home=not self._picks.get(node_id) and all(
                self._now[p].home for p in above if p in self._now),
            current=not node.dirty,
            shares=None if entry is None or entry.alias_of is None
            else (entry.alias_of, entry.alias_port,
                  self._now.get(entry.alias_of)))
        self._reached.discard(node_id)
        self._kept[node_id] = [kept for kept in self._kept.get(node_id, ())
                               if kept.made.settings != settings]
        if places.written_by(node, node.params):
            self._is_old(node_id)       # the file has what is in this one

    def asked_again(self, node_ids: Iterable[str]) -> None:
        """Somebody wants these read again, whether they have changed or not
        (`ExecutionEngine.refresh`)."""
        for node_id in node_ids:
            if not _same_every_time(self._graph.nodes[node_id]):
                self._is_old(node_id)

    def run_starts(self, targets: Iterable[str], pressed: bool) -> None:
        """A run is about to be planned. Whoever presses Run wants the files
        as they are now, and nobody has looked at those of what is set aside.
        """
        if pressed:
            for node_id in self._graph.with_upstream(targets):
                node = self._graph.nodes[node_id]
                if sources.runs_every_time(node):
                    self._is_old(node_id)
                else:
                    self._is_old(node_id, _may_have_changed)
        self.put_back()
        self._make_room()

    def _leads_elsewhere(self) -> None:
        """Names without a folder start from another. No setting says so, and
        the results there are were for the files in the one before."""
        for node_id in places.by_name(self._graph):
            self._is_old(node_id)

    def _is_old(self, node_id: str, test=None) -> None:
        for kept in self._kept.get(node_id, ()):
            if test is None or test(kept.reads):
                kept.made.old = True

    def _removed(self, node_id: str) -> None:
        for store in (self._now, self._kept, self._memo):
            store.pop(node_id, None)
        self._reached.discard(node_id)
        self._arriving.discard(node_id)

    # -------------------------------------------------------- setting aside

    def _set_aside(self, node_id: str) -> None:
        kept = self._in_place(node_id)
        self._now.pop(node_id, None)
        if kept is not None:
            kept.entry = _on_file(kept.entry)
            self._kept[node_id] = [
                each for each in self._kept.get(node_id, ())
                if each.made is not kept.made] + [kept]

    def _in_place(self, node_id: str) -> Optional[_Kept]:
        """The result a step has, as it would be set aside."""
        node, cache = self._graph.nodes[node_id], self._cache
        entry, made = cache.get(node_id), self._now.get(node_id)
        if made is None or (not (node.released and made.current)
                            if entry is None else entry.stale):
            return None
        if entry is not None:
            cache.tell_of_copy(entry.alias_of or node_id)
        failed = node.status is NodeStatus.ERROR
        return _Kept(
            made, entry, loaded=entry is not None and entry.resident,
            lost=node.lost,
            status=(node.status, node.status_message, node.error) if failed
            else (NodeStatus.DONE, node.status_message
                  if node.status is NodeStatus.DONE else ""),
            reads=cache.reads.get(node_id), before=cache.before.get(node_id),
            unkept=cache.unkept.get(node_id), behind=node_id in cache.behind)

    def _make_room(self) -> None:
        """Of what was made with something picked, the oldest goes first. With
        memory short, all goes that taking the picks back can do without."""
        short = self._engine._pressure_level != pressure.CALM
        picked = {n for n, settings in self._picks.items() if settings}
        away = picked.union(*map(self._graph.downstream, picked)) \
            if short else ()
        spare = []
        for node_id, all_kept in self._kept.items():
            home = next((kept for kept in reversed(all_kept)
                         if kept.made.home), None)
            for kept in all_kept:
                kept.entry = _on_file(kept.entry)
                if (kept.entry is not None and kept.entry.resident
                        and (kept is not home
                             or short and node_id not in away)):
                    spare.append((kept.entry.timestamp, node_id, kept))
        room = 0 if short else ROOM
        for _when, node_id, kept in sorted(
                spare, key=lambda each: each[0], reverse=True):
            room -= kept.entry.memory_bytes
            if room < 0:
                self._kept[node_id].remove(kept)

    # ---------------------------------------------------------- putting back

    def put_back(self) -> list[str]:
        """Give each step an edit has reached the result it had for the flow
        as it is set now. Returns the ones that are out of date all the same,
        in the flow's order, for the caller to run (`request_run`).

        A run in flight reads what is in the cache, so until it is over this
        changes nothing. The engine asks again before the next one."""
        if self._engine.running:
            return [node_id for node_id in self._graph.topo_order()
                    if node_id in self._reached]
        if not self._reached:
            return []
        found = self._look(self._graph, self._memo, self._reached)
        self._bring([(each.node_id, each.kept) for each in found
                     if each.kept is not None and not each.here],
                    [each.node_id for each in found if each.current])
        self._reached.difference_update(
            each.node_id for each in found if each.fits and not each.again)
        return [each.node_id for each in found if each.again]

    def show_last(self, node_ids: Iterable[str]) -> list[str]:
        """For steps that are passed over: put the last result they had on
        show again, marked out of date. Returns the ones that had one. With
        nothing picked it is the last from then, if there is one.

        Not during a run, which would take it for a new one. Nor for a step
        that waits to be asked: what is below that works with what it has."""
        if self._engine.running:
            return []
        flags, node_ids = self._engine.run_flags(), set(node_ids)
        picked = any(self._picks.values())
        back = []
        for node_id in self._graph.topo_order():
            if (node_id in node_ids and self._cache.get(node_id) is None
                    and self._graph.nodes[node_id].dirty
                    and not flags.manual(node_id)):
                there = [kept for kept in self._kept.get(node_id, ())
                         if kept.entry is not None]
                home = [kept for kept in there
                        if kept.made.home and not picked]
                back += [(node_id, kept) for kept in (home or there)[-1:]]
        self._bring(back, [])
        for node_id, kept in back:      # a run may put another in its place
            self._kept[node_id].append(kept)
        return [node_id for node_id, _kept in back]

    def _look(self, flow: Graph, memo: dict[str, str],
              wanted: set[str]) -> list[_Found]:
        """What there is for each of these steps in this flow, which is the
        live one or a copy of it, in the flow's order."""
        flags, now = self._engine.run_flags(), dict(self._now)
        found: list[_Found] = []
        again: set[str] = set()
        current: set[str] = set()

        def good(above: str) -> bool:
            node = flow.nodes[above]
            return (above in current or not node.dirty
                    or node.frozen or flags.manual(above)
                    # never had a result: nothing newer has come of it
                    or above not in wanted and self._cache.get(above) is None)

        for node_id in flow.topo_order():
            if node_id not in wanted:
                continue
            node, above = flow.nodes[node_id], flow.predecessors(node_id)
            settings = _settings(flow, node_id, memo)
            asked = _asked(flow, node_id, settings, now)
            here = self._in_place(node_id)
            pinned = node.frozen and here is not None
            there = [kept for kept in (
                here, *(() if pinned
                        else reversed(self._kept.get(node_id, ()))))
                if kept is not None and kept.made.settings == settings]
            best = next((kept for kept in there
                         if kept.made.asked == asked and not kept.made.old
                         and not sources.other_order(
                             kept.reads, flow.date_order)), None)
            kept = here if pinned else best or next(iter(there), None)
            runs = not pinned and (best is None
                                   or not again.isdisjoint(above))
            if runs and not flags.manual(node_id):
                again.add(node_id)
            if (best is not None and not runs and best.made.current
                    and all(map(good, above))):
                current.add(node_id)
            if kept is None:
                now.pop(node_id, None)
            else:
                now[node_id] = kept.made
            found.append(_Found(node_id, kept, kept is here, best is not None,
                                node_id in current, runs))
        return found

    def _bring(self, back: list[tuple[str, _Kept]], current: list[str]) -> None:
        """All of them are in the cache before anybody hears of one: a view of
        one step looks at others too."""
        graph, engine = self._graph, self._engine
        for node_id, kept in back:
            self._set_aside(node_id)        # one that was only on show
            self._kept[node_id].remove(kept)
            self._now[node_id] = kept.made
            if kept.entry is None:
                self._cache.evict(node_id)
            else:
                self._cache.put_back(node_id, kept.entry, *_handed_on(
                    kept.made, self._now))
            _note(self._cache, node_id, kept)
        for node_id, kept in back:
            graph.set_released(node_id, kept.entry is None)
            graph.set_lost(node_id, kept.lost)
        for node_id in current:
            graph.mark_clean(node_id)
        for node_id, kept in back:
            graph.set_status(node_id, *kept.status)
        reading = [node_id for node_id, kept in back
                   if kept.loaded and not self._cache.is_resident(node_id)]
        self._arriving.update(reading)
        for node_id, kept in back:
            if kept.entry is None:
                engine.output_released.emit(node_id)
            elif node_id not in self._arriving:
                engine.node_succeeded.emit(node_id)
        engine.warm_entries(reading)

    def arriving(self) -> set[str]:
        """The steps that `put_back` gave a result which is still being read
        from the file. It may turn out to be gone from there: then the engine
        tells (`cache_load_failed`), and the step has to run after all."""
        return set(self._arriving)

    def _arrived(self, node_id: str) -> None:
        if node_id in self._arriving:
            self._arriving.discard(node_id)
            self._engine.node_succeeded.emit(node_id)

    # --------------------------------------------------------------- saving

    def at_home(self, settings: Optional[Settings] = None) -> AtHome:
        """The flow as it would be with nothing picked, or with these settings
        put back, and the results that belong to it. The live ones are left as
        they are; only that a save has stored a result is known to both.

        A step with no result for that has the last one it had with nothing
        picked: a page is not to open blank because somebody saved. What is
        in `behind` and `missing` is for a run to put right, if it can."""
        flow = _copy_of(self._graph)
        for node_id, params in (
                self._picks if settings is None else settings).items():
            for name, value in params.items():
                flow.set_param(node_id, name, value)
        live, flags = self._cache, self._engine.run_flags()
        found = {each.node_id: each for each in self._look(flow, {}, {
            node_id for node_id, node in flow.nodes.items()
            if node.changes != self._graph.nodes[node_id].changes
            or node_id in self._reached})}
        cache, now = live.copy(), dict(self._now)
        behind, missing = [], []
        for node_id, each in found.items():
            kept, node = each.kept, flow.nodes[node_id]
            if kept is None and not flags.manual(node_id):
                kept = next((k for k in reversed(self._kept.get(node_id, ()))
                             if k.made.home and k.entry is not None), None)
            node.dirty = not each.current
            node.released = kept is not None and kept.entry is None
            node.lost = kept.lost if kept is not None else ()
            _note(cache, node_id, kept)
            if kept is None:
                missing.append(node_id)
            elif each.again:
                behind.append(node_id)
            now[node_id] = kept.made if kept is not None else None
            entry = kept.entry if kept is not None else None
            if entry is not None and entry is not live.get(node_id):
                # nobody else goes by what this one says it re-serves
                entry.alias_of, entry.alias_port = _handed_on(kept.made, now)
            cache.look_at(node_id, entry)
        return AtHome(flow, cache, behind, missing)


# ------------------------------------------------------------------- helpers

class _AsAsked:
    """A flow as its steps are asked, for `node_fingerprint`: without settings
    that only say how something looks, which put nothing out of date, and with
    what a `${env:...}` stands for. That is part of the answer, and never of
    the fingerprint in a file."""

    def __init__(self, graph: Graph) -> None:
        self._graph = graph

    def __getattr__(self, name: str) -> Any:
        return getattr(self._graph, name)

    def node(self, node_id: str) -> NodeInstance:
        node = copy.copy(self._graph.node(node_id))
        node.saved_mark = ""
        params = {}
        for name, value in node.params.items():
            spec = node.spec.param(name)
            if spec is not None and spec.cosmetic:
                continue
            if spec is not None and spec.presentation:
                value = _without(value, spec.presentation) or value
            params[name] = value
        env = {name: self._graph.env.get(name)
               for name in sorted(env_references(node))}
        node.params = {**params, "${env}": env} if env else params
        return node


def _settings(flow: Graph, node_id: str, memo: dict[str, str]) -> str:
    if flow.nodes[node_id].frozen:
        return freeze_fingerprint(_AsAsked(flow), node_id)
    return node_fingerprint(_AsAsked(flow), node_id, memo)


def _asked(flow: Graph, node_id: str, settings: str,
           now: Mapping[str, _Made]) -> str:
    return _digest(settings, sorted(
        (above, now[above].answer if above in now else "")
        for above in flow.predecessors(node_id)))


def _own_part(node: NodeInstance, record: Optional[dict]) -> Any:
    """What a result owes to more than the settings and the results above.

    Nothing, for most of flograph's own steps, or the files it read. A step
    that asks a database, or runs code of somebody's own, can have another
    answer each time it runs."""
    reads = (record or {}).get("reads")
    if node.bypassed or _same_every_time(node):
        return reads
    if (node.type_id.startswith("flograph.io.") and not node.code_override
            and sources.files(record) and not sources.runs_every_time(node)):
        return reads
    return uuid.uuid4().hex


def _may_have_changed(record: Optional[dict]) -> bool:
    """Whether a Run would find something newer than this. Files are not
    looked at, which can take its time."""
    return bool(sources.files(record)) or any(
        sources.state(read) != sources.SAME
        for read in sources.outside(record))


def _on_file(entry: Optional[CacheEntry]) -> Optional[CacheEntry]:
    """A big result that is in the project file as well, as that copy. It is a
    new entry: a save may be writing the old one at this moment."""
    if (entry is None or not entry.resident or entry.stored is None
            or entry.memory_bytes <= SMALL):
        return entry
    return replace(entry, outputs={}, spilled=True)


def _handed_on(made: _Made, now: Mapping[str, Optional[_Made]]
               ) -> tuple[Optional[str], Optional[str]]:
    """The (step, port) whose value this one is, if that is there again."""
    source, port, theirs = made.shares or (None, None, None)
    if theirs is None or now.get(source) is not theirs:
        return None, None
    return source, port


def _note(cache: OutputCache, node_id: str, kept: Optional[_Kept]) -> None:
    """What goes with a result, beside the entry itself."""
    for store, said in (
            (cache.reads, kept and kept.reads),
            (cache.before, kept and kept.before),
            (cache.unkept, kept and kept.unkept)):
        if said is None:
            store.pop(node_id, None)
        else:
            store[node_id] = said
    if kept is not None and kept.behind:
        cache.behind.add(node_id)
    else:
        cache.behind.discard(node_id)


def _copy_of(graph: Graph) -> Graph:
    """The flow once more, to put settings back in. Nobody listens to this
    one, and nothing done to its steps and pages reaches the live one."""
    flow = copy.copy(graph)
    flow.events = GraphEvents()
    flow.nodes = {node_id: copy.copy(node)
                  for node_id, node in graph.nodes.items()}
    for node in flow.nodes.values():
        node.params = dict(node.params)
    flow.pages = {page_id: copy.copy(page)
                  for page_id, page in graph.pages.items()}
    for page in flow.pages.values():
        page.tiles = {tile_id: copy.copy(tile)
                      for tile_id, tile in page.tiles.items()}
    return flow


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(
        parts, sort_keys=True, default=str).encode()).hexdigest()
