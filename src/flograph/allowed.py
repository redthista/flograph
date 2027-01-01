"""The flows this PC may open without asking, and what a file is known by.

A flow is a program, so one from somewhere else is asked about before anything
of it is shown or run (`ui.ask_first`). The user's own never is: `known` says
what such a file is recognised by.

The list is `<user folder>/allowed_flows.jsonl`, with a line for each flow as
it was saved or opened here. It is there so that nobody is asked twice, and
keeps nothing secret. What is copied from the canvas carries a sign that it was
copied here, made with a number in `copies.key`, and that one is.

With FLOGRAPH_ASK=off in the environment nobody is asked, and nothing is read
or written here. No Qt.
"""
from __future__ import annotations

import hmac
import json
import os
import sys
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Optional

from .paths import user_data_dir

if TYPE_CHECKING:
    from .core.container import ProjectFile, Stamp

#: what `known` answers
PLACE = "it was opened or saved here before"
FOLDER = "it is in a folder that is allowed"
BEFORE = "it was here before flograph began to ask"
OURS = "it came with flograph"
CONTENT = "it is a copy of one that was opened or saved here"

#: How many bytes the flow in a file, or the list of its results, may have to
#: be read before anybody has said yes to it.
MOST = 64 << 20
#: How long to look for Python files beside a flow.
_PATIENCE_S = 1.0

#: How big the list may get before old lines are left out of it. The last line
#: of a file always stays: a flow nobody opened for a year is still known.
_LONG = 2 << 20
_KEPT = 5000

#: Kinds of disk, see `_disk`.
_HERE, _CARRIED, _AWAY = "of this PC", "carried around", "on another PC"


#: Settings > General: whether to ask at all.
SETTING = "opening/ask_first"


def is_on(setting: bool) -> bool:
    """Whether flograph asks before it opens a flow, given the setting."""
    return bool(setting) and not _off()


def asks(settings: Any) -> bool:
    """The same by the program's QSettings."""
    return is_on(settings.value(SETTING, True, type=bool))


def _off() -> bool:
    return os.environ.get("FLOGRAPH_ASK", "").strip().lower() == "off"


# -------------------------------------------------------------- what is seen

@dataclass(frozen=True)
class Look:
    """What was seen of a file before anything of it was opened."""

    path: str
    #: as it is named, and where that leads: a drive letter can stand for a
    #: shared folder. As `_place` spells them.
    places: tuple[str, ...]
    size: int
    mtime_ns: int
    #: when this copy of it came to be, as far as the disk says
    born: float
    #: the disk it is on
    disk: int
    #: it has the mark Windows gives what comes from the internet
    downloaded: bool

    @property
    def state(self) -> tuple[int, int]:
        return self.size, self.mtime_ns


def look(path: str) -> Look:
    """On any thread. Reads nothing of the flow. Raises OSError if the file
    isn't there, or can't be read."""
    from .core.container import open_to_read
    path = os.path.abspath(path)
    # as `container.ProjectFile` has it: on a shared folder the name of a file
    # can lag behind the file itself
    with open_to_read(path) as file:
        state = os.fstat(file.fileno())
    info = os.stat(path)
    # Windows' creation date, which older Pythons call st_ctime. Elsewhere the
    # last change of the file or of its name: a date of birth there can be the
    # one it had on another PC.
    born = info.st_ctime
    if sys.platform == "win32":
        born = getattr(info, "st_birthtime", born)
    return Look(path, _places(path), state.st_size, state.st_mtime_ns, born,
                info.st_dev, _is_downloaded(path))


def _place(path: "str | Path") -> str:
    return os.path.normcase(os.path.abspath(path))


def _places(path: str) -> tuple[str, ...]:
    real = path
    with suppress(OSError):         # a drive that is away
        real = os.path.realpath(path)
    return tuple(dict.fromkeys((_place(path), os.path.normcase(real))))


