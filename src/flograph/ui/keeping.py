"""What a reader changes on the pages of a flow that opens as an app, and what
of it is kept in the file. Also what the window knows of its file, to tell
whether somebody else saved it meanwhile.
"""
from __future__ import annotations

import os
import re
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional

from PySide6.QtCore import (
    QEvent, QEventLoop, QObject, QStandardPaths, Qt, QTimer, Signal)
from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

from flograph import allowed, places
from flograph.core import NodeStatus, container
from flograph.core.container import NotThere, ReadOnly, Stamp
from flograph.core.input_panel import parse_fields
from flograph.core.managed_folder import FILES_PARAM, METADATA_PARAM
from flograph.core.page_needs import shown
from flograph.engine import aside as set_aside
from flograph.engine import meanwhile, take_over
from flograph.engine.cache_persistence import defaults_of
from flograph.engine.check import far_away

from . import control_binding, keep_question
from .app_refresh import _at as _day_and_time
from .app_refresh import _is_today
from .aside import Aside
from .commands import (
    START, ChooseFileCommand, SetPageMaximizedTileCommand,
    SetPagePreviewModeCommand, SetPagePreviewViewCommand, SetParamCommand,
    SetParamsCommand)
from .files_read import short_folder
from .spreadsheet import binding

if TYPE_CHECKING:
    from PySide6.QtGui import QUndoCommand

    from flograph.core import Graph
    from flograph.engine.cache import OutputCache
    from flograph.engine.cache_persistence import ProjectSavePlan


#: What a page's change is. Nothing but these two can be changed there.
PICK, ENTRY = "pick", "entry"

#: Cards that show what is there: every setting of theirs is about what is
#: looked at.
_SHOWS = frozenset(("slicer", "table_viewer", "webview", "figure", "image",
                    "pdf", "wiki"))
#: The settings of the others that a page can change, all of them put in.
_PUT_IN = {"control": ("value", "draft"), "form": ("value",),
           "grid": ("data", "draft"), "managed_reader": ("filename",),
           "managed_folder": (FILES_PARAM, METADATA_PARAM)}


def kind_of(graph, command: "QUndoCommand") -> str:
    """PICK for what a reader chose to look at, ENTRY for what was put in and
    is kept, "" for what isn't theirs to change."""
    if isinstance(command, (SetPageMaximizedTileCommand,
                            SetPagePreviewModeCommand,
                            SetPagePreviewViewCommand)):
        return PICK
    if isinstance(command, ChooseFileCommand):
        return ENTRY
    if not isinstance(command, (SetParamCommand, SetParamsCommand)):
        return ""
    kinds = {_kind_of_setting(graph.nodes[step], name)
             for step, name in command.was()}
    return kinds.pop() if len(kinds) == 1 else ""


def _kind_of_setting(node, name: str) -> str:
    param, card = node.spec.param(name), node.spec.card
    if param is not None and param.type in ("file_open", "folder_open"):
        return ENTRY
    if card in _SHOWS:
        return PICK
    if name not in _PUT_IN.get(card, ()):
        return ""
    return PICK if card == "control" and _only_filters(node) else ENTRY


def _only_filters(node) -> bool:
    """Whether this is an Input Panel that picks rows and nothing else: every
    field goes by a column of its input."""
    if node.spec.control != "panel":
        return False
    fields, _problems = parse_fields(node.params.get("fields"))
    return bool(fields) and all(field["column"] for field in fields)


