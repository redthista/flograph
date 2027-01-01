"""Saving a flow whose file somebody else may have saved meanwhile: a colleague
on a shared drive, or a second window on this PC (flograph issue #239).

The file is compared twice with what the window knows of it: before anything
is written, and again just before it is replaced (`container.BundleWriter`).
If somebody saved it, nothing is written yet. What they made of the flow and
typed into it is never merged with this window's, so where that is different
the user is asked (`ui.keeping`). Their results are taken over
(`engine.take_over`), and then the window saves once more.

Reads and writes files, so it runs on a thread, and it is Qt-free.
"""
from __future__ import annotations

import errno
import os
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from flograph.core import container
from flograph.core.container import (
    LeftAlone, NotThere, ProjectFile, SavedMeanwhile, Stamp)

from . import cache_persistence
from .cache import Stored
from .cache_persistence import ProjectSavePlan

#: How often a save starts over because the file was saved again while it was
#: writing, before it says that somebody is busy with the file.
TRIES = 5

#: Windows says so once of a drive on the network that was away, and finds it
#: again for whoever looks next: ERROR_UNEXP_NET_ERR, _NETNAME_DELETED,
#: _SEM_TIMEOUT, _NETWORK_UNREACHABLE.
_DROPPED = frozenset({59, 64, 121, 1231})

#: (step, where its result should be), of results that are not there
Gone = frozenset[tuple[str, Stored]]


class TheirResults(LeftAlone):
    """Somebody else saved the file, or results that this window never read
    into memory are not where they were. What the file has now is to be taken
    over first."""

    def __init__(self, file: Optional[ProjectFile], gone: Gone,
                 stamp: Optional[Stamp] = None) -> None:
        super().__init__("The file was saved by somebody else meanwhile.")
        #: None if there is no file any more to take anything from
        self.file, self.gone = file, gone
        #: the state it is in, None if it isn't the one to be saved over
        self.stamp = stamp


class OtherSettings(TheirResults):
    """And with other settings than this window's, or it can't be told: it is
    damaged, or has only arrived in part. Then there are no `differs`."""

    def __init__(self, file: ProjectFile, gone: Gone, stamp: Stamp,
                 differs: "Optional[Differences]") -> None:
        super().__init__(file, gone, stamp)
        self.differs = differs


class AlreadyThere(SavedMeanwhile):
    """With what was taken over from it, this window has nothing that the file
    doesn't have: there is nothing to write."""


@dataclass(frozen=True)
class Saved:
    """The file is in place."""

    stamp: Stamp
    #: a folder with results lay beside it, as flograph kept them once
    folded: bool = False


def save(path: str, plan: ProjectSavePlan, *,
         expected: Optional[Stamp] = None, taken_over: bool = False,
         skipped: "Optional[list[str]]" = None,
         patience: float = container.SWAP_PATIENCE_S,
         **options: Any) -> Saved:
    """`cache_persistence.write_project`, if the file at `path` may go.

    `expected` is the state it was in when this window last had to do with it,
    None for one it is only now given. `taken_over` says that this `plan` has
    what somebody else saved in it: then nothing is written that is there
    already.

    Raises a `LeftAlone`, or NotThere, ReadOnly, FileInUse or another OSError,
    and then the file is as it was.
    """
    try:
        for _ in range(TRIES):
            container.refuse_read_only(path)
            now = expected and _may_go(path, plan, expected, taken_over,
                                       patience)
            if gone := only_there(plan):
                raise TheirResults(_file_of(gone, patience), gone)
            stamps: list[Stamp] = []
            folded = cache_persistence.lies_beside(path)
            try:
                cache_persistence.write_project(
                    path, plan, expected=now, stamps=stamps, skipped=skipped,
                    patience=patience, **options)
            except SavedMeanwhile:
                # While this was being written. The next look says by whom.
                if skipped is not None:
                    skipped.clear()
                continue
            return Saved(stamps[0], folded)
    except NotThere:
        raise
    except OSError as exc:
        # in a Save As it can be the drive that is copied from
        dropped = (expected is not None
                   and getattr(exc, "winerror", None) in _DROPPED)
        if container.folder_is_there(path) and not dropped:
            raise
        problem = NotThere(path)
        problem.folder = problem.folder and not dropped
        raise problem from exc
    raise in_use(path)


def in_use(path: str) -> container.FileInUse:
    return container.FileInUse(errno.EACCES, os.strerror(errno.EACCES), path)


def _may_go(path: str, plan: ProjectSavePlan, expected: Stamp,
            taken_over: bool, patience: float) -> Stamp:
    """The state the file is in, if this may take its place."""
    try:
        file = ProjectFile(path, patience, whole=False)
    except FileNotFoundError as exc:
        raise NotThere(path) from exc
    now, known = container.stamp(file), plan.defaults
    mine = container.flow_in(container.as_written(plan.project))
    if now.is_same(expected):
        if taken_over and is_same_flow(mine, now.flow, known) and (
                cache_persistence.has_all_results(file, plan)):
            raise AlreadyThere(now)
        return now
    gone, readable = only_there(plan), cache_persistence.is_listed(file)
    if not readable or not (
            is_same_flow(mine, now.flow, known)
            or is_same_flow(expected.flow, now.flow, known)
            # all there is of a file that a recovery copy tells of
            or now.settings == expected.settings != ""):
        raise OtherSettings(file, gone, now, differences(
            mine, now.flow, known) if readable and now.flow else None)
    raise TheirResults(file, gone, now)


