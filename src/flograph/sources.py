"""What a step read from outside the flow, and whether it has changed since.

A step's cached result is what its settings and inputs produce, and the graph
can say when either of those moves. It cannot say when a *file* does: a CSV
overwritten under the same name leaves every step clean, and Run All used to
answer with last week's numbers and a green light (flograph issue #144).

So each step that reads files leaves a record of what it read: a plain dict,
`{"when": <time>, "reads": [<read>, ...]}`, that lives beside the cached
result (`OutputCache.reads`), is saved in the project file, and is compared
with the disk when Run is pressed. A read is one of

    {"kind": "file",   "path": ..., "sig": [size, mtime_ns]}
    {"kind": "folder", "path": ..., "recurse": ..., "pattern": ...,
                       "sig": [count, digest]}
    {"kind": "found",  "path": ..., "args": {...}, "sig": [count, digest]}
    {"kind": "glob",   "path": <pattern>, "sig": [count, digest]}
    {"kind": "newest", "path": <pattern>, "sig": [size, mtime_ns, path]}
    {"kind": "clock",  "path": "day" or "minute", "sig": [which one]}
    {"kind": "order",  "path": "dates", "sig": ["day" or "month"]}

`found` is a folder as `folders.discover` searched it: only the files that
search picks are part of it, so a report written into the same folder is not
taken for new data. `newest` is the most recent file a pattern matches, for a
step that takes that one and leaves the rest. `clock` is not a file: the
step went by today's date, or by the time (`core.clock`). `order` is neither:
the step read dates like 03/04/2026 the way round the flow has them
(`core.dates`). It is held against `Graph.date_order` (`other_order`), and as
far as the disk goes it never changes.

A folder, or a pattern, has a `"newest"` as well: when the newest file in it
was saved, in nanoseconds, which a digest can't say. A record from before
that has none. It is there to be told (`saved_at`), and never compared.

A signature of `[]` says the step looked and there was nothing there. A copy
of flograph from before that existed reads it as a file that has gone, which
costs it a line in the log and nothing else.

`"path"` is where the file was. A read has an `"as"` too where the flow calls
it something else: a path beside the flow, or one that led to another place
here (`places`). A flow is moved, and its files with it, so the look before a
Run asks where that name leads by now, and says what came of it as well when
the file there is not the one that was read.

A read of a child flow, which a Run Flow hands on, has an `"in"`: the flows it
is in, the outermost first, each `{"as": ..., "path": ..., "was": [the folders
it was saved in before], "start": the folder its names start from, if that is
another than its own}`. Its `"as"` is the child's own name for the file, and is
looked for from where the child is.

Nothing here touches Qt or the graph. `tracks`, `planned`, `overlaps`,
`may_write`, `reading_for` and `confirm` are called on the GUI thread and
never look at the disk there: a stat on a network drive that has gone away
can take half a minute.
"""
from __future__ import annotations

import datetime
import fnmatch
import functools
import glob
import hashlib
import math
import os
import posixpath
import re
import stat
import threading
import time
from dataclasses import replace
from typing import (
    TYPE_CHECKING, Any, Callable, Collection, Iterable, Mapping, Optional)

from . import dated
from .core import clock, dates
from .core.ports import PortType

if TYPE_CHECKING:
    from .places import Place

FILE, FOLDER, FOUND, WIRED = "file", "folder", "found", "wired"
GLOB, NEWEST = "glob", "newest"
CLOCK, ORDER = "clock", "order"

SAME, CHANGED, MISSING = "same", "changed", "missing"
#: Only from `from_before`: it can't be told, and running it again is safe.
UNSURE = "unsure"

#: The signature of something a step looked for and did not find.
_NOT_THERE: list = []

#: Steps whose path is not something they read: a working directory, or a
#: folder shown live by its own card. Comparing those would re-run a shell
#: command because it had written a file where it was told to.
_NOT_A_SOURCE = frozenset({
    "flograph.automation.shell_command",
    "flograph.viz.markdown_wiki",
})

#: What our own folder nodes call "look in subfolders too".
_RECURSE_PARAMS = ("recurse", "recursive", "include_subdirs")

#: A string longer than this is text (or a picture pasted into a setting),
#: not a path.
_LONGEST_PATH = 1024

_SHELL_COMMAND = "flograph.automation.shell_command"
_RUN_FLOW = "flograph.scripting.run_flow"

#: Steps that write where a setting says that is not a `file_save`, because
#: it may be a folder or a new name as well.
_WRITES_TO = {"flograph.automation.file_operations": "destination"}

#: Steps that name their files in a plain text setting, and report them as
#: they run (see `look`). The setting is only asked about a result saved
#: before they did.
_IN_TEXT = {"flograph.connect.duckdb_query": "files",
            "flograph.automation.wait_for_file": "path",
            "flograph.io.read_html": "url"}

#: What code that writes files looks like. Read from the text of the script,
#: so it can only be a guess: a helper imported from elsewhere gives nothing
#: away. When in doubt, yes: a step not known to write over what it reads
#: would write again on every Run.
_OPEN_TO_WRITE = r"""["'](?=[a-z+]*[wax+])[rwxabtU+]{1,4}(?::\w*)?["']"""
_WRITING = re.compile(
    rf"""(?:open|File)\((?:[^()]|\([^()]*\))*?{_OPEN_TO_WRITE}
       | (?:open|File)\([^\n]*?(?:,|mode\s*=)\s*{_OPEN_TO_WRITE}
       | \.to_(?:csv|excel|parquet|json|feather|pickle|hdf|orc|stata|xml|html
                |markdown|latex|sql|netcdf|zarr|file)\(
       | \.(?:write|sink)_\w+\(
       | \b\w*save\w*\(
       | \.dump\(
       | \.(?:commit|executemany|extractall|urlretrieve|unlink|touch|mkdir
            |rmdir|rmtree|hardlink_to|symlink_to)\(
       | \bimwrite\(
       | \bExcelWriter\(
       | \bshutil\.(?!which|disk_usage|get_terminal_size)
       | \bos\.(?:replace|renames?|remove|unlink|rmdir|removedirs|mkdir
                 |makedirs|link|symlink|truncate|utime|system|popen|startfile
                 |spawn\w*|exec\w*)\b
       | \bsubprocess\b
       | \bCOPY\b[^"']*\bTO\b
    """, re.VERBOSE)

#: What code that goes on into subfolders looks like. `**` only as part of a
#: pattern: it is also how Python spells a power and a dict of arguments.
_INTO_SUBFOLDERS = re.compile(
    r"""\brglob\(|\bwalk\(|\*\*[\\/]|["'\\/]\*\*|recursive\s*=\s*True""")

_PLAIN_GLOB = re.compile(r"""[\w\s.*?-]*[*?][\w\s.*?-]*""")


# ------------------------------------------------------------ what to look at

def tracks(node) -> bool:
    """Whether this kind of step reads files its settings can name."""
    return not node.spec.always_run and takes_paths(node)


def takes_paths(node) -> bool:
    """Whether a text wired into this kind of step can name a file to read."""
    spec = node.spec
    return (spec.type_id not in _NOT_A_SOURCE
            and (spec.type_id in _IN_TEXT
                 or any(p.type in ("file_open", "folder_open")
                        for p in spec.params)))


