"""A .flograph project file is one of two things on disk:

  * **a zip bundle** — ``project.json`` plus a ``cache/`` tree (the
    manifest, one pickle blob per cached node, and the run history). This
    is what every ``.flograph`` save writes: one file you can hand to
    someone, cached results and all.
  * **plain JSON** — the graph alone, byte-identical to what flograph has
    always written. Produced by *File ▸ Export Workflow* as a ``.flowf``
    (for version control), and by every ``.flograph`` written before the
    bundle format existed.

``core.serialization.load`` sniffs the first bytes and dispatches; this
module owns the bundle side. Two properties the sidecar-folder design had
are kept:

  * **Lazy open.** ``BundleReader`` reads only the zip's central directory,
    so opening a project still touches one small manifest and inflates no
    blob — a node's output is pulled from its member only when something
    asks for it (see ``engine.cache_persistence``).
  * **Crash safety.** ``BundleWriter`` builds the whole archive in a
    helper file of its own and swaps it in with ``os.replace`` only once
    ``commit()`` has been called and the archive closed cleanly. A crash
    mid-write leaves the previous file untouched — there is no
    half-written state to recover, which is simpler than the per-blob
    atomicity the folder needed. The archive is forced to the disk before
    the swap, so a power cut cannot leave the name pointing at a file whose
    contents never landed.

A zip keeps its directory at the *end*, so a file that lost its tail (a copy
cut short, a sync that stopped) will not open as a zip at all although the
graph, written first, is still whole. ``ProjectFile`` reads it from the front
then, and ``ProjectFile.left`` says what it found.

Blobs are stored, not deflated: what they hold is already compressed when
cache compression is on (``engine.blobs`` tells how from the first bytes of
each), and deflating an incompressible stream a second time only burns CPU.
The small JSON members are deflated.
"""
from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import re
import struct
import sys
import threading
import time
import uuid
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Callable, Iterator

#: First four bytes of every zip file (local file header signature).
ZIP_MAGIC = b"PK\x03\x04"

PROJECT_MEMBER = "project.json"
CACHE_PREFIX = "cache/"
MANIFEST_MEMBER = "cache/manifest.json"
RUNS_MEMBER = "cache/runs.json"
ASSET_PREFIX = "assets/"

#: How long a finished save keeps trying to take the old file's place while
#: something else has that file open. Windows refuses the swap for as long as
#: anyone is reading: flograph loading a result, a second window, a sync tool,
#: a virus scanner. Those are over in moments; a save is not worth losing to
#: one. Only ever waited out on a pool thread — see BundleWriter.
SWAP_PATIENCE_S = 6.0
#: How long a save waits for the turn of another, see `_turn`.
TURN_S = 5.0

#: Elsewhere a file can be replaced while it is being read, so a refusal
#: there means the folder is not ours to write in, and waiting changes nothing.
_READERS_BLOCK_SWAP = sys.platform == "win32"

#: How old a helper file has to be before it is taken for what a crash left
#: behind. Anything younger may be a save that another PC is making just now.
LEFTOVER_AGE_S = 24 * 60 * 60


class DamagedBlob(zipfile.BadZipFile):
    """One stored result is damaged; the bundle around it still opens."""


class TwoOfOneName(zipfile.BadZipFile):
    """Two parts of a bundle have the same name, and nobody can say which of
    them is meant. flograph never writes one."""


class TooBig(MemoryError):
    """The flow in a file, or the list of its results, is bigger than whoever
    asked for it wanted to read."""


class FileInUse(PermissionError):
    """Another program has the project file open, so it could not be read, or
    a complete new one could not take its place. The file is untouched."""


class LeftAlone(Exception):
    """A save has left the file as it was, because somebody has to say, or to
    do, something first."""


class SavedMeanwhile(LeftAlone):
    """The file is not the one that was opened any more: somebody else saved
    it. `stamp` is what it is now."""

    def __init__(self, stamp: "Stamp") -> None:
        super().__init__("The file was saved by somebody else meanwhile.")
        self.stamp = stamp


class NotThere(FileNotFoundError):
    """The file to be saved over is gone, or its folder can't be reached:
    `folder` says whether that one is there. Asks the disk for it."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(errno.ENOENT, os.strerror(errno.ENOENT), str(path))
        self.folder = folder_is_there(path)


class ReadOnly(PermissionError):
    """The file, or the folder it is in, is not for this user to change."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(errno.EACCES, os.strerror(errno.EACCES), str(path))


