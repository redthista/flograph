"""Where the files a flow names are on this PC. No Qt.

A path in a flow was written on the PC of whoever made it. Handed on, the flow
often has its files beside it, or in the same place below its folder.

A name without a folder, `data/sales.csv`, starts from one folder for the whole
flow, to read and to write alike (`Place.base`). A whole path is read where it
says, or else in the same place beside this flow as it had beside the flow
where that was saved.

`here` answers for one path, and everything that reads a file goes by it: a
step as it runs (`settle`), the look before a Run (`sources.compare`), the
cards on the canvas. It looks at the disk, so it is asked on a thread. Asked of
the text alone, and so allowed on the window's: `place_of`, `full`,
`written_by`, `folders_to_note`, `steps_naming`, `kind_of_folder`.

The settings are never changed by any of it.
"""
from __future__ import annotations

import filecmp
import fnmatch
import functools
import glob
import ntpath
import os
import posixpath
import re
import stat
import threading
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Mapping, Optional

from . import sources
from .core.images import looks_like_base64
from .core.varlinks import MARKER

if TYPE_CHECKING:
    from .core.graph import Graph


class Start:
    """The folder that the names without one in a flow start from: its own, or
    the one its file `said`, None if it says nothing. The disk is asked once,
    for the whole flow, by whoever needs to know first.

    The folders to `ask` about come before that one: the first with something
    the flow `reads` is it. Until flows had a folder of their own to start
    from, all of them started from the working folder, and nothing in their
    files says so. `been` is where they were read last time, by the records of
    such a flow. With `anew` it is asked each time the flow is opened."""

    def __init__(self, own: str, said: Optional[str] = "",
                 ask: Iterable[str] = (), reads: Iterable[str] = (),
                 writes: Iterable[str] = (), been: str = "",
                 anew: bool = False) -> None:
        self._own, self._said, self._ask = own, said, list(filter(None, ask))
        self._reads, self._writes = list(reads), list(writes)
        self.been, self._anew = been, anew
        self._one = threading.Lock()    # steps that run together ask together

    @property
    def folder(self) -> str:
        """Looks at the disk."""
        with self._one:
            return self._found or self._stands

    @property
    def now(self) -> str:
        """The same as far as it is known, for the window's thread."""
        return (vars(self).get("_found", self.been) or self._said
                or self._own)

    @property
    def noted(self) -> Optional[str]:
        """What the file of the flow is to say, None if that isn't known: it is
        then asked again the next time, maybe where the files are. A folder
        that isn't on this PC stays: it may be on another."""
        known = (None if self._anew
                 else vars(self).get("_found") or self._said)
        return "" if known and _key(known) == _key(self._own) else known

    @property
    def in_vain(self) -> bool:
        """Whether it was asked, and what it goes by was nowhere."""
        return vars(self).get("_found") == "" and self.noted is None

    def once_more(self, reads: Iterable[str], writes: Iterable[str]) -> "Start":
        """The same, to be asked anew."""
        return Start(self._own, self._said, self._ask, reads, writes,
                     self.been, self._anew)

    @functools.cached_property
    def _found(self) -> str:
        """What the flow reads tells. If that is nowhere, what it writes does,
        of the folder flograph was started in: that need not be there yet, but
        its folder is. The one from the records is taken only if something
        that was read there still is."""
        if not self._ask:
            return ""

        def one_is_in(folder: str, names: list[str], least: int = 1) -> bool:
            return any(_there(_join(folder, name)) >= least for name in names)
        for folder in dict.fromkeys((*self._ask, self._stands)):
            # an empty one there may be full where the flow is now
            if one_is_in(folder, self._reads, 1 + (folder == self.been)):
                return folder
        been = self.been if self.been and one_is_in(
            self.been, self._reads or self._writes) else ""
        first = self._ask[0]
        started = first if first != self.been and any(
            os.path.isdir(_join(first, _folder_in(name)))
            for name in self._writes) else ""
        return been or started if self._reads else started or been

    @functools.cached_property
    def _stands(self) -> str:
        return (self._said if self._said and os.path.isdir(self._said)
                else self._own)