def named_in_text(type_id: str) -> str:
    """The setting of a step that names its files in plain text, "" for a
    step that has none. The one called "files" has a `name = path` a line."""
    return _IN_TEXT.get(type_id, "")


def reads_nothing(spec) -> bool:
    """Whether this is a file step that takes nothing from outside: what is
    in it was typed or stored there, or it only writes."""
    return (spec.type_id in ("flograph.io.table", "flograph.io.managed_folder")
            or writes_files(spec))


def may_go_by_date(node) -> bool:
    """Whether what this kind of step gives can depend on what day it is."""
    return dated.may_go_by(node.type_id)


def runs_every_time(node) -> bool:
    """Whether this node is to run on every Run, changed or not: its script
    says so, or it offers an "always run" tick box and that is ticked (Run
    Flow's "Always run child")."""
    if node.spec.always_run:
        return True
    box = node.spec.param("always_run")
    return (box is not None and box.type == "bool"
            and bool(node.params.get("always_run")))


def writes_files(spec) -> bool:
    return (any(p.type == "file_save" for p in spec.params)
            or spec.type_id in _WRITES_TO)


#: These take a dataset kept as a folder of files, often in subfolders
#: (`year=2025/part-0.parquet`), where they take a file.
_DATASETS = ("flograph.io.read_parquet", "flograph.io.read_file")
_FILE_CONTROL = "flograph.input.file_pick"


#: Steps that give the paths of the files they found, for those below to read.
_HANDS_ON_PATHS = frozenset({
    _FILE_CONTROL, "flograph.io.list_files", "flograph.automation.wait_for_file",
    "flograph.io.read_pdf", "flograph.io.read_pdf_folder",
    "flograph.viz.pdf_viewer"})


def hands_on_paths(node) -> bool:
    """Whether what is below this step may read files where it says they are.
    With code of somebody's own that is any text it gives, unless it could
    write something: that isn't run again for nothing."""
    return node.type_id in _HANDS_ON_PATHS or (
        node.type_id == "flograph.io.read_csv_dict"
        and node.params.get("key") == "full path") or (
        own_code(node) and not may_write(node, node.params)
        and any(port.type is PortType.STRING for port in node.spec.outputs))


def own_code(node) -> bool:
    """Whether this step runs code that did not come with flograph."""
    return (not node.type_id.startswith("flograph.")
            or node.code_override is not None)


@functools.lru_cache(maxsize=512)
def _writes(code: str) -> bool:
    return _WRITING.search(code) is not None


@functools.lru_cache(maxsize=512)
def _into_subfolders(code: str) -> bool:
    return _INTO_SUBFOLDERS.search(code) is not None


def may_write(node, params: Mapping[str, Any]) -> bool:
    """Whether this step could plausibly write files.

    It has a setting that names one, or it can run anything at all, or it is
    somebody's own code and the code looks as if it does.
    """
    return (writes_files(node.spec) or node.type_id == _SHELL_COMMAND
            or (own_code(node) and _writes(node.source)))


def _is_url(text: str) -> bool:
    return "://" in text or text[:5].lower() == "data:"


def is_path(text: str) -> bool:
    """Whether a text can be a path at all, by the look of it."""
    return (0 < len(text) <= _LONGEST_PATH and "\n" not in text
            and not _is_url(text))


def _option(params: Mapping[str, Any], names: Iterable[str]) -> bool:
    return any(bool(params.get(name)) for name in names)


def planned(node, params: Mapping[str, Any],
            inputs: Mapping[str, Any]) -> list[dict]:
    """The reads this run of a step is about to make, not yet signed.

    From the settings as they are handed to the worker (every `${name}`
    already replaced), plus any path that arrives by wire. Does not look at
    the disk, so a wired string is only a candidate here; `Reading` settles
    whether it names anything.
    """
    if not tracks(node):
        return []
    if node.type_id in _IN_TEXT:
        return _planned_in_text(node, params)
    reads: list[dict] = []
    for spec in node.spec.params:
        if spec.type not in ("file_open", "folder_open"):
            continue
        path = str(params.get(spec.name) or "").strip()
        if not is_path(path):
            continue
        if spec.type == "file_open":
            read = {"kind": FILE, "path": path}
            if node.type_id in _DATASETS:
                read["recurse"] = True
            elif node.type_id == _FILE_CONTROL \
                    and params.get("mode") == "folder":
                read["picked"] = True       # see Reading._output_folder
            reads.append(read)
        else:
            reads.append(_folder_read(node, FOLDER, path, params))
    for value in inputs.values():
        if isinstance(value, str) and is_path(value.strip()):
            reads.append(_folder_read(node, WIRED, value.strip(), params))
    return reads


def _planned_in_text(node, params: Mapping[str, Any]) -> list[dict]:
    lines = str(params.get(_IN_TEXT[node.type_id]) or "").splitlines()
    if _IN_TEXT[node.type_id] == "files":       # `name = path`, one a line
        lines = [line.partition("=")[2] for line in lines
                 if not line.lstrip().startswith("#")]
        pattern = GLOB
    else:
        pattern = NEWEST
    return [{"kind": pattern if glob.has_magic(path) else FILE, "path": path}
            for path in map(str.strip, lines) if is_path(path)]


def _folder_read(node, kind: str, path: str,
                 params: Mapping[str, Any]) -> dict:
    """Subfolders count if a setting says so. A step of somebody's own may
    have no such setting and go into them all the same, which only its code
    can say. Counting them always would be wrong the other way: a folder
    another step writes its results into is often right below."""
    if any(name in params for name in _RECURSE_PARAMS):
        recurse = _option(params, _RECURSE_PARAMS)
    else:
        recurse = own_code(node) and _into_subfolders(node.source)
    pattern = str(params.get("pattern") or "")
    if own_code(node) and not _PLAIN_GLOB.fullmatch(pattern):
        pattern = ""            # a regular expression, say, or a list: then
                                # any file counts, rather than none
    return {"kind": kind, "path": path, "recurse": recurse,
            "pattern": pattern}


def _is_listing(read: Mapping[str, Any]) -> bool:
    """Whether a `file` read turned out to be a folder: a File control set to
    pick one, or a dataset kept in several files."""
    sig = read.get("sig") or ()
    return read["kind"] == FILE and len(sig) == 2 and isinstance(sig[1], str)


def overlaps(read: Mapping[str, Any], written: str) -> bool:
    """Whether writing the file `written` could show up in this read."""
    mine, other = one_file(read["path"]), one_file(written)
    if read["kind"] == FILE and not _is_listing(read):
        return mine == other
    if read["kind"] in (GLOB, NEWEST):
        return fnmatch.fnmatchcase(other, mine)
    return mine == other or other.startswith(mine.rstrip("\\/") + os.sep)


def one_file(path: str) -> str:
    """The same text for every way to write the path of one file."""
    return os.path.normcase(os.path.abspath(path))