class PageStack(QObject):
    """The undo stack the pages push on. It has what they use of a
    QUndoStack, and hands it all to the flow's own.

    In the app view it tells picks from entries. An entry goes to the flow's
    stack, which the title, Save and the recovery copy go by. A pick goes to a
    stack of its own and is forgotten with it, so that nobody is asked to save
    what somebody only looked at. Ctrl+Z takes back whichever came last.
    """

    canUndoChanged = Signal(bool)
    canRedoChanged = Signal(bool)
    indexChanged = Signal(int)

    def __init__(self, window, stack: QUndoStack) -> None:
        super().__init__(window)
        self._window, self._stack = window, stack
        self._picks = QUndoStack(self)
        #: the app view is on
        self.reading = False
        #: {step: {setting: its value with nothing picked}}, for the Aside,
        #: which looks at it whenever a result comes in
        self.picked: dict[str, dict[str, Any]] = {}
        #: {(step or page, setting): what it was before anything was picked}
        self._before: dict[tuple[str, str], Any] = {}
        #: {(step, setting): what the file has}, of all that was put in
        self.entered: dict[tuple[str, str], Any] = {}
        #: something else in the flow isn't saved: it was changed in the
        #: editing window, or brought back after flograph had closed
        self.others = False
        self._left_at = 0           # where the flow's stack was then
        self._aside: "Optional[set_aside.Aside]" = None
        #: what had not been read from the file yet as the app view ended
        self._arriving: set[str] = set()
        self._taken: Optional[SetParamsCommand] = None
        self._mine = False          # the flow's stack moves because of this
        self._forget_steps()
        # what they are given, and not the stack: it says this once more as
        # the window goes, when it can't be asked any longer
        stack.indexChanged.connect(self._moved_by_others)
        stack.canUndoChanged.connect(self._can_undo)
        stack.canRedoChanged.connect(self._can_redo)

    def _forget_steps(self) -> None:
        #: which stack each step went on, or both for one with a pick and an
        #: entry in it. Of those done, the first `_floor` are in the file.
        self._done: list[tuple[QUndoStack, ...]] = []
        self._undone: list[tuple[QUndoStack, ...]] = []
        self._floor = 0
        self._depth, self._macro = 0, ""
        self._open: list[QUndoStack] = []
        self._picks.clear()
        self._before.clear()
        self.picked.clear()

    # ------------------------------------------------- as on a QUndoStack

    def push(self, command: "QUndoCommand") -> None:
        if not self.reading:
            self._stack.push(command)
            return
        kind = kind_of(self._window.graph, command)
        if not kind:
            self._window.show_status("This page is locked.", 4000)
            return
        for setting, value in command.was().items():
            (self._before if kind == PICK else self.entered).setdefault(
                setting, value)
        self._set_aside()
        with self._moving():
            self._put_on(self._picks if kind == PICK else self._stack, command)

    def _put_on(self, stack: QUndoStack, command: "QUndoCommand") -> None:
        if self._depth:
            if stack not in self._open:
                stack.beginMacro(self._macro)
                self._open.append(stack)
            stack.push(command)
            return
        if not self.canUndo() or self._done[-1] != (stack,):
            # it may not join a step that something else came after
            alone = getattr(stack.command(stack.index() - 1)
                            if stack.index() else None, "stand_alone", None)
            if alone is not None:
                alone()
        at = stack.index()
        stack.push(command)
        if stack.index() > at:
            self._done.append((stack,))
        elif stack.index() < at:        # together the two change nothing
            self._done.pop()
        self._undone.clear()

    def beginMacro(self, text: str) -> None:
        if not self.reading:
            self._stack.beginMacro(text)
            return
        self._depth += 1
        if self._depth == 1:
            self._macro = text

    def endMacro(self) -> None:
        if not self.reading:
            self._stack.endMacro()
            return
        self._depth -= 1
        if self._depth or not self._open:
            return
        done, self._open = tuple(self._open), []
        with self._moving():
            for stack in done:
                stack.endMacro()
            self._done.append(done)
            self._undone.clear()

    def undo(self) -> None:
        if not self.reading:
            self._stack.undo()
        elif self.canUndo():
            self._go(self._done, self._undone, QUndoStack.undo)

    def redo(self) -> None:
        if not self.reading:
            self._stack.redo()
        elif self.canRedo():
            self._go(self._undone, self._done, QUndoStack.redo)

    def _go(self, here: list, there: list, move: Callable) -> None:
        with self._moving():
            there.append(here.pop())
            for stack in there[-1]:
                move(stack)

    def canUndo(self) -> bool:
        return (not self._depth and len(self._done) > self._floor
                if self.reading else self._stack.canUndo())

    def canRedo(self) -> bool:
        return (not self._depth and bool(self._undone)
                if self.reading else self._stack.canRedo())

    @contextmanager
    def _moving(self):
        self._mine = True
        try:
            yield
        finally:
            self._mine = False
            if not self._depth:
                self._note_picks()
                self.follow()
                self.indexChanged.emit(self._stack.index())
                self._tell()

    def _tell(self) -> None:
        self.canUndoChanged.emit(self.canUndo())
        self.canRedoChanged.emit(self.canRedo())

    def _can_undo(self, can: bool) -> None:
        if not self.reading:
            self.canUndoChanged.emit(can)

    def _can_redo(self, can: bool) -> None:
        if not self.reading:
            self.canRedoChanged.emit(can)

    def _moved_by_others(self, index: int) -> None:
        if self._mine:
            return
        self.indexChanged.emit(index)
        if self.reading:
            # Nobody here knows where that comes among the steps above.
            self.others = True
            self._done, self._undone, self._floor = [], [], 0
            self._tell()

    # ---------------------------------------------------- on, and off

    def begin_reading(self) -> None:
        """The app view is on: picks are told from entries from here on."""
        self.reading = True
        if self._stack.isClean():
            self.others = False
        elif self._stack.index() != self._left_at:
            self.others = True
        self._tell()

    def end_reading(self) -> None:
        """It is off, and the picks are forgotten."""
        if not self.reading:
            return
        self.reading = False
        self._picks.setIndex(0)
        self._forget_steps()
        self._left_at = self._stack.index()
        self._let_go()
        self._tell()

    def forget(self) -> None:
        """The flow itself is going. Nothing in it is changed any more."""
        self.reading = False
        self._forget_steps()
        self.entered.clear()
        self.others, self._left_at = False, 0
        self._arriving.clear()
        self._end_aside()

    # -------------------------------------------------- picks and entries

    def _note_picks(self) -> None:
        self.picked.clear()
        for step, name in self._changed(self._before):
            self.picked.setdefault(step, {})[name] = self._before[step, name]

    def _changed(self, before: dict) -> list[tuple[str, str]]:
        now = self._now(before)
        return [each for each, value in before.items()
                if each in now and not _is_same(now[each], value)]

    def _now(self, settings: Iterable[tuple[str, str]]) -> dict:
        """What each of these is, without the steps that are gone."""
        graph = self._window.graph
        return {(step, name): places.start_to_note(graph)
                if (step, name) == START else
                graph.nodes[step].params.get(name) for step, name in settings
                if step in graph.nodes or (step, name) == START}

    def entries(self) -> list[tuple[str, str]]:
        """The settings that are not as the file has them."""
        return self._changed(self.entered)

    def flow(self) -> "Graph":
        """The flow with nothing picked. A copy of it, if something is."""
        if not self._before:
            return self._window.graph
        flow = set_aside._copy_of(self._window.graph)
        for step, settings in self.picked.items():
            for name, value in settings.items():
                flow.set_param(step, name, value)
        self._put_looks_back(flow)
        return flow

    def at_home(self) -> "set_aside.AtHome":
        """That, and the results that belong to it, for a save."""
        if self._aside is None:
            return set_aside.AtHome(self._window.graph,
                                    self._window.engine.cache, [], [])
        home = self._aside.at_home()
        self._put_looks_back(home.graph)
        return home

    def _put_looks_back(self, flow: "Graph") -> None:
        """How its pages were looked at: a tile over all of one, say."""
        for (of, name), value in self._before.items():
            if of in flow.pages:
                setattr(flow.pages[of], name, value)

    def take_back(self) -> list[str]:
        """Undo the picks, until `put_back`. The steps to work out again."""
        if self.picked:
            self._taken = SetParamsCommand(self._window.graph, {
                (step, name): value for step, settings in self.picked.items()
                for name, value in settings.items()}, "")
            self._taken.redo()
            self._note_picks()
        return self._aside.put_back() if self._aside is not None else []

    def put_back(self) -> None:
        """Do again what `take_back` undid."""
        taken, self._taken = self._taken, None
        if taken is not None:
            taken.undo()
            self._note_picks()
        self.follow()

    # ---------------------------------------------------------- the results

    def _set_aside(self) -> None:
        """From the first change on: by then the results in the file are
        there, and whoever only reads has nothing to pay for."""
        if self._aside is None:
            engine = self._window.engine
            self._aside = set_aside.Aside(engine, self.picked)
            engine.run_finished.connect(self._let_go)
            engine.cache.became_resident.connect(self._arrived)

    def follow(self) -> None:
        """Each step has the result it had for the settings as they are now.
        What has none is run."""
        if self._aside is not None:
            window = self._window
            window.engine.request_run(
                window.app_view.running_only(self._aside.put_back()))

    def renew(self) -> None:
        """All results have been thrown away, and those set aside go too."""
        if self._aside is not None:
            self._aside.end()
            self._aside = set_aside.Aside(self._window.engine, self.picked)

    def _let_go(self, _ok: bool = True) -> None:
        """After the app view: what was set aside goes, once each step has the
        one it can use. A run that is going has to end first. Then runs what
        would have run on the page: a pick may have hidden that an entry was
        never worked out without it."""
        window = self._window
        if self._aside is None or self.reading or window.engine.running:
            return
        behind = self._aside.put_back()
        self._aside.show_last(behind)
        self._arriving = self._aside.arriving()
        self._end_aside()
        window.engine.request_run(
            window.app_view.fresh.running_only(behind))

    def _arrived(self, step: str) -> None:
        self._arriving.discard(step)

    def is_to_run(self, step: str) -> bool:
        """Whether a step whose result is no longer in the file runs without
        anybody asking: nobody has changed anything about it, and a page has
        no Run to press. In the editing window that is so for what a pick had
        set aside."""
        return self.reading or step in self._arriving

    def _end_aside(self) -> None:
        if self._aside is not None:
            self._window.engine.run_finished.disconnect(self._let_go)
            self._aside.end()
            self._aside = None

    # ---------------------------------------------------------------- a save

    def mark(self) -> tuple:
        """What a save that begins now writes, for `saved`."""
        return (len(self._done), self._stack.index(),
                self._now(self.entered))

    def saved(self, mark: tuple) -> None:
        """It is in the file. Undo goes back no further than to there."""
        done, self._left_at, values = mark
        self._floor = min(done, len(self._done))
        self.entered.update(values)
        self.others = False
        self._tell()