def refuse_read_only(path: str | Path) -> None:
    """Raises ReadOnly for a file that says it isn't to be written."""
    if os.path.isfile(path) and not os.access(path, os.W_OK):
        raise ReadOnly(path)


def folder_is_there(path: str | Path) -> bool:
    """Whether the folder `path` is in can be reached. A drive that was pulled
    out, or a server that is away, says no in a dozen different ways."""
    return os.path.isdir(os.path.dirname(os.path.abspath(path)))


def replace_file(tmp: str | Path, target: str | Path,
                 patience: float = SWAP_PATIENCE_S,
                 check: "Callable[[], None] | None" = None) -> None:
    """``os.replace``, waiting out a reader for up to `patience` seconds.

    Only a PermissionError is waited on, and only where the target is a file
    and not simply read-only: nothing else gets better with time. `check` is
    asked before every attempt, and raises if the target may not go: whoever
    has it open may be about to save it. Nor does anybody else who checks
    replace the target between that and the swap."""
    deadline = time.monotonic() + patience
    pause = 0.02
    while True:
        try:
            if check is None:
                os.replace(tmp, target)
            else:
                with _turn(target, patience):
                    check()
                    os.replace(tmp, target)
            return
        except PermissionError as exc:
            if (not _READERS_BLOCK_SWAP or not os.path.isfile(target)
                    or not os.access(target, os.W_OK)):
                raise
            if time.monotonic() + pause > deadline:
                raise FileInUse(exc.errno, exc.strerror, str(target)) from exc
        time.sleep(pause)
        pause = min(pause * 2, 0.5)


@contextmanager
def _turn(target: str | Path, patience: float) -> "Iterator[None]":
    """One save after the other, on any number of PCs: whoever could make the
    helper file with this name has the turn, for a few milliseconds.

    Best effort, since a crash can leave the file there, and some servers
    can't say who was first. It isn't waited for long, and then not at all."""
    mark = _helper_file(Path(target), f"{0:010}")
    until = time.monotonic() + min(patience, TURN_S)
    # on Windows it goes with whoever made it, whatever happens to them
    how = os.O_CREAT | os.O_EXCL | getattr(os, "O_TEMPORARY", 0)
    held = None
    while held is None:
        try:
            held = os.open(mark, how)
        except (FileExistsError, PermissionError) as exc:
            # refused as well while it is on its way out
            if patience == 0:
                raise FileInUse(exc.errno, exc.strerror, str(target)) from exc
            if time.monotonic() > until:
                _drop(mark)
                break
            time.sleep(0.005)
        except OSError:
            break
    try:
        yield
    finally:
        if held is not None:
            os.close(held)
            _drop(mark)


def _drop(helper: Path) -> None:
    try:
        os.unlink(helper)
    except OSError:
        pass


def open_to_read(path: str | Path, patience: float = 0.05) -> IO[bytes]:
    """Open a project file that a save may be replacing just now.

    Windows refuses that while the new file takes the old one's place, for a
    few milliseconds. Taken for an answer, it made a good result look lost,
    and a whole file look as if it held none. The usual `patience` is short
    enough for the GUI thread."""
    deadline = time.monotonic() + patience
    while True:
        try:
            return open(path, "rb")
        except PermissionError as exc:
            if not _READERS_BLOCK_SWAP:
                raise
            if time.monotonic() > deadline:
                raise FileInUse(exc.errno, exc.strerror, str(path)) from exc
        time.sleep(0.01)


def flush_to_disk(path: str | Path) -> None:
    """Make sure a file just written is on the disk and not only in the
    system's memory, before anything is replaced by it."""
    with open(path, "rb+") as fh:
        os.fsync(fh.fileno())


def _flush_folder(folder: Path) -> None:
    """The same for the rename itself, where a folder can be flushed.
    Best effort: the swap has already happened."""
    if sys.platform == "win32":
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _helper_file(path: Path, name: str = "") -> Path:
    """Where one save of `path` is written before it takes the project's
    place. By a name nobody else has: two windows, or two PCs on a shared
    folder, that wrote into the same file at once put the mixture there. The
    ``~`` keeps it apart from a copy somebody named after the date."""
    return path.with_name(
        f"{path.name}.~{name or uuid.uuid4().hex[:10]}.tmp")


def _clear_leftovers(path: Path) -> None:
    """Remove the helper files that crashed saves of this project left, the
    one name older versions used for theirs included."""
    clear_leftovers(path, re.compile(
        re.escape(path.name) + r"(\.~[0-9a-f]{10})?\.tmp"))