@dataclass(frozen=True)
class Place:
    """Where a flow stands (`Graph.place`)."""

    #: the flow's own file
    flow: str
    #: the folders it was saved in before, newest first (`Graph.saved_in`)
    was: tuple[str, ...] = ()
    #: where names without a folder start from, None for the flow's own
    start: Optional[Start] = None
    #: what one step read last time (`sources.as_read`)
    reads: tuple[Mapping[str, Any], ...] = ()

    @property
    def folder(self) -> str:
        return os.path.dirname(os.path.abspath(self.flow))

    @property
    def base(self) -> str:
        """The folder that names without one start from. Looks at the disk."""
        return self.start.folder if self.start is not None else self.folder

    @property
    def base_now(self) -> str:
        return self.start.now if self.start is not None else self.folder


@dataclass(frozen=True)
class Found:
    """The file a path stands for here."""

    path: str
    #: why it is another than the path says, in words, "" where it isn't
    how: str = ""
    #: a file that is not read, and could be the one meant: it has the same
    #: place beside this flow as this one has beside the flow this is a copy of
    other: str = ""
    #: There is nothing at the path. These could be it, and only whoever knows
    #: the files can say.
    offered: tuple[str, ...] = ()
    #: False where there is nothing at `path`
    there: bool = True
    #: The last figures came from a newer file somewhere else, and this is not
    #: the same: when it was saved. The one offered, or if none is, the one
    #: that is read.
    older: float = 0.0

    @property
    def speaks(self) -> bool:
        """Whether there is anything to say of it: see `in_words`."""
        return bool(self.how or self.other or self.offered or self.older)

    def is_news(self, known: Collection[str]) -> bool:
        """Whether to say it to somebody whose figures are from the files at
        `known`. That there is another file to choose is said each time."""
        return bool(self.other or self.offered or (self.how or self.older)
                    and os.path.abspath(self.path) not in known)


def place_of(graph: "Graph", path: Optional[str], *, run: bool = False,
             started_in: Optional[str] = None, before: Optional[str] = None,
             been: Optional[str] = None) -> Optional[Place]:
    """Where `graph` stands when `path` is its file, None if it has none.

    Of a file that doesn't say where names start from, its records may tell
    (`been`: `been_in`, left out for what was found when it was loaded). If
    not, the working folder is asked about. That one comes first for a `run`
    without a window, which is often started in the folder with the files
    (`started_in`, if not in this one), and in the window if it is the flow's
    own: a folder for each month, copied, has its own files.

    A flow that is saved in another folder goes on reading what it read when
    names started from `before`, unless that is beside the new file too. With
    one of the names in a step's own code it stays there for good: that step
    wouldn't come along. For the same reason a file from before goes on saying
    nothing if such a step has the name of a file that the flow writes: the two
    have always met in the working folder, whichever that is."""
    if not path:
        return None
    own, said = os.path.dirname(os.path.abspath(path)), graph.starts_from
    until_now = graph.place and graph.place.start
    if been is None:
        been = until_now.been if until_now else ""
    if before is not None:
        if until_now and _key(graph.place.folder) == _key(own):
            start = until_now
        elif in_own_code(graph):
            start = Start(own, before)
        elif reads := without_folder(graph)[0]:
            start = Start(own, before, [own], reads)
        else:
            start = Start(own, said or "")
    elif said is not None and not run:
        start = Start(own, said)
    else:
        reads, writes = without_folder(graph)
        anew = said is None and bool(in_own_code(graph, writes))
        been = "" if anew else been
        here = started_in or _working_folder(own)
        ask = [here, been]
        if said is None and not reads and not writes:
            said = ""               # there is nothing yet that starts anywhere
        elif been and not run and _key(been) == _key(own):
            said, ask = "", []      # also while its files are away
        elif been and not run and _key(here) != _key(own):
            ask = [been, own, here]
        start = Start(own, said, ask, reads, writes, been, anew)
    return Place(path, tuple(graph.saved_in), start)


def look_again(graph: "Graph") -> None:
    """Before a Run: what the names without a folder lead to was nowhere when
    it was asked. It may have come since."""
    start = graph.place and graph.place.start
    if start and start.in_vain:
        graph.place = replace(graph.place, start=start.once_more(
            *without_folder(graph)))


