"""Persist node output caches as part of a .flograph project file.

By default the project is a **zip bundle** (see `core.container`): the
graph in ``project.json``, and beside it a ``cache/`` tree holding one
pickle blob per cached node — bar the pass-through nodes, which get a
manifest entry pointing at whoever owns the value instead of a blob of
their own — plus ``cache/manifest.json`` keyed by a fingerprint of that
node's type, source, and params, folded recursively with every upstream
node's fingerprint — so any change to a node or anything upstream of it
invalidates its entry. The cache half has its own CACHE_SCHEMA,
independent of the project JSON's SCHEMA_VERSION.

The graph-only ``.flowf`` export (File ▸ Export Workflow) is a plain
``serialization.save`` and never comes through here — it carries no cache
by definition. A project saved by an older flograph keeps a legacy
**side-car directory** ``<project>.flograph.cache/`` with the same manifest
+ blob layout; every reader here takes either shape transparently through
`open_cache_source`, and the first bundled save folds an old side-car in
and removes it.

Blobs written since CACHE_SCHEMA 3 are zlib-compressed (level 1, from
measurement — see flograph issue #26), and say so in a per-entry
"codec" field. A large one is packed in pieces, on several threads (see
`engine.blobs`). Reading never trusts the manifest on this point: the first
bytes of a blob say which form it is in. That is what keeps every era of
side-car readable forever — raw pickles from before compression existed,
compressed blobs from after, and the mixed directory a project gets when the
setting was off for a while and is on again.

Loading is never fatal: a missing manifest, a schema mismatch, a stale
fingerprint, or a corrupt/unpicklable blob just means that node is left
dirty, exactly as if there were no side-car cache at all. Pickling arbitrary
node outputs (DataFrames, matplotlib Figures, ...) is not guaranteed stable
across library/Python versions — every read and write of a blob is wrapped
so one bad node can never block the rest of the save/load. An *OSError*
from the write path (the disk filled up) is deliberately not swallowed:
that failure is the user's to fix, and silent is the worst way to lose
their work — see save_cache/write_cache_plan and K2.
"""
from __future__ import annotations

import copy
import errno
import functools
import hashlib
import json
import os
import pickle
import shutil
import sys
import uuid
import zipfile
import zlib
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from types import SimpleNamespace
from typing import IO, Any, Iterable, Optional

from flograph import dated, secrets, sources
from flograph.core import container, losses
from flograph.core.corrections import since
from flograph.core.drop_output import settled_on_open
from flograph.core.graph import Graph
from flograph.core.node import NodeInstance
from flograph.core.ports import is_flow
from flograph.core.serialization import FLOGRAPH_VERSION, graph_to_dict
from flograph.core.varlinks import (
    FORMULAS, MARKER, PATTERN, formula_pieces, uses_env,
)

from . import blobs, check_steps
from .cache import CacheEntry, OutputCache, Stored
from .frames import normalize_strings
from .runstats import RunHistory, RunRecord

CACHE_SCHEMA = 3
# Schema 2 adds "bytes" and "ports" per node, which is what lets a project
# open without unpickling anything. Schema 1 side-cars are still read: they
# simply do not know how big an entry is until it is loaded, and discarding
# somebody's cached work over a missing size would be a poor trade.
# Schema 3 adds "codec" per entry and starts writing compressed blobs; the
# reader sniffs rather than trusting it (see the module docstring), so even
# so the field earns its place by making a side-car self-describing.
# An optional per-entry "columns" ({port: column names}, see _columns_meta)
# arrived later and deliberately did *not* bump the schema: it is purely
# additive, its absence is handled, and a bump would have made every older
# flograph throw away the whole cache of a project this one had saved.
# "blob_id" (see cache.Stored.stamp) joined it later on the same terms, and
# so did "looked_for" (see KeepOut), "made" (see plan_made) and, beside "nodes",
# "reads" (plan_reads), "lost" (plan_lost) and a "made" for the nodes that
# have no entry.
SUPPORTED_SCHEMAS = (1, 2, 3)

# zlib level 1, chosen by measurement over levels 6/9 and lzma: string-heavy
# frames — most of what caches hold — drop to ~40% of raw for a few percent
# of the pickle time, float blocks barely shrink for any codec but cost
# level 9 occasional seconds for nothing, and lzma's ratio edge is paid for
# with a 4x slower read on every project open. See flograph issue #26.
CACHE_COMPRESS_LEVEL = 1

#: From this size in memory a result is packed in pieces when compression is
#: on. Below it there is no time to be won, and an older flograph can read it.
LARGE_BYTES = 1_000_000


def _with_post_script(reduced: tuple, script: str) -> Any:
    """A chart as projects saved before flograph issue #158 hold it. Nothing
    writes this any more, but their blobs name it: it must stay importable at
    this path."""
    obj = reduced[0](*reduced[1])
    obj._flograph_post_script = script
    return obj


#: What flograph hangs on a Plotly figure beside its data: the page script and
#: the settings Plotly is started with (see core/html).
_ON_A_FIGURE = ("_flograph_post_script", "_flograph_config")


class _OutputsPickler(pickle.Pickler):
    """pickle.Pickler that keeps what flograph hangs on a chart.

    A plotly figure pickles by rebuilding itself from its data
    (`Figure.__reduce__`), so an attribute set on it is lost — and
    `_flograph_post_script` is how a Show Plotly, Plotly Table or Gantt
    chart's clicks, lassos, zooms and double-clicks reach flograph. A chart
    restored from a saved project, or read back after a spill, came up with
    none of them: the saved selection still filtered and nothing on the page
    could clear it. `_flograph_config`, its Interactivity (JSON), went the
    same way (flograph issue #158).

    Only a figure carrying one is touched, and only when its reduce is the
    plain `(class, args)` pair plotly's is; anything else pickles as before.
    They go in as the object's state, which every pickle reader puts back by
    itself, so an older flograph reads the blob as well."""

    def reducer_override(self, obj: Any) -> Any:
        attrs = getattr(obj, "__dict__", None)
        if not isinstance(attrs, dict) or not hasattr(obj, "to_plotly_json"):
            return NotImplemented
        state = {name: attrs[name] for name in _ON_A_FIGURE if attrs.get(name)}
        if not state:
            return NotImplemented
        reduced = obj.__reduce__()
        if not (isinstance(reduced, tuple) and len(reduced) == 2):
            return NotImplemented
        return (*reduced, state)


class _StoredPickler(_OutputsPickler):
    """_OutputsPickler for what goes into a project file. The file may be
    opened where there is no pyarrow, so text that pyarrow holds is written in
    a way that doesn't need it (see `engine.blobs`)."""

    def __init__(self, fh: Any, large: bool, buffer_callback: Any = None) -> None:
        super().__init__(fh, protocol=5, buffer_callback=buffer_callback)
        # A step on another thread may be in the middle of importing pandas.
        arrays = getattr(sys.modules.get("pandas"), "arrays", None)
        self._held_text = getattr(arrays, "ArrowStringArray", ())
        self._write_text = blobs.text_apart if large else blobs.text_plain

    def reducer_override(self, obj: Any) -> Any:
        if isinstance(obj, self._held_text) and blobs.is_sound(obj):
            return self._write_text(obj)
        return super().reducer_override(obj)


def _figure(cls: Any, props: dict) -> Any:
    """A Plotly figure from what one was saved as, maybe by another Plotly.

    Plotly checks every name it is given, and the default look it puts on
    each chart names every kind of chart there was. Plotly 7 dropped a few,
    so it refused every chart 6 had saved, a plain bar chart as well
    (flograph issue #157). Names it doesn't know may go from the look alone:
    a chart that really is of a kind that is gone still fails to load, and
    its step runs again."""
    try:
        return cls(props)
    except ValueError:
        layout = props.get("layout") or {}
        if not layout.get("template"):
            raise
        from plotly.graph_objects import layout as parts
        look = parts.Template(layout["template"], skip_invalid=True)
        return cls({**props, "layout": {**layout, "template": look}})


class _OutputsUnpickler(pickle.Unpickler):
    """pickle.Unpickler that reads charts another Plotly saved (`_figure`),
    and gives text back to pyarrow where that is installed."""

    def find_class(self, module: str, name: str) -> Any:
        found = super().find_class(module, name)
        if name in ("Figure", "FigureWidget") and module.startswith("plotly."):
            return functools.partial(_figure, found)
        if name == "array" and module.startswith("pandas"):
            return blobs.text_again
        return found


def _dump(obj: Any, fh: Any) -> None:
    """pickle.dump, keeping what flograph hangs on a figure (_OutputsPickler).
    For handing a value to another process or comparing it; what goes into a
    project file goes through `_store`."""
    _OutputsPickler(fh, protocol=pickle.HIGHEST_PROTOCOL).dump(obj)


def _load(fh: Any) -> Any:
    """pickle.load for whatever `_dump` wrote, now or in an older flograph."""
    return _OutputsUnpickler(fh).load()


class _ZlibSink:
    """A file-object stand-in that pickle.dump can stream compressed into.

    Streaming, not pickle.dumps()-then-compress(): building the whole blob
    in memory first doubles the cost of the largest thing in the project at
    the moment it is least affordable — the same reason the raw write was
    streamed before compression arrived. pickle needs only `.write()` (and
    calls `.flush()`, which mid-stream has nothing to do); `finish()` emits
    the compressor's tail once the pickler is done.

    While it goes it tallies what passed through on both sides — `raw_bytes`
    in, `out_bytes` out — which is how a manifest entry comes to know both
    its uncompressed and its stored size without anyone ever holding the
    uncompressed form in memory for the sake of a number.
    """

    __slots__ = ("_fh", "_compressor", "_watch", "raw_bytes", "out_bytes")

    def __init__(self, fh: Any, watch: "secrets.Watch | None" = None) -> None:
        self._fh = fh
        self._watch = watch
        self._compressor = zlib.compressobj(CACHE_COMPRESS_LEVEL)
        self.raw_bytes = 0
        self.out_bytes = 0

    def write(self, data: Any) -> None:
        # Protocol-5 pickling hands its out-of-band buffers to write() as
        # pickle.PickleBuffer — not bytes — and pandas' Arrow-backed string
        # columns go exactly that way, so every frame with text in it lands
        # here. A PickleBuffer speaks the buffer protocol but has no len(),
        # so measure through a memoryview and feed the compressor the same;
        # anything that cannot even be viewed is a genuine failure and
        # raises, which the caller treats as one uncacheable node.
        view = memoryview(data)
        self.raw_bytes += view.nbytes
        if self._watch is not None:
            self._watch.feed(data)
        chunk = self._compressor.compress(view)
        if chunk:
            self._fh.write(chunk)
            self.out_bytes += len(chunk)

    def flush(self) -> None:
        pass

    def finish(self) -> bytes:
        tail = self._compressor.flush()
        if tail:
            self.out_bytes += len(tail)
        return tail


class _CountingSink:
    """`_ZlibSink` without the compressor — for the raw (compress-off) write
    into a bundle member. A zip write stream has no `tell()`, and pickle
    protocol 5 hands out `PickleBuffer`s with no `len()`, so the byte count
    a manifest entry needs is tallied here through a memoryview exactly as
    the compressed path does it.
    """

    __slots__ = ("_fh", "_watch", "raw_bytes")

    def __init__(self, fh: Any, watch: "secrets.Watch | None" = None) -> None:
        self._fh = fh
        self._watch = watch
        self.raw_bytes = 0

    def write(self, data: Any) -> None:
        view = memoryview(data)
        self.raw_bytes += view.nbytes
        if self._watch is not None:
            self._watch.feed(data)
        self._fh.write(view)

    def flush(self) -> None:
        pass


def _store(outputs: Any, fh: Any, compress: bool, large: bool,
           watch: "secrets.Watch | None" = None) -> tuple[int, int]:
    """Write one result to `fh` the way a project file holds it. Returns
    `(raw_bytes, stored_bytes)`."""
    if compress and large:
        return blobs.dump(outputs, fh,
                          functools.partial(_StoredPickler, large=True),
                          CACHE_COMPRESS_LEVEL, watch)
    if compress:
        sink = _ZlibSink(fh, watch)
        try:
            _StoredPickler(sink, large).dump(outputs)
        finally:
            fh.write(sink.finish())
        return sink.raw_bytes, sink.out_bytes
    counter = _CountingSink(fh, watch)
    _StoredPickler(counter, large).dump(outputs)
    return counter.raw_bytes, counter.raw_bytes


