"""Which steps stopped and which wait for them, and what the window says of it.

A step that never ran asks for a Run. One that stopped, or that waits for one
that did, asked for that in vain: the user has just run the flow, and another
Run ends the same way. So wherever a result is wanted and isn't there (a
dashboard tile, a report, a card, the Inspector), the step to look at is named.
`StoppedSteps` is the part of the window that sees to it.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from operator import itemgetter
from typing import Iterator, Mapping, Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QKeySequence

from flograph.core import NodeStatus
from flograph.core.app_facts import failed, state_for
from flograph.core.page_needs import parts
from flograph.engine import page_run
from flograph.engine.missing import goes_back_to
from flograph.engine.scheduler import RunFlags
from flograph.sources import writes_files

from . import find_jump

WHERE = "The Model tab shows why."


def where(graph) -> str:
    """Where to look for the reason, "" where there is no Model tab."""
    return WHERE if state_for(graph).model_tab else ""


#: what is the matter with a step that others wait for: see `waiting`
STOPPED, SWITCHED_OFF, WHEN_ASKED, NOT_KEPT = (
    "stopped", "is switched off", "runs only when asked",
    "is from Flo and not kept yet")


def stopped(node) -> bool:
    """Whether a step failed, by itself. One the user ended with Stop is red
    too, and has nothing to look into."""
    return failed(node) and not (
        node.status_message == "cancelled"
        and (node.error is None or node.error.cancelled))


def own_code(node) -> bool:
    """Whether a step's script is the user's own to read and put right."""
    return node.forked or node.type_id.startswith("user.")


def _run_flags(graph) -> RunFlags:
    """Which steps are switched off and which run only when asked, as the
    engine of the window has it: a frame can say so for what is in it."""
    flags = state_for(graph).run_flags
    return flags() if flags else RunFlags(graph)


def matter(graph, step, flags: Optional[RunFlags] = None) -> str:
    """What is the matter with a step that `waiting` names. It goes behind
    the step's name."""
    if not (flags or _run_flags(graph)).active(step.id):
        return NOT_KEPT if step.id in graph.proposed_new else SWITCHED_OFF
    return STOPPED if stopped(step) else WHEN_ASKED


def nothing_to_show(graph, step) -> str:
    """For the place of a result that `step` is the reason there is none of."""
    why = matter(graph, step)
    return (f"“{step.label}” {why}, so there is nothing to show here."
            + f" {where(graph)}".rstrip() * (why == STOPPED))


def stopped_step(graph, node) -> Optional[object]:
    """The step to look at if this one has no result because one stopped:
    itself, or the one that `waiting` names for it."""
    if node is None:
        return None
    return (waiting(graph, node).get(node.id)
            or (node if stopped(node) else None))


def waiting(graph, only=None) -> dict[str, object]:
    """Every step that waits for one that stopped, by id, with the step to
    look at. That is the nearest that stopped, if mending it is enough for the
    step to run. It isn't where the step itself or one above it is switched
    off, or runs only when asked, and then that one is named. Nobody waits
    behind a step that is up to date or frozen, which has something to give.

    For the whole flow, or for the step `only`, whatever state that is in.
    """
    # A From goes on naming its Goto for a moment after that was deleted
    among = graph.nodes if only is None else (
        graph.nodes.keys() & graph.with_upstream([only.id]))
    if not any(stopped(graph.nodes[node_id]) for node_id in among):
        return {}
    flags = _run_flags(graph)
    has_result = state_for(graph).has_result or (
        lambda node_id: graph.nodes[node_id].status is NodeStatus.DONE)
    # For each step the one to look at: how much that weighs, how far up it
    # is, and the step. The rules are those of engine.scheduler.build_plan,
    # where one that is switched off takes everything below it along.
    OFF, ASKED, RED = range(3)
    why: dict[str, tuple[int, int, object]] = {}
    # those below one that stopped, and those with an older result to give
    below, gives = set(), set()
    found = {}
    for node_id in graph.topo_order():
        if node_id not in among:
            continue
        node = graph.nodes[node_id]
        # One that let go of its result is not out of date. If it stops on
        # the way to have it back, it is waited for all the same.
        waits = node is only or not node.frozen and (node.dirty
                                                     or stopped(node))
        off = not flags.active(node_id)
        above = [n for n in graph.predecessors(node_id) if n in why]
        ways = [(rank, away + 1, step) for n in above
                for rank, away, step in [why[n]]
                if rank == OFF or waits and n not in gives]
        if waits and any(n in below and n not in gives for n in above):
            below.add(node_id)
        if off:
            ways.append((OFF, 0, node))
        elif waits and flags.manual(node_id) and not node.bypassed:
            ways.append((ASKED, 0, node))
            if has_result(node_id):
                gives.add(node_id)
        if waits and stopped(node):
            ways.append((RED, 0, node))
            below.add(node_id)
        if ways:
            why[node_id] = min(ways, key=itemgetter(0, 1))
        if node_id in below and (off or not stopped(node)):
            found[node_id] = why[node_id][2]
    return found