def been_in(graph: "Graph", records: Mapping[str, Mapping[str, Any]],
            path: str) -> str:
    """The one folder from which every name without one leads to what was read
    for it, by the `records` of the flow in the file `path` (`{step: record}`),
    "" if there is none. By the text alone."""
    from .engine.asking import settings_of
    settings, read = settings_of(graph), []
    for step, record in records.items():
        node = graph.nodes[step]
        record = sources.with_names(record, node, settings(node))
        read += [(_join("", each["as"]), os.path.normpath(each["path"]))
                 for each in sources.files(record)
                 if each.get("sig") and not sources.of_a_child(each)
                 and _starts_from_the_base(each.get("as", ""))]
    if not read:
        return ""
    own = os.path.dirname(os.path.abspath(path))
    # A name through the folder above doesn't tell which folder it left.
    folders = [os.path.normpath(file[:-len(name)]) for name, file in read
               if not name.startswith("..")
               and _key(file).endswith(os.sep + _key(name))][:1]
    return next((folder for folder in folders or (_working_folder(own), own)
                 if all(_key(_join(folder, name)) == _key(file)
                        for name, file in read)), "")


#: What stands in quotes. Each mark may be the first of two: after an
#: apostrophe, all of them would be taken the wrong way round.
_QUOTED = re.compile(r"""(?=(["'])([^"'\r\n]{1,260})\1)""")


def in_own_code(graph: "Graph", names: Optional[Iterable[str]] = None) -> str:
    """In words, a step that has one of these `names` without a folder in a way
    of its own, "" for none: in somebody's own code or a setting of that, in a
    command, or in quotes in any setting, a query say. Left out, they are all
    that the flow has. Such a step starts from the working folder, wherever the
    names in a flow do."""
    known = {_in_short(name): name for name in (
        all_names(graph) if names is None else names)}
    ends = {short.rpartition("/")[2]: name for short, name in known.items()}

    def meant(text: str, code: bool) -> str:
        """The one that a text is, or has in it, as "out/" and "*.csv" may."""
        short, a_path = _in_short(text), re.search(r"[./\\]", text)
        if short in known and (code or a_path):
            return known[short]
        if not a_path:
            return ""               # any word at all
        end = short.rpartition("/")[2] if "{" in short else short
        if "." in end and end in ends:
            return ends[end]        # it is put together
        return next((name for each, name in known.items()
                     if _holds(short, each) or _holds(each, short)), "")

    from .engine.asking import SHELL_COMMAND, settings_of
    settings = settings_of(graph)
    for node in graph.nodes.values() if known else ():
        code, texts = sources.own_code(node), []
        named = {spec.name: spec.default for spec in node.spec.params
                 if spec.type in ("file_open", "folder_open", "file_save")}
        if code:
            texts = _quoted(node.source)
            for default in filter(texts.__contains__, named.values()):
                texts.remove(default)
        if node.spec.inputs or node.spec.outputs:
            for name, value in settings(node).items():
                if (name in named or not isinstance(value, str)
                        or len(value) > 100_000):
                    continue
                texts += _quoted(value)
                if node.type_id == SHELL_COMMAND:
                    texts += value.split()
                elif code:
                    texts.append(value)
        for text in texts:
            if name := meant(text, code):
                return f"“{node.label}” names {name} in a way of its own"
    return ""


def _quoted(text: str) -> list[str]:
    return [found[2].replace("\\\\", "\\")
            for found in _QUOTED.finditer(text)]


def _in_short(name: str) -> str:
    """A name without a folder, to compare it with a text."""
    return posixpath.normpath(re.sub(r"[\\/]+", "/", name.strip())).lower()


def _holds(one: str, other: str) -> bool:
    """Whether a pattern finds this, or a folder has it in it."""
    return (fnmatch.fnmatchcase(other, one) if glob.has_magic(one)
            else other.startswith(f"{one}/"))


def _working_folder(own: str) -> str:
    try:
        return os.getcwd()
    except OSError:                 # it is gone
        return own


def place_of_a_child(path: str, was: Iterable[str], said: str,
                     name: str) -> Place:
    """Where a flow stands that another one runs, for this `name` in it. It
    runs in its own folder."""
    own = os.path.dirname(os.path.abspath(path))
    return Place(path, tuple(was), Start(own, said, [own], [name]))


def without_folder(graph: "Graph") -> tuple[list[str], list[str]]:
    """The names without a folder that the steps of a flow read, and those
    they write. One that is both is only among the second: it need not be
    there yet."""
    from .engine.missing import covers
    found = _without_folder(graph)
    writes = list(dict.fromkeys(name for _, _, some in found for name in some))
    return [name for name in dict.fromkeys(
        name for _, some, _ in found for name in some)
        if name and not any(each and covers(name, each) for each in writes)
            ], writes


