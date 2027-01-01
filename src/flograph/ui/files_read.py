"""Tools ▸ Files This Flow Reads: each file with where it is, when it was saved
and when it was read, and another one chosen in its place.

A flow that was handed on has its files somewhere else here, and next month's
have another name. Whoever reads its pages puts that right in this window, or
from the line over a page (ui/page_notice.py), and knows no step for it: the new
file goes into every setting that named the old one, as one step to undo.
"""
from __future__ import annotations

import copy
import glob
import math
import os
import re
import stat
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from flograph import places, sources
from flograph.engine import asking
from flograph.engine.missing import covers

from .aside import Aside
from .commands import ChooseFileCommand
from .requirements_dialog import used_by_text

FILE, FOLDER, SAVED, READ, USED_BY, CHOOSE = range(6)

GONE = "Not there"

NOT_BY_NAME = ("No setting has this path as it is: the flow works it out, or "
               "hands it from one step to another.")

#: How long to wait for a drive to say whether a folder is there. After that
#: the dialog opens in the folder of the flow.
PATIENCE_S = 0.5


@dataclass
class FileRead:
    """A file the flow reads, or a folder or pattern it takes files from."""

    #: as the flow has it, and where that was read or would be
    name: str
    path: str
    #: a folder or a pattern
    several: bool = False
    #: the steps that read it, and when the first of them did
    steps: tuple[str, ...] = ()
    read: Optional[float] = None
    #: when it had been saved, or the newest of several, as far as is known
    saved: Optional[float] = None
    #: the read, if `path` is where it was read and not only would be
    made: Optional[Mapping] = None


def files_read(graph, reads: Mapping[str, dict]) -> list[FileRead]:
    """Every file the steps of this flow read, or will. `reads` are the
    engine's records (`OutputCache.reads`)."""
    found: dict[str, FileRead] = {}
    for node in graph.nodes.values():
        for one in _of_step(node, reads.get(node.id), graph.place):
            known = found.setdefault(_key(one.path), one)
            known.steps = tuple(dict.fromkeys((*known.steps, node.id)))
            known.read = min(filter(None, (known.read, one.read)),
                             default=None)
    return list(found.values())


def _of_step(node, record: Optional[dict], place) -> Iterable[FileRead]:
    named = {read["path"]: read for read in
             sources.planned(node, node.params, {})}
    been = {sources.called(read): read for read in sources.files(record)}
    if been:        # a path with a variable in it is known by what it came to
        named = {name: read for name, read in named.items()
                 if "${" not in name}
    if named and node.dirty:        # another file was chosen since
        been = {name: read for name, read in been.items() if name in named}
    when = sources.read_when(record)
    for name, read in {**named, **been}.items():
        saved = sources.saved_at({"reads": [read]}) if name in been else []
        yield FileRead(
            name, read["path"] if name in been
            else places.full(name, place),
            read["kind"] != sources.FILE, (),
            when if name in been and when < math.inf else None,
            next(iter(saved), None), been.get(name))


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


# -------------------------------------------------------------- another one

def choosable(graph, name: str) -> list[tuple[str, str]]:
    """The settings that name this file, by step and name: what another one
    goes into. None where the path is put together or in somebody's code."""
    return [] if not name or "${" in name else places.steps_naming(graph, name)


def which_choosable(graph, names: Iterable[str]) -> set[str]:
    """Those of these files that are `choosable`, in one look at the steps."""
    named = {places._same_text(path, graph.place)
             for node in graph.nodes.values()
             for _setting, path in places.names(node)}
    return {name for name in names if name and "${" not in name
            and places._same_text(name, graph.place) in named}


def choose_another(window, name: str, several: bool = False,
                   run: bool = True) -> bool:
    """Ask for a file to read in the place of `name`. `run`: work out again
    what comes of it, as after any change on a page."""
    folder = _start_folder(window, name)
    title = f"Choose Another for {short_name(name)}"
    if several:
        chosen = QFileDialog.getExistingDirectory(window, title, folder)
    else:
        chosen, _ = QFileDialog.getOpenFileName(window, title, folder)
    if not chosen:
        return False
    # of a pattern, it is the folder that is another: data/*.csv
    pattern = split_pattern(name)[1]
    put_in_place(window, name, f"{chosen}/{pattern}" if pattern else chosen,
                 run)
    return True