def save_failure_text(what: str, exc: BaseException) -> str:
    """One line for a dialog when writing to disk failed.

    A disk-full save is its own sentence: "OSError: [Errno 28] No space
    left on device" is accurate and still leaves somebody googling whether
    their flow is broken. Shared by both writers that can fail this way —
    the project JSON on the GUI thread and the cache blobs on the pool
    thread — so the wording cannot drift between them.
    """
    if isinstance(exc, container.FileInUse):
        return (f"Another program is using {what}: a sync tool, a virus "
                f"scanner or a second flograph window, perhaps. Your last "
                f"save is untouched. Wait a moment and save again.")
    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return (f"The disk holding {what} is full. Free some space "
                f"(Reset Caches releases this project's cached results) "
                f"and try again.")
    detail = (exc.strerror if isinstance(exc, OSError) and exc.strerror
              else str(exc) or type(exc).__name__)
    return f"{what.capitalize()} could not be written: {detail}"


def _cache_dir_for(project_path: str | Path) -> Path:
    return Path(str(project_path) + ".cache")


def has_sidecar(project_path: str | Path) -> bool:
    """True if a legacy ``<project>.flograph.cache/`` folder sits beside the
    project — what a bundled save is about to fold in and remove."""
    return _cache_dir_for(project_path).is_dir()


def lies_beside(project_path: str | Path) -> bool:
    """`has_sidecar`, for a save: False as well where that can't be told."""
    return os.path.isdir(_cache_dir_for(project_path))


def discard_sidecar(project_path: str | Path) -> bool:
    """Remove a legacy side-car folder — its contents live in the bundle
    now, or the user asked for no cache at all. Best effort: a folder we
    cannot delete is cosmetic clutter, not a failed save. True if a folder
    was there to remove."""
    if not lies_beside(project_path):
        return False
    try:
        shutil.rmtree(_cache_dir_for(project_path))
    except OSError:
        return False
    return True


class _DirSource:
    """Cache members read from a legacy side-car folder. Member names are
    relative to the cache root — ``"manifest.json"``, ``"<node>.pkl"`` — so
    the bundle and folder sources are called the same way."""

    def __init__(self, cache_dir: Path) -> None:
        self._dir = cache_dir

    def read_text(self, member: str) -> "str | None":
        try:
            return (self._dir / member).read_text(encoding="utf-8")
        except OSError:
            return None

    def blob_open(self, node_id: str) -> IO[bytes]:
        return open(self._dir / f"{node_id}.pkl", "rb")  # caller catches OSError

    def blob_bytes(self, node_id: str) -> bytes:
        return (self._dir / f"{node_id}.pkl").read_bytes()  # caller catches

    def blob_exists(self, node_id: str) -> bool:
        return (self._dir / f"{node_id}.pkl").exists()

    def blob_disk_size(self, node_id: str) -> int:
        try:
            return (self._dir / f"{node_id}.pkl").stat().st_size
        except OSError:
            return 0

    def total_blob_bytes(self) -> int:
        total = 0
        for blob in self._dir.glob("*.pkl"):
            try:
                total += blob.stat().st_size
            except OSError:
                continue
        return total

    def close(self) -> None:
        pass


class _BundleSource:
    """Cache members read from the ``cache/`` tree inside a .flograph zip
    bundle, without inflating anything but the member asked for."""

    def __init__(self, project_path: str | Path) -> None:
        self._reader = container.reader_of(project_path)

    def read_text(self, member: str) -> "str | None":
        return self._reader.read_text(f"{container.CACHE_PREFIX}{member}")

    def blob_open(self, node_id: str) -> IO[bytes]:
        member = container.blob_member(node_id)
        if not self._reader.has(member):
            raise FileNotFoundError(member)
        return self._reader.open(member)

    def blob_bytes(self, node_id: str) -> bytes:
        data = self._reader.read_bytes(container.blob_member(node_id))
        if data is None:
            raise FileNotFoundError(node_id)
        return data

    def blob_exists(self, node_id: str) -> bool:
        return self._reader.has(container.blob_member(node_id))

    def blob_disk_size(self, node_id: str) -> int:
        return self._reader.stored_size(container.blob_member(node_id))

    def total_blob_bytes(self) -> int:
        return sum(self._reader.stored_size(m)
                   for m in self._reader.blob_members())

    def close(self) -> None:
        self._reader.close()


def open_cache_source(project_path: str | Path) -> "Any":
    """Read access to a project's cached results, whichever way they are
    stored: the ``cache/`` tree of a zip bundle, or a legacy side-car
    folder. A bundle that will not open (truncated, not really a zip) falls
    back to the folder, exactly as a missing side-car degrades to nothing.
    Always returns something with a ``close()`` — use it and close it.

    Here, and in all that only lists what is stored (`register_cache`,
    `restore_report`, `load_run_history`), the path may be a
    `container.ProjectFile`, and then nothing is read again."""
    if container.is_bundle(project_path):
        try:
            return _BundleSource(project_path)
        except (OSError, zipfile.BadZipFile):
            pass
    return _DirSource(_cache_dir_for(project_path))


def node_fingerprint(graph: Graph, node_id: str, memo: dict[str, str]) -> str:
    """Hash over a node's type/source/params and every upstream node's
    fingerprint. Identical fingerprint across a save/load round trip means
    "safe to reuse this node's cached output".

    Iterative, with an explicit stack, rather than the obvious recursion:
    the walk is as deep as the graph is long, so a chain of more than about
    a thousand nodes hit Python's recursion limit and raised — and since
    this runs inside both `save_cache` and `resolve_entries`, that meant a
    deep enough project could not be saved or reopened at all.
    """
    if node_id in memo:
        return memo[node_id]
    # (node, its parents already fingerprinted?) — a node is pushed twice:
    # once to discover its parents, once to be hashed after they are done.
    stack: list[tuple[str, bool]] = [(node_id, False)]
    while stack:
        current, resolved = stack.pop()
        if current in memo:
            continue
        _fingerprint_one(graph, current, resolved, memo, stack)
    return memo[node_id]


def _fingerprint_one(graph: Graph, node_id: str, resolved: bool,
                     memo: dict[str, str],
                     stack: list[tuple[str, bool]]) -> None:
    node = graph.node(node_id)
    if node.frozen:
        # A frozen node's output is pinned, so it no longer follows from its
        # params or its inputs — it follows from the freeze. Hashing a
        # constant is what lets the pin survive a reopen at all, and it also
        # stops an edit *upstream* of a pin from invalidating the caches
        # below it: those were computed from a value that has not moved, so
        # recomputing them would be work for nothing. Unfreezing restores
        # the real hash, which no longer matches, so the node loads dirty
        # and runs again — exactly what unfreezing is for.
        memo[node_id] = hashlib.sha256(f"frozen:{node_id}".encode()).hexdigest()
        return
    if node.saved_mark and _without_code(node):
        memo[node_id] = node.saved_mark
        return
    parents = _dependencies(graph, node_id)
    if not resolved:
        pending = [p for p in parents if p not in memo]
        if pending:
            stack.append((node_id, True))
            stack.extend((p, False) for p in pending)
            return
    payload = json.dumps({
        "type_id": node.type_id,
        "source": node.source,
        "params": node.params,
        "upstream": sorted(memo[p] for p in parents),
        **_input_bindings(graph, node_id, memo),
        **_report_content(graph, node),
        **_corrected(node),
        # only when set, so no existing hash moves: a bypassed node's cached
        # value is its input, not its result, and must never be served for
        # the real thing (or the other way round) across a reopen
        **({"bypassed": True} if node.bypassed else {}),
    }, sort_keys=True, default=str)
    memo[node_id] = hashlib.sha256(payload.encode()).hexdigest()


def _without_code(node: NodeInstance) -> bool:
    """A step this PC doesn't have: its node pack is missing, or it was taken
    out of flograph. It can't run, and nor can anybody say what it is."""
    return node.spec.broken and not node.source


def _take_marks(graph: Graph, saved: dict[str, dict[str, Any]],
                made: dict[str, dict[str, Any]]) -> None:
    """Let each step this PC doesn't have keep the mark the file gives it.

    The code of a step is part of the mark of every result below it. Without
    this nothing below such a step was shown, on any page, although all of it
    is in the file: a colleague without the node pack got blank pages.

    Not when anything above the step is no longer as it was saved. Its result,
    and all below, is then as out of date as it would be with the pack. A step
    without a result in the file has no mark there either."""
    memo: dict[str, str] = {}
    for node_id in graph.topo_order():
        node = graph.nodes[node_id]
        if (_without_code(node) and not node.frozen and node_id in saved
                and _same_edition(node, made.get(node_id))
                and _as_saved_above(graph, node_id, saved, made, memo)):
            node.saved_mark = _unmarked(saved[node_id].get("fingerprint"))


def _as_saved_above(graph: Graph, node_id: str,
                    saved: dict[str, dict[str, Any]],
                    made: dict[str, dict[str, Any]],
                    memo: dict[str, str]) -> bool:
    """Whether every step above this one is what it was when the project was
    saved. The mark of a result in the file says so for all above it as well;
    a step without one is known by its edition."""
    waiting, seen = _dependencies(graph, node_id), set()
    while waiting:
        above = waiting.pop()
        if above in seen:
            continue
        seen.add(above)
        if above in saved:
            if (node_fingerprint(graph, above, memo)
                    != _unmarked(saved[above].get("fingerprint"))):
                return False
        elif not _same_edition(graph.nodes[above], made.get(above)):
            return False
        else:
            waiting.extend(_dependencies(graph, above))
    return True


def _same_edition(node: NodeInstance, made: "dict[str, Any] | None") -> bool:
    return (made or {}).get("step", "") == (node.spec.version or "")


def _input_bindings(graph: Graph, node_id: str,
                    memo: dict[str, str]) -> dict:
    """Distinguish wire slots where an upstream multiset is ambiguous.

    flograph issue #97: swapping two inputs, or choosing another output of
    one source, used to keep the same hash. Simple single-input chains keep
    their existing fingerprints so this correction does not discard their
    saved results on upgrade. Ambiguous legacy entries must re-run once.
    """
    node = graph.node(node_id)
    bindings = []
    ambiguous = len(node.spec.inputs) > 1
    for port in node.spec.inputs:
        conn = graph.input_connection(node_id, port.name)
        if conn is None:
            continue
        ambiguous |= len(graph.node(conn.src_node).spec.outputs) > 1
        bindings.append((port.name, conn.src_port, memo[conn.src_node]))
    return {"input_bindings": sorted(bindings)} if ambiguous and bindings else {}


def _corrected(node: NodeInstance) -> dict:
    """The corrections an edited copy of a built-in step has had since it was
    copied. They are made in shared code as often as not, so they can reach
    it, and nothing else would say so: its own code and version are as they
    were. And one that reaches few of the steps of a kind, whose version then
    stays: a value goes in another way where its variable stands in quotes or
    backticks in a formula. Empty for every other node, so their hashes are
    exactly what they were."""
    marks: dict = {}
    formula = str(node.params.get(FORMULAS.get(node.type_id, "")) or "")
    if MARKER in formula and any(
            stands_in in ("'", '"', "`") and PATTERN.search(piece)
            for piece, stands_in in formula_pieces(formula)):
        marks["quoted_variable"] = 1
    if node.forked and (versions := [entry.version for entry in since(
            node.type_id, node.spec.version, None)]):
        marks["corrected"] = versions
    return marks


def _report_content(graph: Graph, node) -> dict:
    """For a node that renders a report page, the page itself — its text
    is as much an input as its embeds are, and lives on neither the node's
    params nor any upstream node. Empty for every other node, so their
    hashes are exactly what they were."""
    from flograph.core.reportlinks import is_reader, page_of
    if not is_reader(node):
        return {}
    page = page_of(graph, node)
    if page is None:
        return {"report": None}
    return {"report": [page.title, page.body, page.custom_css,
                       page.setup.to_dict() if page.setup else None]}


def _dependencies(graph: Graph, node_id: str) -> list[str]:
    """Every node whose value `node_id`'s cached value follows from.

    What the fingerprint folds in, and what the restore report walks to tell
    an out-of-date entry from the one that made it so.
    """
    node = graph.node(node_id)
    # Port order, and one entry per *connected* port, so two ports fed by the
    # same node still contribute twice — as the recursive version did.
    parents = []
    for port in node.spec.inputs:
        conn = graph.input_connection(node_id, port.name)
        if conn is not None:
            parents.append(conn.src_node)
    # A `${name}` reference is a real dependency with no port to hang off, so
    # the by-port walk above cannot see it. Without this, a node whose param
    # reads "${region}" hashes identically whichever region is selected — and
    # the engine would serve the cached frame for the wrong one. The values
    # themselves are not hashed: the Variables node's own fingerprint covers
    # them, and folding it in here is what makes the dependency transitive.
    parents.extend(graph.var_sources(node_id))
    # An order edge is a dependency too, and portless in the same way. A node
    # told to run after a step that writes a file is stale the moment that
    # step changes, even though nothing was handed to it directly — that is
    # the reason to have drawn the edge at all.
    parents.extend(graph.order_sources(node_id))
    # ...and so is every node the report a Save Report renders embeds.
    parents.extend(graph.report_sources(node_id))
    return parents


