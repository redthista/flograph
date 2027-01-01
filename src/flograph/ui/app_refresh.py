"""Refresh in the app view: bring what the pages show up to date, and say what
came of it.

A Refresh is an ordinary run of the steps the pages need (`engine.page_run`),
in parts: what is read from a file is read once the file is written. So is
what a button on a page runs, which has no words of its own.
Before it, those are marked out of date that nothing but asking them can tell
anything new of. It lasts until the engine has nothing more to do, so what is
picked meanwhile is part of it.

The words beside the button are about the pages: what is new on them and what
isn't. They are put together from what happened each time they are read, so
"at 14:10" becomes "on 5 January at 14:10" overnight, and a tile that a pick
has brought up to date since is no longer counted.
"""
from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from itertools import count
from threading import Thread
from typing import Callable, Iterable, Mapping, NamedTuple, Optional

from PySide6.QtCore import QLocale, QObject, QTime, QTimer, Signal

from flograph import sources
from flograph.core import app_facts
from flograph.core.page_nav import reader_pages
from flograph.core.page_needs import parts, shown_and_above
from flograph.engine import asking, data_read, page_run
from flograph.schedules import MONTHS

from .aside import Aside
from .canvas.node_item import card_kind
from .stopped import _run_flags

#: How often to see how far a Refresh is, and whether there is another day.
POLL_MS, DAY_MS = 50, 60_000

#: They show what is set on them, or a file. Not a result.
_NO_RESULT = ("button", "control", "form", "image", "pdf")


@dataclass
class _Came:
    """What a Refresh came to."""

    at: float
    #: "tile", or "figure" where there is a report among the pages
    what: str = "tile"
    stopped: bool = False
    #: it got as far as looking at everything
    looked: bool = True
    #: a step on the way to a page ran, and one that reads read something new
    ran: bool = False
    news: bool = False
    #: there was a file to look at, or a step to ask
    looked_at: bool = False
    #: (name, when it was saved) of the files the pages go by, "" for those
    #: that were found in a folder
    files: list[tuple[str, Optional[float]]] = field(default_factory=list)
    #: (name, whether it asks somebody, when it was last read)
    unasked: list[tuple[str, bool, Optional[float]]] = field(
        default_factory=list)
    #: {step: the files it had read}, those that weren't asked, and whether
    #: one has read something else since: what was said of that is over then
    reads: dict[str, list] = field(default_factory=dict)
    held: list[str] = field(default_factory=list)
    since: bool = False
    #: how many tiles there are, and what those show that are not up to date
    total: int = 0
    left: dict[tuple, Optional[float]] = field(default_factory=dict)


class Press(NamedTuple):
    """What an Action Button runs."""

    #: what it is called, for whoever waits for it
    name: str
    targets: list[str]
    #: those of them that somebody aims at (see `scheduler._aimed_at`), and
    #: those to run whether anything about them is new or not
    asked: list[str]
    again: list[str]


