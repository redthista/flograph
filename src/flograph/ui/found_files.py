"""Says on the page where a file was found, if that isn't where the flow names
it, and asks which one is meant if it can't be told: `flograph.places`.

The news is a line over the page (ui/page_notice.py), one for all files: a flow
that was handed on can have every one of them somewhere else. A line speaks of
the files it is true of now, and goes with the last of them. The Log has it all
as well, and the Properties of a step always say where its files are.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from PySide6.QtCore import QObject, QTimer

from flograph import places, sources

from . import files_read, in_time
from .aside import Aside
from .files_read import short_folder, short_name
from .stopped import stopped

#: How many files a line names.
_NAMED = 3

#: The lines: files that could be another, files that aren't there with others
#: that could be meant or with an older one beside the flow, files that were
#: read and are older than those before, and files that were found somewhere
#: else.
KEYS = WHICH, OFFERED, OLDER, AGED, LED = (
    "which", "offered", "older", "aged", "led")

#: And one as the flow is opened: it writes into another folder than its own,
#: by names without one. After the first Run that would be too late to say.
START = "start"

#: Where it is kept what Go On was said to, and how much of it.
_GO_ON, _KEPT = "files/go_on", 200


@dataclass(frozen=True)
class _File:
    """A file there is something to say of."""

    #: a step that reads it, the path as the flow has it, and where it leads
    step: str
    named: str
    found: places.Found

    @property
    def line(self) -> str:
        if self.found.other:
            return WHICH
        if self.found.older:
            return OLDER if self.found.offered else AGED
        return OFFERED if self.found.offered else LED

    @property
    def came_along(self) -> bool:
        """Whether the other has the same place beside this flow as this one
        has in the folder the flow was copied from."""
        return bool(self.found.other or self.found.offered
                    and not places.says_where(self.named))

    @property
    def another(self) -> str:
        return self.found.other or self.found.offered[0]


class FoundFiles(QObject):

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window, self._graph = window, window.graph
        #: {(step, path as the flow has it): where that leads}
        self._found: dict[tuple[str, str], places.Found] = {}
        #: what somebody has seen, or said Not Now to
        self._answered: set[tuple[str, places.Found]] = set()
        #: {step: what the run that is going has found}, until the step is done
        self._new: dict[str, set[str]] = {}
        #: what somebody chose to read, and when that file was saved
        self._chosen: Optional[tuple[files_read.Change, float]] = None
        self._asks_the_disk: Optional[Aside] = None
        #: whether what is read by a name without a folder is beside the flow
        self._is_beside = False
        # many settings can change at once, and one look does for all of them
        self._soon = QTimer(self, singleShot=True, interval=0)
        self._soon.timeout.connect(self._say)
        engine, events = window.engine, window.graph.events
        engine.sources_checked.connect(self._looked)
        engine.files_found.connect(self._has_run)
        engine.node_succeeded.connect(self._is_done)
        engine.node_failed.connect(self._is_done)
        for over in (engine.run_finished, engine.nothing_to_run):
            over.connect(self._over)
        events.param_changed.connect(self._changed)
        for event in (events.connected, events.disconnected):
            event.connect(lambda wire, *_: self._changed(wire.dst_node))
        for event in (events.node_removed, events.starts_from_changed):
            event.connect(lambda *_: self._soon.start())

    def opened(self) -> None:
        """A flow is there. Where its names start from is for the disk to
        say."""
        place = self._graph.place
        reads, writes = places.without_folder(self._graph)
        if place is not None and writes:
            for answer in in_time.ask(place.flow, _is_beside, place, reads,
                                      later=self._starts):
                self._starts(answer)

    def _starts(self, answer: "Optional[tuple[places.Place, bool]]") -> None:
        if answer is not None and answer[0] is self._graph.place:
            self._is_beside = answer[1]
            self._say(START)

    def forget(self) -> None:
        """Another flow is coming."""
        self._found, self._new = {}, {}
        self._answered, self._chosen = set(), None
        if self._asks_the_disk is not None:
            self._asks_the_disk.forget()

    def moved(self) -> None:
        """The flow was saved somewhere else. What lies beside it there is for
        the next look to say."""
        self._found.clear()
        self._is_beside = False         # or they would start beside it now
        self._say()

    # ------------------------------------------------------- what is so now

    def _looked(self, check) -> None:
        """Before a Run."""
        found = {(step, named): each for step, named, each in check.found}
        looked = set(check.looked)
        for key in list(self._found):
            if (key[0] in looked and key not in found
                    and (read := self._read(*key)) is not None
                    and not self._as_read(key, read)):
                del self._found[key]
        self._found.update(found)
        self._say(WHICH, OFFERED, OLDER)

    def _has_run(self, step: str, found: dict) -> None:
        """Comes before `_is_done`."""
        self._new[step] = set(found)
        for named, each in found.items():
            self._found[step, named] = each

    def _is_done(self, step: str, *_) -> None:
        new = self._new.pop(step, ())
        for key in list(self._found):
            read = self._read(*key)
            if (key[0] == step and key[1] not in new
                    and not self._as_read(key, read)
                    # what a flow run by this one reads is told by a look only
                    and not (read is not None and sources.of_a_child(read)
                             and _same(read["path"], self._found[key].path))):
                del self._found[key]

    def _over(self, *_) -> None:
        self._new.clear()
        self._look_at_the_chosen()
        self._say(*KEYS)

    def _changed(self, node_id: str, *_) -> None:
        """A setting or a wire of a step. A path that no setting has any more
        is no longer asked about, and one that a variable or a wire brings may
        be another now."""
        if not self._found:
            return
        steps = {node_id, *self._graph.downstream(node_id)} \
            if node_id in self._graph.nodes else {node_id}
        for step, named in list(self._found):
            if step in steps and not self._is_set(step, named):
                del self._found[step, named]
        self._soon.start()

    def _is_set(self, step: str, named: str) -> bool:
        node = self._graph.nodes.get(step)
        return node is not None and any(
            path == named for _setting, path in places.names(node))

    def _read(self, step: str, named: str) -> Optional[dict]:
        """What the step read last time for this path."""
        record = self._window.engine.cache.reads.get(step)
        return next((read for read in sources.files(record)
                     if sources.called(read) == named), None)

    def _as_read(self, key: tuple[str, str], read: Optional[dict]) -> bool:
        """Whether a file is still read where it was found. That there is
        another to choose is told anew each time."""
        found = self._found[key]
        return (read is not None and not found.other and not found.offered
                and _same(read["path"], found.path)
                and found.older in (0, sources.when_saved(read)))

    # ------------------------------------------------------------- saying it

    def _say(self, *new: str) -> None:
        """Bring the lines up to date. One that isn't there comes only if it
        is among the `new`."""
        notice = self._window.page_notice
        gone_on = self._gone_on() if self._found or START in new else ()
        if START in new or notice.says(START):
            line = self._start_line(gone_on)
            notice.say(START, *line) if line else notice.unsay(START)
        for key in KEYS:
            files = [file for file in self._files(key) if key != WHICH
                     or (pair := self._pair(file)) not in gone_on
                     and not (pair == self._start and notice.says(START))]
            if not files:
                notice.unsay(key)
            elif key in new or notice.says(key):
                notice.say(key, *self._line(key, files), amber=key == AGED)

    def _files(self, key: str) -> list[_File]:
        """Those that a line is about, each once."""
        found: dict[tuple, _File] = {}
        for (step, named), each in self._found.items():
            file = _File(step, named, each)
            if (step in self._graph.nodes and file.line == key
                    and (named, each) not in self._answered):
                found.setdefault((named, each), file)
        return list(found.values())

    def _line(self, key: str, files: list[_File]) -> tuple[str, list]:
        one, first = len(files) == 1, files[0]
        said = (places.in_words(first.found,
                                self._graph.nodes[first.step].label) if one
                else _WORDS[key](files))
        show = ("Show Files...", lambda: self._show(key))
        if key in (AGED, LED):
            return said, [show, ("OK", lambda: self._answer(files))]
        buttons = [("Go On", lambda: self._go_on(
            [self._pair(file) for file in files])) if key == WHICH else
                   ("Not Now", lambda: self._answer(files))]
        buttons.insert(0, ("Choose File...", lambda: self._choose(
            key, first.named)) if one and files_read.choosable(
                self._graph, first.named) else show)
        if any(len(file.found.offered) > 1 for file in files):
            return said, buttons        # only somebody who knows them can tell
        # What was copied with the flow was copied as a whole. A file that only
        # has the same name says nothing of any other.
        whole = any(file.came_along for file in files)
        change = (files_read.beside if whole else files_read.change)(
            self._graph, {file.named: file.another for file in files})
        if change.steps and change.in_the_way:
            said += (" Those beside this flow can't be used in one go: "
                     f"{change.in_the_way}.")
        elif change.steps:
            buttons.insert(0, (
                "Use Those Beside This Flow" if whole else
                f"Use {'That One' if one else 'Those'}" if key != OLDER else
                f"Use the Older File{'s' * (not one)}",
                lambda: self._use(files, change)))
            said += self._of_what_it_writes(change)
            said += f" {change.same}" * bool(change.same)
        return said, buttons

    def _of_what_it_writes(self, change: "files_read.Change",
                           moves: bool = True) -> str:
        if not change.writes:
            return ""
        labels = [self._graph.nodes[step].label for step in change.writes]
        who = (f"“{labels[0]}” changes" if len(labels) == 1
               else f"{len(labels)} steps change")
        return (f" {who} files in {_folder(change.written)}" + (
            ", and will do so beside this flow if you use those." if moves
            else "."))

    @property
    def _start(self) -> tuple[str, ...]:
        """Where names without a folder start from and the flow's own folder,
        nothing if they are one."""
        place = self._graph.place
        if place is None or _same(place.base_now, place.folder):
            return ()
        return place.base_now, place.folder

    def _start_line(self, gone_on) -> "Optional[tuple[str, list]]":
        start, place = self._start, self._graph.place
        reads, writes = places.without_folder(self._graph)
        if not start or not writes or start in gone_on:
            return None
        change = files_read.beside(self._graph, {
            name: os.path.join(place.folder, name) for name in reads})
        said = (f"Names without a folder start from {short_folder(start[0])}, "
                f"and not from the folder this flow is in.")
        buttons = [("Show Files...", lambda: self._show(START)),
                   ("Go On", lambda: self._go_on([start]))]
        if change.in_the_way:
            said += (self._of_what_it_writes(change, False) + " Those beside "
                     f"this flow can't be used in one go: {change.in_the_way}.")
        elif not reads:
            said += self._of_what_it_writes(change, False)
            buttons.insert(0, ("Write Beside This Flow",
                               lambda: self._write_beside(change)))
        else:
            said += self._of_what_it_writes(change, self._is_beside)
            if self._is_beside:
                buttons.insert(0, ("Use Those Beside This Flow", lambda:
                                   self._use(self._files(WHICH), change)))
        return said, buttons

    def _use(self, files: list[_File], change: "files_read.Change") -> None:
        same = {(file.named, file.found) for file in files}
        for key in [key for key, each in self._found.items()
                    if (key[1], each) in same and key[0] in change.steps]:
            del self._found[key]
        files_read.put(self._window, change)
        self._say(WHICH, OFFERED, OLDER)    # what no setting names

    def _choose(self, key: str, named: str) -> None:
        if not files_read.choose_another(self._window, named):
            self._say(key)              # the question is still there

    def _show(self, key: str) -> None:
        files = self._files(key)
        if key in (AGED, LED):
            self._answer(files)
        files_read.show(self._window, [file.named for file in files])
        self._say(key)

    def _answer(self, files: list[_File]) -> None:
        self._answered.update((file.named, file.found) for file in files)

    def _pair(self, file: _File) -> tuple[str, ...]:
        """What a file is remembered by: where it is and where the other one
        is. Those named without a folder go together."""
        by_name = not places.says_where(file.named) and self._start
        return by_name or (file.found.path, file.another)

    def _go_on(self, pairs: Iterable[tuple[str, ...]]) -> None:
        """Remembered on this PC: it is asked once for the two paths."""
        kept, new = self._gone_on(), dict.fromkeys(pairs)
        self._window.settings.setValue(_GO_ON, json.dumps([
            *(pair for pair in kept if pair not in new), *new][-_KEPT:]))

    def _gone_on(self) -> list[tuple[str, ...]]:
        try:
            pairs = json.loads(self._window.settings.value(_GO_ON, "[]"))
        except (TypeError, ValueError):
            pairs = []
        return [tuple(pair) for pair in pairs if isinstance(pair, list)
                ] if isinstance(pairs, list) else []

    # --------------------------------------- a folder to write into is gone

    def write_beside(self, path: str) -> "Optional[Callable[[], None]]":
        """What has all go beside this flow that goes into the folder it was
        in before: a step could not write `path` there. None if that folder is
        another, or if it can't be done."""
        place = self._graph.place
        if place is None or not places.could_be_beside(path, place):
            return None
        change = files_read.beside(self._graph, {})
        if change.in_the_way or not change.writes:
            return None

        return lambda: self._write_beside(change)

    def _write_beside(self, change: "files_read.Change") -> None:
        files_read.put(self._window, change, run=False)
        if self._window.app_view.on:
            self._window.app_view.fresh.start()
        else:           # what reads it waits for Run, and the page says so
            self._chosen = change, 0.0
            self._say_chosen()
            self._window._run_after(*change.writes)

    # ------------------------------------------------------ what was chosen

    def chose(self, change: "files_read.Change") -> None:
        """Another file is read from now on. The page says which it is, once
        the disk has said how old that is."""
        if self._asks_the_disk is None:
            self._asks_the_disk = Aside(_saved, self._now_reading, self)
        self._asks_the_disk.ask(change)

    def _now_reading(self, answer: "tuple[files_read.Change, float]") -> None:
        if any(step in self._graph.nodes for step in answer[0].steps):
            self._chosen = answer
            self._say_chosen()

    def _say_chosen(self) -> None:
        change, saved = self._chosen
        nodes = self._graph.nodes
        waits = not self._window.app_view.on and any(
            step in nodes and nodes[step].dirty for step in change.after)
        if change.steps:
            said = _now_reading(change, saved, waits)
        elif waits:
            said = _now_written([nodes[step].label for step in change.writes])
        else:
            self._chosen = None
            self._window.page_notice.unsay("chosen")
            return
        self._window.page_notice.chosen(said)

    def _look_at_the_chosen(self) -> None:
        """Take back what was said of a file that is gone, can't be read or
        was saved again since."""
        if self._chosen is None:
            return
        (change, saved), nodes = self._chosen, self._graph.nodes
        files = list(change.chosen.values())
        gone = self._window.engine.missing_files.now()
        reads = [read for step in change.steps for read in sources.files(
            self._window.engine.cache.reads.get(step))
            if len(files) == 1 and _same(read["path"], files[0])]
        if (any(step not in nodes or step in gone or stopped(nodes[step])
                for step in change.steps or change.writes)
                or saved > 0 and any(
                    # the two are worked out in two ways, and rounded so
                    when is not None and abs(when - saved) > 0.001
                    for when in sources.saved_at({"reads": reads}))):
            self._chosen = None
            self._window.page_notice.unsay("chosen")
        elif self._window.page_notice.says("chosen"):
            self._say_chosen()