def _is_same(value: Any, before: Any) -> bool:
    """A setting that was never set and an empty one are the same."""
    return value == before or value in (None, "") and before in (None, "")


class Keeping(QObject):
    """What there is to keep in the window's file, and the question about it.

    The file may be somebody else's to save as well, on a shared drive, or a
    second window's. `engine.meanwhile` finds out on the save's thread. Their
    results are taken over, into the file and then into the window, and
    nobody is asked. Settings are never merged: where theirs are different
    the file has one of the two as a whole, and here is the question which.
    """

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        #: the state of the window's file as it was opened, or saved here.
        #: None if it has none, or nobody looked
        self.stamp: "Optional[Stamp]" = None
        #: what the save that is begun next is to take over, and how often it
        #: may start over because of that
        self._theirs: "Optional[meanwhile.TheirResults]" = None
        self._tries = meanwhile.TRIES
        #: the flow as it is in the file by now, with results that the window
        #: gets as soon as no run is going
        self._ahead: "Optional[take_over.InFile]" = None
        #: what the window got the last time, and when that was saved
        self._found = take_over.Found()
        self._when = ""
        self._path: "Optional[str]" = None      # the file `stamp` is of
        self._put_there = False     # by this window, and not only opened there
        self._elsewhere = ""        # why Save As was asked for, see _TITLES
        self._newer = ""            # the line that offers the newer file
        self._looking = Aside(_saved_since, self._say_newer, self)
        #: {step: when a Refresh brought it a result that no save has written}
        self._new: dict[str, float] = {}
        #: what the save that was begun last writes: `PageStack.mark`, `_new`,
        #: and the flow with what was taken over, if anything was
        self._writing: tuple = (0, 0, {}), {}, None
        self._at_once = False       # nobody wants to wait for this save
        #: steps that are out of date since results were taken over: for the
        #: next save to work out, if a page shows them
        self._below: list[str] = []
        #: what the last save would have had to work out. If somebody didn't
        #: want to wait for it, the next one does it
        self._owed: list[str] = []
        #: ProjectSavePlan.defaults of the flow as it was opened. Some of its
        #: steps may be deleted by now
        self._defaults: dict[str, dict] = {}
        window.installEventFilter(self)
        window.engine.run_finished.connect(self._run_is_over)
        window.engine.nothing_to_run.connect(self._run_is_over)

    # ------------------------------------------------------------- the file

    def opened(self, stamp: "Optional[Stamp]") -> None:
        """Another flow is in the window, None for one without a file."""
        graph = self._window.graph
        if stamp is not None and stamp.flow is not None:
            # what it was given here, if it says nothing of it
            given = {"date_order": graph.date_order,
                     "starts_from": places.start_to_note(graph)}
            stamp = replace(stamp, flow={
                **{name: value for name, value in given.items()
                   if value is not None}, **stamp.flow})
        self._know(stamp)
        self._put_there = False
        self._new, self._owed, self._below, self._ahead = {}, [], [], None
        self._defaults = defaults_of(graph)

    def now_at(self, path: str) -> None:
        """Save As has led to `path`. Nobody has had that file open here,
        unless it is the one the flow came from."""
        if self._elsewhere or not _is_one_file(path, self._path):
            self.stamp = None
            self._window.page_notice.unsay(self._newer)
        self._path, self._put_there = path, True

    def saved(self, stamp: "Optional[Stamp]") -> None:
        """The flow is in its file, and this is what the file is now."""
        self._know(stamp)
        self._put_there = True
        self._window.page_notice.unsay(self._newer)     # it was replaced

    def _know(self, stamp: "Optional[Stamp]") -> None:
        self.stamp, self._path = stamp, self._window._project_path

    def expected(self, path: str) -> "Optional[Stamp]":
        """The state `path` should be in when it is saved over, None for a
        file that this window has not had to do with."""
        return self.stamp if path == self._path else None

    def may_replace(self, path: str) -> dict:
        """What `meanwhile.save` is to know of the file that this save writes
        over. It has the results that were in there, and no others, so it is
        for the file as it was then."""
        theirs, expected = self._theirs, self.expected(path)
        if theirs is not None and theirs.stamp is not None:
            expected = theirs.stamp
        return {"expected": expected, "taken_over": theirs is not None}

    @staticmethod
    def is_far(path: str) -> bool:
        """Whether a small save is to be left to a thread as well: a drive on
        the network can take a minute to say that it isn't there."""
        return far_away(path)

    # ------------------------------------------- a save that needs an answer

    def go_on(self, problem: "Optional[Exception]") -> "Optional[bool]":
        """A save has left the file as it was. Whether the flow is in a file
        now or on its way into one, after asking what there is to ask. None
        if nothing can be done about it here: a full disk, a file in use."""
        for kind, answer in ((meanwhile.AlreadyThere, self._nothing_to_write),
                             (meanwhile.OtherSettings, self._ask_which),
                             (meanwhile.TheirResults, self._take_over),
                             (NotThere, self._ask_where),
                             (ReadOnly, self._not_here)):
            if isinstance(problem, kind):
                return answer(problem)
        return None

    def _again(self, theirs: "Optional[meanwhile.TheirResults]" = None
               ) -> bool:
        """The save once more, to the same file, and with those results."""
        self._theirs = theirs
        if theirs is not None:
            self._when = self._saved_when(theirs.stamp)
        try:
            return self._window._save(carry_from=self._window._project_path)
        finally:
            self._theirs = None

    def _take_over(self, problem: "meanwhile.TheirResults") -> bool:
        if not self._tries:     # they never stop saving
            raise meanwhile.in_use(self._window._project_path)
        self._tries -= 1
        return self._again(problem)

    def _nothing_to_write(self, problem: "meanwhile.AlreadyThere") -> bool:
        window, before = self._window, self.stamp
        window._save_failed = False
        window._mark_saved(problem.stamp)
        window.show_status(f"Saved already{_at(problem.stamp, before)}, with "
                           f"figures as new as yours.", 8000)
        self.after_save()
        return True

    def _ask_which(self, problem: "meanwhile.OtherSettings") -> bool:
        name = Path(self._window._project_path).name
        answer = choose(
            self._window, "Saved Meanwhile",
            self._when_saved(problem.stamp),
            f"{self._what_differs(problem.differs)}\n\nSave yours as a copy "
            f"to keep both. Replace Theirs puts yours into {name}, and what "
            f"they changed is gone.",
            "Save Mine as a Copy…", "Replace Theirs with Mine")
        if answer == 0:
            return self._save_as("copy")
        if answer == 1:
            # for the file as it was when it was asked about, and no other
            return self._again(problem)
        return False

    def _ask_where(self, problem: NotThere) -> bool:
        path = Path(self._window._project_path)
        # a box cuts off a long one, which has no place to break
        folder = self._window.fontMetrics().elidedText(
            str(path.parent), Qt.ElideMiddle, 420)
        lost = (f"{path.name} isn't in {folder} any more." if problem.folder
                else f"{folder} can't be reached now.")
        answer = choose(self._window, "Not Saved",
                        f"{lost} Nothing is lost yet.",
                        "The flow is still open here, with your changes.",
                        "Save a Copy on This PC…", "Try Again")
        if answer == 0:
            return self._save_as("gone")
        return answer == 1 and self._again()

    def _not_here(self, problem: ReadOnly) -> bool:
        return self._save_as("read only")

    def _save_as(self, why: str) -> bool:
        self._elsewhere = why
        try:
            return self._window._save_as()
        finally:
            self._elsewhere = ""

    # --------------------------------------------- where Save As is to lead

    def cannot_stay(self, path: str) -> bool:
        """Whether a save has to go somewhere else than to `path`: out of a
        zip or a mail, a file is gone when the other program tidies up. Not
        where the user has put it there with Save As."""
        return (path == self._path and self.stamp is not None
                and not self._put_there
                and allowed.is_on(True)     # whatever is chosen in Settings
                and places.kind_of_folder(os.path.dirname(path)) in _PASSING)

    def _why_elsewhere(self, path: "Optional[str]") -> str:
        return self._elsewhere or (
            "passing" if path and self.cannot_stay(path) else "")

    def folder_for(self, path: "Optional[str]") -> str:
        """The folder Save As is to offer for the flow at `path`, "" for the
        one it is in."""
        if self._why_elsewhere(path) in ("", "copy"):
            return ""
        return QStandardPaths.writableLocation(
            QStandardPaths.DocumentsLocation) or str(Path.home())

    def title_for(self, path: "Optional[str]") -> str:
        """Why Save has led to Save As, over its window. "" if it was asked
        for."""
        return _TITLES[self._why_elsewhere(path)]

    def name_for(self, suggested: str) -> str:
        """The name to offer there: with the date, for one of two versions."""
        if self._elsewhere != "copy":
            return suggested
        path = Path(suggested)
        stem = _DATED.sub("", path.stem)
        return str(path.with_name(
            f"{stem} {datetime.now():%Y-%m-%d %H.%M}{path.suffix}"))

    # ---------------------------------------- results that were in the file

    def _show_theirs(self) -> bool:
        """What was taken over is in the file: let the window have it as well.
        A run reads what is in the window, so not before that is over."""
        engine, there = self._window.engine, self._ahead
        if there is None or engine.active or engine.pending_request:
            return False
        self._ahead = None
        with self._nothing_picked():
            self._found = take_over.hang(engine, there)
        engine.warm_entries(self._window._display_warm_ids(
            list(self._found.taken)))
        self._below = self._found.out_of_date()
        return True

    def _run_is_over(self, *_) -> None:
        if self._show_theirs():
            self._say_taken()

    def _say_taken(self) -> None:
        """What the window has now that it didn't have, and what it lacks."""
        window, found, said = self._window, self._found, []
        nodes, reading = window.graph.nodes, window.page_stack.reading
        named = {step for page in window.app_view.pages()
                 for step in shown(window.graph, page)} if reading else nodes
        lost = [n for n in found.lost if n in named
                and window.engine.cache.get(n) is None]
        late = [n for n in found.out_of_date() if n in named
                and nodes[n].dirty and not self._to_come([n])]
        if found.news:
            said.append(f"Newer figures that were {self._when} are in this "
                        f"window now.")
        if lost:
            one = len(lost) == 1
            said.append(f"The last {'result' if one else 'results'} of "
                        f"{self._names(lost)} {'was' if one else 'were'} only "
                        f"in the old file.")
        if late:
            one = len(late) == 1
            until = ("the next Refresh" if reading else
                     f"{'it is' if one else 'they are'} run again")
            said.append(f"{self._names(late)} {'is' if one else 'are'} out of "
                        f"date until {until}.")
        if said:
            window.page_notice.say_once(f"taken {time.time()}", " ".join(said))

    def _wait(self, text: str, skip: str, going: Callable[[], bool]) -> bool:
        """Hold the window until that is over. False if whoever sits there
        would not wait and pressed `skip`."""
        if not going():
            return True
        dialog = QProgressDialog(text, skip, 0, 0, self._window)
        dialog.setWindowTitle("Before Saving")
        dialog.setWindowModality(Qt.ApplicationModal)
        dialog.setMinimumDuration(0)
        dialog.show()
        try:
            while going() and not dialog.wasCanceled():
                QApplication.processEvents(QEventLoop.WaitForMoreEvents, 100)
            return not dialog.wasCanceled()
        finally:
            dialog.close()
            dialog.deleteLater()

    @contextmanager
    def _nothing_picked(self):
        """The flow without the picks for as long as this lasts. The pages
        are not drawn meanwhile: to whoever looks at them they don't change."""
        stack, pages = self._window.page_stack, self._window._canvas_stack
        pages.setUpdatesEnabled(not stack.picked)
        try:
            yield stack.take_back()
        finally:
            stack.put_back()
            pages.setUpdatesEnabled(True)

    # ------------------------------------------------- the file was saved again

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (event.type() == QEvent.WindowActivate
                and watched is self._window):
            self.look()
        return False

    def look(self) -> None:
        """See, on a thread, whether somebody has saved the file since. A quiet
        line says so. For whoever comes back to the window, and for Refresh."""
        if (self.stamp is not None and not self._looking.looking
                and self._window._cache_save_signals is None):
            self._looking.ask(self._path, self.stamp)

    def _say_newer(self, answer: "tuple[Stamp, Stamp]") -> None:
        before, now = answer
        if before is not self.stamp or (
                self._window._cache_save_signals is not None):
            return                      # this window has saved it meanwhile
        if now.is_same(before):
            # only its time is another
            self.stamp = replace(now, flow=before.flow)
            return
        if now.content:                 # and else it is still on its way here
            self._offer_newer(
                now, f"This file was saved again{_at(now, before)}.")

    def _offer_newer(self, now: Stamp, text: str) -> None:
        news, key = self._window.page_notice, f"saved again {now.content}"
        if key != self._newer:
            news.unsay(self._newer)         # there is one after that by now
            self._newer = key
        news.say_once(key, text, ("Open the Newer One", self._open_newer))

    def _open_newer(self) -> None:
        """Not at once: the line with the button goes with the flow."""
        path = self._path
        QTimer.singleShot(0, self, lambda: self._window.open_path(path))

    # ------------------------------------------------------------- in words

    def _when_saved(self, now: Stamp) -> str:
        at = _at(now, self.stamp)
        return (f"This file was saved{f'{at},' if at else ' again'} after you "
                f"{'last saved' if self._put_there else 'opened'} it.")

    def _saved_when(self, now: "Optional[Stamp]") -> str:
        return f"saved{_at(now, self.stamp) or ' meanwhile'}"

    def _what_differs(self, found: "Optional[meanwhile.Differences]") -> str:
        if found is None:
            return ("What is in it now can't be read, so it can't be compared "
                    "with yours. It may only have arrived in part.")
        said = []
        if found.starts:
            own = str(Path(self._window._project_path).parent)
            folders = [folder or own for folder in found.starts]
            short = [short_folder(folder) for folder in folders]
            theirs, mine = folders if short[0] == short[1] else short
            said.append(f"Names without a folder start from {theirs} in it, "
                        f"and from {mine} in yours.")
        changed = [self._name(n) for n in found.steps]
        changed += [f"the page {title}" for title in found.pages]
        if changed:
            said.append(f"In it {_listed(changed)} "
                        f"{'is' if len(changed) == 1 else 'are'} different "
                        f"from yours.")
        if found.only_there:
            said.append(f"It has {_listed(map(self._kind, found.only_there))},"
                        f" which yours hasn't.")
        if found.only_here:
            said.append(f"It doesn't have {self._names(found.only_here)}.")
        if found.dates:
            said.append("It reads a date like 03/04/2026 the other way round.")
        return " ".join(said) or (
            "In it the steps are placed or wired differently from yours, or "
            "something about the flow as a whole is different.")

    def _kind(self, name: str) -> str:
        """What a step of theirs is called: by its own name, or its type's."""
        spec = self._window.registry.maybe_get(name)
        return spec.label if spec is not None else name

    def _name(self, node_id: str) -> str:
        node = self._window.graph.nodes.get(node_id)
        return node.label if node is not None else node_id

    def _names(self, node_ids: Iterable[str]) -> str:
        return _listed(map(self._name, node_ids))

    # ------------------------------------------------------ what a reader did

    def refreshed(self, node_ids: Iterable[str]) -> None:
        """A Refresh brought these steps newer results."""
        self._new.update(dict.fromkeys(node_ids, time.time()))

    def to_keep(self) -> list[str]:
        """The steps with something the file doesn't have: an entry, a name
        that starts from another folder, or a newer result."""
        graph, changed = self._window.graph, self._window.page_stack.entries()
        return list(dict.fromkeys([
            *(step for step, _name in changed if step),
            *(places.by_name(graph) if START in changed else ()),
            *(step for step in self._new if step in graph.nodes)]))

    def _entries(self) -> "list[keep_question.Entry]":
        """What was put in, in words."""
        graph, stack = self._window.graph, self._window.page_stack
        changed = [each for each in stack.entries() if each != START]
        said = keep_question.entries(graph, stack.entered, changed)
        if START in stack.entries():
            was, named = stack.entered[START], places.by_name(graph)
            said.append(keep_question.Entry(
                "Names without a folder: beside this flow"
                + (f" (was {short_folder(was)})" if was else ""),
                # what was given such a name with it goes back with it
                (START, *(each for each in changed if each[0] in named))))
        return said

    def _typed(self) -> dict:
        """What is typed on the pages and not submitted: {step: its form, or
        None for one that holds it in a setting}."""
        window = self._window
        nodes = window.graph.nodes
        return {**{step: None for step, name in window.page_stack.entries()
                   if name == "draft" and nodes[step].params.get("draft")},
                **window.forms_not_submitted()}

    def _submit(self, typed: dict) -> dict[str, str]:
        """As their own buttons do. {step: why not} of those that can't be."""
        graph, stack, left = self._window.graph, self._window.page_stack, {}
        for step, form in typed.items():
            if form is not None:
                form._submit()
                if form.unsubmitted():
                    left[step] = form._problem.text()
            elif graph.nodes[step].spec.card == "grid":
                binding.submit(graph, stack, step)
            else:
                control_binding.apply(graph, stack, step)
        return left

    def _say_not_submitted(self, left: dict[str, str]) -> None:
        news, key = self._window.page_notice, "not submitted"
        news.unsay(key)
        news.say_once(key, f"What you typed in {self._names(left)} is not "
                           f"submitted, and so not in the file. "
                           f"{next(iter(left.values()))}")

    def ask(self) -> bool:
        """Before the flow goes: whether to keep what a reader did, once and
        about all of it. True to go on."""
        window, stack = self._window, self._window.page_stack
        fresh, path = window.app_view.fresh, window._project_path
        typed = self._typed()
        if not (self.to_keep() or typed or stack.others or fresh.running):
            return True
        answer = keep_question.ask(window, keep_question.Offer(
            Path(path).name if path else "", self._news,
            {step: self._name(step) for step in typed}, self._entries(),
            stack.others, bool(path) and self.is_far(path)), fresh.changed)
        return answer is not None and (not answer.save or self._keep(answer))

    def _news(self) -> str:
        """What the question says of the figures."""
        view = self._window.app_view
        if view.fresh.running:
            return (f"{view.fresh.what} is still going ({view.fresh.percent} "
                    f"%). Save waits until it is done.")
        if not self._new:
            return ""
        pages = view.pages()
        behind = [page.title for page in pages if view.fresh.behind(page.id)]
        return (f"Figures refreshed {_clock(max(self._new.values()))}" + (
            "" if not behind else ", but not all of them"
            if len(behind) == len(pages) else
            f", except on {_listed(behind)}") + ".")

    def _keep(self, answer: "keep_question.Answer") -> bool:
        """Save, with what isn't to be kept as the file has it. False if the
        flow is not in its file after all: then what was left out is back."""
        window, stack = self._window, self._window.page_stack
        typed = self._typed()
        if left := self._submit({step: typed[step] for step in answer.submit
                                 if step in typed}):
            self._say_not_submitted(left)
            return False
        # not what is typed in a form: that is in no setting yet
        back = {each: stack.entered[each] for each in answer.back
                if each in stack.entered}
        if START in back:
            stack.push(ChooseFileCommand(window.graph, {
                each: value for each, value in back.items() if each != START
                }, "leave out", beside=True, start=back[START]))
        elif back:
            stack.push(SetParamsCommand(window.graph, back, "leave out"))
        at = window.undo_stack.index()
        fresh = window.app_view.fresh
        self._at_once = not self._wait(
            f"Waiting for {fresh.what} to finish.", "Save Without Waiting",
            lambda: fresh.running)
        if self._at_once:
            fresh.stop()
        try:
            if window._save() and window._wait_for_cache_save():
                return True
        finally:
            self._at_once = False
        if back and window.undo_stack.index() == at:
            stack.undo()
        return False

    def save(self) -> bool:
        """The Save command, in both views. On a page it does what the
        question does with every tick on."""
        window = self._window
        if not window.page_stack.reading:
            return window._save()
        window._take_in_edits()
        left = self._submit(self._typed())
        saved = window._save()
        if left:
            self._say_not_submitted(left)
        return saved

    # The file has the flow with nothing picked, and the results that go with
    # that. So nothing on a page changes when it is saved, and whoever opens
    # the file next begins with the page as it is meant.

    def before_save(self) -> None:
        """Work out what a page would show out of date in the file: what an
        entry or a Stop left so, what a Refresh worked out for a pick, and
        what stands below a result that was taken over."""
        window, stack = self._window, self._window.page_stack
        engine = window.engine
        if window.app_view.fresh.running or self._theirs is not None or (
                self._ahead is not None):
            return
        home = stack.at_home()
        late = self._late(home.graph, [*home.behind, *home.missing])
        self._owed = [step for step in late if step not in self._below]
        if not late or self._at_once:
            return
        said = (f"Working out {self._names(late)} for the file.",
                _WITHOUT[len(late) == 1])
        if not self._wait(*said, lambda: self._to_come(late)):
            return
        if engine.active and not self._late(stack.at_home().graph, late):
            return              # the others it runs are nothing to wait for
        if not self._wait(*said, lambda: engine.active
                          or engine.pending_request):
            return
        with self._nothing_picked() as behind:
            ran: set[str] = set()
            while late := self._late(window.graph, behind):
                steps = self._with_those_between(late, self._own(behind))
                if ran.issuperset(steps):
                    break
                # and again with what that run finds to be gone from the file
                ran.update(steps)
                engine.run_targets(steps, asked=(), reactive=True)
                if not self._wait(*said, lambda: engine.active):
                    engine.cancel()
                    break
            # A result that is gone takes with it what went by the same copy.
            # The engine asks for all of them, and one may write a file.
            again = [step for step in engine.requested_nodes
                     if window.graph.nodes[step].dirty]
            engine.clear_request()
            engine.request_run(window.app_view.fresh.running_only(again))

    def _to_come(self, steps: Iterable[str]) -> bool:
        """Whether a run is on its way to any of these steps."""
        engine = self._window.engine
        so_far = engine.so_far()
        return engine.checking or any(map(engine.is_requested, steps)) or (
            so_far is not None and not so_far[1].isdisjoint(steps))

    def _late(self, flow: "Graph", behind: Iterable[str]) -> list[str]:
        """The steps on the pages that are out of date in `flow` and are to be
        worked out for the file. After a change or a Refresh of a reader's
        that is all it has reached. What was only taken over is no reason to
        read a source."""
        fresh, cache = self._window.app_view.fresh, self._window.engine.cache
        own = self._own(behind)
        steps = own.union(self._below) - self._stuck()
        if not steps:
            return []
        going = fresh._flow()
        return [step for step in self._to_run(flow, steps) if step in own
                or take_over.steps_to_run(going, cache, step)]

    def _own(self, behind: Iterable[str]) -> set[str]:
        """What a change or a Refresh of a reader's has reached."""
        window = self._window
        return _with_what_follows(window.graph, [
            *behind, *self._new, *self._owed
            ]) if window.page_stack.reading else set()

    def _with_those_between(self, late: list[str], own: set[str]) -> list[str]:
        """And what is out of date between them and the results they can be
        made from. A run goes by the last result of whatever it isn't told to
        run, so without those these would be made from the old one."""
        flow, cache = (self._window.app_view.fresh._flow(),
                       self._window.engine.cache)
        wanted = set(late).union(*(
            take_over.steps_to_run(flow, cache, step, own) for step in late))
        return [step for step in flow.graph.topo_order() if step in wanted]

    def _stuck(self) -> set[str]:
        """What can't be worked out: a step has failed, or one above it."""
        engine, graph = self._window.engine, self._window.graph
        return _with_what_follows(graph, [
            node.id for node in graph.nodes.values()
            if node.status is NodeStatus.ERROR and node.error is not None
            and not node.error.cancelled and not self._to_come([node.id])])

    def _to_run(self, flow: "Graph", steps: set[str]) -> list[str]:
        """Of these steps, those on the pages that are out of date in `flow`
        and can be run. Never one that writes a file or sends something."""
        window, graph = self._window, self._window.graph
        flags = window.engine.run_flags()
        return window.app_view.fresh.running_only(dict.fromkeys(
            step for page in window.app_view.pages()
            for step in shown(graph, page)
            if step in steps
            and flow.nodes[step].dirty and not flow.nodes[step].frozen
            and flags.active(step) and not flags.manual(step)))

    def to_write(self) -> "tuple[Graph, OutputCache]":
        """The flow and the results that a save which begins now writes."""
        stack, flags = self._window.page_stack, self._window.engine.run_flags()
        flow, theirs, ahead = stack.at_home(), self._theirs, self._ahead
        if ahead is not None:
            flow = ahead = take_over.merged(
                flow.graph, flow.cache, ahead, flags)
        self._below = []        # their turn is over
        if theirs is None:
            self._tries = meanwhile.TRIES
        else:
            gone = theirs.gone if ahead is None else theirs.gone | ahead.gone
            flow = ahead = take_over.merged(
                flow.graph, flow.cache,
                take_over.in_file(flow.graph, theirs.file, flags, gone),
                flags)
        self._writing = stack.mark(), dict(self._new), ahead
        return flow.graph, flow.cache

    def add_to(self, plan: "ProjectSavePlan") -> None:
        """What only the window knows: the settings of steps that are deleted."""
        plan.defaults = {**self._defaults, **plan.defaults}

    def after_save(self) -> None:
        """What was to be written is in the file."""
        window = self._window
        mark, new, self._ahead = self._writing
        window.page_stack.saved(mark)
        self._new = {step: when for step, when in self._new.items()
                     if new.get(step) != when}
        window.app_view.show_state()
        if self._show_theirs():
            if not (window._edited_since_snapshot or self._at_once) and (
                    self._late(window.page_stack.at_home().graph, ())):
                self._again()   # with that worked out from what is new
            self._say_taken()