def all_names(graph: "Graph") -> set[str]:
    """All of them, to read or to write."""
    return {name for _step, *both in _without_folder(graph) for some in both
            for name in some if name}


def by_name(graph: "Graph") -> list[str]:
    """The steps that name a file without a folder, to read or to write."""
    return [step for step, *_ in _without_folder(graph)]


def _without_folder(graph: "Graph") -> list[tuple[str, list[str], list[str]]]:
    """`[(step, the names it reads, those it writes)]` for the steps with any.
    Each `${name}` in them is filled in as far as that is known without a run.
    Of a path with another, it is the folder before that."""
    def known(paths: Iterable[str]) -> list[str]:
        return [_folder_in(_UNKNOWN.split(path)[0]) if _UNKNOWN.search(path)
                else path.strip() for path in paths
                if _starts_from_the_base(path.strip()) and not _no_path(path)]

    def of(settings: Callable[[Any], Mapping[str, Any]]) -> list[tuple]:
        found = []
        for node in graph.nodes.values():
            params = settings(node)
            reads = known(path for _setting, path in names(node, params))
            writes = known(written_by(node, params).values())
            if reads or writes:
                found.append((node.id, reads, writes))
        return found
    found = of(lambda node: node.params)
    if not any(MARKER in str(graph.nodes[step].params) for step, *_ in found):
        return found
    from .engine.asking import settings_of
    return of(settings_of(graph))


def _folder_in(name: str) -> str:
    return re.sub(r"[^/\\]*$", "", name)


def start_to_note(graph: "Graph") -> Optional[str]:
    """What the file of a flow is to say of where names start from
    (`Graph.starts_from`)."""
    start = graph.place and graph.place.start
    return start.noted if start else graph.starts_from or ""


#: Where a value begins that `settings_of` can't tell.
_UNKNOWN = re.compile(r"\$\{|\[")


# ------------------------------------------------------------- by the text

_DRIVE = re.compile(r"[A-Za-z]:[\\/]")

#: How many folders a flow remembers.
_REMEMBERED = 5


def _rules(path: str):
    """The path rules of the system a path was written on. It may be another
    than this one."""
    if _DRIVE.match(path) or path.startswith("\\\\"):
        return ntpath
    if path.startswith("/") and not (os.name == "nt" and path[1:2] == "/"):
        return posixpath
    return os.path


def says_where(path: str) -> bool:
    """Whether a path says where it begins, on whatever system."""
    return (path[:1] in ("/", "\\", "~") or bool(_DRIVE.match(path))
            or bool(os.path.splitdrive(path)[0]))


def _key(path: str) -> str:
    rules = _rules(path)
    return rules.normcase(rules.normpath(path))


def _below(folder: str, path: str) -> str:
    """The rest of `path` after `folder`, with "/" between, "" if it doesn't
    lie below it."""
    rules = _rules(folder)
    if _rules(path) is not rules:
        return ""
    path = rules.normpath(path)
    start = rules.normpath(folder).rstrip("\\/") + rules.sep
    if not rules.normcase(path).startswith(rules.normcase(start)):
        return ""
    return path[len(start):].replace(rules.sep, "/")


_HOME = re.compile(r"(?:[a-z]:/users|/home|/users)/[^/]+|/root")
_ROOT = re.compile(r"(?:[a-z]:)?/?|//[^/]+(?:/[^/]+)?|[a-z]:/users|/home|/users"
                   r"|/mnt(?:/[^/]+)?|/volumes(?:/[^/]+)?"
                   r"|(?:/run)?/media(?:/[^/]+){0,2}")
_MAIL = re.compile(r"/content\.outlook/|/olk/attachments/|/mail downloads/"
                   r"|windowscommunicationsapps|/mozillamailnews/")
#: What Explorer, 7-Zip and WinRAR call the folder they open a file from
_ZIP = re.compile(r"/(?:temp\d+_[^/]+|7z[oe][0-9a-f]{6,}|rar\$[^/]+)/")
_TEMP = re.compile(r"/appdata/local/temp/|/windows/temp/|/inetcache/"
                   r"|^(?:/private)?/(?:(?:var/)?tmp|var/folders)/")