# ------------------------------------------------------------------ in words

def _which(files: list[_File]) -> str:
    folder = _folder(os.path.dirname(file.found.path) for file in files)
    return (f"{len(files)} files are read from {folder}. There are files with "
            f"the same names beside this flow.")


def _offered(files: list[_File]) -> str:
    return (f"{len(files)} files are not where this flow names them. There "
            f"are files with the same names beside it: "
            f"{_names(file.named for file in files)}. They are not read "
            f"unless you choose them.")


def _older(files: list[_File]) -> str:
    return (f"{len(files)} files are not where this flow names them. Those "
            f"beside it are older than the ones the figures are from: "
            f"{_names(file.named for file in files)}.")


def _aged(files: list[_File]) -> str:
    return (f"{len(files)} files are older than the ones the figures came "
            f"from before: {_names(file.found.path for file in files)}.")


def _led(files: list[_File]) -> str:
    return (f"{len(files)} files are not where this flow names them, and are "
            f"read from beside it: "
            f"{_names(file.found.path for file in files)}.")


_WORDS: dict[str, Callable[[list[_File]], str]] = {
    WHICH: _which, OFFERED: _offered, OLDER: _older, AGED: _aged, LED: _led}


def _now_reading(change: "files_read.Change", saved: float,
                 waits: bool) -> str:
    files = list(change.chosen.values())
    what = (f"the {len(files)} files beside this flow" if len(files) > 1 else
            short_name(files[0]) + (f", saved {places.on_day(saved)}"
                                    if saved > 0 else ""))
    return (f"Now reading {what}."
            + (" What it writes, moves or deletes is beside it as well."
               if change.writes else "")
            + (_PRESS_RUN if waits else ""))