def clear_leftovers(path: Path, ours: re.Pattern[str]) -> None:
    """Remove the files with a name of `ours` beside `path` that a crash left
    there. Best effort.

    Their age is told from `path`, which has just been written into the same
    folder. This PC's own clock may be wrong."""
    try:
        before = path.stat().st_mtime - LEFTOVER_AGE_S
        with os.scandir(path.parent) as entries:
            found = [entry.path for entry in entries
                     if ours.fullmatch(entry.name)
                     and entry.is_file(follow_symlinks=False)]
    except OSError:
        return
    for name in found:
        try:
            if os.stat(name).st_mtime < before:
                os.unlink(name)
        except OSError:
            continue


def blob_member(node_id: str) -> str:
    """The archive member holding one node's cached output. Node ids are
    already constrained to what a filename allows (the folder layout used
    ``<id>.pkl`` too), so no escaping is needed."""
    return f"{CACHE_PREFIX}{node_id}.pkl"


def asset_member(data: bytes) -> str:
    """The archive member for a file that is kept in a project. Its name says
    what is in it."""
    return ASSET_PREFIX + hashlib.sha256(data).hexdigest()


def blob_node_id(member: str) -> str:
    """Inverse of :func:`blob_member`."""
    return member[len(CACHE_PREFIX):-len(".pkl")]


#: What the two kinds of file are called, in any mix of capitals: a mail
#: program or a scanner's folder can hand on REPORT.FLOGRAPH.
PROJECT_SUFFIX = ".flograph"
WORKFLOW_SUFFIX = ".flowf"


def is_project_name(path: str | Path) -> bool:
    return os.fspath(path).lower().endswith(PROJECT_SUFFIX)


def is_workflow_name(path: str | Path) -> bool:
    return os.fspath(path).lower().endswith(WORKFLOW_SUFFIX)


def is_bundle(path: "str | Path | ProjectFile") -> bool:
    """True if `path` is a zip bundle rather than plain JSON.

    A missing or unreadable file is not a bundle — the caller falls through
    to the JSON path, which raises the error the user should see."""
    if isinstance(path, ProjectFile):
        return path.is_bundle
    try:
        with open_to_read(path) as fh:
            return fh.read(4) == ZIP_MAGIC
    except OSError:
        return False


#: What Python's zip reader raises, besides BadZipFile, over an entry that
#: says it is packed or locked in a way flograph never uses (RuntimeError, and
#: NotImplementedError is one), or has a name that is no text (ValueError).
_ODD_ENTRY = (RuntimeError, ValueError)


class BundleReader:
    """Random-access reader over a .flograph zip bundle.

    Cheap to open — only the central directory is read. Use as a context
    manager or call :meth:`close`. Every accessor returns ``None`` / a
    falsy value for a missing member rather than raising: a bundle written
    by a newer build, or one whose cache half was stripped on a
    save-without-cache, still has to open.

    A damaged bundle raises ``BadZipFile`` here, whatever Python's own reader
    makes of the damage, so that nobody has to know the rest of its errors.
    """

    def __init__(self, path: str | Path,
                 file: "IO[bytes] | None" = None) -> None:
        """`file` is `path` opened already; it is closed with the reader, but
        not where there is none because the bundle is damaged."""
        self._file = open_to_read(path) if file is None else file
        try:
            self._zip = zipfile.ZipFile(self._file)
            names = self._zip.namelist()
            self._names = set(names)
            if len(names) > len(self._names):
                raise TwoOfOneName("two parts of it have the same name")
        except BaseException as exc:
            if file is None:
                self._file.close()
            if isinstance(exc, _ODD_ENTRY):
                raise zipfile.BadZipFile(str(exc)) from exc
            raise

    def __enter__(self) -> "BundleReader":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self._zip.close()
        self._file.close()

    def has(self, member: str) -> bool:
        return member in self._names

    def read_bytes(self, member: str) -> "bytes | None":
        if member not in self._names:
            return None
        with self.open(member) as fh:
            # Without a number Python unpacks all there is, whatever size the
            # list says. Nothing is checked if nothing is asked for.
            return fh.read(max(self.full_size(member), 1))

    def read_text(self, member: str) -> "str | None":
        data = self.read_bytes(member)
        return None if data is None else data.decode("utf-8")

    def open(self, member: str) -> IO[bytes]:
        """A streaming read handle for one member — for copying a blob into
        a new bundle without holding it in memory. Raises ``KeyError`` if
        the member is absent; callers that might ask for a missing blob
        check :meth:`has` first."""
        info = self._zip.getinfo(member)
        if info.header_offset < 0:
            # With bytes missing further on, everything seems to begin that
            # much too early. Python would look in front of the start of the
            # file, and hand on what the system says to that.
            raise zipfile.BadZipFile("some of its bytes are missing")
        try:
            return self._zip.open(info)
        except (*_ODD_ENTRY, zipfile.BadZipFile) as exc:
            if info.compress_type == zipfile.ZIP_STORED:
                # A result with only the lines in front of it damaged is still
                # shown (read_blob), so a save has to be able to copy it.
                return io.BytesIO(_stored_data(self._file, info))
            raise zipfile.BadZipFile(str(exc)) from exc

    def members(self) -> list[str]:
        return self._zip.namelist()

    def blob_members(self) -> list[str]:
        return sorted(n for n in self._names
                      if n.startswith(CACHE_PREFIX) and n.endswith(".pkl"))

    def full_size(self, member: str) -> int:
        """Bytes this member has when it is unpacked, as the list says."""
        return self._zip.getinfo(member).file_size

    def stored_size(self, member: str) -> int:
        """Bytes this member occupies in the archive, or 0 if absent — for
        the resource monitor's on-disk cache figure."""
        try:
            return self._zip.getinfo(member).compress_size
        except KeyError:
            return 0