def _is_downloaded(path: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        with open(f"{path}:Zone.Identifier", encoding="utf-8",
                  errors="replace") as mark:
            return any(line.strip() in ("ZoneId=3", "ZoneId=4")
                       for line in mark)
    except OSError:
        return False


# ------------------------------------------------------- what is known of it

def known(look: Look) -> str:
    """Why nobody needs to be asked about this file, "" to ask. Raises what
    `opening.read` does when the file has to be read for that and can't be."""
    noted = _noted()
    if _is_where_it_was(look, noted):
        return PLACE
    if any(_is_in(place, each.get(folder, "")) for place in look.places
           for each in noted.folders for folder in ("place", "leads_to")):
        return FOLDER
    if (not look.downloaded and _is_older(look, noted.since)
            and _disk(look.path) == _HERE):
        return BEFORE
    if any(_is_in(place, _place(folder)) for place in look.places
           for folder in _of_ours()):
        return OURS
    if (_looks_like_a_copy(look, noted)
            and what_lies_beside(look.path) == Beside()):
        return CONTENT
    return ""


def _is_where_it_was(look: Look, noted: "_Noted") -> bool:
    line = next((noted.files[p] for p in look.places if p in noted.files),
                None)
    if line is None:
        return False
    if (line.get("size"), line.get("changed")) == look.state:
        return True
    if "size" not in line:      # from before flograph began to ask, unseen
        return (not (look.downloaded or _disk(look.path) == _CARRIED)
                or _is_older(look, noted.since))
    if look.downloaded:
        return False            # another one, under the name of the first
    # and so can another stick in the same socket have a file of that name
    return not (sys.platform == "win32" and _disk(look.path) == _CARRIED
                and line.get("disk") != _short(look.disk))


def _is_older(look: Look, day: Optional[float]) -> bool:
    """Whether this copy was made, and last changed, before that day."""
    return bool(day) and max(look.born, look.mtime_ns / 1e9) < day


def _is_in(place: str, folder: str) -> bool:
    return bool(folder) and place.startswith(
        folder.rstrip(os.sep) + os.sep)


def _of_ours() -> list[Path]:
    """The folders of flograph's own examples, of those that came with a pack,
    and of the copies it keeps of unsaved work."""
    from .core import packs, recovery
    return [Path(__file__).parent / "templates", recovery.recovery_dir(),
            *(pack.examples_dir for pack in packs.loaded_packs())]


def _looks_like_a_copy(look: Look, noted: "_Noted") -> bool:
    """A copy is as big as the first, so any other file isn't read for it."""
    from .opening import read, refuse_others
    if look.size not in {size for size, _content in noted.contents}:
        refuse_others(look.path)
        return False
    try:
        file = read(look.path, whole=False, most=MOST)
    except MemoryError:
        return False
    return file.state == look.state and is_a_copy(file)


def is_a_copy(file: "ProjectFile") -> bool:
    """Whether what is in this file was opened or saved here. False as well
    where that can't be told from its list of results: one has no checksum
    there, or they lie in a folder beside it. For a file that is kept in the
    flow its name answers, whenever it is loaded."""
    from .core.container import content_of, flow_and_results
    from .engine.cache_persistence import has_sidecar
    project, results = flow_and_results(file)
    return (file.is_bundle and project is not None
            and (file.state[0], content_of(project, results))
            in _noted().contents
            and _all_have_a_sum(file, results) and not has_sidecar(str(file)))


def _all_have_a_sum(file: "ProjectFile", results: bytes) -> bool:
    from .core.container import blob_node_id
    try:
        listed = json.loads(results or b"{}").get("nodes", {})
        return all(listed[blob_node_id(member)].get("sha256")
                   for member in file.blob_members())
    except Exception:
        return False            # not as flograph writes one


@dataclass(frozen=True)
class Beside:
    """What Python could import from the folder a flow lies in."""

    #: {its path from there: how big it is and when it was written}
    files: dict[str, tuple[int, int]] = field(default_factory=dict)
    #: False if there wasn't the time to look everywhere
    all: bool = True

    def is_news(self, said: "Beside") -> bool:
        """Whether there is a file that somebody who was told what `said` has
        doesn't know of, or not as it is now."""
        return any(said.files.get(name, None if said.all else state) != state
                   for name, state in self.files.items())


def what_lies_beside(path: str) -> Beside:
    """The Python files in the folder of this flow, and in the folders there.
    For a thread the window doesn't wait for."""
    top = os.path.dirname(os.path.abspath(path))
    end = time.monotonic() + _PATIENCE_S
    found: dict[str, tuple[int, int]] = {}
    folders, all_of_it = deque([""]), True
    while folders and all_of_it:
        inner = folders.popleft()
        try:
            with os.scandir(os.path.join(top, inner)) as entries:
                for entry in entries:
                    if _is_a_module(entry.name):
                        found[os.path.join(inner, entry.name)] = _state(entry)
                    elif "." not in entry.name and entry.is_dir():
                        folders.append(os.path.join(inner, entry.name))
                    if time.monotonic() > end:
                        all_of_it = False
                        break
        except PermissionError:
            pass                # nor can Python look in there
        except OSError:
            all_of_it = False
        if folders and time.monotonic() > end:
            all_of_it = False
    return Beside(dict(sorted(found.items())), all_of_it)


def _state(entry: os.DirEntry) -> tuple[int, int]:
    with suppress(OSError):
        info = entry.stat()
        return info.st_size, info.st_mtime_ns
    return 0, 0


def _is_a_module(name: str) -> bool:
    """Whether Python can import a file of this name. With another dot in it
    only what was made by a compiler."""
    stem, ending = os.path.splitext(name.lower())
    return ending in (".pyd", ".so") or (
        ending in (".py", ".pyw", ".pyc") and "." not in stem)


# ------------------------------------------------------------------ the list

@dataclass
class _Noted:
    #: {place: the last line about it}
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: how big a file was, and what was in it
    contents: set[tuple[Any, str]] = field(default_factory=set)
    #: each as it is named, as a place, and where that leads
    folders: list[dict[str, str]] = field(default_factory=list)
    #: when flograph began to ask, 0 where it wasn't used before, None if
    #: nobody wrote that down yet
    since: Optional[float] = None


_last: "tuple[Any, _Noted]" = (None, _Noted())


def _file() -> Path:
    return user_data_dir() / "allowed_flows.jsonl"


def can_keep_a_list() -> bool:
    """Whether the list can be read and written. If not, flograph asks again
    about each file."""
    try:
        _file().parent.mkdir(parents=True, exist_ok=True)
        with open(_file(), "a+", encoding="utf-8"):
            return True
    except OSError:
        return False


def _noted() -> _Noted:
    """What the list says, and nothing if it can't be read."""
    global _last
    if _off():
        return _Noted()
    path = _file()
    try:
        info = os.stat(path)
        state = str(path), info.st_size, info.st_mtime_ns
        if _last[0] != state:
            _last = state, _take_in(_lines(path))
    except OSError:
        return _Noted()
    return _last[1]


def _lines(path: Path) -> list[dict[str, Any]]:
    """Without the ones that are cut short: a program can end in the middle of
    one."""
    lines = []
    with open(path, encoding="utf-8", errors="replace") as file:
        for text in file:
            with suppress(ValueError):
                line = json.loads(text)
                if isinstance(line, dict):
                    lines.append(line)
    return lines


def _take_in(lines: list[dict[str, Any]]) -> _Noted:
    noted = _Noted()
    for line in lines:
        if isinstance(line.get("path"), str):
            for place in (line["path"], line.get("leads_to")):
                if place:
                    noted.files[place] = line
            if line.get("content"):
                noted.contents.add((line.get("size"), line["content"]))
        elif isinstance(line.get("folders"), list):
            noted.folders = [each for each in line["folders"]
                             if isinstance(each, dict)]
        elif isinstance(line.get("since"), (int, float)):
            if noted.since is None:
                noted.since = line["since"]
    return noted


def _write(*lines: dict[str, Any]) -> bool:
    """False if that couldn't be done."""
    if _off():
        return True
    # Each begins a line of its own, whatever became of the one before it.
    text = "".join(f"\n{json.dumps(line)}" for line in lines)
    path = _file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as file:
            file.write(text)
        if path.stat().st_size > _LONG:
            _shorten(path)
    except OSError:
        return False
    return True


def _shorten(path: Path) -> None:
    lines = _lines(path)
    last: dict[Any, int] = {}
    for at, line in enumerate(lines):
        # of the day it began the first line counts, of all else the last
        kind = line.get("path") or ("since" if "since" in line else "folders")
        if kind != "since" or kind not in last:
            last[kind] = at
    keep = sorted({*last.values(), *range(len(lines))[-_KEPT:]})
    if len(keep) * 2 > len(lines):
        return
    from .core.container import replace_file
    helper = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        helper.write_text("".join(f"\n{json.dumps(lines[at])}" for at in keep),
                          encoding="utf-8")
        replace_file(helper, path, 0)
    except OSError:
        helper.unlink(missing_ok=True)      # it stays long until the next one


# -------------------------------------------------------- what is noted down

def saved(path: str, stamp: "Optional[Stamp]") -> bool:
    """Note down a file that was saved or opened here. False if the list
    couldn't be written."""
    if _off():
        return True
    try:
        disk = os.stat(path).st_dev
    except OSError:
        return True             # it is gone again
    places = _places(path)
    line = {"path": places[0]}
    if len(places) > 1:
        line["leads_to"] = places[1]
    if stamp:
        line["size"], line["changed"] = stamp.size, stamp.mtime_ns
        line["disk"] = _short(disk)
        if stamp.content:
            line["content"] = stamp.content
    before = _noted().files.get(places[0], {})
    if all(before.get(key) == value for key, value in line.items()):
        return True             # nothing new
    return _write({**line, "when": int(time.time())})


def _short(disk: int) -> int:
    """The number of a disk, the same in every Python: a newer one gives all
    of it and an older one the last half."""
    return disk & 0xFFFFFFFF


def folders() -> list[str]:
    """The folders whose flows are opened without asking."""
    return [each.get("named", "") for each in _noted().folders]


def set_folders(folders: list[str]) -> bool:
    """False if the list couldn't be written."""
    said = [{"named": folder, "place": _place(folder),
             "leads_to": os.path.normcase(os.path.realpath(folder))}
            for folder in dict.fromkeys(folders)]
    return _write({"folders": said, "when": int(time.time())})


# ------------------------------------------------------ the day it all began

def begin(settings: Any) -> None:
    """The first start of a flograph that asks. Where an older one was used,
    this is the day before which every flow on this PC was the user's to run,
    and the flows it remembers go on the list: they may be on a drive that
    isn't there today, so nobody looks at them. `settings` is the program's
    QSettings, before the window writes to them."""
    if _off() or _noted().since is not None:
        return
    flows = [*_listed(settings, "recent_files"),
             *_listed(settings, "favorite_workflows"),
             *(_from_key(key.partition("/")[2]) for key in settings.allKeys()
               if key.startswith("active_page/")), *_scheduled()]
    used = bool(flows) or settings.contains("window_geometry")
    now = time.time()
    _write({"since": now if used else 0},
           *({"path": place, "when": int(now)}
             for place in dict.fromkeys(map(_place, flows))))


def _listed(settings: Any, name: str) -> list[str]:
    found = settings.value(name, []) or []
    return [found] if isinstance(found, str) else [*filter(None, found)]


def _from_key(path: str) -> str:
    """A path as it was before Qt took it for the name of a setting, without
    the slashes it began with."""
    if sys.platform != "win32":
        return f"/{path}"
    return path if path[1:2] == ":" else f"//{path}"


def _scheduled() -> list[str]:
    from . import schedules
    with suppress(OSError, ValueError):
        return [schedule.flow for schedule in schedules.here()]
    return []


# ------------------------------------------------------------ which disk it is

def _disk(path: str) -> str:
    """Whether the file is on a disk of this PC, on one that is carried from
    one PC to another, or on another PC. One that can't be told is taken for
    one that is carried."""
    path = os.path.realpath(path)
    if sys.platform == "win32":
        return _disk_by_windows(path)
    if path.startswith(("/media/", "/run/media/", "/Volumes/")):
        return _CARRIED
    with suppress(OSError):
        if os.stat(path).st_dev in {os.stat(home).st_dev
                                    for home in ("/", os.path.expanduser("~"))}:
            return _HERE
    return _AWAY


#: What a disk hangs on, by Windows' numbers, when it isn't one that is built
#: in: FireWire, USB, iSCSI, SD, MMC, and a file that stands for a disk.
_LOOSE = {4, 7, 9, 12, 13, 14, 15}


def _disk_by_windows(path: str) -> str:
    import ctypes
    from ctypes import wintypes
    if path.startswith("\\\\"):
        return _AWAY
    kernel32 = ctypes.WinDLL("kernel32")
    root = _volume(kernel32, path)
    kind = kernel32.GetDriveTypeW(wintypes.LPCWSTR(root))
    if kind == 4:                           # DRIVE_REMOTE
        return _AWAY
    if root in (_volume(kernel32, os.path.expanduser("~")),
                _volume(kernel32, os.environ.get("SystemRoot", ""))):
        return _HERE
    if kind != 3:                           # DRIVE_FIXED
        return _CARRIED
    bus = _bus(kernel32, root)
    return _CARRIED if bus is None or bus in _LOOSE else _HERE


def _volume(kernel32: Any, path: str) -> str:
    """The folder where the disk of this path begins, "C:\\" mostly."""
    import ctypes
    from ctypes import wintypes
    root = ctypes.create_unicode_buffer(1024)
    return (root.value if path and kernel32.GetVolumePathNameW(
        wintypes.LPCWSTR(path), root, len(root)) else "")


def _bus(kernel32: Any, root: str) -> Optional[int]:
    """What the disk hangs on. This only asks, and any user may."""
    import ctypes
    import struct
    from ctypes import wintypes
    name = ctypes.create_unicode_buffer(64)
    if not kernel32.GetVolumeNameForVolumeMountPointW(
            wintypes.LPCWSTR(root), name, len(name)):
        return None
    kernel32.CreateFileW.restype = wintypes.HANDLE
    handle = wintypes.HANDLE(kernel32.CreateFileW(
        wintypes.LPCWSTR(name.value.rstrip("\\")), 0, 3, None, 3, 0, None))
    if handle.value in (None, wintypes.HANDLE(-1).value):
        return None
    try:
        # IOCTL_STORAGE_QUERY_PROPERTY for StorageDeviceProperty, and BusType
        # in the STORAGE_DEVICE_DESCRIPTOR that comes back
        ask, answer = struct.pack("<III", 0, 0, 0), ctypes.create_string_buffer(
            1024)
        if not kernel32.DeviceIoControl(
                handle, wintypes.DWORD(0x2D1400), ask, len(ask), answer,
                len(answer), ctypes.byref(wintypes.DWORD()), None):
            return None
        return struct.unpack_from("<I", answer.raw, 28)[0]
    finally:
        kernel32.CloseHandle(handle)


# ------------------------------------------ what the code of a flow may find

#: What this has put at the end of Python's path: the open flow's own folder,
#: and after it the one flograph was started in.
_beside = _here = ""
_put: tuple[str, ...] = ()
#: The folders that were a flow's own since the last time the modules in them
#: were forgotten, as places, and the modules that were there before.
_were: set[str] = set()
_already: frozenset[str] = frozenset()


def find_here(but: Iterable[str] = ()) -> None:
    """flograph starts itself with -P, so that a random.py beside a flow is not
    taken for Python's own. The folder it is started in then comes last instead
    of first: a step can still import the prices.py there. Not a folder in
    `but`, where a flow lies that nobody has said yes to yet."""
    global _here
    with suppress(OSError):                 # the folder is gone
        here = os.getcwd()
        if any(_same(here, folder) for folder in but):
            hide(here)
        elif sys.flags.safe_path:
            _here = here
            _put_last()


def hide(folder: str) -> None:
    """Python no longer looks in this folder because flograph was started in
    it. The folder of the open flow stays."""
    global _here
    here = ""
    with suppress(OSError):
        here = os.getcwd()
    if not here or not _same(here, folder):
        return
    _here = ""
    if _place(here) != _place(Path(__file__).parents[1]):   # flograph's own
        sys.path[:] = [entry for entry in sys.path if entry not in ("", here)]
    _put_last()


def find_beside(folder: str, another: bool = True) -> None:
    """From now on this folder is the open flow's: its steps can import what
    lies there. Where that is `another` flow than before, what the steps of
    that one imported from its folder goes, or this one would be given its
    prices.py."""
    global _beside, _already
    if another:
        _forget_modules()
        _already = frozenset(sys.modules)
    _beside = folder
    _were.update(_places(folder))   # it may be on a drive that is away later
    _put_last()


def _put_last() -> None:
    global _put
    others = [entry for entry in sys.path if entry not in _put]
    _put = tuple(folder for folder in dict.fromkeys((_beside, _here))
                 if folder and folder not in others)
    sys.path[:] = [*others, *_put]


def _forget_modules() -> None:
    from importlib import invalidate_caches
    theirs = {name for name, module in list(sys.modules.items())
              if "." not in name and name not in _already
              and _folder_of(module) in _were}
    _were.clear()
    for name in list(sys.modules):
        if name.partition(".")[0] in theirs:
            del sys.modules[name]
    invalidate_caches()


def _folder_of(module: Any) -> str:
    """The folder a module was found in, not that of a package itself."""
    file = getattr(module, "__file__", None)
    if not isinstance(file, str):
        return ""
    folder, name = os.path.split(file)
    return _place(os.path.dirname(folder)
                  if name.startswith("__init__.") else folder)


def _same(one: str, other: str) -> bool:
    """Whether both are the same folder. A drive that is away lets everybody
    wait who looks at it, so the disk is asked only if they can be."""
    return _place(one) == _place(other) or (
        _kind_of_drive(one) == _kind_of_drive(other)
        and not set(_places(one)).isdisjoint(_places(other)))


def _kind_of_drive(path: str) -> int:
    """Built in, on another PC, not there: Windows tells that without a look
    at the disk, and for another letter of a drive it is the same."""
    if sys.platform != "win32":
        return 0
    import ctypes
    drive = os.path.splitdrive(
        os.path.abspath(path).removeprefix("\\\\?\\"))[0]
    return 4 if drive.startswith("\\\\") else (         # DRIVE_REMOTE
        ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(f"{drive}\\")))


