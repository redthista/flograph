"""Watch Folder

Hand on the files that have turned up in a folder since this node last ran —
the inbound drop, the nightly exports — so the flow below works through each
new file once instead of the whole folder every time.

Every run looks at the folder again, even when nothing in the flow changed
(the folder is outside the flow, so only looking can tell). **Mode** picks
whether a file that was already there but has since been rewritten counts
too. **Already there on the first run** decides what happens the very first
time: hand over the backlog, or only what arrives from now on.

**Wait for a new file** keeps the run here, looking every **Look every**
seconds, until something new turns up or **Wait up to** runs out (then the
outputs are empty, not an error). A file still being written is left alone
until it has not changed for **Settled for** seconds, and picked up on a
later look.

A file counts as seen once every step below this one has finished. If one of
them fails, or you press Stop, the next run hands the same files over again.
Steps that had already finished then get them twice, so one that adds rows to
a table may add them twice.

Two runs at the same time, the app and a scheduled one, don't get the same
file: the second leaves alone what the first is still working on.

What this node has seen is kept in a small file in flograph's own user
folder, one per Watch Folder node, or in **Seen list** if you name one —
point a scheduled `flograph run` and the app at the same list and they agree.
Two Watch Folders on one folder should not share a list: a file counts as
seen for both as soon as the steps below one of them have finished. Untick
**Remember what was seen** to look without using anything up. To start over,
delete the list (the log says where it is).

Outputs: `files` (path, name, ext, size_bytes, modified, change), `paths` (a
list, for a loop) and `count`.
"""
import os

NODE = {
    "label": "Watch Folder",
    "category": "IO",
    "version": "1.1",
    "always_run": True,
    "inputs": [("folder", "any", {"optional": True})],
    "outputs": [("files", "dataframe"), ("paths", "object"), ("count", "number")],
}
NEW = "New files"
NEW_OR_CHANGED = "New or changed files"
HAND_OVER = "Hand them over"
SKIP = "Skip them"
NO_WAIT = "Don't wait"
WAIT = "Wait for a new file"
# How long to wait for somebody else to finish with the seen list. It is
# milliseconds of work.
PATIENCE_S = 2.0
# How long another computer's claim on a file is believed. There is no asking
# whether the run that made it is still going.
OTHER_PC_S = 12 * 3600.0
PARAMS = [
    {"name": "folder", "type": "folder_open", "label": "Folder", "default": ""},
    {"name": "pattern", "type": "string", "label": "Pattern",
     "default": "*", "placeholder": "*.csv"},
    {"name": "include_subdirs", "type": "bool", "label": "Include subfolders",
     "default": False},
    {"name": "mode", "type": "choice", "label": "Mode",
     "options": [NEW, NEW_OR_CHANGED], "default": NEW},
    {"name": "first_run", "type": "choice",
     "label": "Already there on the first run",
     "options": [HAND_OVER, SKIP], "default": HAND_OVER},
    {"name": "wait", "type": "choice", "label": "When nothing is new",
     "options": [NO_WAIT, WAIT], "default": NO_WAIT},
    {"name": "poll_interval_s", "type": "float", "label": "Look every (s)",
     "default": 2.0, "min": 0.2, "max": 3600.0},
    {"name": "timeout_s", "type": "float", "label": "Wait up to (s)",
     "default": 300.0, "min": 1.0, "max": 86400.0},
    {"name": "settle_s", "type": "float", "label": "Settled for (s)",
     "default": 2.0, "min": 0.0, "max": 3600.0},
    {"name": "remember", "type": "bool", "label": "Remember what was seen",
     "default": True},
    {"name": "seen_file", "type": "file_save", "label": "Seen list",
     "default": "", "placeholder": "blank = flograph's own"},
]


def _listing(root, pattern, recurse):
    """`({path: (size, mtime_ns)}, [what could not be read])` for every
    matching file under root. Raises if root itself can't be read."""
    import fnmatch
    import re

    rx = re.compile(fnmatch.translate(os.path.normcase(pattern))).match
    found = {}
    unread = []
    pending = [root]
    while pending:
        folder = pending.pop()
        try:
            it = os.scandir(folder)
        except OSError:
            if folder == root:
                raise
            unread.append(folder)
            continue
        with it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if recurse:
                            pending.append(entry.path)
                        continue
                    if rx(os.path.normcase(entry.name)) is None:
                        continue
                    if not entry.is_file():
                        continue
                    st = entry.stat()
                except OSError:
                    unread.append(entry.path)
                    continue
                found[entry.path] = (st.st_size, st.st_mtime_ns)
    return found, unread


def _seen_path(ctx, p):
    named = (p.get("seen_file") or "").strip()
    if named:
        return named
    from flograph.paths import user_data_dir
    return str(user_data_dir() / "watch_folder" / f"{ctx.node_id}.json")