#: What a step stopped for (`engine.errors.NodeError.about`), what whoever reads
#: the page can put right first. "" for all that isn't known.
KINDS = ("file", "held", "folder", "secret", "package", "unreadable",
         "column", "numbers", "server", "memory", "")

#: Of these, one trouble can stop several steps, and is told by its name.
_SHARED = ("file", "held", "folder", "unreadable", "secret", "package",
           "server")


@dataclass(frozen=True)
class Trouble:
    """One thing that keeps something on a page from being up to date."""

    #: one of `KINDS`
    kind: str
    #: as in `engine.errors.NodeError.about`
    about: Mapping[str, str]
    #: the steps that stopped for it, or go on without their file
    steps: tuple[str, ...]
    #: which parts of the page wait for them: see `core.page_needs.parts`
    parts: frozenset[int]

    @property
    def node_id(self) -> str:
        return self.steps[0]


def page_trouble(graph, page, missing: Mapping[str, Mapping[str, str]],
                 reads: Optional[Mapping[str, dict]] = None) -> list[Trouble]:
    """What keeps something on this page from being up to date, the most useful
    to know first. `missing`: see `StoppedSteps.missing`. `reads`: what each
    step read (`OutputCache.reads`). Not what only needs a Run, or was stopped
    by hand, and nothing that no part of the page shows."""
    found: dict[tuple, tuple[Mapping, dict, set]] = {}
    for part, node_id, step, about in _in_the_way(graph, page, missing,
                                                  reads):
        kind = about.get("kind", "")
        key = ((kind, about.get("path") or about.get("name"))
               if kind in _SHARED else ("", step))
        _, steps, where_ = found.setdefault(key, (about, {}, set()))
        steps[step] = None
        where_.add(part)
    troubles = [Trouble(about.get("kind", "") if about.get("kind") in KINDS
                        else "", about, tuple(steps), frozenset(where_))
                for about, steps, where_ in found.values()]
    return sorted(troubles,
                  key=lambda t: (KINDS.index(t.kind), -len(t.parts)))


def _in_the_way(graph, page, missing, reads
                ) -> Iterator[tuple[int, str, str, Mapping[str, str]]]:
    """`(which part of the page, a step it shows, the step that this waits
    for, what that one stopped for)`."""
    flags = _run_flags(graph)
    waits = waiting(graph)
    writers = _writers(graph, reads, flags)
    for i, shown in enumerate(parts(graph, page)):
        for node_id in shown:
            for step in goes_back_to(graph, node_id, missing, flags):
                yield i, node_id, step, missing[step]
            for each in (node_id, *_files_from(graph, node_id, writers,
                                               flags)):
                step = waits.get(each, graph.nodes[each])
                if stopped(step) and flags.active(step.id):
                    yield i, node_id, step.id, getattr(step.error, "about", {})


def _writers(graph, reads, flags) -> dict[str, set[str]]:
    """`{step that reads a file: those that have yet to write it again}`, if
    any step stopped. No wire says so."""
    if not any(map(stopped, graph.nodes.values())):
        return {}
    return page_run.Flow(graph, flags, {}, reads).writers_of(
        graph.nodes, [nid for nid, node in graph.nodes.items() if node.dirty
                      and writes_files(node.spec) and flags.active(nid)
                      and not node.bypassed])


def _files_from(graph, node_id: str, writers: Mapping[str, set[str]],
                flags) -> list[str]:
    """The steps whose files this one's result is made from, however many
    files there are in between."""
    found: dict[str, None] = {}
    ahead = [node_id] if writers else []
    while ahead:
        for reader in goes_back_to(graph, ahead.pop(), writers, flags):
            new = [nid for nid in writers[reader] if nid not in found]
            found.update(dict.fromkeys(new))
            ahead.extend(new)
    return list(found)


