"""What an update changes in a flow's saved results (flograph issue #156).

A step that has been corrected gives other figures than the ones saved with a
project. This says which, and how they differ, before anybody runs anything:
`check` takes the results in the file, works out again the steps the update
has changed and those a change reaches, and compares.

Nothing outside is touched. The project is only read, and a step runs only if
`check_steps` names it, so none that writes, sends or asks a service does. One
that reads a file runs if that is still the one its result is from, by the
size and time that were saved with it: other figures are then the update's
doing. What all that leaves unknown is said to be: a result is "same" only if
it was found to be, or if nothing it is made from has changed.

A step runs by itself, on this thread, prepared as the engine prepares it
(`scheduler.prepare`): there is no run, no cache and no window here. Meant to
be used in a process of its own, `flograph check`, because a step can take
all the memory there is, or never end.
"""
from __future__ import annotations

import builtins
import functools
import hashlib
import io
import json
import os
import sys
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterable, Mapping, NamedTuple, Optional

from flograph import dated, places, secrets, sources
from flograph.core import serialization
from flograph.core.bypass import bypass_outputs
from flograph.core.compare import Difference, compare, compare_outputs
from flograph.core.control_apply import required_problem
from flograph.core.corrections import number, since
from flograph.core.drop_output import readers
from flograph.core.graph import Graph
from flograph.core.losses import Lost
from flograph.core.ports import is_flow
from flograph.core.varlinks import VariableError, uses_env, var_problem

from . import cache_persistence as cp, check_steps, date_order, varsubst
from .context import CancellationToken
from .frames import normalize_strings
from .headless import frame_members
from .pressure import read_memory
from .scheduler import NoValue, RunFlags, prepare
from .worker import NodeRunnable, WorkerSignals

#: Of the memory that is free, how much one step may take.
SHARE = 0.6
#: What a quick check leaves alone: a step that took longer than this many
#: seconds, one that would bring what is read from the file above so many
#: bytes, and whatever is left after so many seconds. For the check the
#: window starts by itself on opening a file, which nobody asked for.
QUICK_STEP_S, QUICK_READ, QUICK_S = 10, 300 * 2 ** 20, 30
#: How much of what was read is kept, for the next step that asks for it.
KEEP = 256 * 2 ** 20

#: Why a check compared nothing, where that is all there is to say.
NO_RESULTS = ("There are no results saved in this file, so there is nothing "
              "to compare.")
ALL_CURRENT = ("Every result in this file is from this flograph already, so "
               "there is nothing to compare.")
#: And why one ended that was going well, or that had not read the file yet:
#: the old figures are not in it any more.
SAVED_OVER = "The file was saved again meanwhile, with other results."
TOO_LATE = "The file was saved with new results before the check had read it."


@dataclass
class Finding:
    """What became of one step's result."""
    id: str
    label: str
    type_id: str
    #: "same" | "moved" | "stops" | "unchecked" | "off" | "frozen"
    state: str
    #: the change begins here
    began: bool = False
    #: "moved", but the same figures: held or ordered another way
    held: bool = False
    # as in core.compare.Difference, of the output that matters most
    what: str = ""
    old: str = ""
    new: str = ""
    change: str = ""
    words: str = ""
    #: for "unchecked", "stops" and "frozen", in words that go after its name
    reason: str = ""
    #: for "unchecked": "own-code" | "outside" | "file" | "flow" | "date" |
    #: "random" | "size" | "secret" | "below" | "earlier" | "unreadable"; for
    #: "frozen": "corrected" if the step was put right since
    kind: str = ""
    #: the steps the change begins at; for "below", those not checked
    because: list[str] = field(default_factory=list)
    #: the step that has to be asked to run before this one changes
    waits_for: str = ""
    #: where a step whose input moved would write
    not_written: str = ""
    #: What was run to find this out, this step and those above it that keep
    #: no result, and what goes beside their results if they are taken for
    #: current: {id: {"lost": what it says it left out, a line each (as in
    #: NodeInstance.lost), "order": the order it read dates in, or ""}}.
    ran: dict[str, dict] = field(default_factory=dict)

    @property
    def lost(self) -> list[str]:
        """What the step says it leaves out now, if it was run."""
        return self.ran.get(self.id, {}).get("lost", [])


@dataclass
class Report:
    path: str
    #: the flograph that saved the file, and this one
    saved_by: str
    version: str = serialization.FLOGRAPH_VERSION
    #: the flographs that gave the results the update touches, "0.1.30,
    #: 0.1.31": not always the one that saved the file
    made_by: str = ""
    #: a later flograph has been at the file, so nothing was checked
    newer: bool = False
    #: nor was it here, but because every result is from this flograph and
    #: from the edition of its step that is here
    current: bool = False
    findings: dict[str, Finding] = field(default_factory=dict)
    #: {"type_id", "label", "from", "to", "says": [...], "steps": [ids]}
    updated: list[dict] = field(default_factory=list)
    #: edited copies of a corrected step: the correction may reach them, if
    #: it is not in the text of the step but in something that calls
    own_copies: list[str] = field(default_factory=list)
    #: anything else to know about the file, a sentence each
    notes: list[str] = field(default_factory=list)
    #: whether it got to the end, and if not, why
    complete: bool = False
    stopped: str = ""

    def head(self) -> dict:
        """All but what is found on the way."""
        out = asdict(self)
        for later in ("findings", "complete", "stopped"):
            del out[later]
        return out

    def same(self) -> dict[str, Finding]:
        """The results that are as they were, for `ExecutionEngine.adopt`."""
        return {f.id: f for f in self.findings.values() if f.state == "same"}

    def same_ids(self) -> list[str]:
        return list(self.same())

    def moved(self) -> list[Finding]:
        """The results that change, but not those only held another way."""
        return [f for f in self.findings.values()
                if f.state == "moved" and not f.held]

    def stops(self) -> list[Finding]:
        return [f for f in self.findings.values() if f.state == "stops"]

    def unchecked(self) -> list[Finding]:
        return [f for f in self.findings.values() if f.state == "unchecked"]

    def exit_code(self) -> int:
        """1 if something changes, or stops. 0 if nothing does and all of it
        was checked, switched off steps apart, or needs no check. Otherwise
        2."""
        if self.moved() or self.stops():
            return 1
        return 0 if self.current or (
            self.complete and not self.unchecked()) else 2


# ------------------------------------------------- which steps have to be run