def kind_of_folder(folder: str) -> str:
    """"temp", "mail", "zip", "root", "home", "desktop" or "downloads", and
    "" for any other. Goes by the text alone.

    What is below a temporary folder, a zip's or a mail program's is one as
    well. The others are only the folder itself."""
    if not folder:
        return ""
    plain = _plain(folder)
    inside = plain.rstrip("/") + "/"
    for kind, looks in (("mail", _MAIL), ("zip", _ZIP), ("temp", _TEMP)):
        if looks.search(inside):
            return kind
    if any(inside.startswith(_plain(own).rstrip("/") + "/") for own in map(
            os.environ.get, ("TEMP", "TMP", "TMPDIR")) if own):
        return "temp"
    if _ROOT.fullmatch(plain):
        return "root"
    home = _plain(os.path.expanduser("~"))
    if plain == home or _HOME.fullmatch(plain):
        return "home"
    above, _, name = plain.rpartition("/")
    if name in ("desktop", "downloads") and (
            above == home or _HOME.fullmatch(above)
            or above.rpartition("/")[2].startswith("onedrive")):
        return name
    return ""


def _plain(folder: str) -> str:
    """A folder in small letters and with "/", to compare its name."""
    text = _rules(folder).normpath(folder).replace("\\", "/").lower()
    return text.rstrip("/") or "/"


def full(path: str, place: Optional[Place]) -> str:
    """The whole path for one that the flow has, by the text alone."""
    text = path.strip()
    if place is None or not _starts_from_the_base(text):
        return path
    return _join(place.base_now, text)


def _starts_from_the_base(text: str) -> bool:
    return sources.is_path(text) and not says_where(text)


def _join(folder: str, text: str) -> str:
    if os.sep == "/":
        text = text.replace("\\", "/")      # typed on a PC with Windows
    return os.path.normpath(os.path.join(folder, text))


def as_named(chosen: str, place: Optional[Place]) -> str:
    """What to write into a setting for a file somebody chose: relative where
    it lies beside or below the flow, so that the two can be handed on
    together. Not as long as such a name could turn out to start elsewhere."""
    if place is None or place.start is not None and place.start.noted != "":
        return chosen
    return _below(place.folder, chosen) or chosen


def names(node: Any, params: Optional[Mapping[str, Any]] = None
          ) -> Iterator[tuple[str, str]]:
    """`(setting, path)` for the files a step's settings name to read, or to
    move and delete. `params`: these settings, and not its own."""
    params = node.params if params is None else params
    for spec in node.spec.params:
        if spec.type in ("file_open", "folder_open") or (
                node.type_id == _FILE_OPERATIONS and spec.name == "source"):
            path = str(params.get(spec.name) or "").strip()
            if sources.is_path(path):
                yield spec.name, path
    setting = sources.named_in_text(node.type_id)
    if setting:
        for path, _ in _lines(node.type_id, str(params.get(setting) or "")):
            if path:
                yield setting, path


def _lines(type_id: str, text: str) -> Iterator[tuple[str, str]]:
    """`(path, line)` for each line of a setting that names files in text,
    "" for one that names none. In DuckDB's they are `name = path`."""
    for line in text.splitlines(keepends=True):
        path = line.strip()
        if sources.named_in_text(type_id) == "files":
            path = "" if path[:1] == "#" else path.partition("=")[2].strip()
        yield path if sources.is_path(path) else "", line


def folders_to_note(graph: "Graph", path: str) -> list[str]:
    """The `Graph.saved_in` a save to `path` is to write: this folder, the one
    the flow stood in until now and the ones before it, as far as a path in
    the flow begins with them. Nothing goes into the file that isn't there
    already."""
    folder = os.path.dirname(os.path.abspath(path))
    until_now = [graph.place.folder] if graph.place is not None else []
    said = None
    keep: dict[str, str] = {}
    for each in [folder, *until_now, *graph.saved_in]:
        if (len(keep) == _REMEMBERED or _key(each) in keep
                or kind_of_folder(each) in ("root", "home")):
            continue
        if said is None:
            # A path may stand behind a name (`sales = C:/...`), so it is
            # looked for anywhere in a setting. Not in a picture pasted there.
            said = [value.replace("\\", "/").lower()
                    for node in graph.nodes.values()
                    for value in node.params.values()
                    if isinstance(value, str) and len(value) < 100_000
                    and ("/" in value or "\\" in value)]
        begins = f"{_plain(each)}/"
        if any(begins in text for text in said):
            keep[_key(each)] = each
    return list(keep.values())


