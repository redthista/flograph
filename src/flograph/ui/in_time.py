"""Ask a disk something the window wants to know at once: the picture for a
card, the folder a dialog is to open in.

A disk that is there says so within milliseconds. One that is switched off, or
a server seen from outside the office, can take a minute. So it is asked on a
thread, and the window waits for a moment only. That moment is spent once for
a drive or server: until it has answered, nothing waits for it again.

What can come later from the start is asked with `aside.Aside`.
"""
from __future__ import annotations

import os
import re
import threading
import weakref
from typing import Any, Callable, Optional

from PySide6.QtCore import QCoreApplication, QObject, QTimer

from .aside import _answer

#: How long the window waits. The tests set it: a busy machine is no drive
#: that is switched off.
PATIENCE_S = float(os.environ.get("FLOGRAPH_CHECK_PATIENCE") or 0.2)

#: How often to see whether an answer has come that was too late.
_LOOK_MS = 50

#: {drive or server: the answer it owes}
_silent: "dict[str, list]" = {}


def ask(path: str, look: Callable[..., Any], *args: Any,
        later: "Optional[Callable[[Any], None]]" = None) -> list:
    """`[look(*args)]`, or an empty list if the drive or server that `path` is
    on doesn't answer in time. Then `later`, a method, is called with the
    answer once there is one, here on the window's thread.

    `look` is a plain function, as in `aside.Aside`. None if it raised."""
    answer: list = []
    looking = threading.Thread(target=_answer, args=(answer, look, args),
                               daemon=True, name="flograph-look")
    looking.start()
    if not silent(path):
        looking.join(PATIENCE_S)
        if not answer:
            _silent[_drive(path)] = answer
    if answer:
        return answer
    if later is not None:
        _Later.of_app().wait(answer, later)
    return []


def silent(path: str) -> bool:
    """Whether the drive or server of this path has let the window wait, and
    hasn't answered yet."""
    owed = _silent.get(_drive(path))
    if owed:
        del _silent[_drive(path)]       # it has by now
    return owed is not None and not owed


def _drive(path: str) -> str:
    """The drive or the server's share. Where there are no drives, the first
    two folders: /mnt/office."""
    path = os.path.abspath(os.path.expanduser(path.strip()))
    drive = os.path.splitdrive(path)[0]
    return drive.lower() or "/".join(re.split("/+", path)[:3])


class _Later(QObject):
    """Hands over the answers that came too late."""

    _one: "Optional[_Later]" = None

    @classmethod
    def of_app(cls) -> "_Later":
        app = QCoreApplication.instance()
        if cls._one is None or cls._one.parent() is not app:
            cls._one = cls(app)
        return cls._one

    def __init__(self, app: QCoreApplication) -> None:
        super().__init__(app)
        self._owed: list = []
        self._timer = QTimer(self)
        self._timer.setInterval(_LOOK_MS)
        self._timer.timeout.connect(self._look)

    def wait(self, answer: list, tell: Callable[[Any], None]) -> None:
        # whoever asked may be gone by then, and is not to be kept for this
        self._owed.append((answer, weakref.WeakMethod(tell)))
        self._timer.start()

    def _look(self) -> None:
        come = [each for each in self._owed if each[0]]
        self._owed = [each for each in self._owed if not each[0]]
        if not self._owed:
            self._timer.stop()
        for [answer], who in come:
            tell = who()
            if tell is not None:
                tell(answer)