# ------------------------------------------------------------- what is copied

#: What a sign is called among what is copied, and the file with the number it
#: is made with. Nobody else has that: not a web page that puts steps on the
#: clipboard, nor another PC.
_SIGN, _KEY_FILE = "copied_here", "copies.key"
#: for a flograph that can't write to its own folder
_spare_key = os.urandom(32)


def mark(payload: dict) -> dict:
    """What is copied, with a sign that it was copied on this PC."""
    return payload if _off() else {**payload, _SIGN: _sign(payload)}


def is_ours(payload: dict) -> bool:
    """Whether what is to be pasted was copied on this PC, and is as it was."""
    given = payload.get(_SIGN)
    return isinstance(given, str) and hmac.compare_digest(
        given.encode("utf-8", "replace"),
        _sign({name: value for name, value in payload.items()
               if name != _SIGN}).encode())


def _sign(payload: dict) -> str:
    # as it is once it was text: a number that names something is a text then
    text = json.dumps(json.loads(json.dumps(payload)), sort_keys=True)
    return hmac.new(_key(), text.encode(), "sha256").hexdigest()


def _key() -> bytes:
    path = user_data_dir() / _KEY_FILE
    with suppress(OSError):
        key = path.read_bytes()
        if len(key) == len(_spare_key):
            return key
    with suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_spare_key)
    return _spare_key