@dataclass
class Judged:
    """What the file alone says about each result."""
    #: the steps an update has changed since they gave their result
    updated: set[str] = field(default_factory=set)
    #: edited copies of a step that has been corrected since they did
    copies: set[str] = field(default_factory=set)
    #: those, and what reads one of them that keeps no result: all that can
    #: come out different on the very inputs it had
    suspect: set[str] = field(default_factory=set)
    #: frozen ones whose step has been updated
    pinned: set[str] = field(default_factory=set)
    #: {id: why its result was not a current one, update or no update}
    out_of_date: dict[str, str] = field(default_factory=dict)


def judge(graph: Graph, path, metas: dict[str, dict],
          made: dict[str, dict], registry) -> Judged:
    """Tell the results that are as they were from those an update may have
    changed, and those from something else that has changed.

    `metas` is `saved_results` of the project at `path`, and `made` its
    `saved_made`. Each result was saved under a hash of the step's code and
    settings and of the hashes above it. Worked out here from the *saved*
    hashes above, that hash says whether this one step is as it was, whatever
    became of the others.

    If it is not, that is the update's doing where the step is another
    edition now than the one that made the result. If not, somebody changed a
    setting with the file closed. In a file from before 0.1.32 the edition is
    missing, and then an older flograph is enough, unless another step of the
    same kind is as that one left it.
    """
    behind = cp._said_behind(cp._read_manifest(path)[0] or {})
    # The hash of a result that was out of date at the save is the one it
    # would have had at that moment, and says nothing about the result.
    late = {n for n, meta in metas.items()
            if str(meta.get("fingerprint")).startswith(cp._BEHIND)}
    late |= behind - metas.keys()
    order = graph.topo_order()

    def flograph_of(n: str) -> Optional[str]:
        return made.get(n, {}).get("flograph")

    def corrected(n: str, now: str) -> bool:
        """Whether something was put right in this kind of step after the
        flograph that made the result."""
        return bool(since(graph.nodes[n].type_id, None, flograph_of(n), now))

    # The code of an edited copy is in the file, but not what it calls, and a
    # correction can be made there.
    copies = {n for n in order if graph.nodes[n].forked
              and (kind := registry.maybe_get(graph.nodes[n].type_id))
              and corrected(n, kind.version)}
    saved = {n: cp._unmarked(metas[n].get("fingerprint"))
             for n in order if n in metas}
    # One that was found the same after an update, and saved, has a new hash.
    # What was below it then, and was not, still goes by the one it had: the
    # one of the flograph that made it, and after a second update that can be
    # another one for each of the steps above it. So the hashes are worked out
    # as they are now, as they were at first, and as each flograph had them.
    now: dict[str, str] = {}
    then: dict[str, str] = {}
    once: dict[str, str] = {}
    known: dict[Optional[str], dict[str, str]] = {
        flograph_of(n): {} for n in order}
    differs, vouched = set(), set()
    for n in order:
        for memo in (now, then, *known.values()):
            cp._fingerprint_one(graph, n, True, memo, [])
        once[n] = _hash_to_0_1_30(graph, n, once)
        if n in saved:
            if n in copies or saved[n] not in (
                    now[n], then[n], once[n], known[flograph_of(n)][n]):
                differs.add(n)
            had = [*made.get(n, {}).get("was", ()), (flograph_of(n), saved[n])]
            if not (n in late or graph.nodes[n].frozen
                    or graph.nodes[n].forked):
                # found the same since, but the hash that flograph saved still
                # comes out, so its edition of the step is the one here
                vouched |= {(graph.nodes[n].type_id, by) for by, name in had
                            if known.get(by, {}).get(n) == name}
            now[n] = saved[n]
            then[n] = once[n] = had[0][1]
            for by, memo in known.items():
                memo[n] = next((name for whose, name in reversed(had)
                                if number(whose) <= number(by)), had[0][1])
    # not what this flograph has worked out itself since, or vouched for
    as_it_was = {n for n in saved
                 if n not in differs | late and not graph.nodes[n].frozen
                 and flograph_of(n) != serialization.FLOGRAPH_VERSION}
    # what keeps no result is known to be as it was by a result below it that
    # is, for the hash of that one has this one's in it
    for n in reversed(order):
        if n not in saved and n not in copies and not as_it_was.isdisjoint(
                graph.successors(n)):
            as_it_was.add(n)
    # which says it of that kind of step as that flograph had it, and of no
    # other one
    same_kind = {(graph.nodes[n].type_id, flograph_of(n)) for n in as_it_was
                 if not graph.nodes[n].forked} | vouched

    def older(n: str) -> Optional[bool]:
        """Whether the step has been updated since. None: there's no telling"""
        node, step = graph.nodes[n], made.get(n, {}).get("step")
        if node.forked:
            return n in copies
        if step:
            return step != node.spec.version
        if (flograph_of(n) == serialization.FLOGRAPH_VERSION
                or (node.type_id, flograph_of(n)) in same_kind):
            return False
        return corrected(n, node.spec.version) or None

    out = Judged()
    perhaps = set()
    for n in order:
        node = graph.nodes[n]
        changed = older(n)
        # what is below one that keeps no result, and may have been updated,
        # can't match, whatever it is itself
        loose = {p for p in graph.predecessors(n)
                 if p in out.suspect | late and p not in saved}
        fed = any(n in readers(graph, p) for p in loose)
        if node.frozen and n in saved:
            if changed:
                out.pinned.add(n)
            continue
        if n in late:
            out.out_of_date[n] = ("was already out of date when the file "
                                  "was saved")
            if changed is not False and not (node.bypassed or node.forked):
                # the next run brings that as well
                (out.updated if changed else perhaps).add(n)
            continue
        if n in saved:
            if n not in differs and (
                    not fed or _is_from_here(node, made.get(n, {}))):
                continue
            if changed is False and not loose:
                out.out_of_date[n] = ("has a result from before its settings, "
                                      "or something above it, changed")
                continue
        elif n in as_it_was and not fed:
            continue
        # a bypassed step's script does not run, so an update is nothing to it
        if not fed and (changed is False or node.bypassed):
            continue
        out.suspect.add(n)
        if changed and not node.bypassed:
            (out.copies if node.forked else out.updated).add(n)
        elif changed is None and not node.bypassed:
            (perhaps if fed or n not in saved else out.updated).add(n)
    kinds = {graph.nodes[n].type_id for n in out.updated}
    out.updated |= {n for n in perhaps if graph.nodes[n].type_id in kinds}
    return out