def steps_naming(graph: "Graph", path: str) -> list[tuple[str, str]]:
    """`[(step, setting)]` that name this file, by id and name. `path` is as
    the flow has it (a read's `"as"`), or the file itself. One that is put
    together, from a variable say, is named by no setting."""
    wanted = _same_text(path, graph.place)
    return [(node.id, setting) for node in graph.nodes.values()
            for setting in dict.fromkeys(
                name for name, text in names(node)
                if _same_text(text, graph.place) == wanted)]


def _same_text(path: str, place: Optional[Place]) -> str:
    return _key(full(path.strip(), place))


def with_another(node: Any, setting: str, path: str, chosen: str,
                 place: Optional[Place]) -> str:
    """The value of a setting that names `path` (`steps_naming`), with the
    file `chosen` in its place."""
    value = str(node.params.get(setting) or "")
    if sources.named_in_text(node.type_id) != setting:
        return as_named(chosen, place)
    wanted = _same_text(path, place)
    return "".join(
        _put(line, text, as_named(chosen, place))
        if text and _same_text(text, place) == wanted else line
        for text, line in _lines(node.type_id, value))


def _put(line: str, old: str, new: str) -> str:
    """A line with another path: the last in it, as a name may come before."""
    before, _, after = line.rpartition(old)
    return before + new + after


# ------------------------------------------------------- looking at the disk

def here(path: str, place: Optional[Place],
         memo: "Optional[dict]" = None) -> Found:
    """The file to read for `path`. Looks at the disk, so never on the
    window's thread. `memo` is for one look at a whole flow: each path is
    asked for once.

    The text is handed back as it is wherever it leads to the right file by
    itself. So nothing changes for a flow in its own place.
    """
    text = path.strip()
    if place is None or not sources.is_path(text) or text[0] == "~":
        return Found(path)
    memo = {} if memo is None else memo
    read = sources.read_as(text, place.reads)
    key = ("here", place.flow, text, repr(read))
    if key not in memo:
        find = _find_rooted if says_where(text) else _find_named
        memo[key] = find(text, place, read, memo)
    return memo[key]


def _find_named(text: str, place: Place, read: Optional[Mapping[str, Any]],
                memo: dict) -> Found:
    """A name without a folder means one file, there or not, and however old
    it is."""
    if _no_path(text):
        return Found(text, there=False)
    path, beside = to_write(text, place), _join(place.folder, text)
    if read and sources.is_the_one(read, path):     # it is signed as well
        memo["there", path] = sources.is_there(read, memo)
    if not _there(path, memo):
        return Found(path, there=False,
                     offered=(beside,) if _there(beside, memo) else ())
    return Found(path, other=_another(beside, path, memo),
                 older=sources.is_older(read, path, memo) if read else 0.0)


def _find_rooted(text: str, place: Place, read: Optional[Mapping[str, Any]],
                 memo: dict) -> Found:
    """Where it says, or else in the same place beside this flow as it had
    beside the flow where that was saved. An older file there than the one
    that was `read` last time is no file: nobody is to get last year's figures
    without asking for them."""
    spots = _same_place(text, place)
    if _there(text, memo):
        return Found(text, other=next(filter(None, (
            _another(spot, text, memo) for spot in spots)), ""))
    most = max((_there(spot, memo) for spot in spots), default=0)
    best = [spot for spot in spots if most and _there(spot, memo) == most]
    if best and all(_same_content(best[0], spot) for spot in best[1:]):
        older = sources.is_older(read, best[0], memo) if read else 0.0
        return (Found(text, there=False, offered=(best[0],), older=older)
                if older else
                Found(best[0], f"The flow names {text}, which isn't there."))
    return Found(text, there=False,
                 offered=tuple(best) or _of_that_name(text, place, memo))


def _another(spot: str, path: str, memo: dict) -> str:
    """`spot`, if there is something else there than at `path`."""
    return (spot if sources.one_file(spot) != sources.one_file(path)
            and _there(spot, memo) and not _same_file(spot, path) else "")


def _same_place(text: str, place: Place) -> list[str]:
    """Where a path would be if it had come along from each folder the flow
    was saved in. Only from below one, and never from a whole drive, a share
    or somebody's home."""
    spots = {}
    for folder in place.was:
        below = _below(folder, text)
        if (below and _key(folder) != _key(place.folder)
                and kind_of_folder(folder) not in ("root", "home")):
            spots[_join(place.folder, below)] = None
    return list(spots)