#: What to press when it takes too long to work out one step, or several.
_WITHOUT = {True: "Save Without It", False: "Save Without Them"}


#: The kinds of folder (places.kind_of_folder) that are emptied by whoever
#: made them, with all that was saved there.
_PASSING = ("temp", "mail", "zip")

_TITLES = {
    "": "",
    "copy": "Save Your Version as a Copy",
    "gone": "Save a Copy on This PC",
    "read only": "This File Can Only Be Read. Save Yours Here",
    "passing": "This File Is in a Temporary Folder. Save It Where It Can Stay",
}

#: what `Keeping.name_for` puts at the end of a name
_DATED = re.compile(r" \d{4}-\d\d-\d\d \d\d\.\d\d$")


def choose(window, title: str, text: str, more: str, first: str,
           second: str) -> int:
    """A question with two answers and Cancel: 0 for the first, which Enter
    gives as well, 1 for the second, -1 for Cancel and Esc."""
    box = QMessageBox(QMessageBox.Question, title, text,
                      QMessageBox.NoButton, window)
    box.setInformativeText(more)
    answers = [box.addButton(first, QMessageBox.AcceptRole),
               box.addButton(second, QMessageBox.DestructiveRole)]
    box.addButton(QMessageBox.Cancel)
    box.setDefaultButton(answers[0])
    box.exec()
    clicked = box.clickedButton()
    box.deleteLater()
    return answers.index(clicked) if clicked in answers else -1


