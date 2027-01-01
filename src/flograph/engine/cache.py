"""Per-node output cache.

Values are held by reference (nodes must treat inputs as read-only — see the
node contract). What is handed downstream is guarded wherever that is free:
pandas values as copy-on-write shallow copies, containers rebuilt one level
deep, numpy arrays as read-only views, so a node writing to its input cannot
reach back into the entry cached here — see scheduler._read_only_view.

Having an entry and being up to date are two things. An edit evicts what it
puts out of date, but a refresh does not: a node goes on holding its last
result, marked out of date, until there is a new one, and a frozen one or one
waiting to be asked holds it for longer than that. The other way round, Drop
Output lets go of a value once it is read, and its node stays clean.

Some nodes hand their input straight back — Goto, From, Reroute — so several
entries can end up serving one and the same object. Those entries record an
`alias_of`, which is what keeps a single DataFrame from being counted, and
later written to disk, once per hop. It always names an entry that is here and
holds that same value: see `_put` for what happens when one goes.

An entry is *resident* (its values are in memory) or *spilled* (its values are
on disk in the project file and it knows how to get them back). Both are
cached, which is what matters: a value may never simply vanish, but it is free
to be somewhere slower. A spilled entry carries an empty `outputs`, so the many
readers that only want to show a preview see "nothing to show" and leave the
disk alone; the engine calls `outputs_for`, which brings the value back.

This module stays free of I/O: it decides *what* should be in memory, and a
loader supplied by the caller (see set_loader) knows how to read a blob. That
keeps the policy testable without a filesystem and avoids an import cycle with
cache_persistence.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, NamedTuple, Optional

from flograph.core.events import Event


class Stored(NamedTuple):
    """Where the stored copy of a value is, and which value it has to be.

    An alias goes by the one its value came from, unless a save has given it
    one of its own. There may be other outputs in it: `port` is the one the
    alias hands on, and `name` what it calls it.
    """
    path: str                       # the project file
    node_id: str                    # the node it is filed under there
    # Which of the values that node has had: a save gives each a new one.
    # None for a copy from before they were given out, and then `made` has to
    # say it: when the value was computed.
    stamp: Optional[str] = None
    made: Optional[float] = None
    port: Optional[str] = None
    name: Optional[str] = None

    def handed_on(self, port: str, name: str) -> "Stored":
        """The same copy, for an alias of the entry it belongs to."""
        return self._replace(port=self.port or port, name=name)

    def is_as_described(self, stamp: Optional[str],
                        made: Optional[float]) -> bool:
        """Whether what is filed there now, going by what the file says of it,
        is still this copy. Another window may have saved over it. What the
        node was set to says nothing: the same query can have another answer.
        """
        if stamp is not None and self.stamp is not None:
            return stamp == self.stamp
        return made == self.made

    def shares_copy(self, other: Optional["Stored"]) -> bool:
        return other is not None and self[:4] == other[:4]

    def pick(self, outputs: dict[str, Any]) -> dict[str, Any]:
        """This entry's outputs, given all that the copy holds."""
        if self.port is None:
            return outputs
        return {self.name: outputs[self.port]}