class ProjectFile(os.PathLike):
    """A project's file, read once: the flow, the list of its results, its
    runs, and the files that are kept inside it. The results themselves stay
    where they are, and are fetched when something asks for one.

    It goes wherever opening a project takes a path (`serialization.load`,
    `cache_persistence.register_cache`, `load_run_history` and what they
    call), and then nobody looks at the disk again. On a shared drive each
    look is a wait, and there used to be sixteen of them. It is also one file:
    somebody else may save over it between two looks.

    Reads everything on being made, and touches nothing but the file, so it
    can be made on any thread. Raises OSError if the file can't be read. What
    is damaged in it is only said to whoever asks for that part, as
    `BundleReader` would say it.
    """

    def __init__(self, path: str | Path, patience: float = 0.05,
                 whole: bool = True, most: "int | None" = None) -> None:
        """`patience` as for `open_to_read`. Not `whole`: the flow and the
        list of its results, which is all that a `stamp` goes by. Raises
        TooBig, before they are read, if one of them has more bytes than
        `most`."""
        self._path = os.fspath(path)
        self._wanted = (PROJECT_MEMBER, MANIFEST_MEMBER) + (
            (RUNS_MEMBER,) if whole else ())
        self._assets, self._most = whole, most
        #: a file from before bundles, or a .flowf: the whole of it
        self.plain = b""
        self._read: "dict[str, bytes | Exception]" = {}
        self._sizes: dict[str, int] = {}
        self._from_front: dict[str, bytes] = {}
        #: why it won't open as the bundle it says it is
        self.damage: "zipfile.BadZipFile | None" = None
        with open_to_read(path, patience) as file:
            info = os.fstat(file.fileno())
            #: how big it is and when it was written, to tell it from a later one
            self.state = (info.st_size, info.st_mtime_ns)
            self.is_bundle = file.read(4) == ZIP_MAGIC
            file.seek(0)
            if self.is_bundle:
                self._take_in(file)
            else:
                self._refuse_more(info.st_size)
                self.plain = file.read()

    def _refuse_more(self, size: int) -> None:
        if self._most is not None and size > self._most:
            raise TooBig(f"{size} bytes")

    def _take_in(self, file: IO[bytes]) -> None:
        try:
            reader = BundleReader(self._path, file)
        except zipfile.BadZipFile as exc:
            self.damage = exc
        else:
            self._take_members(reader)
        if not (isinstance(self._read.get(PROJECT_MEMBER), bytes)
                or isinstance(self.damage, TwoOfOneName)):
            self._from_front = _members_from_front(file, self._assets,
                                                   self._refuse_more)

    def _take_members(self, reader: BundleReader) -> None:
        for member in reader.members():
            if member.startswith(CACHE_PREFIX) and member.endswith(".pkl"):
                self._sizes[member] = reader.stored_size(member)
            elif member in self._wanted or (
                    self._assets and member.startswith(ASSET_PREFIX)):
                self._refuse_more(reader.full_size(member))
                try:
                    self._read[member] = reader.read_bytes(member)
                except (OSError, EOFError, zipfile.BadZipFile,
                        zlib.error) as exc:
                    self._read[member] = exc

    def left(self) -> dict[str, bytes]:
        """What can still be read of a damaged bundle: the flow and the files
        that are kept in it, by member name. The flow is the one its own list
        leads to, and only without that the first in the file. Whoever tells
        of a flow and whoever opens it have to read it the same way.

        Not the results: the list that says which of them are current is
        written after them, in the part most likely missing."""
        return self._from_front or {
            member: data for member, data in self._read.items()
            if isinstance(data, bytes)}

    def __fspath__(self) -> str:
        return self._path

    def __str__(self) -> str:
        return self._path

    # -- as BundleReader has them

    def __enter__(self) -> "ProjectFile":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        """Nothing is open."""

    def has(self, member: str) -> bool:
        return member in self._read or member in self._sizes

    def read_bytes(self, member: str) -> "bytes | None":
        found = self._read.get(member)
        if isinstance(found, Exception):
            raise found
        return found

    def read_text(self, member: str) -> "str | None":
        data = self.read_bytes(member)
        return None if data is None else data.decode("utf-8")

    def blob_members(self) -> list[str]:
        return sorted(self._sizes)

    def stored_size(self, member: str) -> int:
        return self._sizes.get(member, 0)