def could_be_beside(path: str, place: Place) -> bool:
    """Whether another file beside the flow could be the one meant by a whole
    path. If not there is no need to look. By the text alone."""
    return bool(_same_place(path, place))


def _of_that_name(text: str, place: Place, memo: dict) -> tuple[str, ...]:
    """A file beside the flow with the name this one has, and the folder above
    it if that is there too. It may be quite another, so it is only offered."""
    if not _there(place.folder, memo):
        return ()       # its drive doesn't answer, and won't for any of them
    _drive, below = _rules(text).splitdrive(text)
    parts = [part for part in re.split(r"[\\/]", below) if part]
    for count in range(min(3, len(parts)), 0, -1):
        spot = _join(place.folder, "/".join(parts[-count:]))
        if ".." not in parts[-count:] and _there(spot, memo):
            return (spot,)
    return ()


def _there(path: str, memo: "Optional[dict]" = None) -> int:
    """0 for nothing, 1 for a folder with nothing in it, otherwise 2. A
    pattern is there if it finds something."""
    if memo is not None:
        if ("there", path) not in memo:
            memo["there", path] = _there(path)
        return memo["there", path]
    try:
        folder = stat.S_ISDIR(os.stat(path).st_mode)
    except (OSError, ValueError):
        return 2 if glob.has_magic(path) and next(
            glob.iglob(path, recursive=True), None) else 0
    try:
        if folder:
            with os.scandir(path) as inside:
                return 2 if next(inside, None) else 1
    except OSError:
        pass                    # it is there, and may not be looked into
    return 2


def _same_file(one: str, other: str) -> bool:
    try:
        return os.path.samefile(one, other)
    except (OSError, ValueError):       # a pattern, for one
        return sources.one_file(one) == sources.one_file(other)


def _same_content(one: str, other: str) -> bool:
    if _same_file(one, other):
        return True
    try:
        if os.path.isfile(one) and os.path.isfile(other):
            return filecmp.cmp(one, other, shallow=False)
        return _listed(one) == _listed(other)
    except (OSError, ValueError):
        return False


def _listed(folder: str) -> list[tuple]:
    """What is in a folder, or found by a pattern. By size and time: to read
    all of it could take minutes."""
    if glob.has_magic(folder) and not os.path.isdir(folder):
        paths = glob.glob(folder, recursive=True)
    else:
        paths = [os.path.join(folder, name) for name in os.listdir(folder)]
    return sorted((os.path.basename(path), *(
        (info.st_size, info.st_mtime_ns) if (info := os.stat(path))
        and not os.path.isdir(path) else ())) for path in paths)


def _no_path(text: str) -> bool:
    """Whether a text can't be meant as a path: a setting for a picture can
    hold the picture, and one for a page the page."""
    return bool(re.search(r'[<>|"]', text)) or looks_like_base64(text)


# ---------------------------------------------------------- for a step's run

#: A file that a step changes and that its setting names as one to read.
_CHANGED = {"flograph.io.write_icon": "shortcut"}
_FILE_OPERATIONS = "flograph.automation.file_operations"


def settle(node: Any, params: Mapping[str, Any], inputs: Mapping[str, Any],
           place: Optional[Place], record: Optional[Mapping[str, Any]] = None
           ) -> tuple[Mapping[str, Any], Mapping[str, Any], dict[str, Found]]:
    """The settings and inputs a step is to run with, and `{path as the flow
    names it: what was found for it}`. On the thread of the step, before it
    reads anything. The settings themselves stay as they are. `record` is what
    it read last time (`sources`)."""
    led: dict[str, Found] = {}
    if place is None:
        return params, inputs, led
    place = sources.as_read(place, record)
    memo = sources.Look(place)

    def at(value: str) -> str:
        """The path to use for this one: the value itself, spaces and all,
        wherever that will do."""
        text = value.strip()
        if text not in led:
            led[text] = here(text, place, memo)
        return value if led[text].path == text else led[text].path

    params = written(node, params, place)
    new, wired = {}, {}
    for spec in node.spec.params:
        value = params.get(spec.name)
        if (spec.type in ("file_open", "folder_open") and _is_path(value)
                and _CHANGED.get(node.type_id) != spec.name):
            new[spec.name] = at(value)
    setting = sources.named_in_text(node.type_id)
    if setting and isinstance(params.get(setting), str):
        new[setting] = "".join(
            _put(line, path, at(path)) if path else line
            for path, line in _lines(node.type_id, params[setting]))
    for port, value in inputs.items():
        if _is_path(value) and _path_by_wire(node, value.strip()):
            path = at(value)
            if led[value.strip()].there:    # or it is most likely no path
                wired[port] = path
    if node.type_id == _FILE_OPERATIONS:
        # It moves and deletes, so only ever what it was told to: a whole path
        # is taken as it is.
        for given, into in ((params, new), (inputs, wired)):
            value = given.get("source")
            if _is_path(value) and not says_where(value.strip()):
                into["source"] = at(value)
        value = inputs.get("destination")
        if _is_path(value) and params.get("operation") != "rename":
            wired["destination"] = to_write(value, place)
    return _with(params, new), _with(inputs, wired), led