def _hash_to_0_1_30(graph: Graph, node_id: str, memo: dict[str, str]) -> str:
    """`cache_persistence._fingerprint_one` as it was up to 0.1.30, which did
    not say which input each wire goes into. Not to be changed any more: it
    is what those files have in them."""
    node = graph.nodes[node_id]
    if node.frozen:
        return hashlib.sha256(f"frozen:{node_id}".encode()).hexdigest()
    return hashlib.sha256(json.dumps({
        "type_id": node.type_id,
        "source": node.source,
        "params": node.params,
        "upstream": sorted(memo[p] for p in cp._dependencies(graph, node_id)),
        **cp._report_content(graph, node),
        **({"bypassed": True} if node.bypassed else {}),
    }, sort_keys=True, default=str).encode()).hexdigest()


# ------------------------------------------------------------------ the check

def check(path, registry, *, quick: bool = False, own_code: bool = False,
          tell: Optional[Callable[[dict], None]] = None) -> Report:
    """What this flograph would give for the results saved in `path`.

    `own_code` runs the user's own code as well, unless it looks as if it
    writes files, sends something or changes a database. `quick` keeps to
    small steps (`QUICK_S`). `tell` is given what is found as it is found, a
    dict each time: {"event": "start", all of `Report.head`, "steps": how
    many results there are}, {"event": "step", all of a `Finding`} and
    {"event": "end", "complete", "stopped"}. A step can come twice, and then
    the last one counts.

    Raises what `serialization.load` does for a file that can't be opened.
    """
    began = time.monotonic()
    tell = tell or (lambda event: None)
    report = Report(str(path), cp._saved_by(path)[0] or "")
    walk = None
    if number(report.saved_by) > number(report.version):
        report.newer = True
    else:
        # before anything else is read, so that a save in between is noticed
        metas = cp.saved_results(path)
        stamps = cp.stored_stamps(path) if metas else {}
        made = cp.saved_made(path)
        graph = serialization.load(path, registry)
        # the window's as well: the file doesn't say where a run was started
        graph.place = places.place_of(graph, path)
        if not graph.date_order:        # as the window that opens it
            graph.set_date_order(date_order.for_this_pc())
        report.newer = any(_is_newer(graph.nodes[n], by)
                           for n, by in made.items() if n in graph.nodes)
        if not metas:
            report.stopped = NO_RESULTS
        elif not report.newer and all(
                _is_from_here(graph.nodes[n], made.get(n, {}))
                for n in metas if n in graph.nodes):
            report.current, report.stopped = True, ALL_CURRENT
        elif not report.newer:
            walk = _Walk(path, graph, metas, stamps, made, registry, report,
                         tell, quick, own_code, began)
            walk.describe()
    if report.newer:
        by = report.saved_by
        which = f" ({by})" if number(by) > number(report.version) else ""
        report.stopped = (f"This flow was saved by a newer flograph{which} "
                          f"than this one ({report.version}), so it can't be "
                          f"checked here.")
    tell({"event": "start", **report.head(),
          "steps": len(walk.metas) if walk else 0})
    if walk is not None:
        try:
            walk.go()
            report.complete = True
        except _Ended as exc:
            report.stopped = str(exc)
        except Exception as exc:
            # ours, not the flow's: what was found so far still stands
            report.stopped = walk.hide(f"The check itself failed "
                                       f"({type(exc).__name__}: {exc}).")
    tell({"event": "end", "complete": report.complete,
          "stopped": report.stopped})
    return report


def _is_newer(node, made: dict) -> bool:
    if number(made.get("flograph")) > number(serialization.FLOGRAPH_VERSION):
        return True
    # somebody's own steps count as they like
    return (node.type_id.startswith("flograph.") and not node.forked
            and number(made.get("step")) > number(node.spec.version))


def _is_from_here(node, made: dict) -> bool:
    return (made.get("flograph") == serialization.FLOGRAPH_VERSION
            and made.get("step") in (None, node.spec.version))


class _Ended(Exception):
    """The check ends here. Its text is why, a sentence."""