def reader_of(path: "str | Path | ProjectFile") -> "BundleReader | ProjectFile":
    """What reads the members of a bundle: from the disk, or from what was
    read of it already. Raises BadZipFile for a damaged one either way."""
    if not isinstance(path, ProjectFile):
        return BundleReader(path)
    if path.damage is not None:
        raise path.damage
    return path


def plain_bytes(path: "str | Path | ProjectFile") -> bytes:
    """A project that is not a bundle, whole."""
    return (path.plain if isinstance(path, ProjectFile)
            else Path(path).read_bytes())


@dataclass(frozen=True)
class Stamp:
    """One state of a project's file, to tell it from a later one."""

    size: int
    mtime_ns: int
    #: see `content_of`; "" if that part of the file is damaged
    content: str
    #: see `settings_of`: the flow, whatever its results
    settings: str = ""
    #: see `flow_in`, to compare it with another version of the flow
    flow: "dict | None" = field(default=None, compare=False, repr=False)

    def is_same(self, other: "Stamp") -> bool:
        """The same flow with the same results. When it was written says
        nothing: a sync program or a wrong clock changes that alone. For a
        damaged file there is nothing else to go by."""
        if self.content or other.content:
            return self.content == other.content
        return (self.size, self.mtime_ns) == (other.size, other.mtime_ns)


def settings_of(project: bytes) -> str:
    """What somebody made of a flow, in one short text: what `differences`
    can tell. Not where they had scrolled to, nor which flograph wrote it down
    or in what order. "" if it can't be read."""
    return _sum_of(flow_in(project))


def _sum_of(flow: "dict | None") -> str:
    return "" if flow is None else _sum(
        json.dumps(flow, sort_keys=True).encode("utf-8"))


#: What a save notes of the window, of this PC and of flograph itself, and
#: what somebody chose to look at on a page.
_NOT_SETTINGS = {
    "flow": ("canvas_views", "folded_page_groups", "canvases_folded",
             "folders"),
    "nodes": ("version",), "frames": ("holds", "holds_layout"),
    "pages": ("maximized_tile", "preview_mode", "preview_zoom",
              "preview_flow")}


def flow_in(project: bytes) -> "dict | None":
    """The "graph" of a project.json with nothing but what somebody made of
    it, each step, frame, shape and page under its id. None if it can't be
    read."""
    try:
        flow = json.loads(project, parse_float=_number)["graph"]
        flow = in_short(_without(flow, "flow"))
        for kind in ("nodes", "frames", "shapes", "pages"):
            flow[kind] = {each["id"]: _without(each, kind)
                          for each in flow.get(kind) or ()}
        for page in flow["pages"].values():
            page["tiles"] = {each["id"]: each
                             for each in page.get("tiles") or ()}
        # a wire that was pulled out and put back has another id
        flow["connections"] = sorted(
            [*wire["src"], *wire["dst"]]
            for wire in flow.get("connections") or ())
        flow["order"] = list(flow["pages"])
        return flow
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def _without(entry: dict, kind: str) -> dict:
    return {key: value for key, value in entry.items()
            if key not in _NOT_SETTINGS.get(kind, ())}


#: Longer than any name. A picture that was pasted has millions of letters.
_LONG = 1000


def in_short(value: Any) -> Any:
    """A part of a flow with its long texts as their sums: that is enough to
    tell two of them apart, and the window keeps a flow for as long as it is
    open."""
    if isinstance(value, str):
        return value if len(value) <= _LONG else (
            f"sha256:{_sum(value.encode('utf-8', 'surrogatepass'))}")
    if isinstance(value, dict):
        return {key: in_short(each) for key, each in value.items()}
    if isinstance(value, (list, tuple)):
        return [in_short(each) for each in value]
    return value