@dataclass
class CacheEntry:
    outputs: dict[str, Any]
    wall_time: float                    # seconds spent computing
    timestamp: float = field(default_factory=time.time)
    memory_bytes: int = 0                # estimated size of outputs, computed once at cache time
    # The node this entry is re-serving, if it is not carrying a value of its
    # own: the object here *is* the object cached against `alias_of`, under
    # port `alias_port` there. Set by the engine when a node returns its input
    # untouched. `memory_bytes` stays truthful — it describes the value, and
    # the value is real — so the per-node readout still says how big the thing
    # is; it is the project total that has to stop adding it up twice.
    alias_of: Optional[str] = None
    alias_port: Optional[str] = None
    # Whether the values are on disk rather than in `outputs`. An explicit
    # flag, not "stored is None": a value read back still has its copy.
    # `memory_bytes` keeps describing the value while it is away, on the same
    # principle as an alias — the value is real, it is just not here.
    spilled: bool = False
    # The stored copy of this very value, once there is one: set when a save
    # writes it or when it is registered from a file, and kept when it is
    # loaded. A save that finds that copy in the file it names takes those
    # bytes instead of pickling the value again. It belongs to the entry, not
    # the node: a node that runs again gets a new entry without one, so an old
    # copy can never stand in for a new value. Replaced whole, never changed:
    # a save does that from its own thread.
    stored: Optional[Stored] = None
    # Where the save that is going on has put the value, said before its file
    # is in place: from that moment until `stored` says the same, the old
    # place can hold another value.
    next_stored: Optional[Stored] = None
    # What was stored turned out to be another value than was saved there, and
    # was not used: see cache_persistence.NotAsSaved.
    refused: bool = False
    # Port names, which a spilled entry would otherwise not know: they come
    # from the value, and the value is on disk. Empty for pre-existing
    # side-cars written before the manifest recorded them.
    port_names: tuple[str, ...] = ()
    # {port: column names} for every output that is a DataFrame, on the same
    # principle as `port_names` and for the same reason: the Properties
    # panel's column pickers ask what columns feed a node, and asking the
    # value would mean reading gigabytes off disk to list some strings. So
    # the strings are recorded while the value is in hand and travel in the
    # manifest. None — not {} — for a side-car written before this was
    # recorded: the two have to be told apart, because {} is the honest
    # answer for an entry that carries no frame, while None means "nobody
    # wrote this down" and is the only case worth a disk read.
    column_names: Optional[dict[str, tuple[str, ...]]] = None
    # What the node was given had changed by the time it finished, so this is
    # the answer to an older question. The nodes below it in that run still
    # read it, and it stays on show until the re-run lands, but it must never
    # be saved: the fingerprint it would be saved under is the new question's
    # (flograph issue #143).
    stale: bool = False
    # Which flograph worked this out, and which edition of the step:
    # {"flograph": "0.1.31", "step": "1.6"}. None when it was this session,
    # so one that has it is still the result that was in the file.
    # It stays with the result through every save, so that a file saved again
    # after an update still says which of its results are older than that
    # (flograph issue #156). One that ExecutionEngine.adopt took over has a
    # "was" as well: [[flograph, fingerprint], ...], what it was saved under
    # before that and by which, the oldest first.
    made: Optional[dict[str, Any]] = None

    @property
    def resident(self) -> bool:
        """Whether the values are in memory right now."""
        return not self.spilled

    @property
    def blob(self) -> Optional[str]:
        """The project file a spilled entry has to be read from."""
        return self.stored.path if self.spilled and self.stored else None

    @property
    def out_port(self) -> Optional[str]:
        """What an alias calls the one value it hands on."""
        return self.port_names[0] if self.port_names else self.alias_port

    def fill(self, outputs: dict[str, Any]) -> None:
        """Put the values in, for an entry that was only on disk. `spilled`
        goes last: a save does this from its own thread."""
        self.outputs = outputs
        self.port_names = tuple(outputs)
        self.column_names = column_map(outputs)
        if not self.memory_bytes:
            self.memory_bytes = sum(estimate_size(v) for v in outputs.values())
        self.spilled = False

    def ports(self) -> tuple[str, ...]:
        return tuple(self.outputs) if self.resident else self.port_names

    def columns(self, port: str) -> Optional[tuple[str, ...]]:
        """This port's column names, or None if they are not known without
        reading the value.

        A resident entry answers from the value. A spilled one answers from
        what the manifest recorded — that is the whole point — and returns
        None only for a side-car written before columns were recorded, so a
        caller can decide whether listing them is worth a disk read."""
        if self.resident:
            return column_names_of(self.outputs.get(port))
        if self.column_names is None:
            return None
        return self.column_names.get(port, ())

    def recorded_columns(self) -> Optional[dict[str, tuple[str, ...]]]:
        """The {port: columns} map to write to the manifest, in whatever
        state this entry is in. None only when a spilled entry never had one
        — carried forward as None rather than {} so a re-save does not claim
        to know that an old side-car's entry has no columns."""
        return column_map(self.outputs) if self.resident else self.column_names

    def summary(self, port: str) -> str:
        if not self.resident:
            return "not loaded"
        return summarize(self.outputs.get(port))