def _patiently(act, *args):
    """Windows won't open a file in the moment it is being swapped for
    another, nor swap one that somebody has open. Both pass in no time."""
    import time

    until = time.monotonic() + PATIENCE_S / 4
    while True:
        try:
            return act(*args)
        except PermissionError:
            if time.monotonic() >= until:
                raise
            time.sleep(0.01)


def _read(path):
    """The seen list: `{"watches": {what is watched: {path: sig}},
    "claims": {what is watched: [claim]}}`. See `_claim`."""
    import json

    def read():
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    try:
        data = _patiently(read)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"can't read the seen list {path}: {exc} — "
                         f"delete it to start over") from exc
    if not isinstance(data, dict):
        data = {}
    claims = data.get("claims")
    return {"watches": data.get("watches", {}),
            "claims": claims if isinstance(claims, dict) else {}}


def _load(path):
    return _read(path)["watches"]


def _save(path, data):
    import json
    import tempfile

    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    # Written beside it and swapped in, so a run stopped mid-write (or a
    # second flow reading it) never meets half a list.
    fd, tmp = tempfile.mkstemp(prefix=".watch-", suffix=".json", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            # Claims in a place of their own: a flograph from before they
            # existed reads the list without them, and never takes one for a
            # file that was seen.
            json.dump({"version": 1, "watches": data["watches"],
                       **({"claims": data["claims"]} if data["claims"]
                          else {})}, fh)
        _patiently(os.replace, tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _change(path, change):
    """Let `change(data)` alter the seen list, and return what it returns.
    None from it means there was nothing to write.

    The list is read again here, never written back from the copy read at the
    start of the run: other watches, and a scheduled run, may have written to
    it since. The lock file beside it keeps two of them from doing this in
    the same moment, which would lose whatever the first one wrote.
    """
    import time

    from PySide6.QtCore import QLockFile

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    lock = QLockFile(path + ".lock")
    until = time.monotonic() + PATIENCE_S
    while not lock.tryLock(0):
        if time.monotonic() >= until:
            raise OSError(f"can't write the seen list {path}: its folder is "
                          f"read-only, or something else is using the list")
        time.sleep(0.01)
    try:
        data = _read(path)
        answer = change(data)
        if answer is not None:
            _save(path, data)
        return answer
    finally:
        lock.unlock()


def _update(path, key, add=None, forget=(), done=None):
    """Change this watch's part of the seen list, and nobody else's. `add` of
    None leaves a watch the list has not heard of out of it. `done` is a
    claim that is over, one way or the other."""
    def change(data):
        watches = data["watches"]
        if add is not None or key in watches:
            entries = dict(watches.get(key, {}))
            for gone in forget:
                entries.pop(gone, None)
            entries.update(add or {})
            watches[key] = entries
        if done is not None:
            _keep_claims(data, key, lambda claim: claim["id"] != done)
        return True
    _change(path, change)


def _keep_claims(data, key, keep):
    """Drop the claims `keep` says no to, and any that make no sense."""
    kept = []
    for claim in data["claims"].pop(key, None) or ():
        try:
            if keep(claim):
                kept.append(claim)
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    if kept:
        data["claims"][key] = kept
    return kept


def _this_run():
    """Which process this is. The number alone would not do: it is given out
    again, so the time the process started goes with it."""
    import platform
    import sys

    import psutil

    return {"host": f"{platform.node()}/{sys.platform}", "pid": os.getpid(),
            "started": psutil.Process().create_time()}


def _still_going(claim, here):
    """Whether the run that made this claim may still be working on it. If in
    doubt it is not: the file is handed over again, rather than never."""
    import time

    import psutil

    if claim["host"] != here["host"]:
        return abs(time.time() - claim["at"]) < OTHER_PC_S
    try:
        process = psutil.Process(claim["pid"])
        return (abs(process.create_time() - claim["started"]) < 2.0
                and process.status() != psutil.STATUS_ZOMBIE)
    except psutil.Error:
        return False


def _claim(path, key, node_id, settled, mode):
    """Take what is new for this run: `(what it gets, what the list says has
    been seen, how many files it leaves to another run, its claim)`.

    A file counts as seen only when the steps below have finished with it,
    and that can take as long as the whole flow. A claim says until then that
    somebody has it, so that another run started meanwhile leaves it alone.
    It is dropped when the run is over, however it went, and means nothing
    once the process that made it has gone. One from this same process is not
    in the way: it is this node's last run, or a node beside it.
    """
    import time
    import uuid

    here = _this_run()
    found = []

    def mine(claim):
        return claim["host"] == here["host"] and claim["pid"] == here["pid"]

    def change(data):
        others = set()
        for claim in _keep_claims(
                data, key, lambda claim: isinstance(claim["files"], list)
                and _still_going(claim, here)
                and not (mine(claim) and claim["node"] == node_id)):
            if not mine(claim):
                others.update(claim["files"])
        seen = dict(data["watches"].get(key, {}))
        picked = _changes(settled, seen, mode)
        got = {file: why for file, why in picked.items()
               if file not in others}
        found[:] = [got, seen, len(picked) - len(got), None]
        if not got:
            return None
        found[3] = uuid.uuid4().hex
        data["claims"].setdefault(key, []).append(
            {"id": found[3], "node": node_id, "at": time.time(), **here,
             "files": list(got)})
        return True

    _change(path, change)
    return tuple(found)


def _forget_gone(before, listing, unread):
    """Drop from `before` the files that are not in the folder any more, and
    return them. One in a corner that could not be read just now is not
    known to have gone."""
    gone = [path for path in before
            if path not in listing
            and not any(path == corner or path.startswith(corner + os.sep)
                        for corner in unread)]
    for path in gone:
        del before[path]
    return gone


def _same_file(info):
    """What stays the same about a file that is written to where it is, and
    not about another one that takes its name. None if nothing does: Linux
    gives a new file the number of the one just deleted."""
    born = getattr(info, "st_birthtime",
                   info.st_ctime if os.name == "nt" else None)
    return (info.st_ino, born) if info.st_ino and born else None


def _look_closer(ctx, listing, unread, before, files):
    """Put the true size and time in `listing` for every file that may be
    handed over, and note in `files` which file it is.

    Windows' folder listing shows a file that another program is still
    writing as it was when that program opened it: small, and old enough to
    look finished.
    """
    for path, sig in list(listing.items()):
        if tuple(before.get(path, ())) == sig:
            continue
        ctx.check_cancelled()
        try:
            info = os.stat(path)
        except FileNotFoundError:
            del listing[path]
            continue
        except OSError:
            del listing[path]       # there, but not to be had just now
            unread.append(path)
            continue
        listing[path] = (info.st_size, info.st_mtime_ns)
        files[path] = _same_file(info)


def _still_there(sigs, files):
    """The part of `{path: sig}` that is still in the folder.

    A step below may have moved a file away once it was loaded, and the next
    one of the same name may be there already. Counting that one as seen
    would hide it for good, so its size and time have to be what was handed
    over, unless it is known to be the same file, only written to since.
    """
    folders = {}
    for path in sigs:
        folders.setdefault(os.path.dirname(path), []).append(path)
    there = {}
    for folder, paths in folders.items():
        for path in paths:
            try:
                info = os.stat(path)
            except OSError:
                if not os.path.isdir(folder):
                    break           # a drive that has gone: don't ask it
                continue            # about each of a thousand files
            if ([info.st_size, info.st_mtime_ns] == list(sigs[path])
                    or files.get(path) is not None
                    and files[path] == _same_file(info)):
                there[path] = sigs[path]
    return there


def _settled(listing, settle_s, now_ns):
    """The files that have not been touched for settle_s seconds — the ones
    safe to read. The rest are probably still being written."""
    edge = now_ns - int(settle_s * 1e9)
    return {path: sig for path, sig in listing.items() if sig[1] <= edge}


def _changes(settled, before, mode):
    picked = {}
    for path, sig in settled.items():
        old = before.get(path)
        if old is None:
            picked[path] = "new"
        elif mode == NEW_OR_CHANGED and tuple(old) != tuple(sig):
            picked[path] = "changed"
    return picked


def run(ctx, folder=None):
    import datetime as dt
    import time

    import pandas as pd

    from flograph.sources import settle, when_finished

    # What the last run handed over may still be on its way into the list.
    settle(ctx.check_cancelled)
    p = ctx.params
    root = (folder if isinstance(folder, str) and folder
            else p.get("folder") or "").strip()
    if not root:
        raise ValueError("no folder — set 'Folder'")
    if not os.path.isdir(root):
        raise ValueError(f"not a folder: {root}")
    pattern = p.get("pattern") or "*"
    recurse = bool(p.get("include_subdirs"))
    mode = p.get("mode") or NEW
    settle_s = float(p.get("settle_s") or 0.0)
    remember = bool(p.get("remember", True))

    seen_path = _seen_path(ctx, p)
    watches = _load(seen_path)
    # One list can serve several watches: each is keyed by what it watches,
    # so pointing the node at another folder starts that folder afresh.
    key = "|".join([os.path.abspath(root), pattern, "sub" if recurse else ""])
    first = key not in watches
    before = dict(watches.get(key, {}))

    files_seen = {}

    def look():
        # the time first: asking about a thousand files takes a while, and
        # one written to meanwhile must not have aged by it
        now_ns = time.time_ns()
        listing, unread = _listing(root, pattern, recurse)
        _look_closer(ctx, listing, unread, before, files_seen)
        return listing, unread, _settled(listing, settle_s, now_ns)

    listing, unread, settled = look()
    baseline = None
    if first and p.get("first_run") == SKIP:
        ctx.log(f"first look: {len(settled)} file(s) already in {root}, "
                f"counted as seen")
        baseline = {path: list(sig) for path, sig in settled.items()}
        before = dict(settled)
    gone = _forget_gone(before, listing, unread)
    if remember:
        # Two things are written down now, whatever becomes of the steps
        # below, because putting them off is what would lose a file. The
        # files that were there to be skipped: a run that failed would leave
        # the next one taking its own first look, and skipping whatever had
        # arrived in between. And the files that have gone: one that comes
        # back is new again, but only if somebody remembers that it went.
        # Written even when neither has anything to say, so that a list that
        # can't be written stops the run here, before the steps below work
        # through files that could never be counted as seen.
        _update(seen_path, key, add=baseline, forget=gone)
    claim = None
    left = 0

    def take():
        """What this run gets, of what is new."""
        nonlocal before, claim, left
        picked = _changes(settled, before, mode)
        if picked and remember:
            picked, before, left, claim = _claim(
                seen_path, key, ctx.node_id, settled, mode)
        return picked

    picked = take()

    if not picked and p.get("wait") == WAIT:
        interval = max(0.2, float(p.get("poll_interval_s") or 2.0))
        timeout = float(p.get("timeout_s") or 300.0)
        started = time.monotonic()
        unreadable = False
        ctx.log(f"waiting up to {timeout:g}s for a new file in {root}")
        while not picked:
            elapsed = time.monotonic() - started
            if elapsed >= timeout:
                ctx.log("nothing new turned up")
                break
            ctx.progress(elapsed / timeout)
            # sleep in short slices so Stop is answered promptly
            until = time.monotonic() + min(interval, timeout - elapsed)
            while time.monotonic() < until:
                ctx.check_cancelled()
                time.sleep(min(0.1, max(0.0, until - time.monotonic())))
            try:
                listing, unread, settled = look()
            except OSError as exc:
                # A network folder that drops out for a moment is not a
                # folder that has been emptied: nothing is forgotten.
                if not unreadable:
                    ctx.log(f"can't read {root} just now ({exc}), "
                            f"still looking")
                unreadable = True
                continue
            unreadable = False
            gone = _forget_gone(before, listing, unread)
            if gone and remember:
                _update(seen_path, key, forget=gone)
            picked = take()

    # What this look adds to the list: the files handed over, and those
    # rewritten since that this mode doesn't count. One still being written
    # stays out until a later look finds it settled, and one that another run
    # has is that run's to write down.
    fresh = {path: list(sig) for path, sig in settled.items()
             if path in picked
             or path in before and tuple(before[path]) != tuple(sig)}

    def count_as_seen():
        try:
            _update(seen_path, key, add=_still_there(fresh, files_seen),
                    done=claim)
        except Exception as exc:
            # Nothing is lost by it, so it is not worth failing a run that
            # has done its work.
            why = f"the next run will hand these files over again: {exc}"
            try:
                ctx.log(why)
            except RuntimeError:
                # This step's own log closed when the step ended. The engine
                # prints what a confirmation raises, and carries on.
                raise OSError(why) from exc

    def hand_back():
        _update(seen_path, key, done=claim)

    if remember and (fresh or first):
        when_finished(count_as_seen, hand_back if claim else None)

    rows = []
    for path in sorted(picked, key=lambda q: (settled[q][1], q)):
        size, mtime_ns = settled[path]
        name = os.path.basename(path)
        rows.append({
            "path": path,
            "name": name,
            "ext": os.path.splitext(name)[1].lstrip("."),
            "size_bytes": size,
            "modified": dt.datetime.fromtimestamp(
                mtime_ns / 1e9).isoformat(timespec="seconds"),
            "change": picked[path],
        })
    files = pd.DataFrame(rows, columns=["path", "name", "ext", "size_bytes",
                                        "modified", "change"])
    if left:
        ctx.log(f"{left} new file(s) left to another run, which is still "
                f"working on them")
    ctx.log(f"{len(files)} new file(s) in {root} matching {pattern!r}"
            + (" (not remembered)" if not remember
               else ", counted as seen once the steps below have finished"
               if rows else "")
            + f"; seen list: {seen_path}")
    return {"files": files, "paths": [r["path"] for r in rows],
            "count": int(len(files))}