def freeze_fingerprint(graph: Graph, node_id: str) -> str:
    """What a node's params and inputs hash to *right now*.

    Recorded when a node is frozen and compared afterwards: if it has moved,
    the pinned value no longer reflects what the node would produce, and the
    pin is worth flagging. Deliberately not what node_fingerprint returns for
    a frozen node — that one is a constant, which is the whole point of it.
    """
    memo: dict[str, str] = {}
    node = graph.node(node_id)
    upstream_fps = []
    for port in node.spec.inputs:
        conn = graph.input_connection(node_id, port.name)
        if conn is not None:
            upstream_fps.append(node_fingerprint(graph, conn.src_node, memo))
    for src in (*graph.var_sources(node_id),   # portless — see _fingerprint_one
                *graph.order_sources(node_id),
                *graph.report_sources(node_id)):
        upstream_fps.append(node_fingerprint(graph, src, memo))
    payload = json.dumps({
        "type_id": node.type_id,
        "source": node.source,
        "params": node.params,
        "upstream": sorted(upstream_fps),
        **_input_bindings(graph, node_id, memo),
        **_corrected(node),
    }, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def stale_frozen(graph: Graph) -> list[str]:
    """Frozen nodes whose params or inputs have changed since they were
    frozen — the pins that are now telling the graph something untrue.

    A pinned source node, which is what freezing is mostly for, can never
    appear here: it has no inputs, so nothing moves under it unless its own
    params are edited. That is deliberate. A warning that fires on every
    frozen node is one nobody reads.
    """
    stale = []
    for node_id, node in graph.nodes.items():
        if not node.frozen or node.frozen_fingerprint is None:
            continue
        try:
            if freeze_fingerprint(graph, node_id) != node.frozen_fingerprint:
                stale.append(node_id)
        except Exception:
            continue      # a broken node is somebody else's error to report
    return stale


def is_alias(meta: dict) -> bool:
    """Does this manifest entry share another node's blob rather than own one?"""
    return isinstance(meta.get("alias"), dict)


def _link_of(graph: Graph, node_id: str,
             entry: CacheEntry) -> Optional[tuple[str, str]]:
    """The `(node, port)` whose blob this entry may be saved as another name
    for, or None if it has to have one of its own.

    A frozen node has: its fingerprint is a constant, so it can come back
    from cache when its source cannot, and it must not depend on a blob that
    will not be there. So has one that goes by a node beside it and not above
    it, as two do that were handed the same value by a node that has let go of
    it since: whatever changes that other one says nothing about this one.
    """
    source = entry.alias_of
    if source is None or graph.nodes[node_id].frozen:
        return None
    if (source not in graph.predecessors(node_id)
            and source not in graph.upstream(node_id)):
        return None
    return source, entry.alias_port


def _alias_meta(entry: CacheEntry, manifest: dict,
                link: Optional[tuple[str, str]]) -> Optional[dict]:
    """How to rebuild `entry` from another node's blob, or None if it has to
    be written out itself.

    The source must already be in the manifest. write_cache_plan walks in
    topological order, so a link's source has been dealt with by the time
    the link is reached, and a source that was *skipped* — unpicklable, or
    holding a secret — correctly falls through to the link writing its own
    blob.

    Takes the link as the plan has it (_link_of) and not from the entry: this
    runs on the save's thread, and what an entry goes by can change meanwhile.
    """
    # `ports()`, not `entry.outputs`: a spilled entry has no outputs in hand
    # and reading them would mean loading the very blob this save is trying
    # to avoid touching.
    ports = entry.ports()
    if link is None or link[0] not in manifest or len(ports) != 1:
        return None
    return {"node": link[0], "port": link[1], "as": ports[0]}


def _columns_meta(entry: CacheEntry) -> dict[str, Any]:
    """The manifest's `columns` field for an entry, or nothing at all.

    Recorded so the Properties panel's column pickers can list what feeds a
    node without reading its blob back — the same trade `ports` makes. The
    key is *omitted* rather than written empty when the entry never had a
    map (an old side-car carried over), because {} is a real answer meaning
    "this entry holds no frame" and must not be confused with "unknown"."""
    recorded = entry.recorded_columns()
    if recorded is None:
        return {}
    return {"columns": {port: list(names)
                        for port, names in recorded.items()}}


def _columns_from(meta: dict[str, Any]) -> Optional[dict[str, tuple[str, ...]]]:
    """The inverse: a manifest entry's recorded columns, or None when this
    side-car predates the field."""
    raw = meta.get("columns")
    if not isinstance(raw, dict):
        return None
    return {str(port): tuple(str(c) for c in names)
            for port, names in raw.items()}


def _alias_matches_source(meta: dict[str, Any],
                          metas: dict[str, dict[str, Any]]) -> bool:
    """Whether an alias entry really does re-serve its source's value.

    False when the columns recorded for the two disagree. A node that wrote
    into its input and handed it back — `df["year"] = ...; return df` — was
    once recorded as an alias of the node upstream, so its own value was
    never saved and a reopen rebuilt it without the column (issue 8). The
    engine no longer does that, but files saved before it still say so, and
    the manifest has kept each entry's columns all along: an alias whose
    columns differ from its source's is not restored, and its node re-runs.
    True when either side predates recorded columns — nothing to compare.
    """
    alias = meta.get("alias") or {}
    source = metas.get(alias.get("node"))
    mine = _columns_from(meta)
    theirs = _columns_from(source) if source is not None else None
    if mine is None or theirs is None:
        return True
    return mine.get(alias.get("as")) == theirs.get(alias.get("port"))


def restore_aliases(graph: Graph, cache: OutputCache,
                    entries: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """Rebuild the entries that share another node's value, once the blobs
    they point at are in the cache. Returns the ids actually restored.

    Kept separate from the blob loading because that half runs on a pool
    thread and this half must not: it reads the cache the GUI thread owns.
    The entry list is in the order save_cache wrote it, which is topological,
    so a chain (goto -> from -> from) resolves front to back in one pass. An
    alias whose source did not come back is skipped and its node loads dirty,
    exactly as it would have with no side-car cache at all.
    """
    restored = []
    metas = dict(entries)
    for node_id, meta in entries:
        alias = meta.get("alias")
        if not isinstance(alias, dict) or node_id not in graph.nodes:
            continue
        if not _alias_matches_source(meta, metas):
            continue
        port, out_port = alias.get("port"), alias.get("as")
        outputs = cache.outputs_for(alias.get("node"))
        # `in`, not `.get() is not None`: None is a value a node may cache
        if out_port is None or port not in outputs:
            continue
        cache.set(node_id, {out_port: outputs[port]},
                  meta.get("wall_time", 0.0),
                  alias_of=alias["node"], alias_port=port)
        restored.append(node_id)
    return restored


def _carry_blob_over(source_project: str | None, cache_dir: Path,
                     blob_name: str) -> bool:
    """Make sure a spilled entry's blob exists in `cache_dir`. True on success.

    Usually a no-op, because the entry was spilled from this same project. On
    Save As it is a file copy — which is what keeps "save the project
    somewhere else" from quietly discarding every cached result that had not
    been loaded, at a cost that is disk-to-disk rather than through memory.
    """
    if source_project is None:
        return False
    source = _cache_dir_for(source_project) / blob_name
    target = cache_dir / blob_name
    try:
        if target.exists() and source.exists() and source.samefile(target):
            return True
        if not source.exists():
            return False
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = cache_dir / f"{blob_name}.tmp"
        shutil.copyfile(source, tmp)
        os.replace(tmp, target)
        return True
    except OSError:
        return False


#: In front of the fingerprint of a result that was out of date when it was
#: saved. Part of the fingerprint, so that a flograph from before this takes
#: the entry for one that does not match, and runs the node again.
_BEHIND = "behind:"
#: The same for one from before an update (`OutputCache.before`), above which
#: something has run since. It is still that when the file is opened again: a
#: step that waits to be asked would otherwise hand on, as its last result,
#: the very figure the update has put right.
_BEFORE = f"{_BEHIND}before:"
#: The same for a result that is up to date itself but was made from one that
#: was not: a total below a step that waits to be asked. Here it comes back as
#: up to date. A flograph from before this does not have that step's result,
#: and would show the total as if it had been made from a new one.
_FROM_BEHIND = "from-behind:"


def _unmarked(fingerprint: object) -> str:
    said = str(fingerprint)
    for mark in (_FROM_BEHIND, _BEFORE, _BEHIND):
        said = said.removeprefix(mark)
    return said


def can_be_compared(fingerprint: str) -> bool:
    """Whether a result from before an update, with this fingerprint
    (`OutputCache.before`), still stands next to what it was made from. If
    not, no check can say what the update makes of it."""
    return not fingerprint.startswith(_BEHIND)


#: One result to save: see plan_cache_save.
BlobPlan = tuple[str, CacheEntry, str, Optional[tuple[str, str]]]


def plan_cache_save(
    graph: Graph, cache: OutputCache,
) -> list[BlobPlan]:
    """The cheap half of saving a cache: walk the graph once on the calling
    thread and snapshot what each cached entry needs written — its id, its
    entry object, its fingerprint, and what it may be saved as another name
    for (_link_of).

    Splitting this from write_cache_plan is what lets a long save run off
    the GUI thread (ui.cache_worker's CacheSaveRunnable hands it a plan):
    from here on the worker touches only the snapshot and the filesystem,
    never the graph or the cache, so editing and running continue while the
    blobs pickle themselves out. Entries are held by reference; their
    outputs are read-only by contract — the same guarantee serving them to
    downstream nodes relies on.

    A `${env}` node is left out entirely, for the same reason it always was:
    see the comment in the loop.

    A node that is out of date can still hold a result: the last good one,
    kept through a refresh that failed (ExecutionEngine._refreshing), or the
    one a node waiting to be asked goes on serving. It goes in marked as what
    it is, and comes back the same way: on show, out of date, and first in
    line at the next Run.

    One from before an update (`cache.before`) goes back as it came, under
    the fingerprint it had: opening and saving a file must not wear it down,
    and the flograph it is from still finds its own result again. But only
    while all that is above it is as the file had it. A total next to a newer
    source than it was made from would be taken for the total of that one, by
    that flograph and by the check of what the update changed. So it goes in
    as out of date, and as from before an update (`_BEFORE`) until its step
    has run.
    """
    plan: list[BlobPlan] = []
    memo: dict[str, str] = {}
    behind: set[str] = set()        # out of date, or made from what is
    moved: set[str] = set()         # not as the file had it, or below that
    for node_id in graph.topo_order():
        node = graph.nodes[node_id]
        above = graph.predecessors(node_id)
        mark = ""
        if not node.frozen:
            if node.dirty:
                mark = _BEFORE if node_id in cache.before else _BEHIND
            elif not behind.isdisjoint(above):
                mark = _FROM_BEHIND
        if mark:
            behind.add(node_id)
        entry = cache.get(node_id)
        if not cache.as_opened(node_id):
            moved.add(node_id)      # it has run
        elif node.frozen and entry is not None:
            pass                    # it hands on what it had, whatever is above
        elif not moved.isdisjoint(above) or (
                node.dirty and cache.has(node_id)
                and node_id not in cache.behind):
            moved.add(node_id)      # its result has gone out of date since
        if entry is None:
            continue
        if uses_env(node):
            # A node reading `${env:...}` is never persisted. Its fingerprint
            # cannot include the secret without putting a hash of it in a
            # file beside the project, and leaving the secret out would let a
            # value computed from the old one come back after the .env
            # changed. Recomputing it on reopen costs one run and is right
            # both ways.
            continue
        if entry.stale and not node.frozen:
            # The answer to a question that has since changed, still on show
            # until its re-run lands. The fingerprint is the *new* question's.
            continue
        as_it_came = (None if node_id in moved
                      else cache.before.get(node_id))
        plan.append((node_id, entry,
                     as_it_came
                     or mark + node_fingerprint(graph, node_id, memo),
                     _link_of(graph, node_id, entry)))
    return plan


def _made_here(node: NodeInstance) -> dict[str, str]:
    """What a result this node gives now is down as made by."""
    return {"flograph": FLOGRAPH_VERSION,
            **({"step": node.spec.version} if node.spec.version else {})}


def plan_made(graph: Graph, cache: OutputCache,
              plan: list[BlobPlan]) -> dict[str, dict[str, str]]:
    """Which flograph, and which edition of the step, worked each planned
    result out (CacheEntry.made), and last ran the nodes that have none
    (OutputCache.unkept), where that is not what the project says anyway.

    Said for each result and not once for the file: a flow opened after an
    update, run in part and saved holds results from both.

    With the `order` its dates were read in, which `plan_reads` says as well:
    a flograph that knows of no such order hands this on, and drops that. See
    `_said_reads`.
    """
    reads, _before = plan_reads(graph, cache)
    made = {node_id: _in_order(said, reads.get(node_id)) for node_id, said in (
        *((n, _made_here(graph.nodes[n])) for n in reads),
        *cache.unkept.items()) if node_id in graph.nodes}
    made = {node_id: said for node_id, said in made.items()
            if said != _made_here(graph.nodes[node_id])}
    for node_id, entry, *_ in plan:
        made[node_id] = _in_order(
            entry.made if entry.made is not None
            else _made_here(graph.nodes[node_id]), reads.get(node_id))
    return made


def _in_order(made: dict[str, Any], record: "dict | None") -> dict[str, Any]:
    order = sources.order_of(record)
    return {**{key: said for key, said in made.items() if key != "order"},
            **({"order": order} if order else {})}


def plan_behind(graph: Graph, cache: OutputCache) -> list[str]:
    """The nodes whose last result was out of date, in the file or not.

    For the ones that will not be: a node reading a secret is never saved, and
    if it was behind as well, then so is what was drawn from it, and running it
    again is a reason to run that (ExecutionEngine._out_of_step).
    """
    return [node_id for node_id, node in graph.nodes.items()
            if node.dirty
            and (cache.has(node_id) or node_id in cache.behind)]


def plan_reads(graph: Graph, cache: OutputCache
               ) -> tuple[dict[str, dict], dict[str, dict]]:
    """What each up-to-date node read from outside the flow, to go in the
    file with the results (see `flograph.sources`).

    Kept apart from the entries because it covers nodes that have none: Drop
    Output saves no value, and a reopened project still has to be able to
    tell that such a node's file has changed. One of those can be out of date
    since the project was opened, for want of a reader to vouch for it, while
    what was made from it is not: its record is still what that was read from.

    And what the others read last time, which says nothing of a result. Their
    next run goes by it: an older file than that one isn't read without asking
    (`flograph.places`).
    """
    kept, before, vouched = {}, {}, set()
    if any(n in graph.nodes and graph.nodes[n].dirty and cache.get(n) is None
           for n in cache.reads):
        for node_id in reversed(graph.topo_order()):
            if any(not graph.nodes[n].dirty
                   or n in vouched and cache.get(n) is None
                   for n in graph.successors(node_id)):
                vouched.add(node_id)
    for node_id, record in cache.reads.items():
        node = graph.nodes.get(node_id)
        if node is None:
            continue
        if uses_env(node):
            continue    # its result isn't saved, and the path may be secret
        entry = cache.get(node_id)
        (kept if not node.dirty or node.frozen
         or (node_id in vouched if entry is None else not entry.stale)
         else before)[node_id] = record
    return kept, before


def lost_without_cells(graph: Graph, node_id: str,
                       lines: Iterable[str]) -> list[str]:
    """What a node says it left out, without the cells it shows if their data
    is not to be in a file: the node has Drop Output on or reads a secret, or
    a node has whose value it reads."""
    node = graph.nodes[node_id]
    lines = list(lines)
    if not (uses_env(node) or node.drop_output or any(
            graph.nodes[wire.src_node].drop_output
            for wire in graph.in_connections(node_id)
            if not is_flow(wire.src_port))):
        return lines
    if check_steps.is_own_code(node, node.params):
        return [losses.UNSAID] if lines else []
    return list(dict.fromkeys(map(losses.no_examples, lines)))


def lost_for_a_file(graph: Graph, node_id: str,
                    keep_out: "KeepOut") -> list[str]:
    """What a node says its result leaves out (NodeInstance.lost), as it may
    stand in a file. The line shows cells, so it is searched for keys like a
    result; and it was cut short, a key in it perhaps with it."""
    return [secrets.hide_cut(line, keep_out.spelt) for line in
            lost_without_cells(graph, node_id, graph.nodes[node_id].lost)]


def plan_lost(graph: Graph, cache: OutputCache,
              keep_out: "KeepOut") -> dict[str, list[str]]:
    """What each node says its result leaves out, for the same nodes as
    `plan_reads`: an opened flow must not look like a whole one."""
    kept = {}
    for node_id, node in graph.nodes.items():
        entry = cache.get(node_id)
        if node.lost and not uses_env(node) and (
                not node.dirty or node.frozen
                or (entry is not None and not entry.stale)):
            kept[node_id] = lost_for_a_file(graph, node_id, keep_out)
    return kept


def write_cache_plan(project_path: str | Path,
                     plan: list[BlobPlan],
                     progress: Any = None,
                     compress: bool = True,
                     reads: "dict[str, dict] | None" = None,
                     behind: "Iterable[str]" = (),
                     made: "dict[str, dict] | None" = None,
                     lost: "dict[str, list[str]] | None" = None) -> int:
    """The expensive half: pickle every planned blob out and write the
    manifest. Returns how many entries were recorded.

    Runs wherever the caller put it — the GUI thread through save_cache, or
    a pool thread through CacheSaveRunnable. Touches nothing but `plan` and
    the filesystem. `progress(done, total)` fires once per planned entry,
    whatever became of it — written, carried over, aliased, skipped — so a
    bar that reaches its end means "looked at everything", not "wrote
    everything".

    An OSError from the writes propagates: a disk filling up is the user's
    to fix, and losing their work silently is the worst outcome (see the
    module docstring). Any other exception while pickling one entry skips
    just that entry — unpicklable output loads dirty next time, as ever.
    """
    total = len(plan)
    done = 0

    def tick() -> None:
        nonlocal done
        done += 1
        if progress is not None:
            progress(done, total)

    cache_dir = _cache_dir_for(project_path)
    manifest: dict[str, Any] = {}
    keep_files = set()
    codec = "zlib" if compress else "raw"
    for node_id, entry, fingerprint, link in plan:
        alias = _alias_meta(entry, manifest, link)
        if alias is not None:
            manifest[node_id] = {
                "fingerprint": fingerprint,
                "wall_time": entry.wall_time,
                "timestamp": entry.timestamp,
                "bytes": entry.memory_bytes,
                "ports": list(entry.ports()),
                **_columns_meta(entry),
                "alias": alias,
            }
            tick()
            continue

        blob_name = f"{node_id}.pkl"
        if (not entry.resident and entry.stored is not None
                and entry.stored.node_id != node_id):
            # It goes by another node's blob, and needs one of its own now.
            # Kept in memory: the sweep below may take that other one away.
            try:
                entry.fill(load_stored(entry))
            except Exception:
                tick()
                continue
        if not entry.resident:
            # The value is on disk and has not been loaded. Move the *file*,
            # never the value: reading a blob back only to write out what we
            # just read would undo the whole point of not loading it. The
            # entry must still join keep_files, or the sweep at the end of
            # this function deletes the blob a live entry depends on. Its
            # bytes are whatever era wrote it — no "codec" here; the reader
            # sniffs rather than trusting the manifest anyway.
            if not _carry_blob_over(entry.blob, cache_dir, blob_name):
                tick()
                continue    # source blob gone — that node loads dirty next time
            keep_files.add(blob_name)
            # The blob's stored size is one stat away and worth recording —
            # it feeds the on-disk total in the resource monitor's hover.
            # Its raw size stays unknown without unpickling, which is the
            # one thing this save exists to avoid; the entry simply has no
            # raw_bytes, and totals built from the manifest skip it.
            try:
                carried_bytes = (cache_dir / blob_name).stat().st_size
            except OSError:
                carried_bytes = 0
            manifest[node_id] = {
                "fingerprint": fingerprint,
                "wall_time": entry.wall_time,
                "timestamp": entry.timestamp,
                "bytes": entry.memory_bytes,
                "ports": list(entry.ports()),
                **_columns_meta(entry),
                "disk_bytes": carried_bytes,
            }
            tick()
            continue

        cache_dir.mkdir(parents=True, exist_ok=True)
        blob_path = cache_dir / blob_name
        tmp_path = cache_dir / f"{blob_name}.tmp"
        raw_bytes = disk_bytes = 0
        try:
            # Streamed, not pickle.dumps() then write_bytes(): building the
            # whole blob in memory first doubles the cost of the largest
            # thing in the project at the moment it is least affordable.
            with open(tmp_path, "wb") as fh:
                raw_bytes, disk_bytes = _store(
                    entry.outputs, fh, compress,
                    entry.memory_bytes >= LARGE_BYTES)
        except OSError:
            tmp_path.unlink(missing_ok=True)
            raise
        except Exception:
            # unpicklable output — skip; that node loads dirty next time
            tmp_path.unlink(missing_ok=True)
            tick()
            continue
        os.replace(tmp_path, blob_path)
        keep_files.add(blob_name)
        manifest[node_id] = {
            "fingerprint": fingerprint,
            "wall_time": entry.wall_time,
            "timestamp": entry.timestamp,
            "bytes": entry.memory_bytes,
            "ports": list(entry.ports()),
            **_columns_meta(entry),
            "codec": codec,
            "raw_bytes": raw_bytes,
            "disk_bytes": disk_bytes,
        }
        tick()

    if not manifest:
        # nothing cached (e.g. caches were reset) — drop any stale side-car
        if cache_dir.exists():
            for stale in cache_dir.glob("*.pkl"):
                stale.unlink(missing_ok=True)
            for stale in cache_dir.glob("*.pkl.tmp"):
                stale.unlink(missing_ok=True)
            (cache_dir / "manifest.json").unlink(missing_ok=True)
            try:
                cache_dir.rmdir()
            except OSError:
                pass  # not empty (unexpected extra files) — leave it alone
        return 0

    manifest_path = cache_dir / "manifest.json"
    tmp_manifest = cache_dir / "manifest.json.tmp"
    tmp_manifest.write_text(
        json.dumps(_manifest(manifest, reads, behind, made, lost), indent=2))
    os.replace(tmp_manifest, manifest_path)
    for stale in cache_dir.glob("*.pkl"):
        if stale.name not in keep_files:
            stale.unlink(missing_ok=True)
    # A crash mid-write leaves the .tmp behind — the *.pkl sweep above can
    # never match it, and without this it sits there forever.
    for stale in cache_dir.glob("*.pkl.tmp"):
        stale.unlink(missing_ok=True)
    return len(manifest)


def _manifest(nodes: dict[str, Any], reads: "dict[str, dict] | None",
              behind: "Iterable[str]" = (),
              made: "dict[str, dict] | None" = None,
              lost: "dict[str, list[str]] | None" = None,
              read_before: "dict[str, dict] | None" = None) -> dict:
    """The manifest as written. `reads` is a key of its own, which a version
    from before it simply does not look at. So is `behind`: the nodes that
    were out of date and have no entry here to say so, or a frozen one, whose
    entry an older flograph must still take. `made` goes in with each entry,
    and for a node without one beside them (plan_made). `lost` is beside
    them for all (plan_lost), and `read_before` for those that `reads` leaves
    out."""
    unsaid = [node_id for node_id in behind if not str(
        nodes.get(node_id, {}).get("fingerprint", "")).startswith(_BEHIND)]
    unkept = {node_id: said for node_id, said in (made or {}).items()
              if node_id not in nodes}
    if made:
        nodes = {node_id: {**meta, "made": made[node_id]}
                 for node_id, meta in nodes.items()}
    return {"cache_schema": CACHE_SCHEMA, "nodes": nodes,
            **({"reads": reads} if reads else {}),
            **({"read_before": read_before} if read_before else {}),
            **({"lost": lost} if lost else {}),
            **({"behind": unsaid} if unsaid else {}),
            **({"made": unkept} if unkept else {})}


def _said_behind(manifest: dict) -> set[str]:
    """The steps without a result here that were out of date at the save."""
    ids = manifest.get("behind")
    return ({n for n in ids if isinstance(n, str)}
            if isinstance(ids, list) else set())


def _read_manifest(project_path: str | Path) -> "tuple[dict | None, bool]":
    """`(the manifest, whether one is there but can't be read)`. A damaged
    file, or half of one, is no manifest: the flow is still good, and its
    nodes run again. Never raises."""
    try:
        source = open_cache_source(project_path)
        try:
            text = source.read_text("manifest.json")
        finally:
            source.close()
        if text is None:
            return None, False
        manifest = json.loads(text)
    except (OSError, ValueError, zipfile.BadZipFile, zlib.error, EOFError):
        return None, True       # UnicodeDecodeError is a ValueError
    if (not isinstance(manifest, dict)
            or not isinstance(manifest.get("nodes", {}), dict)):
        return None, True
    return manifest, False


def is_listed(project_path: "str | Path | container.ProjectFile") -> bool:
    """Whether it can be told which results a file has, and be it none. Not
    of a damaged one, or one that a later flograph has saved."""
    manifest, damaged = _read_manifest(project_path)
    return not damaged and (
        manifest is None or manifest.get("cache_schema") in SUPPORTED_SCHEMAS)


def has_all_results(project_path: "str | Path | container.ProjectFile",
                    plan: "ProjectSavePlan") -> bool:
    """Whether a file has every result that this plan would write there, and
    says the same of it: that it is out of date, and what was read for it."""
    manifest = _read_manifest(project_path)[0] or {}
    there = {node_id: (meta.get("timestamp"),
                       str(meta.get("fingerprint")).startswith(_BEHIND))
             for node_id, meta in manifest.get("nodes", {}).items()
             if isinstance(meta, dict)}
    read = {node_id: record.get("when")
            for node_id, record in _said_reads(manifest).items()}
    return all(there.get(node_id) == (entry.timestamp,
                                      fingerprint.startswith(_BEHIND))
               for node_id, entry, fingerprint, _link in plan.blobs) and all(
        read.get(node_id) == record.get("when")
        for node_id, record in plan.reads.items())


def save_cache(graph: Graph, cache: OutputCache, project_path: str | Path,
               progress: Any = None, compress: bool = True) -> int:
    """Plan and write in one call, on the calling thread.

    The form tests and headless tools use; the GUI splits the two halves so
    the expensive one runs off the UI thread with progress to show for it.
    Returns the number of entries recorded."""
    plan = plan_cache_save(graph, cache)
    return write_cache_plan(project_path, plan,
                            progress=progress, compress=compress,
                            reads=plan_reads(graph, cache)[0],
                            behind=plan_behind(graph, cache),
                            made=plan_made(graph, cache, plan),
                            lost=plan_lost(graph, cache, KeepOut.of(graph)))


def saved_reads(project_path: str | Path) -> dict[str, dict]:
    """`{node id: what it read}` as saved with a project's results. {} for a
    project without any, or one saved before they were kept. Never raises."""
    return _said_reads(_read_manifest(project_path)[0] or {})


def last_reads(graph: Graph, project_path: str | Path) -> dict[str, dict]:
    """The same with the nodes that were out of date, for their next run."""
    manifest = _read_manifest(project_path)[0] or {}
    return reads_by_name(graph, {**_records(manifest.get("read_before")),
                                 **_said_reads(manifest)})


def reads_by_name(graph: Graph, reads: "Mapping[str, dict]") -> dict[str, dict]:
    """These records with the paths as the steps of the flow have them, where
    they are from a flograph that didn't note that."""
    return {node_id: sources.with_names(record, graph.nodes[node_id])
            for node_id, record in reads.items() if node_id in graph.nodes}


def _records(reads: Any) -> dict[str, dict]:
    return {node_id: record for node_id, record in reads.items()
            if sources.is_record(record)} if isinstance(reads, dict) else {}


def _said_reads(manifest: dict) -> dict[str, dict]:
    nodes = manifest.get("nodes", {})
    found = _records(manifest.get("reads"))
    # A result that went by an order and has no record has been through a
    # flograph that knew of none. It dropped the flow's own order as well, so
    # this one is no flow's: the result opens out of date.
    unkept = manifest.get("made")
    for node_id, made in (
            *(unkept.items() if isinstance(unkept, dict) else ()),
            *((n, meta.get("made")) for n, meta in nodes.items()
              if isinstance(meta, dict))):
        if (isinstance(made, dict) and "order" in made
                and node_id not in found):
            found[node_id] = sources.with_order(None, "lost", 0.0)
    return found


def saved_lost(project_path: str | Path) -> dict[str, tuple[str, ...]]:
    """`{node id: what its result leaves out, a line each}` as saved with a
    project's results. Never raises."""
    return _said_lost(_read_manifest(project_path)[0] or {})


def _said_lost(manifest: dict) -> dict[str, tuple[str, ...]]:
    lost = manifest.get("lost")
    return {node_id: tuple(lines) for node_id, lines in lost.items()
            if isinstance(lines, list) and all(map(_is_text, lines))
            } if isinstance(lost, dict) else {}


def _saved_by(project_path: str | Path,
              ) -> tuple[Optional[str], dict[str, Optional[str]]]:
    """`(the flograph that saved a project, {node id: the edition of its
    step})`, as far as the file says: None for what it does not. Never
    raises."""
    try:
        if container.is_bundle(project_path):
            with container.reader_of(project_path) as reader:
                text = reader.read_bytes(container.PROJECT_MEMBER)
        else:
            text = container.plain_bytes(project_path)
        data = json.loads(text)
        flograph = data.get("flograph_version")
        steps = {node["id"]: node.get("version")
                 for node in data["graph"]["nodes"]}
    except Exception:
        return None, {}
    return (flograph if isinstance(flograph, str) else None), {
        node_id: step if isinstance(step, str) and step else None
        for node_id, step in steps.items()}


def _saved(project_path: str | Path) -> tuple[dict, dict[str, dict[str, Any]]]:
    """`(the manifest of a project's file, saved_made of it)`. {} for one
    that is not there, or that can't be read. Never raises."""
    manifest = _read_manifest(project_path)[0] or {}
    if manifest.get("cache_schema") not in SUPPORTED_SCHEMAS:
        manifest = {}
    flograph, steps = _saved_by(project_path)
    made = {node_id: {**({"flograph": flograph} if flograph else {}),
                      **({"step": step} if step else {})}
            for node_id, step in steps.items()}
    unkept, nodes = manifest.get("made"), manifest.get("nodes", {})
    said = dict(unkept) if isinstance(unkept, dict) else {}
    said.update((node_id, meta.get("made"))
                for node_id, meta in nodes.items() if isinstance(meta, dict))
    for node_id, each in said.items():
        if isinstance(each, dict):
            good = {key: value for key, value in each.items()
                    if (_is_history if key == "was" else _is_text)(value)}
            if good or not each:        # {}: nobody knew, and still doesn't
                made[node_id] = good
    return manifest, made


def _is_text(value: Any) -> bool:
    return isinstance(value, str)


def _is_history(value: Any) -> bool:
    """Whether this is a "was", as CacheEntry.made has it."""
    return isinstance(value, list) and bool(value) and all(
        isinstance(each, list) and len(each) == 2 and all(map(_is_text, each))
        for each in value)


def saved_made(project_path: str | Path) -> dict[str, dict[str, Any]]:
    """`{node id: which flograph and which edition of the step last worked it
    out}`, as in CacheEntry.made, for every step of a project, with a result
    in the file or without. Never raises.

    What a file from before 0.1.32 does not say of each is taken from the
    project itself: the flograph that saved it. The edition of the step is
    not in there either, and then there is no "step".
    """
    return _saved(project_path)[1]


def saved_results(project_path: str | Path) -> dict[str, dict[str, Any]]:
    """`{node id: its manifest entry}` for every result in a project's file,
    current or not, each with a "made" (saved_made). {} for a project without
    any. Never raises.
    """
    return _results(*_saved(project_path))


def _results(manifest: dict, made: dict) -> dict[str, dict[str, Any]]:
    return {node_id: {**meta, "made": made.get(node_id, {})}
            for node_id, meta in manifest.get("nodes", {}).items()
            if isinstance(meta, dict)}


def reads_behind(graph: Graph, reads: dict[str, dict], node_id: str,
                 order: bool = False) -> tuple[dict, bool]:
    """`(everything this node's value was read from, whether that is all)`.

    The node's own reads and those of every node above it, in one record,
    dated by the oldest. The second half is False when a node up there names
    a file, or goes by today's date, and left no record of it, as one saved by
    an older flograph has: "unchanged" is then not something this can say.

    The `order` dates were read in is no source, and whoever asks may be
    another flow with its own: it is in there only if asked for.
    """
    merged: list[dict] = []
    when = []
    complete = True
    for nid in sorted({node_id, *graph.upstream(node_id)}):
        node = graph.nodes[nid]
        record = None if node.bypassed else reads.get(nid)
        if record is None:
            if node.frozen or node.bypassed:
                continue        # neither reads anything
            wired = [port.name for port in node.spec.inputs
                     if graph.input_connection(nid, port.name) is not None]
            if dated.did_go_by(node.type_id, node.params, wired) or (
                    sources.tracks(node)
                    and sources.planned(node, node.params, {})):
                complete = False
            continue
        when.append(record.get("when") or 0.0)
        merged.extend(read for read in (
            record["reads"] if order else sources.outside(record))
            if read not in merged)
    return {"when": min(when, default=0.0), "reads": merged}, complete


def resolve_entries(
    graph: Graph, project_path: str | Path,
) -> list[tuple[str, dict[str, Any]]]:
    """Cheap half of restoring a cache: read the manifest and keep only the
    entries whose fingerprint still matches the *current* graph — no blobs
    are touched. Returns `[(node_id, meta), ...]` in manifest order; each
    still needs `load_blob` to actually fetch its output. Never raises.

    `meta["behind"]` is true for a result that was out of date when it was
    saved. It is worth showing, and a node waiting to be asked goes on serving
    it, but it is not what the node would give now. One from before an update
    is not among them, however often the file has been saved since."""
    manifest, _damaged = _read_manifest(project_path)
    if (manifest is None
            or manifest.get("cache_schema") not in SUPPORTED_SCHEMAS):
        return []
    return _current(graph, manifest.get("nodes", {}))


def _current(graph: Graph, found: dict[str, Any],
             ) -> list[tuple[str, dict[str, Any]]]:
    """Those of a file's entries that `resolve_entries` returns."""
    memo: dict[str, str] = {}
    entries = []
    for node_id, meta in found.items():
        if node_id not in graph.nodes or not isinstance(meta, dict):
            continue
        try:
            fp = node_fingerprint(graph, node_id, memo)
        except Exception:
            continue
        saved = str(meta.get("fingerprint"))
        if fp != _unmarked(saved) or saved.startswith(_BEFORE):
            continue
        entries.append((node_id, {**meta, "behind": True}
                        if saved.startswith(_BEHIND) else meta))
    return entries


def _from_before_update(graph: Graph, saved: dict[str, dict[str, Any]],
                        current: "Iterable[str]") -> dict[str, str]:
    """`{node id: the fingerprint in the file}` for the results an update
    left behind (`OutputCache.before`): not among the `current` ones, and made
    by another flograph or by another edition of the step. Or that one has
    left behind already, and the file says so.

    What hangs below one of those is one as well, whoever made it: a new
    version of a node pack raises only its own steps. Not a result that was
    out of date already when it was saved, or that was made by just this
    flograph: something else changed, and it goes as it always has.
    """
    before: dict[str, str] = {}
    fed_by: set[str] = set()        # those, and what keeps no result below one
    current = set(current)
    for node_id in graph.topo_order():
        if node_id in current:
            continue
        below = not fed_by.isdisjoint(graph.predecessors(node_id))
        meta = saved.get(node_id)
        if meta is not None:
            fingerprint = str(meta.get("fingerprint"))
            made, here = meta["made"], _made_here(graph.nodes[node_id])
            if not fingerprint.startswith(_BEFORE) and (
                    fingerprint.startswith(_BEHIND) or not (
                    below or made.get("flograph") != here["flograph"]
                    or made.get("step", here.get("step")) != here.get("step"))):
                continue
            before[node_id] = fingerprint
        elif not below:
            continue
        fed_by.add(node_id)
    return before


@dataclass
class RestoreReport:
    """What opening a project got back from its cached results, and why the
    rest did not come (issue 8).

    `cached` counts the manifest's entries for nodes still in the graph.
    `stale` is the ones whose fingerprint no longer matches — something that
    made them changed since the file was saved: a node's settings, anything
    upstream, or the script behind a node, which a new flograph often
    changes. `starts` is the topmost of those, the ones no other out-of-date
    entry feeds: where the change is. `unreadable` is a manifest that is
    there but could not be used — damaged, or written by a newer cache schema.
    """

    cached: int = 0
    stale: list[str] = field(default_factory=list)
    starts: list[str] = field(default_factory=list)
    unreadable: bool = False


def restore_report(graph: Graph, project_path: str | Path,
                   restored: Iterable[str]) -> RestoreReport:
    """Account for the entries `register_cache` did not restore.

    Restoring stays forgiving — an entry that does not match is skipped and
    its node re-runs. It used to be silent as well, and silent is what made a
    big flow that had lost most of its cache (every node below one whose
    script changed in an upgrade) look like a bug in the cache. Never raises.
    """
    manifest, damaged = _read_manifest(project_path)
    if manifest is None:
        return RestoreReport(unreadable=damaged)
    present = [n for n in manifest.get("nodes", {}) if n in graph.nodes]
    if manifest.get("cache_schema") not in SUPPORTED_SCHEMAS:
        return RestoreReport(cached=len(present), unreadable=True)
    back = set(restored)
    stale = [n for n in present if n not in back]
    # Where it starts: an out-of-date entry with no out-of-date entry above
    # it — walked through uncached nodes too, so an edit two steps up is not
    # blamed on the first cached node below it.
    children: dict[str, list[str]] = {}
    for node_id in graph.nodes:
        for parent in _dependencies(graph, node_id):
            children.setdefault(parent, []).append(node_id)
    below: set[str] = set()
    frontier = list(stale)
    while frontier:
        for child in children.get(frontier.pop(), ()):
            if child not in below:
                below.add(child)
                frontier.append(child)
    return RestoreReport(len(present), stale,
                         [n for n in stale if n not in below])


def sidecar_stats(project_path: str | Path) -> tuple[int, int]:
    """How much room the cached results take and what they held uncompressed.

    Returns `(bytes on disk, raw bytes recorded)`. The disk figure is the
    stored size of every blob — the ``.pkl`` files of a side-car folder, or
    the ``cache/*.pkl`` members of a bundle — true whatever wrote them; the
    raw figure sums the manifest's per-entry `raw_bytes`, which only entries
    this app wrote since compression know, so a carried-over blob counts
    toward the first number and not the second. The pair is for one line in
    the resource monitor's hover: what the cache costs on the drive, against
    what the same values would have cost raw. Anything unreadable reads as
    zero — a hover line never earns an exception.
    """
    try:
        source = open_cache_source(project_path)
        try:
            disk = source.total_blob_bytes()
        finally:
            source.close()
    except (OSError, ValueError, zipfile.BadZipFile):
        return 0, 0
    manifest, _damaged = _read_manifest(project_path)
    raw = 0
    for meta in (manifest or {}).get("nodes", {}).values():
        if isinstance(meta, dict):
            value = meta.get("raw_bytes")
            if isinstance(value, int) and value > 0:
                raw += value
    return disk, raw


RUNS_FILE = "runs.json"


def save_run_history(history: RunHistory, project_path: str | Path) -> None:
    """Write the run records beside the cache, so reopening shows the
    project's previous runs instead of a blank statistics window.

    Lives in the side-car rather than the .flograph file on purpose: it is
    derived data, regenerated by running again, and a run-timing log has no
    business inside a document somebody diffs. Written atomically like the
    manifest; OSError propagates for the caller to weigh (the window's own
    save swallows it — losing a timing log must not fail a completed save).
    """
    cache_dir = _cache_dir_for(project_path)
    payload = {"runs": [record.to_dict() for record in reversed(history.all())]}
    tmp = cache_dir / f"{RUNS_FILE}.tmp"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, cache_dir / RUNS_FILE)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def load_run_history(project_path: str | Path) -> list[RunRecord]:
    """The saved runs, oldest first, or [] when there are none.

    A missing, corrupt, or half-written file is simply "no history" — the
    statistics window degrades to what this session has seen, exactly as it
    always did on a first open. A project saved without its cache carries no
    history at all, by the same reasoning: it is derived data."""
    try:
        source = open_cache_source(project_path)
        try:
            text = source.read_text(RUNS_FILE)
        finally:
            source.close()
    except (OSError, ValueError, zipfile.BadZipFile, zlib.error, EOFError):
        return []
    if text is None:
        return []
    try:
        payload = json.loads(text)
        records = [RunRecord.from_dict(d)
                   for d in payload.get("runs", [])]
    except (ValueError, TypeError, AttributeError):
        return []
    return [r for r in records if isinstance(r, RunRecord)]


def _stored_bytes(project_path: str | Path, node_id: str) -> bytes:
    """One blob as stored, through container.read_blob for a bundle so that
    reading back a whole flow does not parse the zip's directory per node.
    Falls back to a side-car folder exactly where open_cache_source does."""
    if container.is_bundle(project_path):
        try:
            return container.read_blob(project_path, node_id)
        except container.DamagedBlob:
            raise
        except zipfile.BadZipFile:
            pass
    return _DirSource(_cache_dir_for(project_path)).blob_bytes(node_id)


def load_blob(project_path: str | Path, node_id: str) -> Any:
    """Expensive half: unpickle one node's cached output. This is the part
    that can take a long time for large DataFrames/figures — callers that
    care about UI responsiveness (see flograph.engine.cache_worker) run this
    off the GUI thread, one node at a time. Raises on any failure; the
    caller decides whether to skip or surface it.

    The first bytes say how the blob is stored, so every era reads forever.
    Old side-cars written raw before compression existed, compressed blobs
    since schema 3, large ones in pieces, and the mixed directory a project
    accumulates when the setting was toggled — all one code path
    (`blobs.load`), and no trust placed in a manifest that may be older or
    newer than its blobs.

    Raises NotAsSaved, before any of it is unpickled, for one that isn't what
    the save put there."""
    return blobs.load(_checked_bytes(project_path, node_id),
                      _OutputsUnpickler)


class NotAsSaved(container.DamagedBlob):
    """A stored result is another one than was saved: it has another
    checksum."""


def _checked_bytes(project_path: str | Path, node_id: str) -> bytes:
    while True:
        should = _stored_sums(project_path).get(node_id)
        try:
            return _as_saved(_stored_bytes(project_path, node_id), should)
        except NotAsSaved:
            # or was the file saved again between those two?
            if _stored_sums(project_path).get(node_id) == should:
                raise


def _as_saved(data: bytes, should: Optional[str]) -> bytes:
    """`data`, if this is its checksum. A result that an older flograph saved
    has none."""
    if should and hashlib.sha256(data).hexdigest() != should:
        raise NotAsSaved("a stored result isn't the one that was saved")
    return data


class _Summing:
    """A file, and the checksum of what was read from it or written to it."""

    def __init__(self, fh: IO[bytes]) -> None:
        self._fh, self._sum = fh, hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = self._fh.read(size)
        self._sum.update(data)
        return data

    def write(self, data: Any) -> int:
        self._sum.update(data)
        return self._fh.write(data)

    @property
    def sha256(self) -> str:
        return self._sum.hexdigest()


_stamps_read: dict[str, tuple] = {}


def stored_stamps(project_path: str | Path) -> dict[str, tuple]:
    """`{node id: (which value its blob in this file is, when that was
    computed)}`, the first None in a file from before stamps. Remembered for
    as long as the file stays as it is: one is asked for with every value
    loaded.

    Raises OSError when the file cannot be read just now, and remembers
    nothing. Taken for a file without stamps, it had every result another
    window put there pass for this one's.
    """
    return _stored_list(project_path)[0]


def _stored_sums(project_path: str | Path) -> dict[str, str]:
    """`{node id: the checksum of its blob}`, as for `stored_stamps`."""
    return _stored_list(project_path)[1]


def _stored_list(project_path: str | Path) -> tuple[dict, dict]:
    path = str(project_path)
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return {}, {}   # a side-car folder can be there without it
    state = (info.st_size, info.st_mtime_ns)
    known = _stamps_read.get(path)
    if known is None or known[0] != state:
        manifest, _damaged = _read_manifest(path)
        if manifest is None:
            raise OSError(f"what is stored in {path} cannot be read")
        listed = {node_id: meta
                  for node_id, meta in manifest.get("nodes", {}).items()
                  if isinstance(meta, dict)}
        known = (state, ({n: (meta.get("blob_id"), meta.get("timestamp"))
                          for n, meta in listed.items()},
                         {n: meta["sha256"] for n, meta in listed.items()
                          if meta.get("sha256")}))
        _stamps_read.clear()        # one project is open at a time
        _stamps_read[path] = known
    return known[1]


class AnotherValue(Exception):
    """The file holds a different result for this node than the one that was
    in it when it was opened: somebody has saved over it since."""


def _refuse_another(where: Stored) -> None:
    now = stored_stamps(where.path).get(where.node_id)
    if now is not None and not where.is_as_described(*now):
        raise AnotherValue(where.node_id)


def load_stored(entry: CacheEntry) -> dict[str, Any]:
    """The value of an entry that is on disk, and no other. What
    OutputCache.set_loader is given; also runs on pool threads."""
    where = entry.stored
    while True:
        try:
            _refuse_another(where)
            outputs = load_outputs(where.path, where.node_id)
            _refuse_another(where)      # saved over as it was being read?
            return where.pick(outputs)
        except Exception as exc:
            # By this window's own save? Then that has put it somewhere else.
            tried, where = where, entry.next_stored
            if where is None or where == tried:
                if isinstance(exc, NotAsSaved):
                    entry.refused = True
                raise


def load_outputs(project_path: str | Path, node_id: str) -> Any:
    """`load_blob` plus storage normalisation.

    Normalising here rather than in the cache keeps engine.cache free of both
    I/O and pandas, and puts the conversion exactly where old blobs come back:
    a value written months ago carries whatever layout pandas used then, and
    on real project caches the Python-string layout costs two-thirds more
    memory than the Arrow one for identical data.
    """
    return normalize_strings(load_blob(project_path, node_id))


def load_cached_outputs(graph: Graph, project_path: str | Path,
                        node_id: str) -> Optional[dict[str, Any]]:
    """Load one cached node output, following aliases as needed.

    This is for callers that need one named result from a saved project,
    without restoring every cache blob into memory. Invalid or unreadable
    entries return None so the caller can run the graph instead. One that was
    out of date when it was saved is still returned: `resolve_entries` says
    which those are.
    """
    try:
        entries = resolve_entries(graph, project_path)
    except Exception:
        return None
    metas = dict(entries)
    if node_id not in metas:
        return None
    visiting: set[str] = set()

    def read(current: str) -> Optional[dict[str, Any]]:
        if current in visiting:
            return None
        meta = metas.get(current)
        if not isinstance(meta, dict):
            return None
        visiting.add(current)
        try:
            alias = meta.get("alias")
            if isinstance(alias, dict):
                if not _alias_matches_source(meta, metas):
                    return None
                source = read(str(alias.get("node", "")))
                port, output_port = alias.get("port"), alias.get("as")
                if (source is None or port not in source
                        or not isinstance(output_port, str)):
                    return None
                return {output_port: source[port]}
            outputs = load_outputs(project_path, current)
            return outputs if isinstance(outputs, dict) else None
        except Exception:
            return None
        finally:
            visiting.discard(current)

    return read(node_id)


def _with_sources(metas: dict[str, dict], wanted: "Iterable[str]") -> set[str]:
    """`wanted`, and every entry one of them is only another name for."""
    keep: set[str] = set()
    stack = list(wanted)
    while stack:
        node_id = stack.pop()
        if node_id in keep or node_id not in metas:
            continue
        keep.add(node_id)
        if is_alias(metas[node_id]):
            stack.append(metas[node_id]["alias"].get("node"))
    return keep


def register_cache(graph: Graph, cache: OutputCache,
                   project_path: str | Path,
                   only: "Iterable[str] | None" = None,
                   before_update: bool = False) -> list[str]:
    """Register every still-valid cache entry *without loading anything*.

    The counterpart to load_cache, and what opening a project should do. It
    reads one JSON file and allocates nothing: each node is recorded as
    cached-but-spilled, which is enough for it to count as clean, and its
    value is fetched only when something actually asks for it.

    The difference is not marginal. On a 14-node project whose side-car holds
    2M-row frames, load_cache costs about 4 GB of resident memory before the
    user has pressed anything; this costs a directory read.

    `only` limits it to those nodes: `flograph run` computes everything
    afresh except what the app would not have re-run either, a frozen node
    and one that waits to be asked.

    A result that was out of date when it was saved is registered as well, and
    its node goes into `cache.behind`: whoever marks the others as done must
    leave that one marked out of date.

    With `before_update` so is one that an update has left behind, and its
    node goes into `cache.before`. That is for the window, which has a card
    to show it on; it would otherwise be blank, and the next save would throw
    the old figure away before anybody could compare it with the new one
    (flograph issue #156). To be left marked out of date in the same way.
    Nor does the window lose what hangs below a step that isn't on this PC
    (`_take_marks`).
    """
    cache.set_loader(load_stored)
    project = str(project_path)
    registered = []
    registered_ids: set[str] = set()
    source = open_cache_source(project_path)
    try:
        manifest, made = _saved(project_path)
        saved = _results(manifest, made)
        if before_update and any(map(_without_code, graph.nodes.values())):
            _take_marks(graph, saved, made)
        entries = _current(graph, saved)
        metas = current = dict(entries)
        before = (_from_before_update(graph, saved, current)
                  if before_update else {})
        if before:
            # in the order of the file, where what is only another name for
            # a result comes after it
            entries = [(n, metas.get(n, meta)) for n, meta in saved.items()
                       if n in metas or n in before]
            metas = dict(entries)
        if only is not None:
            kept = _with_sources(metas, only)
            entries = [(n, meta) for n, meta in entries if n in kept]
        for node_id, meta in entries:
            alias = meta.get("alias") if is_alias(meta) else None
            if alias is not None:
                # No blob of its own; it resolves through its source, which
                # is registered too and may itself still be spilled.
                if None in (alias.get("node"), alias.get("port"),
                            alias.get("as")):
                    continue
                # ...and only once that source has been. A source refused
                # above (see _alias_matches_source) leaves every link below
                # it with nothing to resolve through: registered anyway they
                # count as done, never load, and hold a card on its
                # placeholder and the restore bar up for good. The entries
                # are in the topological order the save wrote, so one pass
                # carries a whole chain.
                if (not _alias_matches_source(meta, metas)
                        or alias["node"] not in registered_ids):
                    continue
                cache.register_spilled(
                    node_id, None, meta.get("wall_time", 0.0),
                    memory_bytes=meta.get("bytes", 0) or 0,
                    port_names=tuple(meta.get("ports") or (alias["as"],)),
                    alias_of=alias["node"], alias_port=alias.get("port"),
                    column_names=_columns_from(meta),
                    timestamp=meta.get("timestamp"),
                    made=meta["made"], before=before.get(node_id),
                )
            else:
                cache.register_spilled(
                    node_id, project, meta.get("wall_time", 0.0),
                    memory_bytes=_known_size(meta, source, node_id),
                    port_names=tuple(meta.get("ports") or ()),
                    column_names=_columns_from(meta),
                    blob_id=meta.get("blob_id"),
                    timestamp=meta.get("timestamp"),
                    made=meta["made"], before=before.get(node_id),
                )
            registered.append(node_id)
            registered_ids.add(node_id)
            if meta.get("behind"):
                cache.behind.add(node_id)
    finally:
        source.close()
    # One that was out of date, and that an update has left behind since, does
    # not come back. That it was is still to be said by the next save.
    cache.behind.update(
        n for n, meta in saved.items() if n in graph.nodes and n not in current
        and str(meta.get("fingerprint")).startswith(_BEHIND)
        and n not in before)
    cache.behind |= _said_behind(manifest) & graph.nodes.keys()
    cache.unkept.update((n, made[n]) for n in graph.nodes
                        if n in made and n not in registered_ids)
    # For every node, not only the ones with a value to show: one with Drop
    # Output on comes back as clean on its readers' word (settled_on_open).
    # For a node that comes back dirty, its next run goes by the record, and
    # replaces it.
    for node_id, record in reads_by_name(graph, _said_reads(manifest)).items():
        if only is None or node_id in registered_ids:
            cache.reads[node_id] = record
    cache.behind |= _read_the_other_way(graph, cache)
    if only is None:
        for node_id, record in _records(manifest.get("read_before")).items():
            if node_id in graph.nodes:
                cache.reads.setdefault(node_id, record)
    # Only with a result, or the word of its readers that there was one: a
    # step that shows nothing has nothing missing from it.
    if lost := _said_lost(manifest):
        old = cache.behind | cache.before.keys()
        for node_id in registered_ids.union(settled_on_open(
                graph, registered_ids - old, old)) & lost.keys():
            graph.set_lost(node_id, lost[node_id])
    return registered


def up_to_date(graph: Graph, cache: OutputCache,
               registered: Iterable[str]) -> list[str]:
    """Of a file that was just opened, the steps to mark as done: those it
    has a result for that isn't an older one (`registered` is what
    `register_cache` gave), and those that keep none and have run all the
    same. Of the latter nothing is saved, but what was made from them is, and
    vouches for them (`settled_on_open`)."""
    behind = cache.behind.union(cache.before, stale_frozen(graph))
    current = [node_id for node_id in registered if node_id not in behind]
    return [*current, *settled_on_open(graph, current, behind)]


def _read_the_other_way(graph: Graph, cache: OutputCache) -> set[str]:
    """The nodes whose results come from dates read in another order than
    this flow has, with those made from them. As in the engine, one that goes
    on serving what it has says so itself, and is as far as it goes. A
    bypassed one has read nothing, whatever its record is from."""
    other = {node_id for node_id, record in cache.reads.items()
             if node_id in graph.nodes and not graph.nodes[node_id].bypassed
             and sources.other_order(record, graph.date_order)}
    handed_on = set()
    for node_id in graph.topo_order() if other else ():
        node = graph.nodes[node_id]
        if (node_id in other
                or not handed_on.isdisjoint(graph.predecessors(node_id))):
            other.add(node_id)
            if not (node.frozen or node.manual):
                handed_on.add(node_id)
    return other


def _known_size(meta: dict, source: "Any", node_id: str) -> int:
    """How big a spilled entry is, without reading it.

    Schema 2 records the measured size. Schema 1 does not, so fall back to the
    blob's size on disk — a stat, and a serviceable lower bound: the readouts
    would otherwise report a reopened project as holding nothing at all.
    """
    recorded = meta.get("bytes")
    if isinstance(recorded, int) and recorded > 0:
        return recorded
    return source.blob_disk_size(node_id)


def load_cache(graph: Graph, cache: OutputCache, project_path: str | Path) -> list[str]:
    """Restore whatever cache entries are still valid for the *current*
    graph. Returns the ids of nodes that were restored — the caller is
    responsible for marking them clean/DONE and notifying the UI, all but
    the ones in `cache.behind`: see register_cache. Never raises: any problem
    just means fewer (or zero) nodes get restored.

    Synchronous end-to-end (resolve + unpickle) — fine for small caches and
    for tests/headless use. The GUI opens a project through `register_cache`
    instead, which loads nothing up front."""
    cache.set_loader(load_stored)
    restored = []
    entries = resolve_entries(graph, project_path)
    for node_id, meta in entries:
        if is_alias(meta):
            continue        # no blob of its own; rebuilt below from its source
        try:
            outputs = load_outputs(project_path, node_id)
        except Exception:
            continue
        cache.set(node_id, outputs, meta.get("wall_time", 0.0))
        restored.append(node_id)
    restored.extend(restore_aliases(graph, cache, entries))
    cache.behind.update(node_id for node_id, meta in entries
                        if meta.get("behind") and cache.has(node_id))
    return restored


# --------------------------------------------------------------------------
# Writing the whole .flograph file
#
# `save_cache` / `write_cache_plan` above still write the legacy side-car
# folder — the headless/test path. The GUI writes a *bundle* through the two
# halves below: `plan_project_save` snapshots the graph, the blob plan and
# the run history on the calling (GUI) thread; `write_project` streams the
# archive out wherever the caller puts it (a pool thread, via
# ui.cache_worker.CacheSaveRunnable). The split is the same one
# plan_cache_save / write_cache_plan make, for the same reason.
# --------------------------------------------------------------------------


@dataclass
class ProjectSavePlan:
    """A save snapshotted away from the live graph and cache.

    `project` is `graph_to_dict` output; `blobs` is a `plan_cache_save`
    plan; `runs` is the run-history payload. The graph-only export (a
    `.flowf` file) does not go through here — it is a plain
    `serialization.save`.
    """

    project: dict
    blobs: list[BlobPlan]
    runs: dict
    reads: dict = field(default_factory=dict)
    behind: list = field(default_factory=list)
    made: dict = field(default_factory=dict)
    lost: dict = field(default_factory=dict)
    read_before: dict = field(default_factory=dict)
    keep_out: "KeepOut" = field(default_factory=lambda: KeepOut(), repr=False)
    #: {step: what each of its settings is when nobody sets it}, as this
    #: window's edition of the step has it: see `meanwhile.is_same_flow`
    defaults: dict = field(default_factory=dict, repr=False)


def plan_project_save(graph: Graph, cache: OutputCache,
                      history: "RunHistory | None" = None) -> ProjectSavePlan:
    """The cheap, GUI-thread half of a save. Mirrors `plan_cache_save`,
    which it reuses for the blob half.

    The same during a run as outside one. A save made mid-run used to plan
    no blobs and copy every one the previous file held, manifest and all —
    so a node re-run since that file was written (after Reset Caches, or
    over a source that changed) went into the new file with its *old* value
    under a fingerprint that still matched, and came back as current on
    reopen with nothing to say otherwise (issue 8). The live cache needs no
    such caution: the GUI thread owns it, so this snapshot is one instant of
    it, and a node dirtied for a re-run is absent, or in it as out of date;
    either way it runs again next open.
    """
    keep_out = KeepOut.of(graph)
    runs = {"runs": []}
    if history is not None:
        runs = {"runs": [keep_out.clean_run(r.to_dict())
                         for r in reversed(history.all())]}
    blobs = plan_cache_save(graph, cache)
    reads, before = copy.deepcopy(plan_reads(graph, cache))
    return ProjectSavePlan(graph_to_dict(graph), blobs, runs, reads,
                           plan_behind(graph, cache),
                           plan_made(graph, cache, blobs),
                           plan_lost(graph, cache, keep_out),
                           before, keep_out,
                           defaults=defaults_of(graph))


def defaults_of(graph: Graph) -> dict[str, dict]:
    """See `ProjectSavePlan.defaults`."""
    return {node.id: node.spec.default_params()
            for node in graph.nodes.values()}


def write_project(project_path: str | Path, plan: ProjectSavePlan, *,
                  prev_path: "str | Path | None" = None,
                  compress: bool = True, progress: Any = None,
                  skipped: "list[str] | None" = None,
                  kept: "list[str] | None" = None,
                  patience: float = container.SWAP_PATIENCE_S,
                  expected: "container.Stamp | None" = None,
                  stamps: "list[container.Stamp] | None" = None) -> int:
    """Write the whole .flograph bundle, atomically. Returns the number of
    cache entries recorded.

    `project.json`, then each planned blob streamed out (spilled and
    unchanged ones copied verbatim from the file each says it is in), then the
    manifest and run history. So what a save costs follows what changed since
    the last one, not what the project holds.

    `prev_path` has no use any more, and need not be passed. It was the one
    file to copy from, and after a Save As that failed the results are in
    another.

    `patience` is how long to wait for another program to let go of the file
    being replaced, or of one that is copied from (container.FileInUse if it
    never does); the GUI thread passes 0.

    `expected` is the state the file has to be in still, just before it is
    replaced: container.SavedMeanwhile if it isn't (see `meanwhile.save`,
    which is what a window calls). None to replace whatever is there. `stamps`
    collects the state of the file that was written.

    An `OSError` from the writes propagates (a full disk is the user's to
    fix — see the module docstring); anything else while pickling one entry
    skips just that entry, which then loads dirty next open. Pass a list as
    `skipped` to hear which: their ids are appended, so the caller can say
    so now rather than leave it to be found on reopen.

    A result that is only in the previous file, and may not go into this one,
    is read into memory before that file is replaced: a save must not take
    away what the window still has on show. `kept` collects those.
    """
    files = _SavedFiles(patience)
    rescued: dict[str, tuple[CacheEntry, dict]] = {}
    places: dict[str, Stored] = {}
    done = 0
    total = len(plan.blobs)

    def tick() -> None:
        nonlocal done
        done += 1
        if progress is not None:
            progress(done, total)

    try:
        with container.BundleWriter(project_path, patience,
                                    expected) as writer:
            writer.write_project(plan.project)
            manifest = _write_planned_blobs(
                writer, plan.blobs, files, compress, tick, skipped,
                plan.keep_out, rescued)
            writer.write_manifest(
                _manifest(manifest, plan.reads, plan.behind, plan.made,
                          plan.lost, plan.read_before))
            writer.write_runs(plan.runs)
            # Close what was copied from *before* BundleWriter.__exit__ does
            # its os.replace: on Windows, replacing a file another handle still
            # has open fails, and on a plain Save it is `project_path` itself.
            files.close()
            for node_id, (entry, outputs) in rescued.items():
                if not entry.resident:
                    entry.fill(outputs)
                    if kept is not None:
                        kept.append(node_id)
            for node_id, entry, _fingerprint, _link in plan.blobs:
                meta = manifest.get(node_id)
                if meta is None:
                    continue
                if is_alias(meta):
                    alias = meta["alias"]
                    place = places[alias["node"]].handed_on(alias["port"],
                                                            alias["as"])
                else:
                    place = Stored(str(project_path), node_id,
                                   meta["blob_id"], meta["timestamp"])
                entry.next_stored = places[node_id] = place
            writer.commit()
    finally:
        files.close()
    if stamps is not None:
        stamps.append(writer.stamp)

    # The file is in place, so these values have a stored copy the next save
    # can take, and it is the one to read from here on: after a Save As the
    # old file is somebody else's to change, or to delete. Writing to the
    # entries from here is safe: the plan holds the entry itself, and a node
    # that has run again since has a different one.
    for node_id, entry, _fingerprint, _link in plan.blobs:
        if node_id in places:
            entry.stored = places[node_id]
    discard_sidecar(project_path)
    return len(manifest)


class _SavedFiles:
    """The files a save copies results out of, each opened once it is needed.
    As a rule that is one, the project as it was last saved. After a Save As
    that failed, the results nobody has looked at yet are in another."""

    def __init__(self, patience: float) -> None:
        self._patience = patience
        self._open: dict[str, tuple[Any, dict[str, dict]]] = {}

    def open(self, path: str) -> "tuple[Any, dict[str, dict]]":
        """The file, and its own list of what is in it. FileInUse if another
        program will not let us have it: a save that went on without it would
        put a file in its place with none of those results."""
        if path not in self._open:
            try:
                container.open_to_read(path, self._patience).close()
            except FileNotFoundError:
                pass        # and they are gone, which the save will say
            except OSError:
                if container.folder_is_there(path):
                    raise   # and else it is the same: a copy on this PC
            source = open_cache_source(path)
            self._open[path] = source, _stored_entries(source)
        return self._open[path]

    def close(self) -> None:
        while self._open:
            self._open.popitem()[1][0].close()


#: {stamp of a blob: the secrets it was searched for}, while flograph is open
_SEARCHED_FOR: dict[str, frozenset] = {}


@dataclass(frozen=True)
class KeepOut:
    """What must not go into the file with the results: the secrets this
    flow reads from its .env file or the environment.

    The step that reads one is never saved (`uses_env`), but the one below
    it that was handed the key is an ordinary step, and its result is an
    ordinary value with a key in it. A project is a thing people send each
    other, so each result is searched as it is written, and one that holds a
    secret is left out: that step runs again on the next open, like the one
    it had the key from.
    """

    values: frozenset = frozenset()
    #: which ones those are, for the file: see `was_searched`
    names: tuple = ()
    #: frozen nodes. Each is kept for the result it has, so when that can't
    #: be saved, somebody has to be told.
    pinned: frozenset = frozenset()
    #: {node id: the parts of an LLM Config that `secrets.scrub` asks about}
    configs: dict = field(default_factory=dict)

    @classmethod
    def of(cls, graph: Graph) -> "KeepOut":
        # one that was replaced or deleted since the project was opened may
        # still work, and still be in what a frozen step holds
        found = {**graph.secrets_seen, **secrets.named(graph)}
        return cls(frozenset(found), tuple(sorted(
            {hashlib.sha256(name.encode()).hexdigest()[:12]
             for name in found.values()})), frozenset(
            node.id for node in graph.nodes.values() if node.frozen), {
            node.id: SimpleNamespace(type_id=node.type_id,
                                     params=dict(node.params))
            for node in graph.nodes.values()
            if node.type_id == "flograph.ai.llm_config"})

    @cached_property
    def needles(self) -> tuple[bytes, ...]:
        return secrets.needles(self.values)

    @cached_property
    def spelt(self) -> frozenset:
        return secrets.spelt(self.values)

    @cached_property
    def _beginnings(self) -> frozenset:
        return secrets.beginnings(self.values)

    def was_searched(self, node_id: str, stored: dict) -> bool:
        """Whether a blob was searched for all of today's secrets when it went
        into the file. A key typed into a step and moved to the .env file
        later is a new one, and may well be in what was made before.

        By name, as a hash: the names are nobody else's business and their
        values never go into a file. While flograph is open it is also
        known what they were, and a frozen one is searched again the first
        time: its name may have a new value by now, and nothing else would
        make that step run again.

        Builds from before results were stored in pieces said this under
        "searched", and said it as well of one in pieces, which they can't
        read. So that word counts for nothing.
        """
        names, blob_id = stored.get("looked_for"), stored.get("blob_id")
        if not isinstance(blob_id, str) or not isinstance(names, list) \
                or any(name not in names for name in self.names):
            return False
        return _SEARCHED_FOR.get(
            blob_id, frozenset() if node_id in self.pinned else self.values
        ).issuperset(self.values)

    def searched(self, blob_id: str) -> dict:
        """What to say of a blob that has just been searched."""
        if len(_SEARCHED_FOR) > 20_000:
            _SEARCHED_FOR.clear()
        _SEARCHED_FOR[blob_id] = self.values
        return {"looked_for": list(self.names)} if self.names else {}

    def clean(self, node_id: str, outputs: Any) -> Any:
        node = self.configs.get(node_id)
        return outputs if node is None else secrets.scrub(node, outputs)

    def clean_run(self, run: dict) -> dict:
        """One run's history without a key in it: what a step gave back is
        described in a few words there, and for text those are its first."""
        for node in run.get("nodes", ()):
            said = str(node.get("summary") or "")
            if said.startswith("str") and secrets.begins(
                    said, self._beginnings):
                node["summary"] = "str"
        return run

    def passes(self, prev: "Any", node_id: str) -> bool:
        """Whether a blob from a file nobody searched may be copied on.

        Costs a read of the blob, once: the copy is marked as searched. One
        that the file has damaged passes, for the copy itself to find out and
        deal with, and so does one that hasn't got the checksum it should.
        One that arrived whole and still can't be read does not: nobody can
        say what is in it.
        """
        if node_id not in self.configs and not self.values:
            return True
        watch = secrets.Watch(self.needles)
        try:
            with prev.blob_open(node_id) as src:
                try:
                    for chunk in blobs.chunks(src):
                        watch.feed(chunk)
                        if watch.found:
                            return False
                except blobs.Unreadable:
                    while src.read(1 << 20):
                        pass        # raises at the end if the file is damaged
                    return False
        except (OSError, zipfile.BadZipFile, zlib.error, EOFError):
            return True
        except Exception:
            return False
        if watch.found:
            return False
        if node_id not in self.configs:
            return True
        should = _stored_entries(prev).get(node_id, {}).get("sha256")
        try:
            outputs = blobs.load(_as_saved(prev.blob_bytes(node_id), should),
                                 _OutputsUnpickler)
        except NotAsSaved:
            return True
        except Exception:
            return False        # an LLM Config that won't load: it is free to re-run
        return self.clean(node_id, outputs) is outputs


def _pickle_blob(writer: "container.BundleWriter", node_id: str,
                 outputs: Any, compress: bool, large: bool,
                 watch: "secrets.Watch | None" = None) -> tuple[int, int, str]:
    """Stream one entry's outputs into a bundle member. Returns
    `(raw_bytes, stored_bytes, checksum)`. Raises `OSError` on a full disk
    (the caller lets it propagate) and anything else for an unpicklable value
    (the caller skips that entry). `watch` sees the bytes before they are
    compressed."""
    with writer.open_blob(node_id) as dst:
        summing = _Summing(dst)
        sizes = _store(outputs, summing, compress, large, watch)
        return (*sizes, summing.sha256)


def _copy_stored(writer: "container.BundleWriter", prev: "Any",
                 node_id: str, sha256: Optional[str]) -> tuple[int, str]:
    """Copy an entry's blob straight from the previous file into the new
    bundle, never unpickling it. Returns `(bytes copied, checksum)`. The bytes
    are -1 if the source blob is gone or damaged, with no checksum, and if it
    has another one than it should. `OSError` from the write side — a full
    disk — propagates."""
    try:
        src = prev.blob_open(node_id)
    except (OSError, zipfile.BadZipFile):       # damaged where it begins
        return -1, ""
    with src:
        summing = _Summing(src)
        size = writer.copy_blob(summing, node_id)
    if size < 0:
        return size, ""
    if sha256 and summing.sha256 != sha256:
        writer.drop_blob(node_id)
        size = -1
    return size, summing.sha256


def _stored_entries(source: "Any") -> dict[str, dict]:
    """A saved file's manifest entries, or {} if it has none to offer."""
    try:
        nodes = json.loads(source.read_text("manifest.json") or "{}")["nodes"]
    except (KeyError, TypeError, ValueError, zipfile.BadZipFile, zlib.error):
        return {}
    if not isinstance(nodes, dict):
        return {}
    return {n: meta for n, meta in nodes.items() if isinstance(meta, dict)}


def _read_back(source: "Any", where: Stored,
               sha256: Optional[str]) -> "dict | None":
    """One result out of a saved file, or None if it won't load."""
    try:
        outputs = where.pick(normalize_strings(blobs.load(
            _as_saved(source.blob_bytes(where.node_id), sha256),
            _OutputsUnpickler)))
    except Exception:
        return None
    return outputs if isinstance(outputs, dict) else None


def _is_stored_as(entry: CacheEntry, stored: dict, codec: str) -> bool:
    """Whether the blob `stored` describes, in the file `entry.stored` names,
    holds this entry's value.

    In memory, only the stamp will do. Going by the fingerprint would bring
    back issue 8: a node re-run over a source that had changed has the same
    fingerprint and a different value. It must also be stored the way saving
    is set now, or switching compression would never reach a result that
    does not change.

    Not in memory, the stored blob *is* the value and there is nothing to
    write in its place, so it is refused only if it is known to be another
    one: a second window has saved over the file since. See Stored for how a
    file from before stamps says that.
    """
    stamp = stored.get("blob_id")
    if entry.resident:
        return (stamp is not None and stamp == entry.stored.stamp
                and stored.get("codec", codec) == codec)
    return entry.stored.is_as_described(stamp, stored.get("timestamp"))


def _write_planned_blobs(writer: "container.BundleWriter",
                         plan: list[BlobPlan], files: _SavedFiles,
                         compress: bool, tick: "Any",
                         skipped: "list[str] | None",
                         keep_out: KeepOut,
                         rescued: "dict[str, tuple[CacheEntry, dict]]",
                         ) -> dict[str, Any]:
    """The bundle equivalent of write_cache_plan's loop: one manifest entry
    per planned node, its blob either copied from the file that already holds
    this value or pickled out. A node that gets no entry is appended to
    `skipped`, when one is given; `rescued` collects the values that are
    nowhere but in an old file and will not be in this one."""
    manifest: dict[str, Any] = {}
    codec = "zlib" if compress else "raw"
    for node_id, entry, fingerprint, link in plan:
        base = {
            "fingerprint": fingerprint,
            "wall_time": entry.wall_time,
            "timestamp": entry.timestamp,
            "bytes": entry.memory_bytes,
            "ports": list(entry.ports()),
            **_columns_meta(entry),
        }
        alias = _alias_meta(entry, manifest, link)
        if alias is not None:
            manifest[node_id] = {**base, "alias": alias}
            tick()
            continue

        where, stored = entry.stored, {}
        there = copy_it = refused = False
        if where is not None:
            source, listed = files.open(where.path)
            stored = listed.get(where.node_id, {})
            there = _is_stored_as(entry, stored, codec)
            # Filed under another node's name it may have other outputs with
            # it, and goes in as what this node hands on, under its own.
            copy_it = there and where.node_id == node_id
        searched = keep_out.was_searched(node_id, stored)
        if copy_it and not searched and not keep_out.passes(source, node_id):
            copy_it, refused = False, True
        should = stored.get("sha256")
        size, sha256 = (_copy_stored(writer, source, node_id, should)
                        if copy_it else (-1, ""))
        if size < 0 and sha256:
            entry.refused = True
        if size >= 0:
            # a file from before stamps gives its blobs one as they pass
            blob_id = stored.get("blob_id")
            if not blob_id or not isinstance(blob_id, str):
                blob_id = uuid.uuid4().hex
            manifest[node_id] = {
                **base,
                **{key: stored[key] for key in ("codec", "raw_bytes")
                   if key in stored},
                "disk_bytes": size, "sha256": sha256, "blob_id": blob_id,
                **({"looked_for": stored["looked_for"]} if searched
                   else keep_out.searched(blob_id))}
            tick()
            continue
        # Asked now, not remembered from above: a load finishing on the GUI
        # thread can bring the value into memory partway through this.
        outputs = entry.outputs if entry.resident else None
        if outputs is None and there and not copy_it:
            outputs = _read_back(source, where, should)
            if outputs is not None:
                rescued[node_id] = entry, outputs
        if outputs is None:
            if skipped is not None and (
                    not refused or node_id in keep_out.pinned):
                skipped.append(node_id)
            tick()
            continue            # source blob gone — loads dirty next open

        watch = secrets.Watch(keep_out.needles) if keep_out.values else None
        try:
            raw_bytes, disk_bytes, sha256 = _pickle_blob(
                writer, node_id, keep_out.clean(node_id, outputs),
                compress, entry.memory_bytes >= LARGE_BYTES, watch)
        except OSError:
            raise
        except Exception:
            writer.drop_blob(node_id)       # what was written before it failed
            if skipped is not None:
                skipped.append(node_id)
            tick()
            continue            # unpicklable output — loads dirty next open
        if watch is not None and watch.found:
            # Not one of `skipped` unless it is frozen, nor is one refused
            # above: nothing went wrong, and the step that reads the key is
            # left out without a word as well.
            writer.drop_blob(node_id)
            if skipped is not None and node_id in keep_out.pinned:
                skipped.append(node_id)
            tick()
            continue
        blob_id = uuid.uuid4().hex
        manifest[node_id] = {**base, "codec": codec, "raw_bytes": raw_bytes,
                             "disk_bytes": disk_bytes, "sha256": sha256,
                             "blob_id": blob_id,
                             **keep_out.searched(blob_id)}
        if not refused:
            rescued.pop(node_id, None)      # it is in this one now
        tick()
    return manifest