def _with_what_follows(graph: "Graph", steps: Iterable[str]) -> set[str]:
    """These steps, and all that is made from any of them."""
    found = {step for step in steps if step in graph.nodes}
    if found:
        for step in graph.topo_order():
            if not found.isdisjoint(graph.predecessors(step)):
                found.add(step)
    return found


def _clock(stamp: float) -> str:
    """"today at 14:10"."""
    now = time.time()
    return ("today " if _is_today(stamp, now) else "") + _day_and_time(
        stamp, now)


def _is_one_file(path: str, other: "Optional[str]") -> bool:
    """By the text alone: a dialog and Windows write slashes differently."""
    return other is not None and (
        os.path.normcase(os.path.abspath(path))
        == os.path.normcase(os.path.abspath(other)))


def _saved_since(path: str, before: Stamp) -> "Optional[tuple[Stamp, Stamp]]":
    """`before`, and the state the file is in now. None if that is the same,
    or can't be told just now: a save will ask."""
    try:
        info = os.stat(path)
        if (info.st_size, info.st_mtime_ns) == (before.size, before.mtime_ns):
            return None
        return before, container.stamp(path)
    except OSError:
        return None


def _at(now: "Optional[Stamp]", before: "Optional[Stamp]") -> str:
    """" at 14:32", or with the day in front. "" where the clocks of two PCs
    don't agree: before the version it came after, or still to come."""
    if now is None or now.mtime_ns > (time.time() + 60) * 1e9 or (
            before is not None and now.mtime_ns < before.mtime_ns):
        return ""
    then, today = datetime.fromtimestamp(now.mtime_ns / 1e9), datetime.now()
    day = ("" if then.date() == today.date() else
           f" on {then.day} {then:%B}" + (
               "" if then.year == today.year else f" {then.year}"))
    return f"{day} at {then:%H:%M}"


def _listed(names: Iterable[str]) -> str:
    """"Prices, Targets and 4 others"."""
    names = list(dict.fromkeys(names))
    if len(names) > 3:
        names[2:] = [f"{len(names) - 2} others"]
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
