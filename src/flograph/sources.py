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

A signature of `[]` says the step looked and there was nothing there. A copy
of flograph from before that existed reads it as a file that has gone, which
costs it a line in the log and nothing else.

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
import os
import re
import stat
import threading
import time
from typing import Any, Callable, Collection, Iterable, Mapping, Optional

from . import dated
from .core import clock, dates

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
    spec = node.spec
    return (not spec.always_run and spec.type_id not in _NOT_A_SOURCE
            and (spec.type_id in _IN_TEXT
                 or any(p.type in ("file_open", "folder_open")
                        for p in spec.params)))


def reads_nothing(spec) -> bool:
    """Whether this is a file step that takes nothing from outside: what is
    in it was typed or stored there, or it only writes."""
    return (spec.type_id in ("flograph.io.table", "flograph.io.managed_folder")
            or writes_files(spec))


def may_go_by_date(node) -> bool:
    """Whether what this kind of step gives can depend on what day it is."""
    return dated.may_go_by(node.type_id)


def writes_files(spec) -> bool:
    return (any(p.type == "file_save" for p in spec.params)
            or spec.type_id in _WRITES_TO)


#: These take a dataset kept as a folder of files, often in subfolders
#: (`year=2025/part-0.parquet`), where they take a file.
_DATASETS = ("flograph.io.read_parquet", "flograph.io.read_file")
_FILE_CONTROL = "flograph.input.file_pick"


def _own_code(node) -> bool:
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
            or (_own_code(node) and _writes(node.source)))


def _is_url(text: str) -> bool:
    return "://" in text or text[:5].lower() == "data:"


def _is_path(text: str) -> bool:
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
        if not _is_path(path):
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
        if isinstance(value, str) and _is_path(value.strip()):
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
            for path in map(str.strip, lines) if _is_path(path)]


def _folder_read(node, kind: str, path: str,
                 params: Mapping[str, Any]) -> dict:
    """Subfolders count if a setting says so. A step of somebody's own may
    have no such setting and go into them all the same, which only its code
    can say. Counting them always would be wrong the other way: a folder
    another step writes its results into is often right below."""
    if any(name in params for name in _RECURSE_PARAMS):
        recurse = _option(params, _RECURSE_PARAMS)
    else:
        recurse = _own_code(node) and _into_subfolders(node.source)
    pattern = str(params.get("pattern") or "")
    if _own_code(node) and not _PLAIN_GLOB.fullmatch(pattern):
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
    mine = os.path.normcase(os.path.abspath(read["path"]))
    other = os.path.normcase(os.path.abspath(written))
    if read["kind"] == FILE and not _is_listing(read):
        return mine == other
    if read["kind"] in (GLOB, NEWEST):
        return fnmatch.fnmatchcase(other, mine)
    return mine == other or other.startswith(mine.rstrip("\\/") + os.sep)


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


def reading_for(node, params: Mapping[str, Any], inputs: Mapping[str, Any],
                above: "Iterable[tuple[str, dict]]" = (),
                order: str = "") -> "Reading":
    """The `Reading` for one run of a step. `order` is the flow's date order.

    `above` is `[(node_id, read), ...]` for everything the steps above this
    one read. Of those it keeps the ones this step is known to write over, or
    that it could be writing over and mentions by name. Not the rest: each
    one kept is signed again after the step, and a file somebody else
    replaced in the meantime would then pass for the one that was read.
    """
    written = [path for path in (str(params.get(p.name) or "").strip()
                                 for p in node.spec.params
                                 if p.type == "file_save" or p.name
                                 == _WRITES_TO.get(node.type_id))
               if _is_path(path)]
    anything = (node.type_id == _SHELL_COMMAND
                or (_own_code(node) and _writes(node.source)))
    kept = []
    above = list(above)
    if above:
        words = [_folded(value)
                 for value in (*params.values(), *inputs.values())
                 if isinstance(value, str) and len(value) < 100_000
                 ] if anything else []
        code = _folded(node.source) if _own_code(node) else ""
        kept = [(node_id, read) for node_id, read in above
                if any(overlaps(read, path) for path in written)
                or (anything and _names(read, code, words))]
    reads = ([] if node.type_id in _IN_TEXT
             else planned(node, params, inputs))
    return Reading(reads, writer=anything,
                   trusted=not _own_code(node), written=written,
                   searches="folders.discover(" in node.source, above=kept,
                   by_date=may_go_by_date(node), order=order,
                   goes_by=functools.partial(dated.parts, node.type_id,
                                             params, inputs))