class PageRefresh(QObject):
    """What the Refresh button does, and what stands beside it. What the
    other buttons on the pages run goes the same way."""

    #: any of what follows is different now
    changed = Signal()

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        self._graph, self._engine = window.graph, window.engine
        #: a Refresh is going, or what a button runs, or it waits for a run
        #: or a save to end
        self.running = False
        #: the button, None in a Refresh, and those that were pressed since
        self.press: Optional[Press] = None
        self._presses: list[Press] = []
        self.percent = 0
        #: how the last one ended, and whether that is something to mind
        self.words = ""
        self.amber = False
        self._on = False
        self._behind: frozenset[str] = frozenset()
        self._came: Optional[_Came] = None
        #: steps that the last picks passed over
        self._passed: set[str] = set()
        #: `Plan.after`, from one question of a pick to the next
        self._after: Optional[dict[str, set[str]]] = None
        # what the flows do that Run Flow steps run, by their files
        self._children: dict[str, asking.Inside] = {}
        self._look_up = Aside(asking.look_into, self._children.update, self)
        self._turns = count()
        self._clear()
        self._poll = QTimer(self, interval=POLL_MS)
        self._poll.timeout.connect(self._go_on)
        self._soon = QTimer(self, singleShot=True, interval=0)
        self._soon.timeout.connect(self._take_stock)
        self._day = QTimer(self, interval=DAY_MS)
        self._day.timeout.connect(self._say)
        # these go on when the app view is left during a Refresh
        engine = self._engine
        engine.sources_checked.connect(self._on_looked)
        engine.node_started.connect(self._on_start)
        engine.node_succeeded.connect(self._on_new)
        engine.node_failed.connect(self._on_fail)
        for told in (engine.run_started, engine.nothing_to_run):
            told.connect(self._on_begun)
        for told in (engine.run_finished, engine.nothing_to_run):
            told.connect(self._on_over)

    def _clear(self) -> None:
        self._plan: Optional[page_run.Plan] = None
        self._stage = 0
        self._stopped = self._begun = False
        self.press = None
        # {step: when it had a new result}, {step: when it looked at its files
        # or began}, each the next number
        self._new: dict[str, int] = {}
        self._looked: dict[str, int] = {}
        self._before: dict[str, list] = {}  # {step: the files it had read}
        # the steps that have begun in any part of it, and that failed
        self._ran: set[str] = set()
        self._failed: dict[str, None] = {}
        engine = self._engine
        engine.had_a_turn, engine.not_again, engine.to_come = (
            set(), set(), set())
        if not engine.active:
            engine.let_go_of_held()

    @property
    def what(self) -> str:
        """What is going, by the name on its button."""
        return self.press.name if self.press else "Refresh"

    @property
    def has_run(self) -> bool:
        """Whether a step has begun in one of its parts so far."""
        return bool(self._ran)

    @property
    def failed(self) -> list[str]:
        """What has failed so far in what is going, in all its parts."""
        return [*self._failed]

    # ------------------------------------------------------ on and off

    def _heard(self) -> Iterable[tuple[object, Callable]]:
        engine, events = self._engine, self._graph.events
        yield engine.run_recorded, self._on_recorded
        yield events.param_changed, self._forget_who_reads
        for told in (engine.run_finished, engine.nothing_to_run,
                     engine.request_changed, engine.sources_checked,
                     events.dirty_changed, events.status_changed,
                     events.frozen_changed, events.active_changed,
                     events.page_changed):
            yield told, self._look_soon

    def begin(self) -> None:
        """The app view is on."""
        if self._on:
            return
        self._on = True
        for told, slot in self._heard():
            told.connect(slot)
        self._day.start()
        self._ask_children(self._graph.nodes)
        if not self._engine.active:
            self._let_go()      # what a Run in the editing window has written
        self._look_soon()

    def forget(self) -> None:
        """Another flow is in the window."""
        self._clear()

    def end(self, for_good: bool = False) -> None:
        """It is off. A run that is going goes on, and may yet write a file
        that a page reads. `for_good` when the flow itself is going."""
        if not self._on:
            return
        self._on = False
        for told, slot in self._heard():
            told.disconnect(slot)
        for timer in (self._poll, self._soon, self._day):
            timer.stop()
        self._look_up.forget()
        self._children.clear()
        self._passed.clear()
        self._presses.clear()
        self.running, self.percent = False, 0
        # there is no later part of it
        self._engine.not_again, self._engine.to_come = set(), set()
        if for_good or not self._engine.active:
            self._let_go()
        self._came, self.words, self.amber = None, "", False
        self._behind = frozenset()

    def _on_over(self, *_args) -> None:
        if not self.running and (self._on or self._plan is not None):
            self._let_go()

    def _let_go(self) -> None:
        """Of a run that nobody waits for any more."""
        self._engine.anew = set()
        nodes, writes = self._graph.nodes, self._flow().writes
        if self._plan is not None or any(
                writes(nid) for nid in self._looked if nid in nodes):
            self._mark_readers()
        self._clear()

    def _pages(self) -> list:
        return self._window.app_view.pages()

    def _page_ids(self) -> list[str]:
        return [page.id for page in self._pages()]

    # ------------------------------------------------------------ a Refresh

    def start(self) -> None:
        if not self._on:
            return
        if self.running:
            self._say_it_is_going()
            return
        self._came = None
        self._window.keeping.look()     # somebody may have saved the file
        self._ask_children(shown_and_above(self._graph, self._page_ids()))
        self._set_out()

    def run(self, press: Press) -> None:
        """A button on a page was pressed. What is going on ends first. If
        that is the same, also in a view that was left since, it isn't run a
        second time: it may send something."""
        if press == self.press and (self.running or self._plan is not None):
            self._say_it_is_going()
        elif not self.running:
            self._set_out(press)
        else:
            self._window.show_status(
                "This runs too, after what is going on already", 5000)
            if press not in self._presses:
                self._presses.append(press)

    def _say_it_is_going(self) -> None:
        self._window.show_status(f"{self.what} is running already", 5000)

    def _set_out(self, press: Optional[Press] = None) -> None:
        self._let_go()
        self.running, self.percent, self.press = True, 0, press
        self._poll.start()
        self._say()
        self._go_on()

    def stop(self) -> None:
        """What is there stays: each step that finished has its new result."""
        if not self.running:
            return
        self._stopped = True
        self._look_up.forget()
        self._engine.cancel()
        self._engine.clear_request()
        self._go_on()

    def _go_on(self) -> None:
        """The next part of it, once nothing else is going."""
        self._show_percent()
        engine, window = self._engine, self._window
        if self._stopped:
            if not engine.active:
                self._finish()
        elif (self._look_up.looking or engine.active or engine.pending_request
                or window._cache_save_signals is not None):
            return
        elif self._plan is None:
            self._make_plan()
            self._run_stage()
        elif self._stage < len(self._plan.stages):
            self._run_stage()
        else:
            self._finish()

    def _make_plan(self) -> None:
        engine = self._engine
        if self.press is not None:
            self._plan = page_run.Plan(_in_parts(self._flow(), [
                nid for nid in self.press.targets
                if nid in self._graph.nodes]))
            engine.refresh(self.press.again)
            return
        self._plan = found = page_run.plan(self._flow(), self._page_ids())
        self._before = {nid: sources.files(engine.cache.reads.get(nid))
                        for nid in found.steps}
        engine.anew = set(found.asked)
        engine.refresh(found.asked)

    def _run_stage(self) -> None:
        nodes, engine, flow = self._graph.nodes, self._engine, self._flow()
        targets = [nid for nid in self._plan.stages[self._stage]
                   if nid in nodes]
        self._stage += 1
        self._begun = False
        engine.had_a_turn = set(self._new)
        # what failed may have done its work before that, and the rest would
        # only wait for it again
        engine.not_again = {*self._failed, *(
            nid for nid in self._ran if nid in nodes and flow.writes(nid))}
        engine.to_come = self._plan.steps.difference(targets)
        # in a Refresh nobody asks for a step by name: one that runs only
        # then stays
        self._engine.run_targets(
            targets, asked=self.press.asked if self.press else ())

    def _show_percent(self) -> None:
        """Over all its parts. A pick adds to what there is to do, but nobody
        likes to see it go back."""
        done = max(0, self._stage - 1)
        if self._stage and self._engine.running:
            done += self._window._run_completion()
        parts_ = len(self._plan.stages) if self._plan else 1
        percent = min(99, max(self.percent, int(100 * done / max(1, parts_))))
        words = "Looking at the files" if self._engine.checking else ""
        if self.running and (percent, words) != (self.percent, self.words):
            self.percent, self.words, self.amber = percent, words, False
            self.changed.emit()

    def _finish(self) -> None:
        found = self._plan or page_run.Plan()
        looked = bool(self._plan and self._begun
                      and self._stage >= len(found.stages))
        self._poll.stop()
        self._engine.anew = set()
        self._mark_readers()
        if self.press is None:
            self._came = self._what_came(found, looked)
        new = [nid for nid in self._new if nid in self._graph.nodes]
        self.running, self.percent = False, 0
        if self._stopped:
            self._presses.clear()
        self._clear()
        self._take_stock()
        if new:
            self._window.keeping.refreshed(new)
        if self._presses:
            self._set_out(self._presses.pop(0))
        self.changed.emit()

    def _mark_readers(self, after: Optional[dict] = None) -> None:
        """A step that reads a file has the old one if the file was written
        since it looked, or has yet to be written again. Nothing on the step
        says so. `after`: which steps read and write one, if that is known."""
        nodes = self._graph.nodes
        readers = dict(after if after is not None else page_run.plan(
            self._flow(), self._page_ids()).after)
        while old := [
                nid for nid, writers in readers.items()
                if not (nodes[nid].dirty or nodes[nid].bypassed) and any(
                    self._new.get(writer, -1) > self._looked.get(nid, -1)
                    or app_facts.behind(self._graph, nodes[writer])
                    for writer in writers)]:
            self._engine.refresh(old)
            # what comes after one may write what another reads
            for node_id in old:
                del readers[node_id]

    def _what_came(self, found: page_run.Plan, looked: bool) -> _Came:
        graph, cache, flow = self._graph, self._engine.cache, self._flow()
        near = [nid for nid in found.near if nid in graph.nodes]
        new = [nid for nid in self._new if nid in found.steps
               and nid in graph.nodes]
        made = data_read.made_at(graph, cache)
        files = {nid for nid in near if sources.files(cache.reads.get(nid))
                 and data_read.read_at(graph, nid, cache.reads, made)}
        unasked, held, read = [], [], data_read.last_reads(graph, cache)
        for nid in near:
            node = graph.nodes[nid]
            asks = flow.leaves_no_file(nid)
            last = read.get(nid)
            if nid not in self._new and (
                    asks and not flow.is_asked(nid)
                    or flow.stays(nid) and last is not None):
                held.append(nid)
                unasked.append((node.label, asks and node.type_id
                                != asking.SHELL_COMMAND, last))
        return _Came(
            time.time(), stopped=self._stopped, looked=looked,
            what="tile" if all(page.kind == "dashboard"
                               for page in self._pages()) else "figure",
            ran=bool(new),
            news=any(nid in found.asked or self._before.get(nid)
                     != sources.files(cache.reads.get(nid)) for nid in new),
            looked_at=any(not flow.stays(nid) for nid in files)
            or bool(found.asked),
            files=_files(cache.reads.get(nid) for nid in files
                         if not flow.stays(nid)),
            unasked=unasked, held=held,
            reads={nid: sources.files(cache.reads.get(nid)) for nid in near},
            total=len(self._tiles()), left=self._left())

    # --------------------------------------------------------- a pick

    def running_only(self, node_ids: Iterable[str]) -> list[str]:
        """Of the steps a pick has made out of date, those to run. It never
        writes or sends anything: what comes after a step that does keeps its
        last figures, marked out of date, until the next Refresh. So does what
        reads the file it writes."""
        entry, flow, node_ids = self._engine.cache.get, self._flow(), [
            *node_ids]
        run, passed = page_run.of_a_pick(
            flow, node_ids, self._page_ids(),
            lambda nid: entry(nid) is not None and not entry(nid).stale)
        self._passed.difference_update(run)
        self._passed.update(passed)
        if any(map(flow.writes, node_ids)):
            self._mark_readers(self._who_reads(flow))
        self._show_passed()
        return run

    def _who_reads(self, flow: page_run.Flow) -> dict[str, set[str]]:
        """`{step that reads a file: the steps that write it}`. It takes a
        look at the whole flow, and a pick asks twice: once for what comes
        back from before, and once for what is to run."""
        if self._after is None or not self._on:
            self._after = page_run.plan(flow, self._page_ids()).after
            QTimer.singleShot(0, self, self._forget_who_reads)
        return self._after

    def _forget_who_reads(self, *_args) -> None:
        self._after = None

    def _show_passed(self) -> None:
        aside = self._engine.aside
        if aside is not None and self._passed and not self._engine.running:
            aside.show_last(nid for nid in self._passed
                            if nid in self._graph.nodes)

    # ---------------------------------------------------- what there is now

    def behind(self, page_id: str) -> bool:
        """Whether something on this page is not up to date."""
        return page_id in self._behind

    def _look_soon(self, *_args) -> None:
        if not self._soon.isActive():
            self._soon.start()

    def _take_stock(self) -> None:
        """Not while a run is going: every step is out of date in turn then."""
        engine = self._engine
        if self.running or engine.active or engine.pending_request:
            return
        self._passed = {nid for nid in self._passed if nid in
                        self._graph.nodes and self._graph.nodes[nid].dirty}
        self._show_passed()
        left = self._left()
        behind = frozenset(page_id for page_id, _n in left)
        news = behind != self._behind
        self._behind = behind
        if self._came is not None:
            self._came.left = {tile: when for tile, when
                               in self._came.left.items() if tile in left}
            reads = engine.cache.reads
            self._came.since = self._came.since or any(
                sources.files(reads.get(nid)) != files
                for nid, files in self._came.reads.items())
        if not self._say() and news:
            self.changed.emit()

    def _tiles(self) -> dict[tuple, list[str]]:
        """`{(page, which on it): its steps with a result}` of every tile
        that shows one."""
        graph, found = self._graph, {}
        for page in self._pages():
            for n, tile in enumerate(parts(graph, page)):
                shown = [nid for nid in tile if self.has_result(nid)]
                if shown:
                    found[page.id, n] = shown
        return found

    def has_result(self, node_id: str) -> bool:
        node = self._graph.nodes[node_id]
        kind = card_kind(node)
        if kind == "grid":      # without a wire it shows what is typed there
            return self._graph.input_connection(node_id, "table") is not None
        return bool(node.spec.outputs) and kind not in _NO_RESULT

    def _left(self) -> dict[tuple, Optional[float]]:
        """`{tile: when what it shows is from}` of those that are not up to
        date, None for one that shows nothing."""
        old = self._engine.missing_files.old()
        nodes, left = self._graph.nodes, {}
        read: Optional[dict[str, float]] = None
        for tile, shown in self._tiles().items():
            late = [nid for nid in shown if nodes[nid].dirty or nid in old
                    or app_facts.failed(nodes[nid])]
            # a report says nothing of a frozen one: it is as it is meant
            if self._graph.pages[tile[0]].kind == "report":
                late = [nid for nid in late if not nodes[nid].frozen]
            if late:
                if read is None:
                    read = data_read.last_reads(self._graph,
                                                self._engine.cache)
                times = [self._from(nid, read.get(nid)) for nid in late]
                left[tile] = None if None in times else min(times)
        return left

    def _from(self, node_id: str, read: Optional[float]) -> Optional[float]:
        graph, cache = self._graph, self._engine.cache
        if cache.get(node_id) is None:
            return None
        made = app_facts.result_from(graph, cache, graph.nodes[node_id])
        return min(when for when in (made, read) if when is not None)

    def _flow(self) -> page_run.Flow:
        cache = self._engine.cache
        return page_run.Flow(self._graph, self._engine.run_flags(),
                             self._children, cache.reads, cache.has)

    def _ask_children(self, node_ids: Iterable[str]) -> None:
        node_ids, reads = [*node_ids], self._engine.cache.reads
        paths = asking.child_flows(self._graph, node_ids,
                                   self._engine.run_flags())
        if paths:
            # an older file than the last time is none for a child flow either
            self._look_up.ask(paths, sources.as_read(self._graph.place, {
                "reads": [read for nid in node_ids
                          for read in sources.files(reads.get(nid))]}))

    # -------------------------------------------------- what the engine tells

    def _on_begun(self, *_args) -> None:
        self._begun = True

    def _on_look(self, node_id: str) -> None:
        self._looked[node_id] = next(self._turns)

    def _on_start(self, node_id: str, *_args) -> None:
        self._on_look(node_id)
        if self._plan is not None:
            self._ran.add(node_id)

    def _on_fail(self, node_id: str, *_args) -> None:
        if self._plan is not None:
            self._failed[node_id] = None

    def _on_new(self, node_id: str) -> None:
        self._failed.pop(node_id, None)
        # not if it has only been given back the one from before a pick
        if self._looked.get(node_id, -1) > self._new.get(node_id, -1):
            self._new[node_id] = next(self._turns)
        if self._came is not None and node_id in self._came.held:
            self._came.since = True

    def _on_looked(self, check) -> None:
        for node_id in check.looked:
            self._on_look(node_id)

    def _on_recorded(self, record) -> None:
        if self.running and record.cancelled:
            self._stopped = True

    def _say(self) -> bool:
        """Put the words together. Whether they are others now."""
        words, amber = (("", False) if self._came is None
                        else in_words(self._came, time.time()))
        if (words, amber) == (self.words, self.amber):
            return False
        self.words, self.amber = words, amber
        self.changed.emit()
        return True


