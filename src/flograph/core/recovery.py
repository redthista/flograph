"""A copy of unsaved work, kept where a crash cannot lose it (flograph
issue #1).

While a flow has unsaved changes, the window keeps the latest graph in one
small file under ``<user dir>/recovery/``. Saving, undoing back to the saved
state, or closing the window removes it, so a file still there when flograph
starts belongs to a session that ended without any of those.

It holds the graph, and in its first line what the project's file was when it
was opened (`container.Stamp`). Results are left to that file: restoring reads
whichever of them still match the recovered graph, the way opening does. The
undo history is not kept.

Never the project file: a recovery copy is only ever offered, and nothing
here writes to anything the user saved.

Qt-free. The window's half — when to write, and the question asked at the
next start — is ``ui.recovery``.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, Optional

from flograph.paths import user_data_dir

from . import container

FORMAT = 1

#: flow-<pid>-<when that process started, ms>-<random>.json. The first two
#: say whose it is without opening it: a file whose process is still running
#: is another window's work in progress, not something left behind.
_NAME = re.compile(r"flow-(\d+)-(\d+)-[0-9a-f]+\.json(\.tmp)?$")

#: Process ids are reused, so the start time has to agree too. Loosely: some
#: systems work it out from the clock, which can be put right in between.
_SAME_START_S = 5.0


def recovery_dir() -> Path:
    return user_data_dir() / "recovery"


def _started_ms(pid: int) -> Optional[int]:
    """When a running process started, or None if there is no such process."""
    import psutil
    try:
        process = psutil.Process(pid)
        if sys.platform != "win32" and (
                process.status() == psutil.STATUS_ZOMBIE):
            return None     # ended, but listed until its parent has noticed
        return int(process.create_time() * 1000)
    except psutil.NoSuchProcess:
        return None
    except psutil.Error:
        return 0        # there is one, but not one we may ask about


def _still_running(pid: int, started_ms: int) -> bool:
    now = _started_ms(pid)
    return now is not None and abs(now - started_ms) < _SAME_START_S * 1000


class RecoveryCopy:
    """One window's recovery file.

    `write` runs on a worker thread while `discard` runs on the window's, so
    each snapshot is given a turn when it is taken: one whose turn has
    passed by the time it is written, because the project was saved in the
    meantime, is dropped rather than put back.
    """

    def __init__(self, folder: Optional[Path] = None) -> None:
        folder = recovery_dir() if folder is None else Path(folder)
        pid = os.getpid()
        self.path = folder / (f"flow-{pid}-{_started_ms(pid) or 0}-"
                              f"{uuid.uuid4().hex[:8]}.json")
        self._lock = threading.Lock()
        self._turn = 0

    def next_turn(self) -> int:
        with self._lock:
            self._turn += 1
            return self._turn

    def write(self, turn: int, project: dict[str, Any],
              project_path: Optional[str],
              stamp: Optional[container.Stamp] = None) -> bool:
        """Put this snapshot in the file. False if it was overtaken.

        The first line describes it, so the list shown at the next start
        need not read a whole flow to name it. `stamp` is the state the file
        at `project_path` was opened in. ``json.dump`` to a file, not
        ``dumps``: that one encodes in a single call that lets no other
        thread run, and a flow with files kept inside it would hold the
        window still for as long as it took."""
        about = {"flograph_recovery": FORMAT, "project_path": project_path,
                 "saved_at": time.time(),
                 "file": None if stamp is None else {
                     name: value for name, value in vars(stamp).items()
                     if name != "flow"},     # there is one below
                 "nodes": len(project.get("graph", {}).get("nodes", []))}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(about) + "\n")
                json.dump(project, fh)
                fh.flush()
                os.fsync(fh.fileno())
            with self._lock:
                if turn != self._turn:
                    return False
                container.replace_file(tmp, self.path, patience=1.0)
                return True
        finally:
            tmp.unlink(missing_ok=True)

    def discard(self) -> None:
        """The work is saved, or was let go on purpose. Best effort: a file
        that cannot be removed is offered once more than it need be."""
        with self._lock:
            self._turn += 1
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass


@dataclass(frozen=True)
class Leftover:
    """Unsaved work from a session that never got to finish."""

    path: Path
    project_path: Optional[str]
    saved_at: float
    nodes: int
    #: what the project's file was when the lost changes were begun, None in
    #: a copy from before 0.1.32
    stamp: Optional[container.Stamp] = None

    @property
    def name(self) -> str:
        return (Path(self.project_path).name if self.project_path
                else "Untitled flow")

    @cached_property
    def belongs_to_file(self) -> bool:
        """Whether this is still that file plus some unsaved changes. Not
        once the file has gone, or been saved again since: then Save must
        not put these older changes over it. By what is in the file, since
        the clocks of two PCs don't agree. Reads it, so the window asks this
        on a thread first."""
        if not self.project_path or self.stamp is None:
            return False
        try:
            return container.stamp(self.project_path).is_same(self.stamp)
        except OSError:
            return False

    def project(self) -> dict[str, Any]:
        """The graph's data. Raises ValueError or OSError if unreadable."""
        with open(self.path, encoding="utf-8") as fh:
            fh.readline()
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("not a recovery copy")
        return data

    def delete(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def _stamp_of(told: Any) -> Optional[container.Stamp]:
    try:
        return container.Stamp(**told) if told else None
    except TypeError:
        return None         # another flograph's: it opens as a separate copy


def leftovers(folder: Optional[Path] = None) -> list[Leftover]:
    """What earlier sessions left behind, newest first. Never raises."""
    folder = recovery_dir() if folder is None else Path(folder)
    found = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    for name in names:
        match = _NAME.match(name)
        if match is None or _still_running(int(match[1]), int(match[2])):
            continue
        path = folder / name
        if match[3]:        # the crash came partway through writing it
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                about = json.loads(fh.readline())
            if about["flograph_recovery"] != FORMAT:
                continue
            found.append(Leftover(path, about.get("project_path") or None,
                                  float(about["saved_at"]),
                                  int(about.get("nodes", 0)),
                                  _stamp_of(about.get("file"))))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(found, key=lambda item: item.saved_at, reverse=True)