# ----------------------------------------------------------- looking at disk

def _digest(rows: Iterable[tuple[str, int, int]]) -> list:
    """`[how many, a hash of their names, sizes and times]`."""
    total, sha = 0, hashlib.sha1()
    for name, size, mtime_ns in sorted(rows):
        total += 1
        sha.update(f"{name}\0{size}\0{mtime_ns}\0".encode("utf-8", "replace"))
    return [total, sha.hexdigest()]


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


def _sign_matches(read: Mapping[str, Any]) -> Optional[list]:
    rows = []
    for path in glob.iglob(read["path"], recursive=True):
        try:
            info = os.stat(path)
        except OSError:
            continue
        if not stat.S_ISDIR(info.st_mode):
            rows.append((path, info.st_size, info.st_mtime_ns))
    if not rows:
        return None
    if read["kind"] == GLOB:
        return _digest(rows)
    path, size, mtime_ns = max(rows, key=lambda row: row[2])
    return [size, mtime_ns, path]


def _tick(what: str) -> list:
    return [clock.tick(what)]


def sign(read: Mapping[str, Any]) -> Optional[list]:
    """What this read looks like on disk now, or None if it is not there.

    A `found` read with nothing left to find is "not there" as well: the
    steps that search that way refuse an empty folder, so there is no newer
    answer to go and get. The same goes for a pattern nothing matches.
    """
    path = read["path"]
    if read["kind"] == CLOCK:
        return _tick(path)
    try:
        if read["kind"] == FOUND:
            from .folders import search
            files = search(path, **read["args"])
            return _digest(_found_rows(path, files)) if files else None
        if read["kind"] in (GLOB, NEWEST):
            return _sign_matches(read)
        if read["kind"] == FILE:
            info = os.stat(path)
            if not stat.S_ISDIR(info.st_mode):
                return _sign_file(path, info)
        return _digest(_scan(path, bool(read.get("recurse")),
                             read.get("pattern") or ""))
    except (OSError, ValueError):
        return None


def state(read: Mapping[str, Any], memo: "Optional[dict]" = None) -> str:
    """`SAME`, `CHANGED` or `MISSING`: this read against the disk now.

    `memo` lets one check of a whole flow look at each file once, however
    many steps read it.
    """
    if read["kind"] == ORDER:
        return SAME
    key = repr(sorted((k, v) for k, v in read.items() if k != "sig"))
    if memo is not None and key in memo:
        now = memo[key]
    else:
        now = sign(read)
        if memo is not None:
            memo[key] = now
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
    states = [(state(read, memo), read["path"])
              for read in record.get("reads", ())]
    missing = [path for what, path in states if what == MISSING]
    if any(what == CHANGED for what, _path in states):
        return CHANGED, missing
    return (MISSING if missing else SAME), missing


def only_the_date(record: Mapping[str, Any],
                  memo: "Optional[dict]" = None) -> bool:
    """Of a record that has changed: whether no file did."""
    return not any(read["kind"] != CLOCK and state(read, memo) == CHANGED
                   for read in record.get("reads", ()))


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


def is_record(value: Any) -> bool:
    """Whether something read out of a project file can be used as a record."""
    if not isinstance(value, dict) or not isinstance(value.get("reads"), list):
        return False
    return all(isinstance(r, dict) and isinstance(r.get("path"), str)
               and isinstance(r.get("sig"), list)
               and (r.get("kind") in (FILE, FOLDER, GLOB, CLOCK, ORDER)
                    or (r.get("kind") == NEWEST and len(r["sig"]) in (0, 3))
                    or (r.get("kind") == FOUND
                        and isinstance(r.get("args"), dict)))
               for r in value["reads"])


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
        read["path"] = os.path.abspath(os.path.expanduser(read["path"]))
        if read["kind"] in (GLOB, NEWEST) and os.path.isfile(read["path"]):
            read["kind"] = FILE         # its name has a bracket in it
        sig = sign(read)
        if sig is None:
            missing = True
            continue
        read["sig"] = sig
        reads.append(read)
        if read["kind"] == GLOB:
            sig = sign({**read, "kind": NEWEST}) or [0, 0]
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