def put_in_place(window, name: str, chosen: str, run: bool = True) -> None:
    """Have every step that reads `name` read `chosen`: one step to undo."""
    put(window, change(window.graph, {name: chosen}), run)


@dataclass
class Change:
    """What becomes of the settings when other files are read."""

    #: {path as the flow has it: the file to read for it}
    chosen: dict[str, str]
    #: {(step, setting): the value it is to have}
    values: dict[tuple[str, str], str] = field(default_factory=dict)
    #: the steps that read one of the chosen
    steps: list[str] = field(default_factory=list)
    #: the steps that write somewhere else then, and the folders until now
    writes: list[str] = field(default_factory=list)
    written: list[str] = field(default_factory=list)
    #: steps that read what those write
    after: list[str] = field(default_factory=list)
    #: names without a folder start beside the flow from then on
    beside: bool = False
    #: why it can't be done for the user, "" if it can
    in_the_way: str = ""
    #: which steps go by one file then, and named two until now
    same: str = ""
    #: {file that a setting names then: {the file it names now: a step}}
    names: dict[str, dict[str, str]] = field(default_factory=dict)


def change(graph, chosen: Mapping[str, str]) -> Change:
    """What to set so that every step that reads one of these files, or puts
    it away, takes the other: `{path as the flow has it: file}`."""
    place = graph.place
    new = {places._same_text(name, place): places.as_named(file, place)
           for name, file in chosen.items() if name and "${" not in name}
    named: set[str] = set()
    found = Change({})
    for node in graph.nodes.values():
        _set_paths(node, [name for name, _ in places.names(node)], place,
                   lambda path: new.get(places._same_text(path, place), path),
                   place, found)
        here = {places._same_text(path, place)
                for _, path in places.names(node)} & new.keys()
        named |= here
        found.steps += [node.id] * bool(here)
    found.chosen = {name: file for name, file in chosen.items()
                    if places._same_text(name, place) in named}
    found.in_the_way = _the_same(found)
    return found


def _set_paths(node, settings: Iterable[str], place, another, then,
               found: Change) -> None:
    """`another(path)` for each path in these settings of a step of a flow at
    `place`. The new ones are for one that stands as it does `then`."""
    def instead(path: str) -> str:
        new = another(path)
        found.names.setdefault(places._same_text(new, then), {})[
            places._same_text(path, place)] = node.label
        return new

    for setting in dict.fromkeys(settings):
        old = str(node.params.get(setting) or "")
        value = (instead(old.strip())
                 if sources.named_in_text(node.type_id) != setting else
                 "".join(places._put(line, path, instead(path))
                         if path else line
                         for path, line in places._lines(node.type_id, old)))
        if value not in (old, old.strip()):
            found.values[node.id, setting] = value


def _the_same(found: Change) -> str:
    return next((f"{_in_quotes(steps.values())} would have the same "
                 f"{short_name(file)}" for file, steps in found.names.items()
                 if len(steps) > 1), "")


def _join_again(found: Change) -> str:
    """Takes out what is named by a name that came along with the flow, and by
    the whole path of the file that this is a copy of: those were one file, as
    far as anybody can tell now. Says so, in case they weren't."""
    both = {file: steps for file, steps in found.names.items()
            if len(steps) == 2 and file in steps}
    found.names = {file: steps for file, steps in found.names.items()
                   if file not in both}
    if len(both) > 1:
        return (f"{len(both)} files that the steps name in two ways will be "
                "one file each then.")
    return "".join(f"{_in_quotes(steps.values())} will have the same "
                   f"{short_name(file)} then." for file, steps in both.items())