def _in_parts(flow: page_run.Flow, node_ids: list[str]) -> list[list[str]]:
    """These steps and all above them, as in `page_run.Plan.stages`."""
    graph = flow.graph
    wanted = graph.with_upstream(node_ids)
    return page_run._stages(graph, graph.topo_order(), wanted,
                            flow.writers_of(wanted, wanted))


# -------------------------------------------------------------- the words

def in_words(came: _Came, now: float) -> tuple[str, bool]:
    """What stands beside the button at this moment, and whether in amber."""
    at, late = f"{_at(came.at, now)}", len(came.left)
    amber = came.stopped and not came.looked or late > 0
    if came.stopped:
        said = f"Stopped {at}"
        if late:
            said += f": {_still(came, now)}"
        elif not came.looked:
            said += ", before everything was looked at"
    elif late and late == came.total:
        said = f"Not refreshed {at}: the figures are {_since(came, now)}"
    elif late:
        said = f"Refreshed {at}, but {_still(came, now)}"
    elif came.ran:
        said = f"Refreshed {at}"
        if not came.news and (files := _of_the_files(came, now)):
            said += f", {files}"
    elif came.since:
        return "", False
    elif came.looked_at:
        said = f"Looked {at}: nothing new"
        if files := _of_the_files(came, now):
            said += f", {files}"
    elif came.unasked:
        said, amber = f"Not refreshed {at}", True
    else:
        said = "Nothing to refresh: these pages read no file or database"
    if held := _unasked(came, now):
        said += f". {held}."
    return said, amber