class OutputCache:
    def __init__(self) -> None:
        self._entries: dict[str, CacheEntry] = {}
        # {node id: the ids of its aliases}, in the order they came: every
        # edit asks, and looking for them would be a walk of the whole flow
        # for each node it reaches.
        self._aliases: dict[str, dict[str, None]] = {}
        self._loader: Optional[Callable[[CacheEntry], dict[str, Any]]] = None
        # {node id: what it read from outside the flow}, in the form
        # `flograph.sources` describes. Beside the entries rather than in
        # them because it outlives the value: Drop Output lets go of what a
        # node produced, and whether its file has changed since is still
        # worth knowing.
        self.reads: dict[str, dict] = {}
        # The nodes whose result was out of date when the project was saved.
        # Most have it back, and it says so by still being marked out of date;
        # one whose result could not go into the file has nothing else to say
        # it by. Until they next run.
        self.behind: set[str] = set()
        # {node id: the fingerprint its result has in the file}, for the
        # results that were made before an update and may not be what the node
        # would give now. Something to look at, not something to work from: it
        # is on show, marked out of date, and for a run it is not there at all
        # (`has`). A save writes it back as such, until its step has run:
        # under this same fingerprint, as long as nothing above it has.
        self.before: dict[str, str] = {}
        # {node id: the same as CacheEntry.made}, for the nodes that have no
        # result here to say it: Drop Output let go of it, or it could not go
        # into the file. As long as they have not run since the project was
        # opened, and saved with it: a file saved again after an update would
        # otherwise name the new edition of a step that has yet to run.
        self.unkept: dict[str, dict[str, str]] = {}
        # Fired (node_id) when a spilled entry comes back to life. This is
        # the notification the whole lazy-open design was missing: cards are
        # built against a cache where everything is on disk, and without it
        # nothing ever told them when a value they were showing as a
        # placeholder had actually arrived. Fired on the GUI thread — every
        # path that reaches mark_resident ends there.
        self.became_resident = Event()
        # Fired (node_id) each time `outputs_for` finds that a value cannot be
        # read back: the file has been renamed, or saved over by another
        # window. The id is that of the entry the copy belongs to, which for
        # an alias is the one it goes by. Whoever listens is to `lose` it.
        # Fired on the thread that asked. For the window's cache that is the
        # window's: cards, the inspector, reports, Flo's tools and the engine
        # all ask from there. A step that runs a flow of its own has a cache
        # of its own, on its worker thread.
        self.could_not_load = Event()

    def set_loader(
        self, loader: Optional[Callable[[CacheEntry], dict[str, Any]]],
    ) -> None:
        """Supply the "read this value back" function, as
        `loader(entry) -> outputs`: `entry.stored` says where it is.

        Injected rather than imported so this module does no I/O and the
        eviction/residency policy can be tested without a filesystem.
        """
        self._loader = loader

    def set(self, node_id: str, outputs: dict[str, Any], wall_time: float,
            alias_of: Optional[str] = None,
            alias_port: Optional[str] = None,
            stale: bool = False) -> None:
        memory_bytes = sum(estimate_size(v) for v in outputs.values())
        if alias_of not in self._entries:
            alias_of = alias_port = None    # nothing there to share with
        self.behind.discard(node_id)
        self._put(node_id, CacheEntry(
            outputs=outputs, wall_time=wall_time, memory_bytes=memory_bytes,
            alias_of=alias_of, alias_port=alias_port,
            port_names=tuple(outputs),
            column_names=column_map(outputs),
            stale=stale,
        ))

    def _put(self, node_id: str, entry: Optional[CacheEntry]) -> None:
        """Give a node this entry, or none, in place of the one it has. What
        re-served that one goes on holding the value it had.

        It matters when the node below does not follow. A check that refused
        the new figures keeps the last ones it let through, and as an alias it
        was saved, and brought back, as the very figures it had refused. A
        node waiting to be asked goes on handing on its last result after the
        one above it was reset.

        The last of them takes the old entry's place, and the others re-serve
        that one from here on: an edit clears them in the order they came, and
        so the place is handed on once and not once for each. If the old entry
        was an alias too, they all go by what it went by. Each has the value
        in memory or knows where it is stored, so nothing is read from disk
        for this.
        """
        old = self._entries.pop(node_id, None)
        self.before.pop(node_id, None)
        if entry is not None:
            self.unkept.pop(node_id, None)
        elif old is not None and old.made is not None:
            self.unkept[node_id] = old.made     # gone, and still not run
        arrived = {}
        if old is not None:
            if old.alias_of is not None:
                del self._aliases[old.alias_of][node_id]
            aliases = self._aliases.pop(node_id, {})
            heirs = {self._entries[a].alias_port: a for a in aliases}
            for alias_id in aliases:
                alias = self._entries[alias_id]
                port, heir = alias.alias_port, heirs[alias.alias_port]
                if (old.resident and not alias.resident
                        and port in old.outputs):
                    arrived[alias_id] = {alias.out_port: old.outputs[port]}
                if old.alias_of is not None:
                    self._link(alias_id, alias, old.alias_of, old.alias_port)
                elif alias_id != heir:
                    self._link(alias_id, alias, heir,
                               self._entries[heir].out_port)
                else:
                    alias.alias_of = alias.alias_port = None
        if entry is not None:
            self._entries[node_id] = entry
            if entry.alias_of is not None:
                self._link(node_id, entry, entry.alias_of, entry.alias_port)
        for alias_id, outputs in arrived.items():
            self.mark_resident(alias_id, outputs)

    def _link(self, alias_id: str, entry: CacheEntry, node_id: str,
              port: Optional[str]) -> None:
        entry.alias_of, entry.alias_port = node_id, port
        self._aliases.setdefault(node_id, {})[alias_id] = None

    def register_spilled(
        self, node_id: str, blob: Optional[str], wall_time: float,
        memory_bytes: int = 0, port_names: tuple[str, ...] = (),
        alias_of: Optional[str] = None, alias_port: Optional[str] = None,
        column_names: Optional[dict[str, tuple[str, ...]]] = None,
        blob_id: Optional[str] = None,
        timestamp: Optional[float] = None,
        made: Optional[dict[str, str]] = None,
        before: Optional[str] = None,
    ) -> None:
        """Record that a node's outputs are cached, on disk, and not loaded.

        This is what opening a project does instead of unpickling everything:
        the node counts as clean, nothing is allocated, and the value comes
        back when something actually needs it.

        `blob` is the project file it is in, under this node's id. None for an
        alias, which owns no blob and goes by the entry named by `alias_of`:
        that one has to be registered first.

        `column_names` stays None for a side-car that never recorded them —
        the one case where listing a spilled entry's columns still costs a
        read (see CacheEntry.columns).

        `before` is the fingerprint of a result from before an update, which
        is only there to be looked at: see `OutputCache.before`.
        """
        entry = CacheEntry(
            outputs={}, wall_time=wall_time, memory_bytes=memory_bytes,
            alias_of=alias_of, alias_port=alias_port,
            spilled=True, port_names=tuple(port_names),
            column_names=column_names, made=made,
            # when the value was computed, not when the project was opened
            **({"timestamp": timestamp} if timestamp else {}),
        )
        source = self._entries.get(alias_of)
        if source is not None and source.stored is not None:
            entry.stored = source.stored.handed_on(alias_port, entry.out_port)
        elif blob is not None:
            entry.stored = Stored(blob, node_id, blob_id, timestamp)
        self._put(node_id, entry)
        if before is not None:
            self.before[node_id] = before

    def mark_resident(self, node_id: str, outputs: dict[str, Any]) -> None:
        """Attach values loaded elsewhere (a pool thread) to a spilled entry.

        A no-op if the entry has gone or has already been recomputed since the
        load started — the fresh value wins, and the stale one is dropped.
        Fires `became_resident` only on a real transition, so late arrivals
        can be told apart from echoes.
        """
        entry = self._entries.get(node_id)
        if entry is None or entry.resident:
            return
        entry.fill(outputs)
        self.arrived(node_id)

    def arrived(self, node_id: str) -> None:
        """Tell whoever is waiting for this node's value that it is here."""
        self.became_resident.emit(node_id)
        self._wake_aliases_of(node_id)

    def _wake_aliases_of(self, node_id: str) -> None:
        """A spilled alias owns no blob — it comes to life the instant its
        source does. `materialize` unwinds a chain on demand for the blocking
        path; this is the same unwind for the off-thread warm path, which
        only ever attaches the one entry it read off disk. Without it an
        alias that feeds a card — a Reroute, or a pass-through Slicer, ahead
        of another Slicer — stays a placeholder after its source is warmed,
        because nothing ever told it (or the card below it) that the value
        had arrived. The recursion carries a chain; the object is shared, so
        this allocates nothing.
        """
        source = self._entries.get(node_id)
        if source is None or not source.resident:
            return
        for alias_id in list(self._aliases.get(node_id, ())):
            entry = self._entries.get(alias_id)
            if (entry is None or entry.resident
                    or entry.alias_port not in source.outputs):
                continue
            self.mark_resident(
                alias_id, {entry.out_port: source.outputs[entry.alias_port]})

    def get(self, node_id: str) -> Optional[CacheEntry]:
        """The entry as it stands. Never touches the disk — a spilled entry
        comes back with empty `outputs`, so callers that only want to show
        what is already in hand degrade to showing nothing, which is the
        honest answer and keeps a project open cheap."""
        return self._entries.get(node_id)

    def has(self, node_id: str) -> bool:
        """Whether there is a result to work from — resident *or* spilled.

        Spilled has to count: this is what the engine asks before deciding a
        clean node needs no re-run, and what _blocking_problem asks before
        declaring an upstream produced nothing. It is not a promise that the
        value can still be read: only `outputs_for` finds that out.

        One from before an update does not count (`before`). What decides only
        what to *show* asks `get`, which has that one too.
        """
        return node_id in self._entries and node_id not in self.before

    def as_opened(self, node_id: str) -> bool:
        """Whether the node has not run since the project was opened: the
        result it has, or had, is the one from the file."""
        entry = self._entries.get(node_id)
        return (node_id in self.unkept if entry is None
                else entry.made is not None)

    def is_resident(self, node_id: str) -> bool:
        entry = self._entries.get(node_id)
        return entry is not None and entry.resident

    def peek(self, node_id: str) -> dict[str, Any]:
        """Outputs if they happen to be in memory, else empty. Never loads."""
        entry = self._entries.get(node_id)
        return entry.outputs if entry else {}

    def outputs_for(self, node_id: str) -> dict[str, Any]:
        """Outputs, loading them back from disk if they were spilled.

        The engine's accessor: it needs the real value to hand to a node. The
        load is a blocking read, so callers on the GUI thread should have
        warmed the entry first (ExecutionEngine does); this remains correct
        if they did not, just slower. Empty when the value cannot be read, and
        then `could_not_load` says so.
        """
        lost = None
        while (entry := self._entries.get(node_id)) is not None:
            if entry.resident:
                return entry.outputs
            if not self.materialize(node_id):
                owner = self.blob_source(node_id) or node_id
                if owner == lost:
                    break           # and nobody has let go of it
                lost = owner
                self.could_not_load.emit(owner)
                # An alias with a copy of its own is still here after that,
                # and is read from there now.
        return {}

    def materialize(self, node_id: str) -> bool:
        """Bring a spilled entry back into memory. True if it is now resident.

        A failure here is not fatal and must not be silent, or the node stays
        green with nothing to give. `outputs_for` reports it through
        `could_not_load`; anyone else who asks here has to `lose` the entry and
        see that its node runs again.

        An alias has no blob of its own — it is re-serving somebody else's
        value — so it resolves through its source, which both keeps the two
        sharing one object (the thing `alias_of` exists to guarantee) and
        avoids reading the same blob twice. Alias chains are walked with an
        explicit stack for the same reason node_fingerprint is: goto -> from
        -> from can be as long as the project is, and a deep one must not
        take the app out on a recursion limit.
        """
        chain: list[str] = []
        current = node_id
        seen: set[str] = set()
        while True:
            entry = self._entries.get(current)
            if entry is None:
                return False
            if entry.resident:
                break
            if entry.alias_of is None or entry.alias_port is None:
                if not self._load_blob_into(current, entry):
                    return False
                break
            if current in seen:
                return False        # a cycle: refuse rather than spin
            seen.add(current)
            chain.append(current)
            current = entry.alias_of

        # Unwind: each alias takes its port from the source now resident.
        for alias_id in reversed(chain):
            entry = self._entries.get(alias_id)
            source = self._entries.get(entry.alias_of) if entry else None
            if entry is None or source is None:
                return False
            if entry.alias_port not in source.outputs:
                return False
            self.mark_resident(
                alias_id, {entry.out_port: source.outputs[entry.alias_port]})
        return True

    def _load_blob_into(self, node_id: str, entry: CacheEntry) -> bool:
        if self._loader is None or entry.stored is None:
            return False
        try:
            outputs = self._loader(entry)
        except Exception:
            # A save may have read it back meanwhile, on its own thread, to
            # keep it: it was not going into the new file.
            return entry.resident
        if not isinstance(outputs, dict):
            return False
        self.mark_resident(node_id, outputs)
        return True

    def spilled_nodes(self) -> list[str]:
        return [nid for nid, e in self._entries.items() if not e.resident]

    def blob_source(self, node_id: str) -> Optional[str]:
        """Which node's blob has to be read off disk to make `node_id`
        resident, or None if nothing needs reading.

        An alias owns no blob, so the answer for one is its chain's root.
        This is what lets the engine warm a run's inputs on a pool thread and
        then resolve the aliases in memory, rather than discovering the disk
        read halfway through starting a node on the GUI thread.
        """
        seen: set[str] = set()
        current = node_id
        while True:
            entry = self._entries.get(current)
            if entry is None or entry.resident:
                return None
            if entry.alias_of is None:
                return current if entry.stored is not None else None
            if current in seen:
                return None
            seen.add(current)
            current = entry.alias_of

    def total_bytes(self) -> int:
        """What the project is actually holding *in memory*, counted once.

        Spilled entries are excluded: they are cached but they are not held,
        and this number is drawn as a slice of the process's own memory. So
        are aliases: the entry they share with is here and is counted. When
        that one goes, one of them takes its place (`_put`).
        """
        return sum(entry.memory_bytes for _, entry in self._owners(True))

    def spilled_bytes(self) -> int:
        """What is cached on disk and not loaded — the memory *not* being
        spent, which is the number worth showing next to the one above."""
        return sum(entry.memory_bytes for _, entry in self._owners(False))

    def _owners(self, resident: bool) -> Iterator[tuple[str, CacheEntry]]:
        return ((node_id, entry) for node_id, entry in self._entries.items()
                if entry.resident is resident and entry.alias_of is None)

    def heaviest(self, limit: int = 3) -> list[tuple[str, int]]:
        """The nodes holding the most memory, largest first.

        For telling someone whose machine is filling up *which* steps to
        freeze or drop, rather than only that something is. Counted the same
        way as total_bytes, so a value shared down a link chain is credited
        once, to the entry that is really holding it.
        """
        sized = [(node_id, entry.memory_bytes)
                 for node_id, entry in self._owners(True)
                 if entry.memory_bytes]
        sized.sort(key=lambda pair: pair[1], reverse=True)
        return sized[:limit]

    def evict(self, node_id: str) -> None:
        """Let go of this node's result, and of no other's: what re-served it
        keeps it, in memory or on disk as it was (`_put`)."""
        self._put(node_id, None)

    def put_back(self, node_id: str, entry: CacheEntry,
                 alias_of: Optional[str] = None,
                 alias_port: Optional[str] = None) -> None:
        """Give a node a result it had before (`engine.aside`). `alias_of`
        names the one that has the same value, if there is one."""
        if alias_of not in self._entries:
            alias_of = alias_port = None        # Drop Output let go of it
        entry.alias_of, entry.alias_port = alias_of, alias_port
        self._put(node_id, entry)

    def tell_of_copy(self, node_id: str) -> None:
        """Let what re-serves this result know where its stored copy is. It
        goes by this entry for that, which is about to go."""
        entry = self._entries.get(node_id)
        if entry is None or entry.stored is None:
            return
        for alias_id in self._aliases.get(node_id, ()):
            alias = self._entries[alias_id]
            if alias.stored is None:
                alias.stored = entry.stored.handed_on(
                    alias.alias_port, alias.out_port)

    def copy(self) -> "OutputCache":
        """The same entries once more, to look at and to save from: see
        `look_at`."""
        other = OutputCache()
        other._loader = self._loader
        other._entries = dict(self._entries)
        other.reads, other.before = dict(self.reads), dict(self.before)
        other.unkept, other.behind = dict(self.unkept), set(self.behind)
        return other

    def look_at(self, node_id: str, entry: Optional[CacheEntry]) -> None:
        """In a `copy`: put this entry, or none, in place of the one there.
        The entries belong to the cache it was copied from, so what they
        re-serve stays as it is."""
        self._entries.pop(node_id, None)
        if entry is not None:
            self._entries[node_id] = entry

    def lose(self, node_id: str) -> list[str]:
        """The stored copy of this result cannot be read. Let go of it, and
        of every result that is only on disk and goes by the same copy: with
        that handed on to them, each would be found out one at a time. One
        with a copy of its own, as a frozen alias has once it is saved, stays.
        Returns whose results are gone; those nodes have to run again."""
        entry = self._entries.get(node_id)
        if entry is None or entry.resident:
            return []
        gone, stack = [], [node_id]
        while stack:
            current = stack.pop()
            gone.append(current)
            for alias_id in self._aliases.get(current, ()):
                alias = self._entries[alias_id]
                if not alias.resident and (
                        alias.stored is None
                        or alias.stored.shares_copy(entry.stored)):
                    stack.append(alias_id)
        for current in reversed(gone):
            self.evict(current)
        return gone

    def forget(self, node_id: str) -> None:
        """The node is gone, and with it what it read. Its result goes as in
        `evict`."""
        self.evict(node_id)
        self.reads.pop(node_id, None)
        self.behind.discard(node_id)
        self.unkept.pop(node_id, None)

    def clear(self) -> None:
        self._entries.clear()
        self._aliases.clear()
        self.reads.clear()
        self.behind.clear()
        self.before.clear()
        self.unkept.clear()