def beside(graph, chosen: Mapping[str, str]) -> Change:
    """What to set so that nothing in the flow names a folder any more that it
    stood in before: what it reads, writes and puts away there is beside it
    then. One half of that alone would go on reading what the other has
    stopped writing."""
    place = graph.place
    left = [folder for folder in (*place.was, place.base_now)
            if places._key(folder) != places._key(place.folder)
            and places.kind_of_folder(folder) not in ("root", "home")]

    def another(path: str) -> str:
        return next(filter(None, (places._below(folder, path)
                                  for folder in left)), path)

    asked = change(graph, chosen)
    found = Change(asked.chosen, steps=asked.steps,
                   beside=places.start_to_note(graph) != "")
    moves = places._key(place.base_now) != places._key(place.folder)
    then = replace(place, start=None)
    for node in graph.nodes.values():
        writes = places.written_by(node, node.params)
        _set_paths(node, [*(name for name, _ in places.names(node)), *writes],
                   place, another, then, found)
        folders = [os.path.dirname(places.full(path, place))
                   for setting, path in writes.items()
                   if (node.id, setting) in found.values
                   or moves and not places.says_where(path.strip())]
        found.writes += [node.id] * bool(folders)
        found.written += folders
    found.after = _read_what_is_written(graph, found.writes)
    found.same = _join_again(found)
    after = _with(graph, found.values)
    names = places.all_names(after)
    found.in_the_way = (_names_it_too(after, left) or places.in_own_code(
        after, names if moves else names - places.all_names(graph))
                        or _the_same(found))
    return found


def _read_what_is_written(graph, writes: Iterable[str]) -> list[str]:
    """The steps that name a file these ones write, or a folder or a pattern
    it is in."""
    def full(path: str) -> str:
        return sources.one_file(places.full(path, graph.place))
    written = {full(path) for step in writes for path in places.written_by(
        graph.nodes[step], graph.nodes[step].params).values()}
    there = written.union(*(map(str, Path(file).parents) for file in written))
    return [node.id for node in graph.nodes.values() if written and any(
        path in there or glob.has_magic(path) and any(
            covers(path, file) for file in written)
        for path in (full(name) for _setting, name in places.names(node)))]


def _with(graph, values: Mapping[tuple[str, str], str]):
    """The flow with these settings, to look at."""
    after = copy.copy(graph)
    after.nodes = dict(graph.nodes)
    for (step, setting), value in values.items():
        node = after.nodes[step] = copy.copy(after.nodes[step])
        node.params = {**node.params, setting: value}
    return after


def _names_it_too(graph, folders: Iterable[str]) -> str:
    """Which step has one of these folders in a variable, a text it hands on
    or its own code, where nothing can be changed for the user."""
    def plain(text: str) -> str:
        return re.sub(r"[\\/]+", "/", text).lower()
    names = re.compile("(?:%s)(?=[/\"'\\s;,)]|$)" % "|".join(
        re.escape(plain(folder)) for folder in folders))
    nodes = [node for node in graph.nodes.values()
             if node.spec.inputs or node.spec.outputs]
    settings = asking.settings_of(graph)
    for params in (lambda node: node.params, settings):
        for node in nodes if folders else ():
            texts = [value for value in params(node).values()
                     if isinstance(value, str) and len(value) < 100_000]
            if sources.own_code(node):
                texts.append(node.source)
            if any(names.search(plain(text)) for text in texts):
                return f"“{node.label}” names that folder in a way of its own"
    return ""


def _in_quotes(labels: Iterable[str]) -> str:
    return " and ".join(f"“{label}”" for label in dict.fromkeys(labels))


def put(window, change: Change, run: bool = True) -> None:
    """Have it so: one step to undo."""
    if not change.steps and not change.values and not change.beside:
        return
    if change.values or change.beside:
        files = list(change.chosen.values())
        window.page_stack.push(ChooseFileCommand(
            window.graph, change.values, f"read {short_name(files[0])}"
            if len(files) == 1 else "use the files beside this flow",
            change.beside))
    # the file may be back, or another by now, at the path the step has
    window.engine.refresh(change.steps)
    if run:
        _run(window, change)
    if change.steps:
        window.found_files.chose(change)


def _run(window, change: Change) -> None:
    if not change.writes:
        window._run_after(*change.steps)
    elif window.app_view.on:
        window.app_view.fresh.start()       # it writes first, then reads
    else:
        # what reads a file that is yet to be written there waits for Run
        window._run_after(*(step for step in change.steps
                            if step not in change.after))


def saved(path: str) -> float:
    """When a file was saved. 0 for a folder or a pattern, which has no time
    of its own, and -1 for what isn't there."""
    folder, pattern = split_pattern(path)
    try:
        info = os.stat(folder or ".")
    except OSError:
        return -1.0
    return 0.0 if pattern or stat.S_ISDIR(info.st_mode) else info.st_mtime