def _still(came: _Came, now: float) -> str:
    """"3 of 9 tiles are still from 5 January"."""
    n = len(came.left)
    return (f"{n} of {came.total} {came.what}{'s' * (came.total != 1)} "
            f"{'is' if n == 1 else 'are'} {_since(came, now)}")


def _since(came: _Came, now: float) -> str:
    times = list(came.left.values())
    if any(when and _at(when, now) == _at(came.at, now) for when in times):
        return "not up to date"         # "still from" this very minute
    return _span(times, now, "still from {}", "not up to date")


def _span(times: list, now: float, words: str, unknown: str) -> str:
    """The words with the newest of these times, and that there are older
    ones."""
    if None in times or not times:
        return unknown
    newest = _day_or_time(max(times), now)
    older = any(_day_or_time(when, now) != newest for when in times)
    return words.format(newest) + " or earlier" * older


def _of_the_files(came: _Came, now: float) -> str:
    """"sales.csv is still the one of 5 January"."""
    times = [saved for _name, saved in came.files]
    if came.since or not times or None in times:
        return ""
    name = (len(times) == 1 and came.files[0][0]) or "the newest file"
    return f"{name} is still the one of {_day_or_time(max(times), now)}"


def _unasked(came: _Came, now: float) -> str:
    """"Prices was not asked again, last read on 3 December"."""
    if came.since or not came.unasked:
        return ""
    names = list(dict.fromkeys(name for name, *_ in came.unasked))
    if len(names) > 3:
        names = [*names[:2], f"{len(names) - 2} others"]
    said = " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
    asks = all(reads for _name, reads, _last in came.unasked)
    said += (f" {'was' if len(names) == 1 else 'were'} not "
             f"{'asked' if asks else 'run'} again")
    times = [last for _name, _reads, last in came.unasked]
    if times and None not in times:
        day = _span(times, now, "{}", "")
        said += f", last read {'at' if _is_today(max(times), now) else 'on'}" \
                f" {day}"
    return said


