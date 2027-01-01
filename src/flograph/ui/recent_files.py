"""Whether the recent and the favourite flows are where they were.

They are listed at once, as the settings have them, and looked for while they
are on show. The window used to ask for each one before it drew the list, and
with one of them on a drive that didn't answer flograph took half a minute to
start. What isn't there goes grey where it stands: rows that jump up are how
the wrong flow gets opened. The next list leaves it out.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple, Optional

from PySide6.QtCore import QObject, Signal

from .aside import Aside

GONE = "isn't there now"
AWAY = "can't be reached now"


class Found(NamedTuple):
    """What a look at one file said."""
    edited: Optional[float] = None      # when it was last written
    why_not: str = ""                   # GONE or AWAY, if it isn't there


def look_for(path: str) -> Found:
    try:
        return Found(os.stat(path).st_mtime)
    except PermissionError:
        return Found()                  # opening it says what is wrong
    except (OSError, ValueError):
        return Found(why_not=GONE if _place_answers(path) else AWAY)


def _place_answers(path: str) -> bool:
    """Whether the drive, or the shared folder, a file was on is there."""
    try:
        os.stat(Path(path).anchor)
    except PermissionError:
        pass
    except (OSError, ValueError):
        return False
    return True


class RecentFiles(QObject):
    """What is known of each file by now. The window's `recent_files`."""

    changed = Signal(str)               # a look at this file is over

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._found: dict[str, Found] = {}
        # Each file by itself, so that one on a drive that doesn't answer
        # keeps nobody waiting for the others.
        self._looks: dict[str, Aside] = {}

    def found(self, path: str) -> Optional[Found]:
        """None until the first look is over."""
        return self._found.get(path)

    def listed(self, paths: list[str]) -> list[str]:
        """Those of `paths` to put in a list that is about to be shown, and a
        new look at all of them. Only what is known to be gone is left out: a
        drive that is away for now may be back in a moment."""
        for path in paths:
            if path in self._looks:
                self._looks[path].take()
        listed = [path for path in paths
                  if self._found.get(path, Found()).why_not != GONE]
        self.look(paths)
        return listed

    def look(self, paths: list[str]) -> None:
        for path in paths:
            look = self._looks.get(path)
            if look is None:
                look = self._looks[path] = Aside(
                    look_for, lambda found, p=path: self._note(p, found), self)
            if not look.looking:
                look.ask(path)

    def is_there(self, path: str) -> None:
        """It has just been opened or saved."""
        self._found.pop(path, None)

    def _note(self, path: str, found: Found) -> None:
        self._found[path] = found
        self.changed.emit(path)
