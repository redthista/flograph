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
graph, written first, is still whole. ``salvage_project`` reads it from the
front instead.

Blobs are stored, not deflated: what they hold is already compressed when
cache compression is on (``engine.blobs`` tells how from the first bytes of
each), and deflating an incompressible stream a second time only burns CPU.
The small JSON members are deflated.
"""
from __future__ import annotations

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
from pathlib import Path
from typing import IO, Any, Iterator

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

#: Elsewhere a file can be replaced while it is being read, so a refusal
#: there means the folder is not ours to write in, and waiting changes nothing.
_READERS_BLOCK_SWAP = sys.platform == "win32"

#: How old a helper file has to be before it is taken for what a crash left
#: behind. Anything younger may be a save that another PC is making just now.
LEFTOVER_AGE_S = 24 * 60 * 60


class DamagedBlob(zipfile.BadZipFile):
    """One stored result is damaged; the bundle around it still opens."""


class FileInUse(PermissionError):
    """Another program has the project file open, so it could not be read, or
    a complete new one could not take its place. The file is untouched."""


def replace_file(tmp: str | Path, target: str | Path,
                 patience: float = SWAP_PATIENCE_S) -> None:
    """``os.replace``, waiting out a reader for up to `patience` seconds.

    Only a PermissionError is waited on, and only where the target is a file
    and not simply read-only: nothing else gets better with time."""
    deadline = time.monotonic() + patience
    pause = 0.02
    while True:
        try:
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


def _helper_file(path: Path) -> Path:
    """Where one save of `path` is written before it takes the project's
    place. By a name nobody else has: two windows, or two PCs on a shared
    folder, that wrote into the same file at once put the mixture there. The
    ``~`` keeps it apart from a copy somebody named after the date."""
    return path.with_name(f"{path.name}.~{uuid.uuid4().hex[:10]}.tmp")


def _clear_leftovers(path: Path) -> None:
    """Remove the helper files that crashed saves of this project left, the
    one name older versions used for theirs included. Best effort.

    Their age is told from the project file, which has just been written into
    the same folder. This PC's own clock may be wrong."""
    ours = re.compile(re.escape(path.name) + r"(\.~[0-9a-f]{10})?\.tmp")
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


def blob_node_id(member: str) -> str:
    """Inverse of :func:`blob_member`."""
    return member[len(CACHE_PREFIX):-len(".pkl")]


def is_bundle(path: str | Path) -> bool:
    """True if `path` is a zip bundle rather than plain JSON.

    A missing or unreadable file is not a bundle — the caller falls through
    to the JSON path, which raises the error the user should see."""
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

    def __init__(self, path: str | Path) -> None:
        self._file = open_to_read(path)
        try:
            self._zip = zipfile.ZipFile(self._file)
        except _ODD_ENTRY as exc:
            self._file.close()
            raise zipfile.BadZipFile(str(exc)) from exc
        except BaseException:
            self._file.close()
            raise
        self._names = set(self._zip.namelist())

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
            return fh.read()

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

    def blob_members(self) -> list[str]:
        return sorted(n for n in self._names
                      if n.startswith(CACHE_PREFIX) and n.endswith(".pkl"))

    def stored_size(self, member: str) -> int:
        """Bytes this member occupies in the archive, or 0 if absent — for
        the resource monitor's on-disk cache figure."""
        try:
            return self._zip.getinfo(member).compress_size
        except KeyError:
            return 0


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
                 patience: float = SWAP_PATIENCE_S) -> None:
        """`patience`: see SWAP_PATIENCE_S. 0 on the GUI thread, which must
        not wait — the caller there retries on a pool thread instead."""
        self._path = Path(path)
        self._patience = patience
        self._tmp = _helper_file(self._path)
        self._zip: "zipfile.ZipFile | None" = None
        self._committed = False

    def __enter__(self) -> "BundleWriter":
        # "x": never into a file that is there already
        self._zip = zipfile.ZipFile(
            self._tmp, "x", compression=zipfile.ZIP_DEFLATED, allowZip64=True)
        return self

    def __exit__(self, exc_type: Any, *rest: Any) -> None:
        assert self._zip is not None
        swapped = False
        try:
            self._zip.close()
            if exc_type is None and self._committed:
                flush_to_disk(self._tmp)
                replace_file(self._tmp, self._path, self._patience)
                swapped = True
                _flush_folder(self._path.parent)
                # A folder can be a long one, and the GUI thread must not wait.
                if self._patience:
                    _clear_leftovers(self._path)
        finally:
            # A save that could not be finished leaves no second copy of
            # the project lying beside it.
            if not swapped:
                self._tmp.unlink(missing_ok=True)

    # -- JSON members ----------------------------------------------------

    def write_project(self, data: dict) -> None:
        assert self._zip is not None
        # Asset bytes belong to the project, never to the disposable cache.
        import copy
        import base64
        import hashlib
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
                member = "assets/" + hashlib.sha256(raw).hexdigest()
                if member not in written:
                    self._zip.writestr(member, raw)
                    written.add(member)
                refs[name] = member
            params.pop(FILES_PARAM)
            node["managed_assets"] = refs
        self._zip.writestr(PROJECT_MEMBER, json.dumps(data, indent=2))

    def write_manifest(self, manifest: dict) -> None:
        assert self._zip is not None
        self._zip.writestr(MANIFEST_MEMBER, json.dumps(manifest, indent=2))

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
    data = fh.read(info.file_size)
    if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
        raise DamagedBlob(f"{info.filename} is damaged")
    return data


# -- a bundle with its end missing ---------------------------------------------

# signature, version, flags, method, time, date, crc, packed size, full size,
# name length, extra length
_LOCAL_HEADER = struct.Struct("<4s5H3I2H")
_SIZE_IN_EXTRA = 0xFFFFFFFF


def _members_from_front(fh: IO[bytes]) -> "Iterator[tuple[str, bytes]]":
    """The archive's members in the order they were written, read from their
    own headers without the directory at the end. Stops, rather than raises,
    at the first one that is cut short, fails its checksum, or is a result:
    everything the graph needs is written before those."""
    while True:
        header = fh.read(_LOCAL_HEADER.size)
        if len(header) < _LOCAL_HEADER.size or header[:4] != ZIP_MAGIC:
            return
        (_, _, flags, method, _, _, crc, packed, _,
         name_length, extra_length) = _LOCAL_HEADER.unpack(header)
        name = fh.read(name_length).decode("utf-8", errors="replace")
        fh.seek(extra_length, os.SEEK_CUR)
        # flag 8: sizes come after the data. flograph never writes one.
        if name.startswith(CACHE_PREFIX) or flags & 8 or packed == _SIZE_IN_EXTRA:
            return
        data = fh.read(packed)
        try:
            if method == zipfile.ZIP_DEFLATED:
                data = zlib.decompressobj(-15).decompress(data)
        except zlib.error:
            return
        if zlib.crc32(data) != crc:
            return
        yield name, data


def salvage_project(path: str | Path) -> "dict[str, bytes] | None":
    """What can still be read of a damaged bundle: ``project.json`` and the
    managed files it names, by member name. None when the graph itself is
    gone. Saved results are not attempted — the list that says which of them
    are current is written after them, in the part most likely missing."""
    found: dict[str, bytes] = {}
    try:
        with open(path, "rb") as fh:
            found.update(_members_from_front(fh))
    except OSError:
        return None
    return found if PROJECT_MEMBER in found else None