def far_away(path: str) -> bool:
    """Whether a file is on a network drive, or in a cloud folder that would
    have to download it first. To read it can take minutes, and is not for
    something nobody asked for. Never asks the network itself."""
    path = os.path.abspath(os.path.expanduser(path))
    if sys.platform == "win32":
        import ctypes
        drive = os.path.splitdrive(path)[0]
        if (drive.startswith("\\\\")
                or ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\") == 4):
            return True
        try:
            inside = ([entry.path for entry in os.scandir(path)]
                      if os.path.isdir(path) else [])
            # offline, or fetched as it is opened
            return any(os.stat(each).st_file_attributes & 0x441000
                       for each in [path, *inside[:1000]])
        except OSError:
            return False
    from PySide6.QtCore import QStorageInfo
    kind = bytes(QStorageInfo(path).fileSystemType()).decode().lower()
    return kind.startswith(("nfs", "cifs", "smb", "afp", "9p", "webdav",
                            "davfs", "fuse.sshfs", "fuse.rclone",
                            "fuse.gvfs"))


class _LeftOut(Exception):
    """A step that is not to be run after all: `(kind, words)`, as in
    `Finding`."""

    def __init__(self, kind: str, words: str) -> None:
        super().__init__(kind, words)
        self.kind, self.words = kind, words


class _Stops(Exception):
    """A step that ends with an error. Its text is what the step said."""


class _Unknown(Exception):
    """Something above can't be worked out: `node_id`."""

    def __init__(self, node_id: str) -> None:
        super().__init__(node_id)
        self.node_id = node_id


class _Values(NamedTuple):
    """What the steps above give, for `prepare`: a cache, as far as that
    asks for one. As things were when the file was saved, or are `now`."""
    walk: "_Walk"
    now: bool

    def outputs_for(self, node_id: str) -> dict[str, Any]:
        return self.walk.value(node_id, self.now)


class _Walk:
    """One pass over the flow, from the top down. What was freed last goes
    first, so that few new results are held at once."""

    def __init__(self, path, graph: Graph, metas: dict[str, dict],
                 stamps: dict[str, tuple], made: dict[str, dict], registry,
                 report: Report, tell: Callable, quick: bool, own_code: bool,
                 began: float) -> None:
        self.path, self.graph, self.report, self.tell = path, graph, report, tell
        self.quick, self.own_code, self.began = quick, own_code, began
        self.in_file, self.stamps = metas, stamps
        self.metas = {n: m for n, m in metas.items() if n in graph.nodes}
        self.known = secrets.spelt(
            secrets.values(graph) | secrets.typed(graph)
            | frozenset(graph.secrets_seen))
        self.made = made
        self.judged = judge(graph, path, self.metas, made, registry)
        self.order = graph.topo_order()
        self.place = {n: i for i, n in enumerate(self.order)}
        self.readers = {n: readers(graph, n) for n in self.order}
        self.above: dict[str, set[str]] = {n: set() for n in self.order}
        for n, below in self.readers.items():
            for reader in below:
                self.above[reader].add(n)

        members, unsure = frame_members(graph)
        self.flags = RunFlags(graph, members)
        self.off: set[str] = set()
        for n in self.order:
            if not self.flags.active(n):
                self.off |= {n} | graph.downstream(n)
        for frame in unsure:
            report.notes.append(self.hide(
                f'The file does not say which steps are in the frame '
                f'"{frame.title}", which '
                f"{'waits to be asked' if frame.active else 'is switched off'}"
                f". They were checked like the others."))
        report.notes += [
            self.hide(f"A wire was left off, it no longer fits its steps: "
                      f"{line}") for line in graph.dropped_connections]

        #: {id: the ports whose value is another one now}
        self.moved: dict[str, set[str]] = {}
        #: {id: the steps the change in it begins at}
        self.starts: dict[str, list[str]] = {}
        #: steps whose value now can't be known, and which of them it began at
        self.dead: dict[str, list[str]] = {}
        self.stopped: set[str] = set()
        #: steps that did not write, and would have written something else
        self.unwritten: set[str] = set()
        self.waits: dict[str, str] = {}
        #: steps that may still read what is above them, and those of them
        #: that read what was there when the file was saved
        self.reading = set(self.order)
        self.reading_old = self.judged.suspect | {
            n for n in self.order if n not in self.metas
            and check_steps.hands_on(graph.nodes[n])}
        #: new values, for as long as there is something to read them, and
        #: the same for one step at a time: what something above that keeps
        #: no result gave when the file was saved
        self.new: dict[str, dict] = {}
        self.was: dict[str, dict] = {}
        #: what was read from the file: {id: (its outputs, their size)}
        self.loaded: "OrderedDict[str, tuple[dict, int]]" = OrderedDict()
        self.bytes_read = 0
        #: what each step read when it gave its result, as saved with it
        self.reads = cp.reads_by_name(graph, cp.saved_reads(path))
        #: {id: what a step that was run said of its result}: see Finding.ran
        self.ran: dict[str, dict] = {}
        self.written_by: dict[str, list[str]] = {}

    def hide(self, text: str) -> str:
        return secrets.hide_cut(text, self.known)

    def describe(self) -> None:
        """What the update did to the steps of this flow, for the report."""
        groups: dict[tuple, dict] = {}
        touched: set[str] = set()
        for n in self.order:
            if n in self.off:
                continue
            if (n in self.judged.suspect
                    or not touched.isdisjoint(self.graph.predecessors(n))):
                touched.add(n)
            if n in self.judged.copies:
                self.report.own_copies.append(n)
            if n not in self.judged.updated:
                continue
            node, made = self.graph.nodes[n], self.made.get(n, {})
            step = made.get("step") or ""
            groups.setdefault((node.type_id, step), {
                "type_id": node.type_id, "label": node.spec.label,
                "from": step, "to": node.spec.version,
                "says": [c.says for c in since(
                    node.type_id, step, made.get("flograph"),
                    node.spec.version)],
                "steps": []})["steps"].append(n)
        self.report.updated = list(groups.values())
        made_by = {self.made.get(n, {}).get("flograph")
                   for n in touched & self.metas.keys()
                   if not _is_from_here(self.graph.nodes[n],
                                        self.made.get(n, {}))}
        self.report.made_by = ", ".join(sorted(made_by - {None}, key=number))

    # ---------------------------------------------------------- the way down

    def go(self) -> None:
        self.written_by = self._files_in_common()
        below = {n: self.graph.successors(n) for n in self.order}
        for reader, writers in self.written_by.items():
            for writer in writers:
                below[writer] = below[writer] | {reader}
        left = dict.fromkeys(self.order, 0)
        for n in self.order:
            for m in below[n]:
                left[m] += 1
        ready = [n for n in reversed(self.order) if not left[n]]
        while ready:
            if self.quick and time.monotonic() - self.began > QUICK_S:
                raise _Ended(f"It took longer than {QUICK_S} seconds.")
            n = ready.pop()
            finding = self._visit(n)
            if finding is not None:
                self._say(finding)
            if n in self.metas or n in self.dead or not self.readers[n]:
                self._has_read(n)
            # else it keeps no result, and reads when something asks for it
            self._let_go()
            for m in sorted(below[n], key=self.place.get, reverse=True):
                left[m] -= 1
                if not left[m]:
                    ready.append(m)
        self._same_file()

    def _has_read(self, n: str) -> None:
        """This step will not read again; so nor will one above it that is
        only worked out for steps like this."""
        stack = [n]
        while stack:
            n = stack.pop()
            if n in self.reading:
                self.reading.remove(n)
                stack += [p for p in self.above[n] if p not in self.metas
                          and not self.readers[p] & self.reading]

    def _let_go(self, waiting: Iterable[str] = ()) -> None:
        """Drop the values nothing is left to read, but for `waiting`."""
        waiting = set(waiting)
        for held, left in ((self.new, self.reading),
                           (self.was, self.reading & self.reading_old)):
            for p in [p for p in held if not self.readers[p] & left
                      and not self.readers[p] & waiting]:
                del held[p]

    def _say(self, finding: Finding) -> None:
        for name in ("label", "what", "old", "new", "change", "words",
                     "reason", "not_written"):
            setattr(finding, name, self.hide(getattr(finding, name)))
        finding.ran = {
            n: {**said, "lost": [self.hide(line) for line in said["lost"]]}
            for n, said in finding.ran.items()}
        self.report.findings[finding.id] = finding
        self.tell({"event": "step", **asdict(finding)})

    def _finding(self, n: str, state: str, **said) -> Finding:
        node = self.graph.nodes[n]
        return Finding(n, node.label, node.type_id, state,
                       waits_for=self.waits.get(n, ""), ran=self._was_run(n),
                       **said)

    def _was_run(self, n: str) -> dict[str, dict]:
        found, stack, seen = {}, [n], {n}
        while stack:
            p = stack.pop()
            if p in self.ran:
                found[p] = self.ran[p]
            without = self.above[p] - seen - self.metas.keys()
            seen |= without
            stack += without
        return found

    def _label(self, n: str) -> str:
        return self.graph.nodes[n].label

    def _leave(self, n: str, kind: str, words: str,
               because: Iterable[str] = ()) -> Finding:
        """This step's value is not known, nor is what is below it."""
        self.dead[n] = list(because) or [n]
        if check_steps.acts(self.graph.nodes[n]):
            self.unwritten.add(n)
        return self._finding(n, "unchecked", kind=kind, reason=words,
                             because=list(because))

    def _below(self, n: str, above: Iterable[str]) -> Finding:
        roots = list(dict.fromkeys(
            root for p in sorted(above, key=self.place.get)
            for root in self.dead[p]))
        why = ("now stops with an error" if roots[0] in self.stopped
               else "could not be checked")
        return self._leave(n, "below",
                           f"comes after {self._label(roots[0])}, which {why}",
                           roots)

    def _ends(self, n: str, exc: _Stops) -> Finding:
        self.dead[n] = [n]
        self.stopped.add(n)
        starts = self.starts.get(n, [])
        # what a step says is wrong with a value has that value in it
        told = "" if self._keeps_quiet(n) else str(exc).strip()
        return self._finding(
            n, "stops", began=n in starts, because=starts,
            reason=f"now stops with an error{': ' * bool(told)}{told}")

    def _keeps_quiet(self, n: str) -> bool:
        """Whether this step, or one it reads, is set to keep its output out
        of the file. Then none of it goes into the report either."""
        return any(self.graph.nodes[p].drop_output
                   for p in (n, *self.above[n]))

    # --------------------------------------------------------------- one step

    def _visit(self, n: str) -> Optional[Finding]:
        """What became of this step's result. None for one that has none in
        the file, and that nothing needs to be said about."""
        if n in self.dead:
            return None             # said already, when it was asked for
        node = self.graph.nodes[n]
        if n in self.off:
            return self._finding(n, "off", reason=(
                "comes after a step that is switched off"
                if self.flags.active(n) else "is switched off"))
        if node.frozen and n in self.metas and not node.bypassed:
            if n in self.judged.pinned:
                made = self.made.get(n, {})
                says = " ".join(c.says for c in since(
                    node.type_id, made.get("step"), made.get("flograph"),
                    node.spec.version))
                return self._finding(
                    n, "frozen", kind="corrected" * bool(says),
                    reason="is frozen, so it keeps the result that "
                    f"{self._edition(n)} gave" + (
                        f". To get the corrected one, unfreeze it and run it. "
                        f"What was corrected: {says.removesuffix('.')}"
                        if says else ""))
            return self._finding(n, "same")

        moved = self._moved_above(n)
        dead = [p for p in self.above[n] if p in self.dead]
        suspect = n in self.judged.suspect
        if moved or dead or suspect:
            self.waits[n] = (
                n if self.flags.manual(n) and not node.bypassed else
                next((self.waits[p] for p in (*moved, *dead)
                      if self.waits.get(p)), ""))
        if n in self.judged.out_of_date:
            return self._leave(n, "earlier", self.judged.out_of_date[n])
        if n not in self.metas and self._problem(n):
            self.dead[n] = [n]
            return None             # it can't have had a result
        before = self.graph.order_sources(n)
        dead += [p for p in before if p in self.stopped]
        if dead:
            return self._below(n, dead)
        for w in before:
            if w in self.unwritten:
                return self._leave(n, "below", f"runs after {self._label(w)}, "
                                   "which was not run for this check", [w])
        for w in self.written_by.get(n, ()):
            if w in self.unwritten:
                return self._leave(n, "below", "reads a file that "
                                   f"{self._label(w)} writes, which was not "
                                   "run for this check", [w])
        try:
            if not moved and not suspect:
                if (node.type_id == check_steps.RUN_FLOW and n in self.metas
                        and self.made.get(n, {}).get("flograph")
                        != self.report.version):
                    # the steps inside may have been updated as well, and
                    # this file has nothing of theirs
                    self._ask(n, now=True)
                return self._finding(n, "same") if n in self.metas else None
            if n in self.metas or (check_steps.hands_on(node) and moved
                                   and not suspect):
                return self._work_out(n, moved, suspect)
            # Nothing to compare with. It runs when something below asks.
            self._ask(n, now=True)
            if check_steps.hands_on(node):
                self.unwritten.add(n)
            if moved:
                self.moved[n] = {p.name for p in node.spec.outputs}
                self.starts[n] = self._starts_of(moved)
            if not self.readers[n]:
                return self._leave(n, "unreadable",
                                   "keeps no result to compare with")
            return None
        except _LeftOut as exc:
            return self._leave(n, exc.kind, exc.words)
        except _Unknown as exc:
            return self._below(n, [exc.node_id])
        except _Stops as exc:
            if n not in self.metas and self._never_could(n):
                self.dead[n] = [n]
                return None
            return self._ends(n, exc)

    def _never_could(self, n: str) -> bool:
        """Whether a step's settings could not be filled in when the file was
        saved either. So that it stops is nothing new."""
        try:
            self._ask(n, now=False)
        except _Stops:
            return True
        except (_LeftOut, _Unknown):
            pass
        return False

    def _edition(self, n: str) -> str:
        made, node = self.made.get(n, {}), self.graph.nodes[n]
        return (f"{node.spec.label} {made['step']}" if made.get("step")
                else f"flograph {made.get('flograph')}")

    def _moved_above(self, n: str) -> list[str]:
        """The steps above whose value, as this step reads it, is another."""
        moved = {}
        for port in self.graph.nodes[n].spec.inputs:
            conn = self.graph.input_connection(n, port.name)
            if conn and conn.src_port in self.moved.get(conn.src_node, ()):
                moved[conn.src_node] = None
        for p in self.graph.report_sources(n):
            if p in self.moved:
                moved[p] = None
        named = [p for p in self.graph.var_sources(n) if p in self.moved]
        if named and self._other_settings(n, named):
            moved.update(dict.fromkeys(named))
        return list(moved)

    def _other_settings(self, n: str, named: list[str]) -> bool:
        """Whether a `${name}` in this step stands for something else now. A
        step that sets variables sets several, and this one may read none of
        those that moved."""
        if any(p not in self.metas for p in named):
            return True
        try:
            return (varsubst.resolve(self.graph, n, _Values(self, False))[0]
                    != varsubst.resolve(self.graph, n, _Values(self, True))[0])
        except _Ended:
            raise
        except Exception:
            return True

    def _starts_of(self, moved: Iterable[str]) -> list[str]:
        return list(dict.fromkeys(
            start for p in moved for start in self.starts.get(p, ())))

    def _work_out(self, n: str, moved: list[str], suspect: bool) -> Finding:
        """Run the step, and compare with what it gave before."""
        node = self.graph.nodes[n]
        self.starts[n] = above = self._starts_of(moved)
        was = stopped = found = None
        if suspect:
            # On what it was given then. If that alone comes out different,
            # this is where the change begins.
            try:
                was = self._run(n, now=False)
                found = self._compare(self._old(n), was)
                began = _differ(found)
            except _Stops as exc:
                stopped, began = exc, True
            if began:
                self.starts[n] = [n, *above]
        if moved:
            if stopped is not None:
                # it may well not stop on what it is given now; if it does,
                # that is no fault of the steps above
                self.starts[n] = [n]
            new, found = self._run(n, now=True), None
            if above and was is not None and not _differ(
                    self._compare(was, new)):
                self.starts[n] = [s for s in self.starts[n] if s not in above]
        elif stopped is not None:
            raise stopped
        else:
            new = was
        del was
        old = self._old(n)
        if found is None:
            found = self._compare(old, new)
        ports = {port for port, d in found.items() if not d.strict}
        ports |= {c.src_port for c in self.graph.out_connections(n)
                  if not is_flow(c.src_port) and c.src_port not in old}
        if ports and not check_steps.hands_on(node) and self._is_own(n):
            again = _what_matters(
                self._compare(new, self._run(n, now=True)).values())
            if again is not None and again.kind == "moved":
                raise _LeftOut("random", "gives a different answer each time")

        handed = check_steps.hands_on(node) and not node.bypassed
        # One that adds its rows to a file has added these: that the step was
        # updated is no reason to have them there twice.
        updated = n in self.judged.updated and not (
            handed and check_steps.adds(node, self._settings(n)))
        if handed and (ports or updated):
            self.unwritten.add(n)
        if ports:
            self.moved[n] = ports
            self.new[n] = new
        most = _what_matters(found.values())
        if most is None:
            if handed and updated:
                return self._finding(
                    n, "unchecked", kind="outside", reason="has been updated, "
                    "and what it writes was not compared")
            return self._finding(n, "same")
        starts = self.starts[n]
        if most.kind == "unsure":
            return self._finding(
                n, "unchecked", kind="unreadable", because=starts,
                reason=_after_its_name(most.words)
                or "gives something that can't be compared")
        quiet = self._keeps_quiet(n) if handed else node.drop_output
        words = "Its result is another one." if quiet else most.words
        if n in starts and (loose := self._loose_above(n)):
            words = (f"{words} The change begins here or in "
                     f"{' or '.join(map(self._label, loose))}, which "
                     f"{'keeps' if len(loose) == 1 else 'keep'} no "
                     f"result.").strip()
        shown = {} if quiet else {
            "what": most.what, "old": most.old, "new": most.new,
            "change": most.change}
        return self._finding(
            n, "moved", began=n in starts, held=most.kind != "moved",
            words=words, because=starts, **shown,
            not_written=self._target(n) if handed else "")

    def _compare(self, old: dict, new: dict) -> dict[str, Difference]:
        return _compare(old, new, self.hide)

    def _loose_above(self, n: str) -> list[str]:
        """The updated steps above this one with nothing between that keeps a
        result, so that the change may have come from there."""
        found, stack, seen = [], [n], {n}
        while stack:
            for p in self.above[stack.pop()] - seen:
                seen.add(p)
                if p in self.judged.suspect and p not in self.metas:
                    stack.append(p)
                    if not self._as_ever(p):
                        found.append(p)
        return sorted(found, key=self.place.get)

    def _as_ever(self, p: str) -> bool:
        """Whether a step that keeps no result is suspect only for what is
        above it."""
        return p not in self.judged.updated | self.judged.copies and any(
            q in self.judged.suspect and q not in self.metas
            for q in self.above[p])

    # ----------------------------------------------------------- running a step

    def _old(self, n: str) -> dict:
        """What the step gave before. For one that hands its input on, whose
        own result was not saved, that is what the input was."""
        if n in self.metas:
            return self._saved(n)
        return self._run(n, now=False)

    def _problem(self, n: str) -> Optional[str]:
        """Why the engine would not start this step, as the flow stands."""
        node = self.graph.nodes[n]
        for port in node.spec.inputs:
            if not port.optional and self.graph.input_connection(
                    n, port.name) is None:
                return f"its input {port.name!r} is not connected"
        if node.bypassed:
            return None
        problem = required_problem(node) or var_problem(self.graph, n)
        return problem and problem.removeprefix("not configured: ")

    def _is_own(self, n: str) -> bool:
        node = self.graph.nodes[n]
        reason = check_steps.left_out(node, node.params)
        return reason is not None and reason[0] == "own-code"

    def _ask(self, n: str, now: bool) -> None:
        """Whether the step may run at all; _LeftOut says why not."""
        node = self.graph.nodes[n]
        if node.bypassed or check_steps.hands_on(node):
            return
        if uses_env(node):
            raise _LeftOut("secret", "reads your .env file")
        self._bring(n, now, only=self.graph.var_sources(n))
        try:
            params, _named = varsubst.resolve(self.graph, n, _Values(self, now))
        except VariableError as exc:
            raise _Stops(str(exc)) from None
        wired = [p.name for p in node.spec.inputs
                 if self.graph.input_connection(n, p.name) is not None]
        reason = check_steps.left_out(node, params, wired)
        if reason is None:
            return
        if reason[0] == "file" and check_steps.reads_again(node):
            if wired or check_steps.files_of(node, params) is not None:
                return      # `_same_files` says, once it has its inputs
            if check_steps.on_the_web(node, params):
                reason = "file", check_steps.WEB
        if reason[0] == "own-code" and self.own_code:
            if check_steps.may_send(node):
                reason = "own-code", (f"{check_steps.OWN_CODE}, which may send "
                                      f"something or change a database")
            elif check_steps.may_write(node, params):
                reason = "own-code", (f"{check_steps.OWN_CODE}, which may "
                                      f"write files")
            elif sources.tracks(node):
                reason = "file", "reads a file"
            else:
                return
        raise _LeftOut(*reason)

    def _run(self, n: str, now: bool) -> dict[str, Any]:
        """The step's outputs with this flograph, on what is above it now or
        on what was there when the file was saved."""
        self._bring(n, now)
        return self._outputs(n, now)

    def _bring(self, n: str, now: bool,
               only: Optional[Iterable[str]] = None) -> None:
        """Have what this step reads and keeps no result worked out again,
        from the top down. In a loop: there can be hundreds in a row."""
        need: dict[str, None] = {}
        stack = list(self.above[n] if only is None else only)
        while stack:
            p = stack.pop()
            if p in self.metas or p in need or p in self._held(p, now):
                continue
            need[p] = None
            stack.extend(self.above[p])
        todo = sorted(need, key=self.place.get)
        for i, p in enumerate(todo):
            try:
                self._held(p, now)[p] = self._outputs(p, now)
            except _LeftOut as exc:
                self._say(self._leave(p, exc.kind, exc.words))
            except _Stops as exc:
                self._say(self._ends(p, exc))
            except _Unknown as exc:
                self._say(self._below(p, [exc.node_id]))
            if p in self.dead:
                raise _Unknown(p)
            if p in self.new:
                self._has_read(p)
            self._let_go((n, *todo[i + 1:]))

    def _held(self, p: str, now: bool) -> dict[str, dict]:
        """Where a value that is not in the file is kept."""
        return self.new if now or p not in self.moved else self.was

    def value(self, p: str, now: bool) -> dict[str, Any]:
        """What this step above gives, for `_Values`."""
        if p in self.dead:
            raise _Unknown(p)
        if p in self.metas and not (now and p in self.moved):
            try:
                return self._saved(p)
            except _LeftOut as exc:
                self._say(self._leave(p, exc.kind, exc.words))
                raise _Unknown(p) from None
        return self._held(p, now)[p]

    def _outputs(self, n: str, now: bool) -> dict[str, Any]:
        node, values = self.graph.nodes[n], _Values(self, now)
        problem = self._problem(n)
        if problem:
            raise _Stops(problem)
        self._ask(n, now)
        self._room_for(n, now)
        if node.bypassed or check_steps.hands_on(node):
            given = {}
            for port in node.spec.inputs:
                conn = self.graph.input_connection(n, port.name)
                given[port.name] = conn and values.outputs_for(
                    conn.src_node).get(conn.src_port)
            if node.bypassed:
                return bypass_outputs(node, given)
            return {node.spec.outputs[0].name: check_steps.handed_on(
                node, node.params, given[node.spec.inputs[0].name])}
        try:
            params, variables, inputs, _sources = prepare(
                self.graph, n, values)
        except VariableError as exc:
            raise _Stops(str(exc)) from None
        except NoValue as exc:
            raise _Unknown(exc.args[0]) from None
        params, inputs, led = places.settle(
            node, params, inputs, self.graph.place, self.reads.get(n))
        files = self._same_files(n, params, inputs, now)
        known = set(map(_place, files))
        reading = sources.Reading([], goes_by=functools.partial(
            dated.parts, node.type_id, params, inputs),
            order=self.graph.date_order)
        reading.go_by(led)
        lost = Lost()
        outcome: dict[str, Any] = {}
        signals = WorkerSignals()
        signals.finished.connect(
            lambda _n, outputs, _s: outcome.update(outputs=outputs))
        signals.failed.connect(lambda _n, error: outcome.update(error=error))
        NodeRunnable(n, node.source, params, inputs, list(node.spec.outputs),
                     CancellationToken(), signals, variables=variables,
                     reading=reading, lost=lost).run()
        # before anything is made of what it gave, or of why it stopped
        self._unchanged(files)
        error = outcome.get("error")
        if error is not None:
            if error.exc_type == "MemoryError":
                raise _LeftOut("size", "needs more memory than there is")
            if known and issubclass(getattr(builtins, error.exc_type, Exception),
                                    OSError):
                raise _LeftOut("file", "reads a file that can't be opened "
                               "just now")
            raise _Stops(error.by_hand or error.message)
        # only now does it show whether a wired "today" was in it
        record = reading.record()
        if len(sources.outside(record)) > len(sources.files(record)):
            raise _LeftOut("date", "goes by today's date")
        if not known.issuperset(map(_place, sources.files(record))):
            raise _LeftOut("file", "reads a file")
        if now or n not in self.moved:
            self.ran[n] = {"lost": cp.lost_without_cells(
                               self.graph, n, lost.lines()),
                           "order": next(iter(reading.went_by), "")}
        return outcome["outputs"]

    def _same_files(self, n: str, params: Mapping[str, Any],
                    inputs: Mapping[str, Any], now: bool) -> list[dict]:
        """Whether a step that reads files may do so again: only if they are
        the ones its result is from. Then it returns what it read of them;
        _LeftOut says why not."""
        node = self.graph.nodes[n]
        if not check_steps.reads_again(node):
            return []
        named = check_steps.files_of(node, params, inputs)
        if named is None:
            raise _LeftOut("file", check_steps.WEB if check_steps.on_the_web(
                node, params, inputs) else "reads a file")
        if not named:
            return []
        record = self.reads.get(n)
        files = sources.files(record)
        known = set(map(_place, files))
        if self.quick and any(map(far_away, known.union(named))):
            raise _LeftOut("file", "reads a file that is on a network drive, "
                           "or has yet to be downloaded")
        for path in named:
            if _place({"path": path}) not in known:
                raise _LeftOut("file", "reads another file now than the one "
                               f"its result is from: {path}" if known else
                               "reads a file, and it isn't known whether that "
                               "is still as it was")
        if len(sources.outside(record)) > len(files):
            raise _LeftOut("date", "goes by today's date")
        self._unchanged(files)
        size = sum(read["sig"][0] for read in files if len(read["sig"]) > 1
                   and all(isinstance(each, int) for each in read["sig"][:2]))
        self._room_for(n, now, size)
        self.bytes_read += size
        return files

    def _unchanged(self, files: list[dict]) -> None:
        """_LeftOut unless they are as they were. It is asked before a step
        reads them and once more after, and nothing is remembered: a check
        can take minutes, and a new file can come in meanwhile."""
        state, missing = sources.compare({"reads": files})
        if missing:
            raise _LeftOut("file", "reads a file that isn't there now")
        if state != sources.SAME:
            raise _LeftOut("file", "reads a file that has changed since")

    def _room_for(self, n: str, now: bool, load: int = 0) -> None:
        """Leave out a step that is too big. The file says how big each
        result is and how long it took. `load` is what else it has to read."""
        meta = self.metas.get(n, {})
        size = meta.get("bytes") or 0
        owners = {self._owner(p)[0] for p in (*self.above[n], n)
                  if p in self.metas and not (now and p in self.moved)}
        load += sum(self.in_file[o].get("bytes") or 0 for o in owners
                    if o in self.in_file and o not in self.loaded)
        if self.quick and (
                (meta.get("wall_time") or 0) > QUICK_STEP_S
                and not check_steps.hands_on(self.graph.nodes[n])
                or self.bytes_read + load > QUICK_READ):
            raise _LeftOut("size", "is too big to check by itself")
        free = read_memory()[2]
        need = load + 2 * size      # the new result, and comparing the two
        if free and need > SHARE * free:
            raise _LeftOut("size", "needs about "
                           f"{max(1, round(need / 2 ** 30))} GB of memory, "
                           "and that is not to spare")

    # ----------------------------------------------------- what is in the file

    def _owner(self, n: str) -> tuple[str, Optional[str], Optional[str]]:
        """`(where the value is stored, its port there, its name here)`. A
        step that hands on what it was given is saved as another name for it."""
        port = name = None
        met: set[str] = set()       # in a damaged file, one can name itself
        while n not in met and cp.is_alias(self.in_file.get(n, {})):
            met.add(n)
            alias = self.in_file[n]["alias"]
            n, port, name = alias["node"], alias["port"], name or alias["as"]
        return n, port, name

    def _saved(self, n: str) -> dict[str, Any]:
        owner, port, name = self._owner(n)
        if owner in self.loaded:
            self.loaded.move_to_end(owner)
            outputs = self.loaded[owner][0]
        else:
            self._same_file()
            size = self.in_file.get(owner, {}).get("bytes") or 0
            while self.loaded and size + sum(
                    s for _o, s in self.loaded.values()) > KEEP:
                self.loaded.popitem(last=False)
            try:
                outputs = cp.load_outputs(self.path, owner)
            except Exception:
                self._same_file()
                raise _LeftOut("unreadable", "has a saved result that can't "
                               "be read") from None
            self.loaded[owner] = outputs, size
            self.bytes_read += size
        return outputs if port is None else {name: outputs[port]}

    def _same_file(self) -> None:
        """End the check if the results in the file are not the ones it began
        with. A window that saves them again as they are changes nothing."""
        try:
            os.stat(self.path)
            now = cp.stored_stamps(self.path)
        except OSError:
            raise _Ended("The file can't be read any more.") from None
        if now is self.stamps:
            return
        for n, (stamp, made) in self.stamps.items():
            there = now.get(n)
            if there is None or (stamp != there[0] if stamp and there[0]
                                 else made != there[1]):
                raise _Ended(SAVED_OVER)
        self.stamps = now

    # ------------------------------------------- steps joined by a file

    def _settings(self, n: str) -> dict[str, Any]:
        """A step's settings, with its `${name}`s filled in if that takes no
        running."""
        node = self.graph.nodes[n]
        if not uses_env(node) and all(
                p in self.metas for p in self.graph.var_sources(n)):
            try:
                return varsubst.resolve(self.graph, n, _Values(self, False))[0]
            except _Ended:
                raise
            except Exception:
                pass
        return node.params

    def _target(self, n: str) -> str:
        return check_steps.writes_to(self.graph.nodes[n], self._settings(n))

    def _files_in_common(self) -> dict[str, list[str]]:
        """`{a step that reads a file: the steps in this flow that write it}`.
        No wire says so, but what is below the second hangs on the first."""
        spot = functools.partial(places.full, place=self.graph.place)
        written = {n: spot(target) for n in self.order
                   if sources.writes_files(self.graph.nodes[n].spec)
                   and (target := self._target(n))}
        if not written:
            return {}
        found: dict[str, list[str]] = {}
        for n in self.order:
            node = self.graph.nodes[n]
            if not sources.tracks(node) or n in written:
                continue
            # what it read last time, and what it is set to read
            reads = [*sources.files(self.reads.get(n)), *(
                {**read, "path": spot(read["path"])} for read
                in sources.planned(node, self._settings(n),
                                   self._wired_text(n)))]
            for w, target in written.items():
                if any(sources.overlaps(read, target) for read in reads) \
                        and not self._leads_to(n, w, found):
                    found.setdefault(n, []).append(w)
        return found

    def _wired_text(self, n: str) -> dict[str, Any]:
        """What comes in by wire and may be a path: short, so little to read."""
        given = {}
        for port in self.graph.nodes[n].spec.inputs:
            conn = self.graph.input_connection(n, port.name)
            if conn and (self.metas.get(conn.src_node, {}).get("bytes")
                         or 2 ** 20) < 2 ** 16:
                try:
                    given[port.name] = self._saved(
                        conn.src_node).get(conn.src_port)
                except _LeftOut:
                    pass
        return given

    def _leads_to(self, start: str, end: str,
                  joined: dict[str, list[str]]) -> bool:
        """Whether `end` is below `start`, going by wires and by the files
        found so far. A log that is read and then added to must not make the
        flow go round in a circle."""
        stack, seen = [start], set()
        while stack:
            n = stack.pop()
            if n == end:
                return True
            if n not in seen:
                seen.add(n)
                stack.extend(self.graph.successors(n))
                stack.extend(r for r, writers in joined.items()
                             if n in writers)
        return False


def _compare(old: dict, new: dict,
             hide: Optional[Callable[[str], str]] = None,
             ) -> dict[str, Difference]:
    """`compare_outputs`, of what is in the file and what a step gives now."""
    old, new = _as_given(old), _as_given(new)
    found = compare_outputs(old, new, hide)
    for port, difference in found.items():
        if not difference.strict:
            # what was saved and read back can differ from a value that never
            # was, and that is not the step's doing
            stored = _as_stored(new[port])
            if stored is not new[port]:
                found[port] = compare(old[port], stored, hide)
    return found


def _differ(found: dict[str, Difference]) -> bool:
    return not all(d.strict for d in found.values())


def _as_given(outputs: dict) -> dict:
    """The outputs without what the engine writes on the result of a Table
    that is fed by another step. Only a run through the engine does, and what
    is worked out from that table has it as well."""
    given = dict(outputs)
    for port, value in outputs.items():
        if "from_input" in (getattr(value, "attrs", None) or ()):
            given[port] = value = value.copy(deep=False)
            value.attrs = {name: said for name, said in value.attrs.items()
                           if name != "from_input"}
    return given


def _as_stored(value: Any) -> Any:
    """A value as it would come back from the file."""
    try:
        if hasattr(value, "iloc"):
            return normalize_strings({"": value})[""]
        held = io.BytesIO()
        cp._dump(value, held)
        held.seek(0)
        return normalize_strings({"": cp._load(held)})[""]
    except Exception:
        return value


def _what_matters(found: Iterable[Difference]) -> Optional[Difference]:
    """Of the differences in a step's outputs, the one to show. If there is
    one with figures to it, that: a card gives its page as well."""
    kinds = ("moved", "unsure", "held")
    return min((d for d in found if not d.strict), key=lambda d: (
        kinds.index(d.kind) if d.kind in kinds else 3, not (d.old or d.new)),
        default=None)


def _place(read: dict) -> str:
    """Where a read is, spelled one way."""
    return os.path.normcase(os.path.abspath(os.path.expanduser(read["path"])))


def _after_its_name(words: str) -> str:
    return words[:1].lower() + words[1:].rstrip(".")