def only_there(plan: ProjectSavePlan) -> Gone:
    """The results that aren't in memory, and no longer in the file where they
    should be."""
    files: "dict[str, Optional[dict]]" = {}
    gone = set()
    for node_id, entry, *_ in plan.blobs:
        where = entry.stored
        if entry.resident or where is None:
            continue
        if where.path not in files:
            files[where.path] = _results_in(where.path)
        listed = files[where.path]
        if listed is None:
            continue
        there = listed.get(where.node_id)
        if there is None or not where.is_as_described(*there):
            gone.add((node_id, where))
    return frozenset(gone)


def _file_of(gone: Gone, patience: float) -> Optional[ProjectFile]:
    """The file they were in, as it is now."""
    for path in dict.fromkeys(where.path for _step, where in gone):
        try:
            return ProjectFile(path, patience, whole=False)
        except OSError:
            continue
    return None


def _results_in(path: str) -> Optional[dict]:
    """None for a file that is only in use: the save waits for that."""
    try:
        return cache_persistence.stored_stamps(path)
    except OSError:
        return None if container.folder_is_there(path) else {}


# ------------------------------------------------------------ what is different

@dataclass(frozen=True)
class Differences:
    """Between two versions of a flow, as far as somebody is told of it."""

    #: ids of steps that both have, with other settings
    steps: tuple[str, ...] = ()
    #: ids of steps that only this window has
    only_here: tuple[str, ...] = ()
    #: of steps that only the file has: what each is called there, or what
    #: kind of step it is
    only_there: tuple[str, ...] = ()
    #: titles of pages that aren't the same, or that one of them doesn't have
    pages: tuple[str, ...] = ()
    #: they don't read 03/04/2026 as the same day
    dates: bool = False
    #: where names without a folder start in the file and here, if that isn't
    #: one folder. "" is the flow's own
    starts: tuple[str, ...] = ()


#: What a step is like on the canvas. Everything else in it is a setting.
_LOOK = frozenset({
    "pos", "canvas", "locked", "preview", "port_labels", "flow_pins",
    "ports_collapsed", "color", "compact_view", "mark", "mark_text",
    "mark_image", "z"})


def is_same_flow(one: Optional[dict], other: Optional[dict],
                 defaults: Mapping[str, dict]) -> bool:
    """Whether two flows, as `container.flow_in` gives them, are the same to
    flograph. `defaults` as in a ProjectSavePlan. None is like no other: that
    one can't be read."""
    return None not in (one, other) and (
        _filled_in(one, other, defaults) == _filled_in(other, one, defaults))


def _filled_in(flow: dict, other: dict, defaults: Mapping[str, dict]) -> dict:
    """`flow`, with what only the `other` says and nobody has set: a setting
    that a newer edition of the step has, and the order of dates and where
    names without a folder start, which are put in as a flow without them is
    opened or saved."""
    steps = dict(flow["nodes"])
    for step, node in flow["nodes"].items():
        there = other["nodes"].get(step, {})
        if there.get("type") != node.get("type"):
            continue
        here, known = node.get("params", {}), defaults.get(step, {})
        added = {name: value for name, value in there.get("params", {}).items()
                 if name not in here and name in known
                 and value == container.in_short(known[name])}
        steps[step] = {**node, "params": {**here, **added}}
    return {**flow, "nodes": steps,
            **{name: flow.get(name, other.get(name))
               for name in ("date_order", "starts_from")}}


def differences(mine: dict, theirs: dict,
                defaults: Mapping[str, dict]) -> Differences:
    """Of two flows as `container.flow_in` gives them. Empty where only the
    canvas or the wires are not the same."""
    mine, theirs = (_filled_in(mine, theirs, defaults),
                    _filled_in(theirs, mine, defaults))
    here, there = mine["nodes"], theirs["nodes"]
    starts = theirs.get("starts_from") or "", mine.get("starts_from") or ""
    pages, other = mine["pages"], theirs["pages"]
    return Differences(
        tuple(n for n in here if n in there
              and _settings(here[n]) != _settings(there[n])),
        tuple(n for n in here if n not in there),
        tuple(str(node.get("label") or node.get("type") or "")
              for n, node in there.items() if n not in here),
        tuple(str((pages.get(p) or other[p]).get("title") or "")
              for p in {**pages, **other} if pages.get(p) != other.get(p)),
        mine.get("date_order") != theirs.get("date_order"),
        starts if starts[0] != starts[1] else ())


def _settings(node: dict) -> dict:
    return {key: value for key, value in node.items() if key not in _LOOK}