def split_pattern(path: str) -> tuple[str, str]:
    """A path up to its first wildcard, and from there on: "" without one."""
    pieces = re.split(r"[\\/]", path)
    at = next((i for i, piece in enumerate(pieces) if glob.has_magic(piece)),
              len(pieces))
    return ((path, "") if at == len(pieces) else
            ("/".join(pieces[:at]), "/".join(pieces[at:])))


def _start_folder(window, name: str) -> str:
    """Where the file was looked for, if that folder is there: next month's is
    most likely beside it. If not, or if that takes long, the flow's own."""
    folder = os.path.dirname(
        split_pattern(places.full(name, window.graph.place))[0])
    there: list[bool] = []
    if os.path.isabs(folder):
        look = threading.Thread(
            target=lambda: there.append(os.path.isdir(folder)), daemon=True,
            name="flograph-look")
        look.start()
        look.join(PATIENCE_S)
    if any(there):
        return folder
    return str(Path(window._project_path).parent if window._project_path
               else Path.home())


def short_name(path: str) -> str:
    """The last part of a path, whatever system it is from."""
    return re.split(r"[\\/]", path.rstrip("\\/"))[-1] or path


def short_folder(folder: str) -> str:
    """The end of a long folder, which says more than its beginning."""
    pieces = [piece for piece in re.split(r"[\\/]", folder) if piece]
    sep = "\\" if "\\" in folder else "/"
    return folder if len(pieces) <= 3 else f"…{sep}{sep.join(pieces[-2:])}"


# --------------------------------------------------------------- the window

def show(window, names: Iterable[str] = ()) -> "FilesReadDialog":
    """The window, with the rows of these files selected."""
    dialog = getattr(window, "_files_read_dialog", None)
    if dialog is None:
        dialog = window._files_read_dialog = FilesReadDialog(window)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    dialog.select(names)
    return dialog