def _number(text: str) -> "int | float":
    """The canvas makes a 100.0 of a 100."""
    number = float(text)
    return int(number) if number.is_integer() else number


def content_of(project: bytes, manifest: bytes = b"") -> str:
    """What is in a project's file, in one short text: the flow, and the list
    of its results. A .flowf is all `project`."""
    return f"{_sum(project)}.{_sum(manifest)}"


def _sum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stamp(path: "str | Path | ProjectFile",
          patience: float = 0.05) -> Stamp:
    """Of what was read already, or else of the file as it is now. Raises
    OSError if it can't be read."""
    file = path if isinstance(path, ProjectFile) else ProjectFile(
        path, patience, whole=False)
    project, manifest = flow_and_results(file)
    if project is None:
        return Stamp(*file.state, "")
    flow = flow_in(project)
    return Stamp(*file.state, content_of(project, manifest), _sum_of(flow),
                 flow)


def flow_and_results(file: ProjectFile) -> "tuple[bytes | None, bytes]":
    """project.json, or all of a .flowf, and the list of the results. None if
    one of them is damaged."""
    if not file.is_bundle:
        return file.plain, b""
    if file.damage is not None:
        return None, b""
    try:
        return (file.read_bytes(PROJECT_MEMBER) or b"",
                file.read_bytes(MANIFEST_MEMBER) or b"")
    except (OSError, EOFError, zipfile.BadZipFile, zlib.error):
        return None, b""


def flow_to_open(file: ProjectFile) -> "bytes | None":
    """The project.json, or all of a .flowf, that will be opened out of this
    file, even if the rest of it is damaged. None if there is none."""
    if not file.is_bundle:
        return file.plain
    return file.left().get(PROJECT_MEMBER)


def as_written(data: dict,
               put: "Callable[[str, bytes], Any]" = lambda *_: None) -> bytes:
    """The project.json of a flow (`graph_to_dict`). The files that are kept
    inside it go beside that in a bundle: `put(member, its bytes)`."""
    # Asset bytes belong to the project, never to the disposable cache.
    import base64
    import copy
    from .managed_folder import FILES_PARAM
    data = copy.deepcopy(data)
    written = set()
    for node in data.get("graph", {}).get("nodes", []):
        params = node.get("params", {})
        files = params.get(FILES_PARAM)
        if not files:
            continue
        refs = {}
        for name, encoded in files.items():
            raw = base64.b64decode(encoded, validate=True)
            member = asset_member(raw)
            if member not in written:
                put(member, raw)
                written.add(member)
            refs[name] = member
        params.pop(FILES_PARAM)
        node["managed_assets"] = refs
    return json.dumps(data, indent=2).encode("utf-8")