def _files(records: Iterable[Optional[Mapping]]
           ) -> list[tuple[str, Optional[float]]]:
    """The files in these records, each once."""
    found: dict[str, tuple[str, Optional[float]]] = {}
    for record in records:
        for read in sources.files(record):
            name = os.path.basename(read.get("as") or read["path"]) \
                if read["kind"] == sources.FILE else ""
            for saved in sources.saved_at({"reads": [read]}):
                found[read["path"]] = name, saved
    return list(found.values())


def _is_today(stamp: float, now: float) -> bool:
    return (datetime.fromtimestamp(stamp).date()
            == datetime.fromtimestamp(now).date())


def _day(stamp: float, now: float) -> str:
    when = datetime.fromtimestamp(stamp)
    year = "" if when.year == datetime.fromtimestamp(now).year \
        else f" {when.year}"
    return f"{when.day} {MONTHS[when.month - 1]}{year}"


def clock_time(stamp: float) -> str:
    """14:10, or 2:10 PM where the PC is set to that."""
    when = datetime.fromtimestamp(stamp)
    return QLocale.system().toString(QTime(when.hour, when.minute),
                                     QLocale.FormatType.ShortFormat)


def _at(stamp: float, now: float) -> str:
    return (f"at {clock_time(stamp)}" if _is_today(stamp, now) else
            f"on {_day(stamp, now)} at {clock_time(stamp)}")