_PRESS_RUN = " Press Run to read what it has written."


def _now_written(labels: list[str]) -> str:
    return ((f"What “{labels[0]}” writes" if len(labels) == 1 else
             f"What {len(labels)} steps write")
            + " is beside this flow now." + _PRESS_RUN)


def _names(paths: Iterable[str]) -> str:
    names = list(map(short_name, paths))
    more = len(names) - _NAMED
    return ", ".join(names[:_NAMED]) + (f" and {more} more" if more > 0
                                        else "")


def _folder(folders: Iterable[str]) -> str:
    """The folder that all of these are, or are in."""
    folders = list(dict.fromkeys(folders))
    try:
        folder = os.path.commonpath(folders)
    except ValueError:                  # on two drives
        folder = ""
    return ("other folders" if places.kind_of_folder(folder) == "root"
            or not folder else short_folder(folder))


def _is_beside(place: places.Place, reads: list[str]
               ) -> "tuple[places.Place, bool]":
    """Asks the disk."""
    return place, _same(place.base, place.folder) or any(
        places._there(os.path.join(place.folder, name)) for name in reads)


def _same(one: str, other: str) -> bool:
    return sources.one_file(one) == sources.one_file(other)


def _saved(change: "files_read.Change"
           ) -> "tuple[files_read.Change, float]":
    files = list(change.chosen.values())
    return change, files_read.saved(files[0]) if len(files) == 1 else 0.0