class BundleWriter:
    """Builds a .flograph bundle in a helper file and swaps it in on
    :meth:`commit` plus a clean close.

    Members go in in order: ``project.json``, then each blob, then the
    manifest and run history. A blob is either streamed in by the caller
    (:meth:`open_blob`) or byte-copied from a previous bundle
    (:meth:`copy_blob`) — the copy path is what keeps a save whose cache
    has not changed from re-pickling gigabytes.
    """

    def __init__(self, path: str | Path,
                 patience: float = SWAP_PATIENCE_S,
                 expected: "Stamp | None" = None) -> None:
        """`patience`: see SWAP_PATIENCE_S. 0 on the GUI thread, which must
        not wait — the caller there retries on a pool thread instead.
        `expected`: the state the file has to be in just before it is
        replaced, or SavedMeanwhile is raised and it stays as it is. None to
        replace whatever is there."""
        self._path = Path(path)
        self._patience = patience
        self._expected = expected
        self._sums: list[str] = [_sum(b""), _sum(b"")]
        self._flow: "dict | None" = None
        #: of the file that was written, once it is in place
        self.stamp: "Stamp | None" = None
        self._tmp = _helper_file(self._path)
        self._zip: "zipfile.ZipFile | None" = None
        self._committed = False

    def __enter__(self) -> "BundleWriter":
        try:
            # "x": never into a file that is there already
            self._zip = zipfile.ZipFile(
                self._tmp, "x", compression=zipfile.ZIP_DEFLATED,
                allowZip64=True)
        except PermissionError as exc:
            if folder_is_there(self._path):
                raise ReadOnly(self._path) from exc
            raise
        return self

    def __exit__(self, exc_type: Any, *rest: Any) -> None:
        assert self._zip is not None
        swapped = False
        try:
            self._zip.close()
            if exc_type is None and self._committed:
                flush_to_disk(self._tmp)
                written = os.stat(self._tmp)
                replace_file(self._tmp, self._path, self._patience,
                             self._still_there)
                swapped = True
                self.stamp = Stamp(written.st_size, written.st_mtime_ns,
                                   ".".join(self._sums), _sum_of(self._flow),
                                   self._flow)
                _flush_folder(self._path.parent)
                # A folder can be a long one, and the GUI thread must not wait.
                if self._patience:
                    _clear_leftovers(self._path)
        finally:
            # A save that could not be finished leaves no second copy of
            # the project lying beside it.
            if not swapped:
                self._tmp.unlink(missing_ok=True)

    def _still_there(self) -> None:
        """Whether the file is the one this may replace. What it says is read
        each time: on some disks two saves can have the same size and time."""
        if self._expected is None:
            return
        try:
            before = os.stat(self._path)
            now = stamp(self._path, patience=0)
            after = os.stat(self._path)     # nobody came during the reading
        except FileNotFoundError as exc:
            raise NotThere(self._path) from exc
        if (not now.is_same(self._expected)
                or (before.st_size, before.st_mtime_ns)
                != (after.st_size, after.st_mtime_ns)):
            raise SavedMeanwhile(now)

    # -- JSON members ----------------------------------------------------

    def write_project(self, data: dict) -> None:
        assert self._zip is not None
        project = as_written(data, self._zip.writestr)
        self._sums[0], self._flow = _sum(project), flow_in(project)
        self._zip.writestr(PROJECT_MEMBER, project)

    def write_manifest(self, manifest: dict) -> None:
        assert self._zip is not None
        listed = json.dumps(manifest, indent=2).encode("utf-8")
        self._sums[1] = _sum(listed)
        self._zip.writestr(MANIFEST_MEMBER, listed)

    def write_runs(self, payload: dict) -> None:
        assert self._zip is not None
        self._zip.writestr(RUNS_MEMBER, json.dumps(payload))

    # -- blobs ---------------------------------------------------------

    def open_blob(self, node_id: str) -> IO[bytes]:
        """A writable stream for one node's blob, stored uncompressed. The
        caller streams the (already zlib-framed, when compression is on)
        pickle into it. Only one blob stream may be open at a time."""
        assert self._zip is not None
        info = zipfile.ZipInfo(blob_member(node_id))
        info.compress_type = zipfile.ZIP_STORED
        # The size is not known until it has all gone past, and zipfile
        # assumes it will be under 2 GB unless told otherwise: a result
        # bigger than that failed at its last byte and was left out.
        return self._zip.open(info, "w", force_zip64=True)

    def copy_blob(self, source: IO[bytes], node_id: str) -> int:
        """Stream an existing blob in unchanged. Returns bytes written, or
        -1 if the source turned out to be damaged, which a zip only finds at
        the end of reading it. What went in by then is taken out again, so
        the caller can write the result afresh, or leave it out:
        one bad result must not be what stops a whole project saving."""
        assert self._zip is not None
        written = 0
        try:
            with self.open_blob(node_id) as dst:
                while True:
                    chunk = source.read(1 << 20)
                    if not chunk:
                        break
                    dst.write(chunk)
                    written += len(chunk)
        except (zipfile.BadZipFile, zlib.error, EOFError):
            self.drop_blob(node_id)
            return -1
        return written

    def drop_blob(self, node_id: str) -> None:
        """Take the blob just written out again, bytes and all.

        Off the zip's list alone would leave them lying in the file for
        anyone who looks, and one reason to drop a blob is that it holds a
        password. Only for the last one written: the file is cut off where
        it began.
        """
        assert self._zip is not None
        info = self._zip.NameToInfo.get(blob_member(node_id))
        if info is None:
            return
        assert self._zip.filelist[-1] is info
        del self._zip.NameToInfo[blob_member(node_id)]
        self._zip.filelist.pop()
        self._zip.fp.seek(info.header_offset)
        self._zip.fp.truncate()
        self._zip.start_dir = info.header_offset

    def commit(self) -> None:
        """Mark the archive complete. Without this the helper is discarded
        on close and the previous file is left in place."""
        self._committed = True