def _day_or_time(stamp: float, now: float) -> str:
    return clock_time(stamp) if _is_today(stamp, now) else _day(stamp, now)


# ------------------------------------------------- for whoever makes the flow

#: How long whoever asks waits for the flows that other steps run.
PATIENCE_S = 0.3

_ASKS_WHAT = {"flograph.connect.sql_query": "a database",
              "flograph.connect.duckdb_query": "a database",
              "flograph.connect.http_request": "the web",
              "flograph.connect.rest_paginate": "the web",
              "flograph.connect.dataiku_source": "Dataiku"}


def each_refresh_asks(graph) -> list[str]:
    """What every Refresh of the pages runs, news or not, by name: "Orders
    (a database)", and after it what sends something or is paid for."""
    return [graph.nodes[nid].label + (
                f" ({what})" if (what := _ASKS_WHAT.get(
                    graph.nodes[nid].type_id)) else "")
            for nid in page_run.run_each_time(*_as_it_is(graph))]


def not_run_by_refresh(graph) -> list[str]:
    """The steps that write or send and that no page shows anything of, by
    name and down the canvas."""
    found = page_run.never_run(*_as_it_is(graph))
    return [graph.nodes[nid].label for nid in sorted(
        found, key=lambda nid: graph.nodes[nid].pos[::-1])]