class StoppedSteps(QObject):
    """Names the steps that stopped: in the line that ends a run, in the
    Inspector, on the cards that wait for them, and one after the other with
    F8."""

    #: How things stand was looked at again: a step stopped or works again, or
    #: a source file is gone or back.
    looked = Signal()

    #: how many the Inspector lists
    LISTED = 50

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window, self._graph = window, window.graph
        # as of the last look: those that stopped, down the canvas, with how
        # many wait for each, what was told of it, and all that stopped, with
        # those switched off since
        self._steps: dict[str, int] = {}
        self._told: tuple = ({}, [])
        self._red: set[str] = set()
        # those with a result from a source file that wasn't there
        self._old: frozenset[str] = frozenset()
        self._at: Optional[str] = None      # where F8 went last
        # Those whose light went red since the run began. One whose result
        # could not be kept is not among those the engine says failed.
        self._in_run: set[str] = set()
        self._ended_red = 0                 # how many when the last one ended
        # many steps can stop at once, and one look does for all of them
        self._timer = QTimer(self, singleShot=True, interval=100)
        self._timer.timeout.connect(self.look)
        window.engine.run_started.connect(self._in_run.clear)
        window.engine.run_recorded.connect(self._after_run)
        for signal in (window.engine.sources_checked,
                       window.engine.nothing_to_run):
            signal.connect(lambda _: self._look_soon(self._old
                                                     or self.missing))
        events = self._graph.events
        events.status_changed.connect(self._on_status)
        events.node_added.connect(
            lambda node: self._look_soon(failed(node) or self._matters))
        for event in (events.node_removed, events.label_changed,
                      events.connected, events.disconnected,
                      events.dirty_changed, events.frozen_changed,
                      events.active_changed, events.manual_changed,
                      events.frame_changed, events.proposed_changed):
            event.connect(lambda *_: self._look_soon(self._matters))

    # ----------------------------------------------------- where they stand

    @property
    def missing(self) -> dict[str, dict[str, str]]:
        """{step: the source file that wasn't there at the last Run}, as in
        `NodeError.about`. The step shows what it had read before."""
        return self._window.engine.missing_files.now()

    @property
    def _matters(self) -> bool:
        """Whether an edit can make any of it different."""
        return bool(self._red or self._old)

    def _on_status(self, node_id: str, *_) -> None:
        if red := failed(self._graph.nodes[node_id]):
            self._in_run.add(node_id)
        self._look_soon(red or node_id in self._red)

    def _look_soon(self, matters) -> None:
        if matters and not self._timer.isActive():
            self._timer.start()

    def _after_run(self, _record) -> None:
        self._at = None         # F8 starts with the first again
        self._told = ()         # a run was asked for: say it, news or not
        self._ended_red = len(self._in_run & self._that_stopped())
        self.look()

    def look(self) -> None:
        """Take in how things stand, and tell the cards and the Inspector if
        that is news."""
        self._timer.stop()
        graph, nodes = self._graph, self._graph.nodes
        self._red = {step for step, node in nodes.items() if stopped(node)}
        looks_at = waiting(graph)
        each = Counter(step.id for step in looks_at.values())
        self._steps = {step: each[step] for step in self._in_order()}
        looks_at.update((step, nodes[step]) for step in self._steps)
        flags = _run_flags(graph)
        words = {step_id: f"“{nodes[step_id].label}” "
                          f"{matter(graph, nodes[step_id], flags)}"
                 for step_id in {step.id for step in looks_at.values()}}
        said = {node_id: words[step.id] for node_id, step in looks_at.items()}
        now = said, [nodes[step].status_message for step in self._steps]
        if now != self._told:
            self._told = now
            self._window.scene.set_stopped_above(said)
            self._window.inspector_panel.on_stopped_changed()
        old = self._window.engine.missing_files.old()
        if old != self._old:
            news, self._old = old ^ self._old, old
            for node_id in news & nodes.keys():
                self._window._note_report_change(node_id)
            self._tell_pages()
        self.looked.emit()

    def retell(self) -> None:
        """The app view goes on or off, and with it the Model tab and Run,
        which the pages may name."""
        has = self._window.engine.cache.has
        if self._matters or not all(map(has, self._graph.nodes)):
            self._tell_pages()
        self.looked.emit()

    def _tell_pages(self) -> None:
        for page in self._window._dashboard_pages.values():
            getattr(page, "scene", page).look_again()

    def _that_stopped(self) -> set[str]:
        """Not one that is switched off since: nobody waits for it to be put
        right."""
        flags = _run_flags(self._graph)
        return {node_id for node_id, node in self._graph.nodes.items()
                if stopped(node) and flags.active(node_id)}

    def _in_order(self) -> list[str]:
        """Down the canvas, one canvas tab after the other. A step in a box
        whose tab is closed comes where the box is, which is what F8 shows."""
        graph = self._graph
        tabs = {page_id: i for i, page_id in enumerate(graph.pages, 1)}

        def place(node_id: str) -> tuple:
            node = graph.nodes[node_id]
            shown, (x, y) = node, node.pos
            kind, item_id = find_jump._on_show(graph, "node", node_id)
            if kind == "frame":
                shown = graph.frames[item_id]
                x, y = shown.rect[:2]
            return tabs.get(shown.canvas, 0), y, x, *reversed(node.pos)
        return sorted(self._that_stopped(), key=place)

    # ---------------------------------------------------------- in words

    def rows(self) -> tuple[list[tuple[str, str, str, int]], int, int]:
        """For the Inspector's list: the id, the name and the reason of each,
        and how many wait for it. Then how many more there are, and how many
        there were when the last run ended."""
        nodes = self._graph.nodes
        steps = [step for step in self._steps if step in nodes]
        return ([(step, nodes[step].label, self._window._why_stopped(step),
                  self._steps[step]) for step in steps[:self.LISTED]],
                max(0, len(steps) - self.LISTED), self._ended_red)

    def of_run(self) -> str:
        """": 2 steps stopped, 3 more wait for them", for the line that ends
        a run."""
        steps = self._in_run & self._that_stopped()
        if not steps:
            return ""
        said = f": {len(steps)} step{'s' * (len(steps) > 1)} stopped"
        below = sum(step.id in steps for step in waiting(self._graph).values())
        if below:
            said += (f", {below} more wait{'s' * (below == 1)} for "
                     f"{'them' if len(steps) > 1 else 'it'}")
        return said

    def key(self) -> str:
        """F8, or what the user has made of it."""
        return self._window.action_next_stopped.shortcut().toString(
            QKeySequence.NativeText)

    def own_line(self, node_id: str) -> Optional[tuple[int, str]]:
        """The line that stopped, with its number, where it is the user's own
        code and still the code that ran."""
        node = self._graph.nodes.get(node_id)
        if node is None or not own_code(node):
            return None
        number = self._line(node)
        lines = node.source.splitlines()
        if not number or number > len(lines):
            return None
        return number, lines[number - 1].strip()

    def _line(self, node) -> Optional[int]:
        ran = self._window._ran_on.get(node.id)
        if node.error is None or ran is None or ran[0].source != node.source:
            return None
        return node.error.script_line

    def in_code(self, node_id: str) -> Optional[tuple]:
        """For the Code tab: why a step stopped, the line of its code, and the
        whole of it to copy. None for one that didn't."""
        node = self._graph.nodes.get(node_id)
        if node is None or not stopped(node):
            return None
        return (self._window._why_stopped(node_id), self._line(node),
                node.error.formatted_tb if node.error else "")

    # ------------------------------------------------------- going to them

    def go_to(self, node_id: str) -> str:
        """Select a step on the canvas, as Find does while one looks through
        its list: without a change to the flow. One in a folded frame, or in a
        box whose tab is closed, can't be selected. Then the frame or the box
        is, the panels show the step, and what comes back says so."""
        window = self._window
        if node_id not in self._graph.nodes:
            return ""               # deleted meanwhile
        window._navigate_to(*find_jump._on_show(self._graph, "node", node_id),
                            keyboard=True)
        if window.scene.node_items[node_id].isSelected():
            return ""
        window.params_panel.set_node(node_id)
        window.editor_panel.set_node(node_id)
        window.inspector_panel.show_node(node_id)
        box = any(item.is_canvas
                  for item in window.scene.selected_frame_items())
        return ", in this box" if box else ", in this folded frame"

    def go_next(self) -> None:
        """F8: the first, the next, and after the last the first again."""
        window, steps = self._window, self._in_order()
        if not steps:
            window.show_status("No step has stopped", 4000)
            return
        picked = [i.node.id for i in window.scene.selected_node_items()]
        now = picked[0] if len(picked) == 1 and picked[0] in steps \
            else self._at
        at = (steps.index(now) + 1) % len(steps) if now in steps else 0
        self._at = steps[at]
        said = self._graph.nodes[steps[at]].label + self.go_to(steps[at])
        said = (f"Stopped step {at + 1} of {len(steps)}: {said}"
                if len(steps) > 1 else f"The only stopped step: {said}")
        if len(steps) > 1 and (key := self.key()):
            said += f". {key} goes to the next"
        window.show_status(said, 8000)

    def show_code(self, node_id: str) -> None:
        """The Code tab, at the line that stopped."""
        if node_id in self._graph.nodes:
            self._window.editor_panel.set_node(node_id)
            self._window._reveal_dock(self._window.editor_dock)
            self._window.editor_panel.go_to_error()