# -- reading one blob at a time ----------------------------------------------
#
# Opening a zip parses its whole directory. Results are read back one node at
# a time, from more than one thread, so doing that per blob parsed the whole
# directory once for every node in the flow: 464,440 entries to read back 680
# results. The directory of the last bundle read is kept instead, and thrown
# away the moment the file on disk is a different one. The *file* is not kept
# open between blobs, because on Windows that would stop a save replacing it.

_index_lock = threading.Lock()
_index: "tuple[str, tuple[int, int], dict[str, zipfile.ZipInfo]] | None" = None


def _index_of(path: str, fh: IO[bytes]) -> "dict[str, zipfile.ZipInfo]":
    global _index
    stat = os.fstat(fh.fileno())
    stamp = (stat.st_mtime_ns, stat.st_size)
    with _index_lock:
        if _index is not None and _index[:2] == (path, stamp):
            return _index[2]
    with zipfile.ZipFile(fh) as archive:
        members = {info.filename: info for info in archive.infolist()}
    with _index_lock:
        _index = (path, stamp, members)
    return members


def read_blob(path: str | Path, node_id: str) -> bytes:
    """One node's stored bytes, checked against the archive's checksum.

    Raises FileNotFoundError when the bundle holds nothing for the node,
    DamagedBlob when that one result is damaged, and zipfile.BadZipFile when
    the bundle will not open at all."""
    path = str(path)
    with open_to_read(path) as fh:
        info = _index_of(path, fh).get(blob_member(node_id))
        if info is None:
            raise FileNotFoundError(blob_member(node_id))
        if info.compress_type != zipfile.ZIP_STORED:
            # not how flograph writes one, but a file somebody re-zipped
            # by hand still reads
            with zipfile.ZipFile(fh) as archive:
                return archive.read(info)
        return _stored_data(fh, info)


def _stored_data(fh: IO[bytes], info: zipfile.ZipInfo) -> bytes:
    """The data of an entry that isn't packed, going by where the zip's list
    says it is and by its checksum alone. DamagedBlob if it isn't whole."""
    fh.seek(info.header_offset)
    header = fh.read(_LOCAL_HEADER.size)
    if len(header) < _LOCAL_HEADER.size or header[:4] != ZIP_MAGIC:
        raise DamagedBlob(f"there is no {info.filename} where it should be")
    *_, name_length, extra_length = _LOCAL_HEADER.unpack(header)
    fh.seek(name_length + extra_length, os.SEEK_CUR)
    data = _next(fh, info.file_size)
    if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
        raise DamagedBlob(f"{info.filename} is damaged")
    return data


# -- a bundle with its end missing ---------------------------------------------

# signature, version, flags, method, time, date, crc, packed size, full size,
# name length, extra length
_LOCAL_HEADER = struct.Struct("<4s5H3I2H")
_SIZE_IN_EXTRA = 0xFFFFFFFF


def _members_from_front(fh: IO[bytes], kept: bool,
                        refuse: Callable[[int], None]) -> dict[str, bytes]:
    """The archive's members as they were written, read from their own headers
    without the directory at the end. Stops, rather than raises, at the first
    result: everything the graph needs is written before those. {} if two have
    the same name.

    `kept`: the files kept in the project as well, but for those that are
    damaged. `refuse` is told how big a member will be."""
    found: dict[str, bytes] = {}
    names: set[str] = set()
    fh.seek(0)
    while True:
        header = fh.read(_LOCAL_HEADER.size)
        if len(header) < _LOCAL_HEADER.size or header[:4] != ZIP_MAGIC:
            return found
        (_, _, flags, method, _, _, crc, packed, size,
         name_length, extra_length) = _LOCAL_HEADER.unpack(header)
        name = fh.read(name_length).decode("utf-8", errors="replace")
        fh.seek(extra_length, os.SEEK_CUR)
        # flag 8: sizes come after the data. flograph never writes one.
        if name.startswith(CACHE_PREFIX) or flags & 8 or packed == _SIZE_IN_EXTRA:
            return found
        if name in names:
            return {}
        names.add(name)
        if name.startswith(ASSET_PREFIX) and not kept:
            fh.seek(packed, os.SEEK_CUR)
            continue
        refuse(size)
        data = _next(fh, packed)
        try:
            if method == zipfile.ZIP_DEFLATED:
                data = zlib.decompressobj(-15).decompress(data, size or 1)
        except zlib.error:
            continue
        if zlib.crc32(data) == crc:
            found[name] = data


def _next(fh: IO[bytes], size: int) -> bytes:
    """The next `size` bytes, or what there is. Python would make room for all
    of them first, and what a damaged file says can be any number."""
    return fh.read(min(size, os.fstat(fh.fileno()).st_size))