# --------------------------------------------------------- during a step's run

_here = threading.local()


class Reading:
    """Collects one run's reads, on the worker thread that runs the step.

    `writer` is a step that may write anywhere, `written` the files one is
    known to write. `trusted` is one of flograph's own, whose folders are
    folders it reads. `above` is what the steps *before* this one read and
    this one is about to write over, as `[(node_id, read), ...]`. See
    `written_over`. `reading_for` works all of it out from a node. `order` is
    the way round the step is to read dates.
    """

    def __init__(self, reads: list[dict], *, writer: bool = False,
                 trusted: bool = True, searches: bool = False,
                 written: Iterable[str] = (),
                 above: "Iterable[tuple[str, dict]]" = (),
                 by_date: bool = False,
                 goes_by: "Callable[[], Collection[str]]" = tuple,
                 order: str = "") -> None:
        self._planned = reads
        self._writer = writer
        self._trusted = trusted
        self._searches = searches
        self._written = list(written)
        self._above = list(above)
        self._by_date = by_date
        self._goes_by = goes_by
        self._clock: set[str] = set()
        self.order = order or dates.DAY
        #: the order again, once the step has read a date that hangs on it
        self.went_by: set[str] = set()
        self._reads: list[dict] = []
        self._noted: list[dict] = []
        self._when = time.time()
        #: Set by the engine when somebody presses Run again meanwhile. What
        #: this read may have been replaced since, so it is compared with the
        #: disk as the step ends, and not only on the next Run.
        self.look_again = False
        #: That look is over, or the step had none coming.
        self.looked = False
        #: And what it found: this is not what is on disk now.
        self.moved_on = False
        #: What to call once everything below the step has finished as well.
        self.confirmations: list[Callable[[], None]] = []
        #: `[(node_id, old read, new sig)]`, None for one to forget: see
        #: `finish`.
        self.written_over: list[tuple[str, dict, Optional[list]]] = []

    def __enter__(self) -> "Reading":
        self._when = time.time()
        self._ticks = {what: _tick(what) for what in (
            clock.DAY, clock.MINUTE, clock.WEEK, clock.MONTH, clock.YEAR)}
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
            # than one would be run twice.
            self.moved_on = any(
                state(read) == CHANGED for read in self._reads + self._noted
            ) or any(_tick(what) != self._ticks[what]
                     for what in self._clock if what != clock.MINUTE)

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
            read = {**read,
                    "path": os.path.abspath(os.path.expanduser(read["path"]))}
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
            read["sig"] = sign(read) or list(_NOT_THERE)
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
        reads = self._reads + self._noted + [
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
    reading._noted.append({
        "kind": FOUND, "path": root, "args": args,
        "sig": (_digest(_found_rows(root, map(os.path.abspath, files)))
                if files else list(_NOT_THERE))})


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
        if not _is_path(path):
            continue
        path = os.path.abspath(os.path.expanduser(path))
        read = {"kind": FILE, "path": path}
        if glob.has_magic(path) and not os.path.isfile(path):
            read["kind"] = NEWEST if newest else GLOB
        read["sig"] = sign(read) or list(_NOT_THERE)
        reads.append(read)
    return {"when": time.time(), "reads": reads}


def note_reads(record: Any) -> None:
    """Add reads that the step's settings can't say: `look` makes a record of
    them, and Run Flow's child process hands back one of what the child flow
    read, so a file behind a child flow counts too. If there is an order in it
    the child has none of its own, and read its dates in the order of this
    flow. Anything that is not a usable record is ignored."""
    reading = getattr(_here, "reading", None)
    if reading is not None and is_record(record):
        noted = outside(record)
        reading._noted.extend(noted)
        if len(noted) < len(record["reads"]):
            reading.went_by.add(reading.order)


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