def _is_path(value: Any) -> bool:
    return isinstance(value, str) and sources.is_path(value.strip())


def _path_by_wire(node: Any, text: str) -> bool:
    """Whether a text wired into a step may be a path. For a step of
    somebody's own it can be anything, and only what is written as a path is
    taken for one."""
    return sources.takes_paths(node) and (
        node.type_id.startswith("flograph.") or says_where(text)
        or "/" in text or "\\" in text)


def _with(old: Mapping[str, Any], new: Mapping[str, Any]) -> Mapping[str, Any]:
    changed = {name: value for name, value in new.items()
               if value != old.get(name)}
    return {**old, **changed} if changed else old


def written(node: Any, params: Mapping[str, Any],
            place: Optional[Place]) -> Mapping[str, Any]:
    """The settings of a step with the files it writes where they belong."""
    return _with(params, {name: to_write(path, place) for name, path
                          in written_by(node, params).items()})


def written_by(node: Any, params: Mapping[str, Any]) -> dict[str, str]:
    """`{setting: path}` for the files a step writes, as they are set."""
    names = [spec.name for spec in node.spec.params if spec.type == "file_save"]
    names += filter(None, [_CHANGED.get(node.type_id)])
    # to rename a file takes a name, and no folder
    if node.type_id == _FILE_OPERATIONS and params.get("operation") != "rename":
        names.append("destination")
    return {name: params[name] for name in names if _is_path(params.get(name))}


def to_write(path: str, place: Optional[Place]) -> str:
    """The file to write for `path`, or `path` itself if it leads there. Asks
    the disk where the flow starts from."""
    text = path.strip()
    if place is None or not _starts_from_the_base(text):
        return path
    spot = _join(place.base, text)
    return path if spot == os.path.abspath(text) else spot


# ----------------------------------------------------------------- in words

def an_older_one(saved: float) -> str:
    return f"The one beside this flow is older (saved {on_day(saved)})."


def on_day(saved: float) -> str:
    """"on 4 February", with the year if it is another than this."""
    from .schedules import MONTHS
    day = datetime.fromtimestamp(saved)
    return f"on {day.day} {MONTHS[day.month - 1]}" + (
        "" if day.year == datetime.now().year else f" {day.year}")


def in_words(found: Found, label: str = "") -> str:
    """What to say of a file that was found, "" for nothing. `label` is the
    step's name, where it isn't plain which step is meant."""
    who = f"{label} is read" if label else "Read"
    if found.how:
        return f"{who} from {found.path}. {found.how}"
    if found.other:
        folder = os.path.dirname(os.path.abspath(found.path))
        return (f"{who} from {folder}. There is also {_a(found.other)} beside "
                "this flow.")
    if found.older and found.offered:
        return f"{found.path} is not there. {an_older_one(found.older)}"
    if found.older:
        return (f"{who} from {found.path}. That one was saved "
                f"{on_day(found.older)}, and is older than the one the "
                "figures came from before.")
    if len(found.offered) == 1:
        return (f"{found.path} is not there. There is {_a(found.offered[0])} "
                f"beside this flow, at {found.offered[0]}. It is not read "
                "unless you choose it.")
    if found.offered:
        return (f"{found.path} is not there. There are {len(found.offered)} "
                "beside this flow that could be it, and they are not the "
                f"same: {' and '.join(found.offered)}. None is read until you "
                "choose one.")
    return ""


def _a(path: str) -> str:
    """"a sales.csv", "a folder data"."""
    name = os.path.basename(path)
    return f"a {name}" if os.path.splitext(name)[1] else f"a folder {name}"