class FilesReadDialog(QDialog):

    def __init__(self, window) -> None:
        super().__init__(window)
        self.setWindowTitle("Files This Flow Reads")
        self.resize(980, 420)
        self._window = window
        self.files: list[FileRead] = []

        self._summary = QLabel()
        self._summary.setObjectName("files_read_summary")
        self._summary.setWordWrap(True)
        self._start = QLabel()
        self._start.setObjectName("files_read_start")
        self._start.setWordWrap(True)
        self._beside = QPushButton("Start Beside the Flow")
        self._beside.setAutoDefault(False)
        self._beside.setToolTip(
            "Have them start from the folder this flow is in, to read and to "
            "write")
        self._beside.clicked.connect(lambda: window.page_stack.push(
            ChooseFileCommand(window.graph, {}, "start beside the flow",
                              beside=True)))
        self._say_start("")
        start = QHBoxLayout()
        start.addWidget(self._start, 1)
        start.addWidget(self._beside)

        self.tree = QTreeWidget()
        self.tree.setObjectName("files_read_tree")
        self.tree.setHeaderLabels(
            ["File", "Folder", "Saved", "Read", "Used by", ""])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        self.tree.setSelectionMode(QTreeWidget.ExtendedSelection)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(FOLDER, QHeaderView.Stretch)
        header.setSectionResizeMode(CHOOSE, QHeaderView.ResizeToContents)
        for column, width in ((FILE, 160), (SAVED, 165), (READ, 165),
                              (USED_BY, 110)):
            self.tree.setColumnWidth(column, width)

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.close)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(close_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(self._summary)
        layout.addLayout(start)
        layout.addWidget(self.tree, 1)
        layout.addLayout(buttons)

        self._looking = Aside(_look, self._show_found, self)
        self._timer = QTimer(self, singleShot=True, interval=100)
        self._timer.timeout.connect(self.refresh)
        window.engine.run_finished.connect(self._refresh_soon)
        for event in (window.graph.events.param_changed,
                      window.graph.events.starts_from_changed):
            event.connect(self._refresh_soon)

    def showEvent(self, event) -> None:
        self.refresh()
        super().showEvent(event)

    def _refresh_soon(self, *_) -> None:
        if self.isVisible():
            self._timer.start()

    def refresh(self) -> None:
        graph = self._window.graph
        picked = [item.data(FILE, Qt.UserRole).name
                  for item in self.tree.selectedItems()]
        self.files = sorted(files_read(graph, self._window.engine.cache.reads),
                            key=lambda f: short_name(f.name).casefold())
        self.tree.clear()
        can = which_choosable(graph, (file.name for file in self.files))
        for file in self.files:
            self._add(file, file.name in can)
        self._summary.setText(self._in_words(len(self.files)))
        self.select(picked)
        self._looking.ask([(f.name, f.path, f.made) for f in self.files],
                          graph.place, bool(places.by_name(graph)))

    def _in_words(self, n: int) -> str:
        said = ("This flow reads no files." if not n else
                f"This flow reads {n} files or folders. Another one goes into "
                f"every step that reads it." if n > 1 else
                "This flow reads 1 file or folder. Another one goes into every "
                "step that reads it.")
        if any(map(sources.own_code, self._window.graph.nodes.values())):
            said += (" A file that only the code of somebody's own step knows "
                     "isn't here.")
        return said

    def _add(self, file: FileRead, can: bool) -> None:
        graph = self._window.graph
        labels = [graph.nodes[step].label for step in file.steps]
        item = QTreeWidgetItem([
            short_name(file.path), os.path.dirname(file.path),
            _moment(file.saved), _moment(file.read) or "Not yet",
            used_by_text(labels), ""])
        item.setData(FILE, Qt.UserRole, file)
        item.setToolTip(FILE, file.path)
        item.setToolTip(FOLDER, os.path.dirname(file.path))
        item.setToolTip(USED_BY, "\n".join(labels))
        self.tree.addTopLevelItem(item)
        button = QPushButton("Choose Another...")
        button.setAutoDefault(False)
        button.setEnabled(can)
        if not can:
            button.setToolTip(NOT_BY_NAME)
        button.clicked.connect(lambda: self._choose(file))
        self.tree.setItemWidget(item, CHOOSE, button)

    def _choose(self, file: FileRead) -> None:
        # with the canvas in front, an edit like any other: Run runs it
        choose_another(self._window, file.name, file.several,
                       run=not self._window._on_canvas_tab)

    def select(self, names: Iterable[str]) -> None:
        names = set(names)
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            item.setSelected(item.data(FILE, Qt.UserRole).name in names)
            if item.isSelected():
                self.tree.scrollToItem(item)

    def _say_start(self, folder: str) -> None:
        """Where names without a folder start from, "" if there are none."""
        graph = self._window.graph
        away = bool(folder) and (places._key(folder)
                                 != places._key(graph.place.folder))
        held = places.in_own_code(graph) if away else ""
        self._start.setText(
            (f"Names without a folder start from {folder}." if folder else "")
            + (f" They can't start beside this flow: {held}." if held else ""))
        self._start.setVisible(bool(folder))
        self._beside.setVisible(away and not held)

    def _show_found(self, found: "tuple[dict, str]") -> None:
        """What the disk said of the files, now."""
        files, start = found
        self._say_start(start)
        bold = QFont(self.tree.font())
        bold.setBold(True)
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            file = item.data(FILE, Qt.UserRole)
            path, saved = files.get((file.name, file.path), ("", 0.0))
            if path:
                item.setText(FOLDER, os.path.dirname(path))
                item.setToolTip(FOLDER, os.path.dirname(path))
                item.setToolTip(FILE, path)
            if saved < 0:
                item.setText(SAVED, GONE)
                item.setFont(SAVED, bold)
            elif saved:
                item.setText(SAVED, _moment(saved))


def _look(files: list[tuple[str, str, Optional[Mapping]]], place,
          by_name: bool) -> tuple[dict[tuple[str, str], tuple[str, float]], str]:
    """`({(name, path): (where it is, when it was saved)}, the folder that
    names without one start from)`. Where a flow was moved, its files can be
    somewhere else than they were."""
    memo = sources.Look(place)
    found = {}
    for name, path, made in files:
        if "${" in name:
            continue                # only a run knows what that comes to
        here = (sources.where_now(made, memo) if made else
                places.here(name, place, memo).path)
        here = os.path.abspath(os.path.expanduser(here))
        found[name, path] = here, saved(here)
    return found, place.base if place is not None and by_name else ""


def _moment(stamp: Optional[float]) -> str:
    if not stamp:
        return ""
    when = datetime.fromtimestamp(stamp)
    return f"{when.day} {when:%B %Y} at {when:%H:%M}"