def column_names_of(value: Any) -> tuple[str, ...]:
    """A DataFrame's column names, or () for anything else.

    `sys.modules.get("pandas")` rather than an import: this module is on the
    path of every cache write, and pandas must not be dragged in for a flow
    that never touches it (same rule `summarize` follows).

    `getattr(pd, "DataFrame", None)` because a fast non-pandas node can
    finish — and be cached, on this path — while a parallel worker is still
    partway through its first `import pandas`, so the module object exists
    in `sys.modules` without `DataFrame` bound yet."""
    import sys
    frame_cls = getattr(sys.modules.get("pandas"), "DataFrame", None)
    if frame_cls is None or not isinstance(value, frame_cls):
        return ()
    return tuple(str(col) for col in value.columns)


def column_map(outputs: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    """{port: column names} for the ports carrying a DataFrame. Ports with
    no frame are left out — absent means "no columns", which is what
    CacheEntry.columns() reads it as."""
    found = {}
    for port, value in outputs.items():
        names = column_names_of(value)
        if names:
            found[port] = names
    return found


#: How much of a text `summarize` shows when it is too long to show whole.
PREVIEW = 37


def summarize(value: Any) -> str:
    """One-line description for the inspector header / tooltips."""
    if value is None:
        return "None"
    type_name = type(value).__name__
    try:
        import sys
        pd = sys.modules.get("pandas")
        if pd is not None:
            if isinstance(value, pd.DataFrame):
                return f"{len(value):,} rows × {len(value.columns)} cols"
            if isinstance(value, pd.Series):
                return f"Series · {len(value):,} values · {value.dtype}"
    except Exception:
        pass
    if isinstance(value, (int, float, bool)):
        return f"{type_name} · {value!r}"
    if isinstance(value, str):
        preview = value if len(value) <= 40 else value[:PREVIEW] + "..."
        return f"str · {preview!r}"
    if isinstance(value, (list, tuple, dict, set)):
        return f"{type_name} · {len(value)} items"
    return type_name


def estimate_size(value: Any) -> int:
    """Best-effort byte size of a node output, for the memory readouts.

    Best-effort is load-bearing: this runs inside the engine's completion
    slot for every node of every run, so an exception here does not merely
    lose a number — it leaves the run unfinished and the Run button
    disabled. Anything it cannot measure is worth zero, never a raise.
    """
    import sys
    try:
        return _measure(value)
    except Exception:
        return 0


# Up to EXACT_ITEMS items a value is measured item by item; past it, SAMPLE
# of them, spread evenly, stand in for the rest. estimate_size runs on the GUI thread
# for every node that finishes, and pandas' deep measure walks every Python
# object in an object column — 0.8 s for a 2M-row frame of six such columns,
# far longer once those pages are in swap, which is exactly when a big flow
# is finishing nodes fastest. The deep figure is itself only a footprint,
# not resident memory (Python strings share and intern; measured against
# RSS it is off by ~1.5x either way), so a sample within a percent of it
# loses nothing worth having.
EXACT_ITEMS = 10_000
SAMPLE = 1_000


def _measure(value: Any) -> int:
    import sys
    pd = sys.modules.get("pandas")
    if pd is not None:
        if isinstance(value, (pd.DataFrame, pd.Series, pd.Index)):
            if len(value) > EXACT_ITEMS:
                return _sampled_pandas(pd, value)
            used = value.memory_usage(deep=True)
            # A DataFrame answers with a Series, one entry per column; a
            # Series and an Index answer with a plain int. Calling .sum() on
            # all three is the obvious way to write this and raises on two
            # of them — which used to wedge any flow containing a groupby.
            return int(used.sum() if hasattr(used, "sum") else used)
    np = sys.modules.get("numpy")
    if np is not None and isinstance(value, np.ndarray):
        return int(value.nbytes)
    if isinstance(value, dict):
        items = value.items()
        return sys.getsizeof(value) + _scaled(
            len(value), (estimate_size(k) + estimate_size(v)
                         for k, v in _spread(items, len(value))))
    if isinstance(value, (list, tuple, set)):
        return sys.getsizeof(value) + _scaled(
            len(value), (estimate_size(v) for v in _spread(value, len(value))))
    try:
        return sys.getsizeof(value)
    except Exception:
        return 0


def _spread(items, count: int):
    """Every item, or SAMPLE of them spread evenly across `items`."""
    if count <= EXACT_ITEMS:
        return items
    step = count // SAMPLE
    if isinstance(items, (list, tuple)):
        return items[::step][:SAMPLE]
    import itertools
    return itertools.islice(items, 0, step * SAMPLE, step)


def _scaled(count: int, sizes) -> int:
    """The sum of `sizes`, scaled up to `count` items if it was a sample."""
    total = seen = 0
    for size in sizes:
        total += size
        seen += 1
    return total if not seen or seen >= count else total * count // seen


def _sampled_pandas(pd, value) -> int:
    """What `memory_usage(deep=True)` would say, without walking every row.

    For pandas the deep figure is the shallow one plus `sys.getsizeof` of
    each Python object held in an object or python-backed string column (or
    index); every other dtype's deep figure *is* its shallow one. So only
    those columns are sampled, and a frame of numbers and Arrow strings
    costs what it always did.
    """
    if isinstance(value, pd.DataFrame):
        total = int(value.memory_usage(deep=False, index=False).sum())
        columns = [value.iloc[:, i] for i, dtype in enumerate(value.dtypes)
                   if _holds_objects(dtype)]
        index = value.index
    elif isinstance(value, pd.Series):
        total = int(value.memory_usage(deep=False, index=False))
        columns = [value] if _holds_objects(value.dtype) else []
        index = value.index
    else:
        total = int(value.memory_usage(deep=False))
        columns = [value] if _holds_objects(value.dtype) else []
        index = None
    if index is not None:
        total += int(index.memory_usage(deep=False))
        if _holds_objects(index.dtype):
            columns.append(index)
    import sys
    for column in columns:
        count = len(column)
        step = max(1, count // SAMPLE)
        picks = (column[::step] if isinstance(column, pd.Index)
                 else column.iloc[::step])[:SAMPLE]
        total += _scaled(count, (sys.getsizeof(item)
                                 for item in picks.to_numpy(dtype=object)))
    return total


def _holds_objects(dtype) -> bool:
    return dtype == object or getattr(dtype, "storage", None) == "python"