def not_asked(engine, node_ids: Iterable[str]) -> list[str]:
    """Of these steps, those that a Run has left alone although only asking
    them can tell whether there is anything new. Not one that was told to stay
    as it is. For the line in the editing window."""
    graph, reads, flags = engine.graph, engine.cache.reads, engine.run_flags()
    nodes = graph.nodes
    ids = [nid for nid in node_ids if not asking.is_held(nodes[nid], flags)
           and nodes[nid].type_id != asking.SHELL_COMMAND
           and data_read.read_at(graph, nid, reads, {}) is not None]
    paths = asking.child_flows(graph, ids, flags)
    # of one that can't be looked into it is true as well: nobody asked it
    children = {**dict.fromkeys(paths, asking.Inside(asks=True)),
                **_look_into(graph, paths)}
    flow = page_run.Flow(graph, flags, children, reads)
    return [nid for nid in ids if flow.leaves_no_file(nid)]


def not_asked_in_words(window, aimed: list[str]) -> str:
    """"2 steps were not asked again: Orders, Rates, last read 18:38", ""
    for none. `aimed`: the steps the Run was for, none for all of them."""
    graph, engine = window.graph, window.engine
    steps = not_asked(engine, graph.with_upstream(aimed) if aimed
                      else graph.nodes)
    if not steps:
        return ""
    names = window._node_names(window._down_the_canvas(steps))
    said = (f"{names} was not asked again" if len(steps) == 1 else
            f"{names} were not asked again" if window.app_view.on else
            f"{len(steps)} steps were not asked again: {names}")
    made = data_read.made_at(graph, engine.cache)
    times = [when for nid in steps if (when := data_read.read_at(
        graph, nid, engine.cache.reads, made)) not in (None, math.inf)]
    return said + (f", last read {app_facts.clock(min(times))}"
                   if times else "")


def _as_it_is(graph) -> tuple[page_run.Flow, list[str]]:
    flags = _run_flags(graph)
    has_result = app_facts.state_for(graph).has_result or (lambda _id: False)
    children = _look_into(graph, asking.child_flows(
        graph, graph.nodes, flags))
    return (page_run.Flow(graph, flags, children, has_result=has_result),
            [page.id for page in reader_pages(graph.pages)])


def _look_into(graph, paths: list[str]) -> dict[str, asking.Inside]:
    """What the flows do that other steps run, as far as their disk answers
    in time."""
    found: dict[str, asking.Inside] = {}
    if paths:
        place = graph.place
        look = Thread(target=lambda: found.update(
            asking.look_into(paths, place)), daemon=True, name="flograph-look")
        look.start()
        look.join(PATIENCE_S)
    return dict(found)