def of_these(read: Mapping[str, Any], written: Collection[str]) -> list[str]:
    """Those of these files, each as `one_file` has it, that this read
    `overlaps`. A flow can have hundreds, so a single file is not held against
    each of them."""
    if read["kind"] == FILE and not _is_listing(read):
        mine = one_file(read["path"])
        return [mine] if mine in written else []
    return [path for path in written if overlaps(read, path)]


def _folded(text: str) -> str:
    return text.lower() if os.name == "nt" else text


def _names(read: Mapping[str, Any], code: str, words: list[str]) -> bool:
    """Whether a step's code, its settings or a wired text (all `_folded`)
    mention this read by the name of its file or folder."""
    path = read["path"]
    if read["kind"] in (GLOB, NEWEST):
        path = os.path.dirname(path)
    name = _folded(os.path.basename(path.rstrip("\\/")))
    if not name:
        return False            # a whole drive has no name to look for
    # the plain search first: this is on the window's thread, and most of
    # what was read above is mentioned nowhere
    words = [text for text in words if name in text]
    if not words and name not in code:
        return False
    word = re.compile(rf"(?<![\w.-]){re.escape(name)}(?![\w-]|\.\w)")
    if any(word.search(text) for text in words):
        return True
    if read["kind"] != FILE or "." not in name:
        # "data" in a script is more often a variable than a folder, so there
        # it has to be written the way a path is.
        word = re.compile(
            rf"""(?<=["'\\/]){re.escape(name)}(?=["'\\/])""")
    return word.search(code) is not None


def _written_to(node, params: Mapping[str, Any]) -> list[str]:
    return [path for path in (str(params.get(p.name) or "").strip()
                              for p in node.spec.params
                              if p.type == "file_save" or p.name
                              == _WRITES_TO.get(node.type_id))
            if is_path(path)]


def reading_for(node, params: Mapping[str, Any], inputs: Mapping[str, Any],
                above: "Iterable[tuple[str, dict]]" = (),
                order: str = "", place: Any = None) -> "Reading":
    """The `Reading` for one run of a step. `order` is the flow's date order,
    and `place` where it stands.

    `above` is `[(node_id, read), ...]` for everything the steps above this
    one read. Of those it keeps the ones this step is known to write over, or
    that it could be writing over and mentions by name. Not the rest: each
    one kept is signed again after the step, and a file somebody else
    replaced in the meantime would then pass for the one that was read.
    """
    from . import places
    written = [places.full(path, place) for path in _written_to(node, params)]
    anything = (node.type_id == _SHELL_COMMAND
                or (own_code(node) and _writes(node.source)))
    kept = []
    above = list(above)
    if above:
        words = [_folded(value)
                 for value in (*params.values(), *inputs.values())
                 if isinstance(value, str) and len(value) < 100_000
                 ] if anything else []
        code = _folded(node.source) if own_code(node) else ""
        kept = [(node_id, read) for node_id, read in above
                if any(overlaps(read, path) for path in written)
                or (anything and _names(read, code, words))]
    reads = ([] if node.type_id in _IN_TEXT
             else planned(node, params, inputs))
    return Reading(reads, writer=anything,
                   trusted=not own_code(node), written=written,
                   written_to=functools.partial(_written_to, node),
                   searches="folders.discover(" in node.source, above=kept,
                   by_date=may_go_by_date(node), order=order,
                   goes_by=functools.partial(dated.parts, node.type_id,
                                             params, inputs))


# ----------------------------------------------------------- looking at disk

def _digest(rows: Iterable[tuple[str, int, int]]) -> tuple[list, int]:
    """`([how many, a hash of their names, sizes and times], the time of the
    newest)`."""
    total, newest, sha = 0, 0, hashlib.sha1()
    for name, size, mtime_ns in sorted(rows):
        total += 1
        newest = max(newest, mtime_ns)
        sha.update(f"{name}\0{size}\0{mtime_ns}\0".encode("utf-8", "replace"))
    return [total, sha.hexdigest()], newest


#: Up to this many files in a folder are each asked for their size and time.
#: Windows' folder listing is quicker, but goes on showing the old ones while
#: another program has the file open.
_ASK_EACH = 1000


def _scan(root: str, recurse: bool, pattern: str):
    """`(path below root, size, mtime_ns)` for every matching file."""
    asked = 0
    matches = (re.compile(fnmatch.translate(os.path.normcase(pattern))).match
               if pattern and pattern != "*" else None)
    pending = [(root, "")]
    while pending:
        folder, below = pending.pop()
        try:
            entries = os.scandir(folder)
        except OSError:
            if not below:
                raise           # the folder itself: gone, not just a corner
            continue
        with entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if recurse:
                            pending.append(
                                (entry.path, f"{below}{entry.name}/"))
                        continue
                    if matches and not matches(os.path.normcase(entry.name)):
                        continue
                    asked += 1
                    info = (os.stat(entry.path) if asked <= _ASK_EACH
                            else entry.stat())
                except OSError:
                    continue
                yield f"{below}{entry.name}", info.st_size, info.st_mtime_ns


def _found_rows(root: str, files: Iterable[str]):
    for path in files:
        try:
            info = os.stat(path)
        except OSError:
            continue
        yield os.path.relpath(path, root), info.st_size, info.st_mtime_ns


def _sign_file(path: str, info: os.stat_result) -> list:
    """`[size, mtime_ns]`, and the same again for a write-ahead log.

    A SQLite database in that mode keeps new rows in a file beside it until
    it gets round to moving them over, and does not change itself. The log
    is there but empty while somebody only reads, so that doesn't count.
    """
    sig = [info.st_size, info.st_mtime_ns]
    try:
        log = os.stat(path + "-wal")
    except OSError:
        return sig
    return sig + [log.st_size, log.st_mtime_ns] if log.st_size else sig


def _absolute(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def _sign_matches(read: Mapping[str, Any]) -> tuple[Optional[list], int]:
    rows = []
    for path in glob.iglob(read["path"], recursive=True):
        try:
            info = os.stat(path)
        except OSError:
            continue
        if not stat.S_ISDIR(info.st_mode):
            rows.append((_as_it_was(path, read), info.st_size,
                         info.st_mtime_ns))
    if not rows:
        return None, 0
    if read["kind"] == GLOB:
        return _digest(rows)
    path, size, mtime_ns = max(rows, key=lambda row: row[2])
    return [size, mtime_ns, path], 0


def _as_it_was(path: str, read: Mapping[str, Any]) -> str:
    """A path that a pattern found, as it was called where the pattern stood
    before (`_elsewhere`). A signature has them in it, and the same files at
    another place are the same."""
    before = read.get("before")
    if before is None:
        return path
    now, then, found = (re.split(r"[\\/]", each)
                        for each in (read["path"], before, path))
    while now and then and _folded(now[-1]) == _folded(then[-1]):
        now.pop(), then.pop()
    return ("\\" if "\\" in before else "/").join(then + found[len(now):])


def _tick(what: str) -> list:
    return [clock.tick(what)]


def sign(read: Mapping[str, Any]) -> Optional[list]:
    """What this read looks like on disk now, or None if it is not there."""
    return _look_at(read)[0]


def _signed(read: Mapping[str, Any]) -> dict:
    """This read as a record keeps it."""
    sig, newest = _look_at(read)
    return {**read, "sig": sig or list(_NOT_THERE),
            **({"newest": newest} if newest else {})}


def _look_at(read: Mapping[str, Any]) -> tuple[Optional[list], int]:
    """`(its signature, None if it is not there; when the newest of several
    files was saved, 0 for a single one)`.

    A `found` read with nothing left to find is "not there" as well: the
    steps that search that way refuse an empty folder, so there is no newer
    answer to go and get. The same goes for a pattern nothing matches.
    """
    path = read["path"]
    if read["kind"] == CLOCK:
        return _tick(path), 0
    try:
        if read["kind"] == FOUND:
            from .folders import search
            files = search(path, **read["args"])
            return _digest(_found_rows(path, files)) if files else (None, 0)
        if read["kind"] in (GLOB, NEWEST):
            return _sign_matches(read)
        if read["kind"] == FILE:
            info = os.stat(path)
            if not stat.S_ISDIR(info.st_mode):
                return _sign_file(path, info), 0
        return _digest(_scan(path, bool(read.get("recurse")),
                             read.get("pattern") or ""))
    except (OSError, ValueError):
        return None, 0


def saved_at(record: Optional[Mapping[str, Any]]) -> list[Optional[float]]:
    """When the files in a record had been saved, as clock times: one for
    each read that found something, None where the record doesn't say. Not
    the project a Run Flow runs, which is no data, nor a folder a File control
    names: what is in it may just as well be written there by this flow."""
    times: list[Optional[float]] = []
    for read in files(record):
        sig = read["sig"]
        if (not sig or read.get("picked")
                or read["path"].lower().endswith((".flograph", ".flowf"))):
            continue
        if _is_empty(read):
            continue
        times.append(when_saved(read) or None)
    return times


def _is_empty(read: Mapping[str, Any]) -> bool:
    """Whether this is a folder there was nothing in, or nothing it asks for."""
    sig = read["sig"]
    return bool(sig) and not sig[0] and (
        read["kind"] not in (FILE, NEWEST) or _is_listing(read))


def when_saved(read: Mapping[str, Any]) -> float:
    """When a read's file was saved, or the newest of several, which its
    signature can't say, as a clock time. 0 if that isn't known."""
    sig, newest = read["sig"], read.get("newest")
    if read["kind"] == NEWEST:
        newest = sig[1]
    elif read["kind"] == FILE and not _is_listing(read):
        newest = max(sig[1::2], default=0)
    return newest / 1e9 if newest and isinstance(newest, int) else 0.0


class Look(dict):
    """One look at the disk for a whole flow: what was asked so far, so that
    each file is looked at once however many steps read it, and where the flow
    stands (`Graph.place`), by which a path is found."""

    def __init__(self, place: Any = None) -> None:
        super().__init__()
        self.place = place


def question(read: Mapping[str, Any]) -> str:
    """What this read asks of the disk, without what it was told."""
    return repr(sorted((k, v) for k, v in read.items()
                       if k not in ("sig", "newest", "as", "in")))


def _asked(read: Mapping[str, Any], memo: "Optional[dict]"
           ) -> tuple[Optional[list], int]:
    """`_look_at`, once for each `memo`."""
    if memo is None:
        return _look_at(read)
    key = question(read)
    if key not in memo:
        memo[key] = signature, _ = _look_at(read)
        if read["kind"] == FILE:        # `places` is going to ask for it too
            memo["there", read["path"]] = 0 if signature is None else 2
    return memo[key]


def is_the_one(read: Mapping[str, Any], path: str) -> bool:
    """Whether this read was of the one file at `path`."""
    return read["kind"] == FILE and one_file(path) == one_file(read["path"])


def is_there(read: Mapping[str, Any], memo: dict) -> int:
    """`places._there` for the file of a read, which is to be signed anyway."""
    return 0 if _asked(read, memo)[0] is None else 2


def called(read: Mapping[str, Any]) -> str:
    """The path of a read as the flow has it. For one of a child flow, as this
    flow would name it."""
    from . import places
    name = _name(read)
    for child in reversed(read.get("in", ())):
        folder = os.path.dirname(child["as"])
        if folder and not places.says_where(name):
            name = f"{folder}/{name}"
    return name


def _name(read: Mapping[str, Any]) -> str:
    """The path of a read as the flow that made it has it."""
    return read.get("as") or read["path"]


def of_a_child(read: Mapping[str, Any]) -> bool:
    """Whether a flow that this one ran made this read. No setting of this
    one names the file."""
    return bool(read.get("in"))


def read_as(name: str, reads: Iterable[Mapping[str, Any]]
            ) -> Optional[Mapping[str, Any]]:
    """Which of these a step of this flow made for the path it has as
    `name`."""
    return next((read for read in reads
                 if _name(read) == name and not of_a_child(read)), None)


def as_read(place: Optional[Place], record: Optional[Mapping[str, Any]]
            ) -> Optional[Place]:
    """Where the flow stands, for one step: what that has read counts."""
    return place and replace(place, reads=tuple(files(record)))


def with_names(record: dict, node: Any,
               params: Optional[Mapping[str, Any]] = None) -> dict:
    """A record from before reads had an `"as"`, with the names without a
    folder that the settings of its step have, or these `params`. Not for a
    file that they name by its whole path as well."""
    from . import places
    if any("as" in read for read in files(record)):
        return record
    names = [name for _setting, name in places.names(node, params)
             if "${" not in name]
    whole = {_ending(name) for name in names if places.says_where(name)}
    short = sorted((name for name in names if not places.says_where(name)),
                   key=len, reverse=True)

    def named(read: dict) -> dict:
        path = _ending(read["path"])
        name = next((name for name in short if read["kind"] not in (
            CLOCK, ORDER) and path not in whole
            and path.endswith(_ending(name))), "")
        return {**read, "as": name} if name else read
    return {**record, "reads": list(map(named, record["reads"]))}


def _ending(path: str) -> str:
    """A path to compare the end of another with."""
    path = posixpath.normpath(_folded(path).replace("\\", "/"))
    return "/" + re.sub(r"^(\.\./)+|^/", "", path)


def _made_in(read: Mapping[str, Any], place: Any, memo: "Optional[dict]"
             ) -> tuple[Any, list[dict]]:
    """`(where the flow stands that made this read, the read's "in" as it is
    by now)`. That is this flow, or a child of it: one is looked for like any
    other file."""
    from . import places
    flows = []
    for child in read.get("in", ()):
        path = _absolute(places.here(child["as"], place, memo).path)
        flows.append({**child, "path": path})
        place = places.place_of_a_child(path, child["was"],
                                        child.get("start", ""), _name(read))
    return place, flows


def _elsewhere(read: Mapping[str, Any], memo: "Optional[dict]",
               ) -> Optional[dict]:
    """This read where its path leads now, if that is another place than the
    file was read from. None if it isn't, or nothing is known of the place."""
    place = getattr(memo, "place", None)
    if place is None or read["kind"] in (CLOCK, ORDER):
        return None
    if "as" not in read and _asked(read, memo)[0] is not None:
        return None             # it is where the flow says
    from . import places
    place, flows = _made_in(read, place, memo)
    path = _absolute(places.here(_name(read), replace(
        place, reads=({**read, "in": []},)), memo).path)
    if os.path.normcase(path) == os.path.normcase(read["path"]):
        return None
    return _at(path, {**read, "in": flows} if flows else read, memo)


def where_now(read: Mapping[str, Any], memo: Look) -> str:
    """Where the path of this read leads by now."""
    return (_elsewhere(read, memo) or read)["path"]


def _against(read: Mapping[str, Any], there: Mapping[str, Any]) -> str:
    """`state` for a file at another place than the one that was read."""
    before, now = list(read["sig"]), list(there["sig"])
    if now == before:
        return SAME
    if now == _NOT_THERE or (_is_empty(there) and not _is_empty(read)):
        return MISSING
    return SAME if _is_unpacked(read, there) else CHANGED


def _is_unpacked(read: Mapping[str, Any], there: Mapping[str, Any]) -> bool:
    """Whether this is the same file, with a time that is out by the clock of
    another PC."""
    had, here = _times(read, there)
    return (read["sig"][:1] == there["sig"][:1]
            and had - here > _FILE_TIMES_S and _by_the_clock(had - here))


def is_older(read: Mapping[str, Any], path: str, memo: dict) -> float:
    """When the file at `path` was saved, if a step has `read` a newer one
    somewhere else and the two are not the same. If not, 0."""
    if one_file(path) == one_file(read["path"]):
        return 0.0
    there = _at(path, read, memo)
    had, here = _times(read, there)
    return here if (had - here > _FILE_TIMES_S
                    and _against(read, there) == CHANGED) else 0.0


def _at(path: str, read: Mapping[str, Any], memo: "Optional[dict]") -> dict:
    """What this read finds at another place now."""
    there = {**read, "path": path}
    if read["kind"] in (GLOB, NEWEST):
        there["before"] = read["path"]
    now, newest = _asked(there, memo)
    return {**there, "sig": list(_NOT_THERE) if now is None else now,
            "newest": newest}


def _times(read: Mapping[str, Any], there: Mapping[str, Any]
           ) -> tuple[float, float]:
    """When the file that was read had been saved, and the one there is, as
    clock times. The same if one of them isn't known."""
    had, here = when_saved(read), when_saved(there)
    return (had, here) if had and here else (0.0, 0.0)


#: A zip and a memory stick keep the time of a file to two seconds.
_FILE_TIMES_S = 2.0


def _by_the_clock(apart_s: float) -> bool:
    """Whether two times are apart as those of one file are that was unpacked
    where the clock shows another hour. A whole day isn't: that is
    yesterday's."""
    return apart_s < 23 * 3600 and (
        (apart_s + _FILE_TIMES_S) % 900 <= 2 * _FILE_TIMES_S)


def state(read: Mapping[str, Any], memo: "Optional[dict]" = None) -> str:
    """`SAME`, `CHANGED` or `MISSING`: this read against the disk now.

    `memo`, a `Look`, lets one check of a whole flow look at each file once,
    however many steps read it, and says where the flow stands. Without that,
    a path is taken as it was.
    """
    if read["kind"] == ORDER:
        return SAME
    there = _elsewhere(read, memo)
    if there is not None:
        return _against(read, there)
    now = _asked(read, memo)[0]
    before = list(read["sig"])
    if now is None:
        return SAME if before == _NOT_THERE else MISSING
    if list(now) == before:
        return SAME
    if read["kind"] == FILE and len(before) == 4 and list(now) == before[:2]:
        return SAME         # only the log has gone, so nothing was left in
                            # it: the last one to close the database tidied up
    if (read["kind"] == NEWEST and before != _NOT_THERE
            and now[2] != before[2] and now[1] <= before[1]):
        return MISSING      # the one it took has gone, and what is left is
                            # older: not something to go back to
    return CHANGED


def compare(record: Mapping[str, Any],
            memo: "Optional[dict]" = None) -> tuple[str, list[str]]:
    """`(state of the whole record, the paths that are missing)`.

    Changed beats missing: with two files, one newer and one gone, running
    the step again and letting it say which file it cannot find is the
    honest answer. Only gone means the last result is kept.
    """
    states = [(state(read, memo), called(read))
              for read in record.get("reads", ())]
    missing = [path for what, path in states if what == MISSING]
    if any(what == CHANGED for what, _path in states):
        return CHANGED, missing
    return (MISSING if missing else SAME), missing


def moved(record: Mapping[str, Any],
          memo: "Optional[dict]" = None) -> Optional[dict]:
    """A record that is the same, of files that are at another place by now,
    with the places they have. None if none is. What a step below writes is
    held against these."""
    reads, any_moved = [], False
    for read in record.get("reads", ()):
        there = _elsewhere(read, memo)
        if there is not None and there["sig"] != _NOT_THERE:
            any_moved = True
            now = {key: value for key, value in there.items()
                   if key != "as" and (value or key != "newest")}
            if now.pop("before", None) is not None:
                # the places of the files are in the signature of a pattern
                now = _signed({key: value for key, value in now.items()
                               if key not in ("sig", "newest")})
            read = _named(now, _name(read))
        reads.append(read)
    return {**record, "reads": reads} if any_moved else None


def to_say(record: Optional[Mapping[str, Any]], memo: "Optional[dict]"
           ) -> "dict[str, Any]":
    """`{path as the flow has it: places.Found}` for the files there is
    something to say of, whether they have to be read again or not. Those of
    a flow that this one runs as well: that one says nothing here."""
    place = getattr(memo, "place", None)
    if place is None:
        return {}
    from . import places
    found = {}
    for read in files(record):
        stands, _flows = _made_in(read, place, memo)
        if ("as" in read or places.could_be_beside(_name(read), stands)
                or _asked(read, memo)[0] is None):
            found[called(read)] = places.here(_name(read), replace(
                stands, reads=({**read, "in": []},)), memo)
    known = [read["path"] for read in files(record)]
    return {named: each for named, each in found.items()
            if each.is_news(known)}


def only_the_date(record: Mapping[str, Any],
                  memo: "Optional[dict]" = None) -> bool:
    """Of a record that has changed: whether no file did."""
    return not any(read["kind"] != CLOCK and state(read, memo) == CHANGED
                   for read in record.get("reads", ()))


def in_part(record: Optional[Mapping[str, Any]]) -> bool:
    """Whether the step did only part of its work, and is to be run again for
    the rest (`clock.AGAIN`)."""
    return any(read["kind"] == CLOCK and read["path"] == clock.AGAIN
               for read in (record or {}).get("reads", ()))


def outside(record: Optional[Mapping[str, Any]]) -> list[dict]:
    """Of a record, what can have changed without the flow having: the
    files, and the clock."""
    return [read for read in (record or {}).get("reads", ())
            if read["kind"] != ORDER]


def files(record: Optional[Mapping[str, Any]]) -> list[dict]:
    """Of a record, the reads whose path is one."""
    return [read for read in outside(record) if read["kind"] != CLOCK]


def other_order(record: Optional[Mapping[str, Any]], order: str) -> bool:
    """Whether what this is the record of read its dates another way round
    than `order`, which is a flow's ("" for one that doesn't say)."""
    return any(read["kind"] == ORDER and read["sig"] != [order or dates.DAY]
               for read in (record or {}).get("reads", ()))


def order_of(record: Optional[Mapping[str, Any]]) -> str:
    """The order a record says its step went by, "" for none."""
    return next((str(each) for read in (record or {}).get("reads", ())
                 if read["kind"] == ORDER for each in read["sig"]), "")


def with_order(record: Optional[Mapping[str, Any]], order: str,
               when: float) -> Optional[dict]:
    """A record that says its step went by this order, or by none (""),
    whatever it said of that before."""
    if record is None and not order:
        return None
    went_by = [{"kind": ORDER, "path": "dates", "sig": [order]}]
    return {"when": when, **(record or {}),
            "reads": outside(record) + went_by * bool(order)}


def read_when(record: Optional[Mapping[str, Any]]) -> float:
    """When a record says its step read, `inf` if it doesn't: a record comes
    out of a file, and `is_record` only asks what it can't do without."""
    when = (record or {}).get("when")
    return when if isinstance(when, (int, float)) and when > 0 else math.inf


def is_record(value: Any) -> bool:
    """Whether something read out of a project file can be used as a record."""
    if not isinstance(value, dict) or not isinstance(value.get("reads"), list):
        return False
    if not _all_texts([*value.get("was", []), value.get("start", "")]):
        return False
    return all(isinstance(r, dict) and isinstance(r.get("path"), str)
               and isinstance(r.get("as", ""), str)
               and isinstance(r.get("in", []), list)
               and all(isinstance(flow, dict)
                       and isinstance(flow.get("as"), str)
                       and isinstance(flow.get("path"), str)
                       and _all_texts(flow.get("was"))
                       and isinstance(flow.get("start", ""), str)
                       for flow in r.get("in", ()))
               and isinstance(r.get("sig"), list)
               and (r.get("kind") in (FILE, FOLDER, GLOB, CLOCK, ORDER)
                    or (r.get("kind") == NEWEST and len(r["sig"]) in (0, 3))
                    or (r.get("kind") == FOUND
                        and isinstance(r.get("args"), dict)))
               for r in value["reads"])


def _all_texts(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(e, str) for e in value)


# ----------------------------------------------------- results saved before

#: The steps that only read, so re-running one to be sure costs time and
#: nothing else. Anything outside this list (an upload, a user's own node) is
#: left alone when it cannot be told whether its file has moved.
_READ_ONLY = ("flograph.io.read_", "flograph.io.list_files")


def from_before(node, ran: "Optional[float]", memo: "Optional[dict]" = None,
                wired: Collection[str] = ()) -> tuple[str, dict]:
    """`(state, record to adopt)` for a result saved before steps kept one.

    `ran` is when the step last ran, from the run history. A file older than
    that is the one it read. With no such time to go by, a step that only
    reads is worth running once more (UNSURE): the alternative is to adopt
    whatever is on disk today as "unchanged" and hide a difference for good.
    `wired` names the ports something is wired to. A path may have come by
    one: the settings can't say what was read then, so the same goes for that
    whatever they name.
    """
    from . import places
    reads = []
    if dated.did_go_by(node.type_id, node.params, wired):
        now = {"kind": CLOCK, "path": clock.DAY, "sig": _tick(clock.DAY)}
        reads.append(now)
    unsure = False
    other_day = bool(reads) and (ran is None or datetime.date.fromtimestamp(
        ran).toordinal() != now["sig"][0])
    newer = missing = False
    for read in planned(node, node.params, {}):
        if "${" in read["path"]:
            unsure = True
            continue
        name = read["path"]
        read = _named({**read, "path": _absolute(places.here(
            name, getattr(memo, "place", None), memo).path)}, name)
        if read["kind"] in (GLOB, NEWEST) and os.path.isfile(read["path"]):
            read["kind"] = FILE         # its name has a bracket in it
        sig = _asked(read, memo)[0]
        if sig is None:
            missing = True
            continue
        read["sig"] = sig
        reads.append(read)
        if read["kind"] == GLOB:
            sig = _asked({**read, "kind": NEWEST}, memo)[0] or [0, 0]
        if (read["kind"] in (FILE, GLOB, NEWEST) and ran is not None
                and not _is_listing(read)):
            newer |= max(sig[1::2]) > ran * 1e9
        else:
            unsure = True
    record = {"when": ran or time.time(), "reads": reads}
    only_reads = node.type_id.startswith(_READ_ONLY)
    # What a flow run by another one read is written down nowhere either.
    if newer:
        return CHANGED, record
    if other_day or ((unsure or wired) and only_reads) or (
            node.type_id == _RUN_FLOW and not missing):
        return UNSURE, record
    return (MISSING if missing else SAME), record


def _named(read: dict, name: str) -> dict:
    """A read with the path the flow has for it, if that says more than the
    one it was read from."""
    return (read if os.path.normpath(name) == read["path"]
            else {**read, "as": name})


# --------------------------------------------------------- during a step's run

_here = threading.local()


class Reading:
    """Collects one run's reads, on the worker thread that runs the step.

    `writer` is a step that may write anywhere, `written` the files one is
    known to write, and `written_to` finds those in its settings. `trusted` is
    one of flograph's own, whose folders are folders it reads. `above` is what
    the steps *before* this one read and this one is about to write over, as
    `[(node_id, read), ...]`. See `written_over`. `reading_for` works all of it
    out from a node. `order` is the way round the step is to read dates.
    """

    def __init__(self, reads: list[dict], *, writer: bool = False,
                 trusted: bool = True, searches: bool = False,
                 written: Iterable[str] = (),
                 written_to: "Callable[[Mapping], list[str]]" = lambda _: [],
                 above: "Iterable[tuple[str, dict]]" = (),
                 by_date: bool = False,
                 goes_by: "Callable[[], Collection[str]]" = tuple,
                 order: str = "") -> None:
        self._planned = reads
        self._writer = writer
        self._trusted = trusted
        self._searches = searches
        self._written = list(written)
        self._written_to = written_to
        self._above = list(above)
        self._by_date = by_date
        self._goes_by = goes_by
        self._clock: set[str] = set()
        self.order = order or dates.DAY
        #: the order again, once the step has read a date that hangs on it
        self.went_by: set[str] = set()
        self._reads: list[dict] = []
        self._noted: list[dict] = []
        #: `{path as the flow has it: what was found for it}`, and the names
        #: by what was found: see `go_by`.
        self.led: dict[str, Any] = {}
        self._names: dict[str, str] = {}
        self._when = time.time()
        #: Set by the engine when somebody presses Run again meanwhile. What
        #: this read may have been replaced since, so it is compared with the
        #: disk as the step ends, and not only on the next Run.
        self.look_again = False
        #: That look is over, or the step had none coming.
        self.looked = False
        #: And what it found: this is not what is on disk now.
        self.moved_on = False
        #: Set by the engine for a step that is asked for something new: see
        #: `asked_anew`.
        self.anew = False
        #: Files it made whose names its settings don't say, for whom each
        #: report among them is, and who got none: see `has_made`.
        self.made: list[str] = []
        self.reports_for: dict[str, str] = {}
        self.no_report_for: list[str] = []
        #: What to call once everything below the step has finished as well.
        self.confirmations: list[Callable[[], None]] = []
        #: `[(node_id, old read, new sig)]`, None for one to forget: see
        #: `finish`.
        self.written_over: list[tuple[str, dict, Optional[list]]] = []

    def __enter__(self) -> "Reading":
        self._when = time.time()
        self._ticks = {what: _tick(what) for what in (
            clock.DAY, clock.MINUTE, clock.WEEK, clock.MONTH, clock.YEAR,
            clock.AGAIN)}
        self._clock.update(self._goes_by())
        clock.listen(self._clock)
        dates.listen(self.order, self.went_by)
        self._reads = self._sign_planned()
        # Only what still matches: a file somebody else has changed since it
        # was read must go on looking changed after this step has written it.
        self._above = [(node_id, read) for node_id, read in self._above
                       if self._output_folder(read) or state(read) == SAME]
        _here.reading = self
        return self

    def __exit__(self, *exc) -> None:
        _here.reading = None
        clock.listen(None)
        dates.listen(None, None)
        self.looked = True      # before look_again is read: see the engine
        if self.look_again:
            # Midnight counts. A minute doesn't, or a step that takes longer
            # than one would be run twice. What is to be done again is, by
            # the next Run.
            self.moved_on = any(
                state(read) == CHANGED for read in self._reads + self._noted
            ) or any(_tick(what) != self._ticks[what]
                     for what in self._clock
                     if what not in (clock.MINUTE, clock.AGAIN))

    def go_by(self, led: "Mapping[str, Any]",
              params: "Optional[Mapping[str, Any]]" = None) -> None:
        """Take what `places.settle` found for the paths this step is given,
        and the settings it gave it. Before the step starts: what is signed is
        what it is going to read."""
        self.led = dict(led)
        self._names = {self._led_to(name): name for name in led}
        if params is None:
            return
        written = self._written_to(params)
        not_there = [path for path in self._written if path not in written]
        self._above = [
            (node_id, read) for node_id, read in self._above
            if any(overlaps(read, path) for path in written)
            or not any(overlaps(read, path) for path in not_there)]
        self._written = written

    def name_of(self, path: str) -> str:
        """A path this step reads, as the flow has it."""
        return self._names.get(path, path)

    @property
    def written(self) -> list[str]:
        """The files the step's settings name to write to."""
        return list(self._written)

    @property
    def files(self) -> dict[str, str]:
        """{where a file is that the step's settings name: the name they have
        for it}, and "" for one it is to write."""
        names = [read["path"] for read in self._planned
                 if read["kind"] != WIRED] + list(self.led)
        return {**{_absolute(path): "" for path in self._written},
                **{self._led_to(name): name for name in names}}

    def _led_to(self, name: str) -> str:
        found = self.led.get(name)
        return _absolute(found.path if found is not None else name)

    @property
    def read_something(self) -> bool:
        return bool(self._reads or self._noted or self._clock)

    def _sign_planned(self) -> list[dict]:
        """Taken before the step runs, so a file replaced while it is being
        read is seen as changed next time rather than as what was read.

        Both a wired path and the one in the settings: our own readers use
        the first instead of the second, but a step may well read the two. A
        path in the settings that names nothing is kept as just that, so that
        the file is noticed when it turns up. A wired text that names nothing
        is most likely not a path.
        """
        signed: list[dict] = []
        for read in self._planned:
            read = {**read, "path": self._led_to(read["path"])}
            if read["kind"] == WIRED:
                if os.path.isfile(read["path"]):
                    read = {"kind": FILE, "path": read["path"]}
                elif os.path.isdir(read["path"]):
                    read["kind"] = FOLDER
                else:
                    continue
            if (read["kind"] == FOLDER and self._searches
                    and os.path.isdir(read["path"])):
                continue        # `discover` will note exactly what it found
            read = _signed(read)
            if read not in signed:
                signed.append(read)
        return signed

    def _output_folder(self, read: Mapping[str, Any]) -> bool:
        """Whether this is the folder a File control above picked for this
        step to write into. What is in it is the flow's own output, and not
        something to run again for: an append would add the same rows on
        every Run. Signing it again after the step, as `finish` does for a
        file, is not enough when several steps write there side by side."""
        return bool(read.get("picked")) and any(
            overlaps(read, path) for path in self._written)

    def finish(self) -> None:
        """The step ran. Settle what its own writing did to its reads.

        A step that writes files signs its reads again, or a file it updates
        in place would look changed for ever. One that says where it writes
        is taken at its word, and only that is signed again. A folder named
        by somebody's own node that writes is dropped if the run changed it:
        there is no parameter type for "folder to write to", so that is what
        it was. A step that only reads keeps what was there before it began,
        so a file that arrived meanwhile is picked up by the next Run.

        And a file a step *above* read, which this one has just written, is
        signed again for that step: a flow that reads a list, adds to it and
        writes it back would otherwise never be up to date, and would add to
        it again on every Run.
        """
        settled = []
        for read in self._reads:
            named = any(overlaps(read, path) for path in self._written)
            output = (read["kind"] == FOLDER and not self._trusted
                      and not named)
            if named or (self._writer and (output or not self._written)):
                now = sign(read) or list(_NOT_THERE)
                if output and now != read["sig"]:
                    continue
                read = {**read, "sig": now}
            settled.append(read)
        self._reads = settled
        self._noted = [
            {**read, "sig": sign(read) or list(_NOT_THERE)}
            if any(overlaps(read, path) for path in self._written) else read
            for read in self._noted]
        for node_id, read in self._above:
            if self._output_folder(read):
                self.written_over.append((node_id, read, None))
                continue
            now = sign(read)
            if now is not None and now != read["sig"]:
                self.written_over.append((node_id, read, now))

    def record(self) -> Optional[dict]:
        """What to keep beside the result, or None for a step that has
        nothing to do with files."""
        reads = [read if "as" in read or of_a_child(read)
                 else _named(read, self.name_of(read["path"]))
                 for read in self._reads + self._noted] + [
            {"kind": CLOCK, "path": what, "sig": self._ticks[what]}
            for what in sorted(self._clock)] + [
            {"kind": ORDER, "path": "dates", "sig": [order]}
            for order in sorted(self.went_by)]
        if not reads and not self._planned and not self._by_date:
            return None
        return {"when": self._when, "reads": reads}


def note_found(folder: str, args: dict, files: list[str]) -> None:
    """`folders.discover` searched a folder for the step on this thread.

    Finding nothing is noted too. Our own folder readers stop there, but a
    step may well make do with none, and has to be run again once there are
    some.
    """
    reading = getattr(_here, "reading", None)
    if reading is None:
        return
    root = os.path.abspath(folder)
    noted = {"kind": FOUND, "path": root, "args": args,
             "sig": list(_NOT_THERE)}
    if files:
        noted["sig"], noted["newest"] = _digest(
            _found_rows(root, map(os.path.abspath, files)))
    reading._noted.append(noted)


def look(paths: "str | Iterable[str]", *, newest: bool = False) -> dict:
    """A record of these files as they are now, to give to `note_reads`.

    For a step whose paths are not in a `file_open` or `folder_open` setting.
    Take it *before* reading them. A path may be a pattern (`*`, `?`, `[`),
    with `**` for subfolders; `newest` is for a step that takes only the most
    recent file one matches. Web addresses are left out.
    """
    reads = []
    for path in [paths] if isinstance(paths, str) else paths:
        path = path.strip()
        if not is_path(path):
            continue
        path = _absolute(path)
        read = {"kind": FILE, "path": path}
        if glob.has_magic(path) and not os.path.isfile(path):
            read["kind"] = NEWEST if newest else GLOB
        reads.append(_signed(read))
    return {"when": time.time(), "reads": reads}


def note_reads(record: Any) -> None:
    """Add reads that the step's settings can't say: `look` makes a record of
    them, and Run Flow's child process hands back one of what the child flow
    read, so a file behind a child flow counts too, and so does how long ago
    the child read it. If there is an order in it the child has none of its
    own, and read its dates in the order of this flow. Anything that is not a
    usable record is ignored."""
    reading = getattr(_here, "reading", None)
    if reading is not None and is_record(record):
        noted = outside(record)
        reading._noted.extend(
            _in_the_child(read, reading, record)
            if "was" in record else read for read in noted)
        reading._when = min(reading._when, read_when(record))
        if len(noted) < len(record["reads"]):
            reading.went_by.add(reading.order)


def _in_the_child(read: dict, reading: Reading, record: dict) -> dict:
    """A read of a flow that this one ran, and where that is: the child finds
    its files from there. Its `record` says where it was saved in before, and
    where its names start from."""
    child = next((each["path"] for each in reading._reads if
                  each["path"].lower().endswith((".flograph", ".flowf"))), "")
    if not child or read["kind"] == CLOCK or not (
            record["was"] or "as" in read or of_a_child(read)):
        return read             # it is where it says, wherever the child is
    stands = {"as": reading.name_of(child), "path": child,
              "was": record["was"],
              **({"start": record["start"]} if record.get("start") else {})}
    return {**read, "in": [stands, *read.get("in", ())]}


# ------------------------------------------- once everything below has run

class _OrElse:
    """A confirmation with something to undo if it never comes.

    Whoever holds it calls it or lets go of it, and letting go is the only
    sign there is that the run failed: `otherwise` is called then.
    """

    def __init__(self, confirm: Callable[[], None],
                 otherwise: Callable[[], None]) -> None:
        self._confirm = confirm
        self._otherwise: "Optional[Callable[[], None]]" = otherwise

    def __call__(self) -> None:
        self._confirm()
        self._otherwise = None

    def give_up(self) -> None:
        otherwise, self._otherwise = self._otherwise, None
        if otherwise is not None:
            otherwise()

    def __del__(self) -> None:
        if self._otherwise is not None:
            try:
                confirm([("", self._otherwise)], lambda *_said: None)
            except RuntimeError:
                pass        # the program is closing: no more threads


#: Set for the process of a child flow, and so for the flows that it runs.
ANEW = "FLOGRAPH_ANEW"


def asked_anew() -> bool:
    """Whether the step on this thread was asked for something new, as by a
    Refresh. For Run Flow: the result stored in its child's file is current as
    far as any file can tell, and still what a database said last week."""
    reading = getattr(_here, "reading", None)
    return (os.environ.get(ANEW) == "1"
            or (reading is not None and reading.anew))


def has_made(paths: Iterable[str], reports_for: Mapping[str, str],
             no_report_for: Iterable[str]) -> None:
    """For the record of the run: files a step made that neither its settings
    nor a `path` it hands on would name, as those of a Run Flow are. Those that
    are reports with the customer, or whatever else its rows are of, and the
    customers it should have made one for and did not."""
    reading = getattr(_here, "reading", None)
    if reading is not None:
        reading.made.extend(paths)
        reading.reports_for.update(reports_for)
        reading.no_report_for.extend(no_report_for)


def when_finished(confirm: Callable[[], None],
                  otherwise: "Optional[Callable[[], None]]" = None) -> None:
    """Call `confirm` once every step below this one has finished as well.

    For a step that uses something up, like Watch Folder marking a file as
    seen: done as it runs, a failure further down loses the file for good.
    `confirm` is dropped if anything below failed, was stopped or has still
    to run, and `otherwise`, if there is one, is called instead. Both run on
    a thread of their own, not the window's, so they may take their time,
    and after the step's own log has closed: to say that something went
    wrong, raise with the words to print. A step that must not start before
    they are through calls `settle` first. Outside the engine there is
    nothing to wait for, and `confirm` is called at once.
    """
    reading = getattr(_here, "reading", None)
    if reading is None:
        confirm()
    else:
        reading.confirmations.append(
            confirm if otherwise is None else _OrElse(confirm, otherwise))


def give_up(confirmations: "Iterable[Callable[[], None]]"
            ) -> "list[Callable[[], None]]":
    """What to call, as jobs for `confirm`, when a run has ended and these
    are kept because something below still has to run.

    Any of them may still be called later. This is only so that what the
    step had put by for the run that failed is not held back from everybody
    else until somebody comes back to the window.
    """
    return [each.give_up for each in confirmations
            if isinstance(each, _OrElse)]


#: The last `confirm` asked for, as the event it sets. Reentrant, because an
#: `_OrElse` can be let go of anywhere, in here too.
_confirming = threading.RLock()
_last_confirm: "Optional[threading.Event]" = None


def confirm(jobs: "Iterable[tuple[str, Callable[[], None]]]",
            report: Callable[[str, str], None]) -> threading.Event:
    """Run `[(node_id, what to call), ...]` in order, on a thread of its own,
    and return the event that is set when all of it is done.

    What one of them raises goes to `report(node_id, words)`, on that thread.
    Returns at once: these jobs look at folders, and one on a drive that has
    gone away can take half a minute to say so. Two calls never run at the
    same time; the second waits for the first.
    """
    global _last_confirm
    jobs = list(jobs)
    done = threading.Event()
    if not jobs:
        done.set()
        return done

    def work() -> None:
        try:
            if before is not None:
                before.wait()
            while jobs:
                node_id, call = jobs.pop(0)
                try:
                    call()
                except Exception as exc:
                    try:
                        report(node_id, str(exc))
                    except RuntimeError:
                        pass    # whoever wanted to know has gone
                del call
        finally:
            done.set()

    # started before it is anybody's to wait for: if it can't be, nobody does
    with _confirming:
        before = _last_confirm
        threading.Thread(target=work, daemon=True,
                         name="flograph-confirm").start()
        _last_confirm = done
    return done


def settle(check: "Optional[Callable[[], None]]" = None,
           timeout: Optional[float] = None) -> bool:
    """Wait until every `confirm` asked for so far is done. False if that
    took longer than `timeout` seconds. `check` is called now and then while
    waiting, and may raise to stop it: `ctx.check_cancelled` in a step."""
    last = _last_confirm
    until = None if timeout is None else time.monotonic() + timeout
    while last is not None:
        left = 0.1 if until is None else min(0.1, until - time.monotonic())
        if last.wait(max(0.0, left)):
            break
        if check is not None:
            check()
        if until is not None and time.monotonic() >= until:
            return False
    return True
