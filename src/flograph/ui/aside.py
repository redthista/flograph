"""Ask a disk something without the window waiting for the answer.

A drive that is switched off, or a folder of the office seen from home, can
take a minute to say that it isn't there. Not on the pool the steps run on: a
few of those would hold a run up as well.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QTimer

#: How often to see whether the answer is there, while one is awaited.
LOOK_MS = 50


class Aside(QObject):
    """`look(...)` on a thread of its own, and `show(answer)` back here.

    `look` is a plain function. It may not belong to anything of Qt's: with
    the window gone, the last to let go of that would be the wrong thread. An
    answer of None is not shown, and nor is one that something else was asked
    before.
    """

    def __init__(self, look: Callable[..., Any], show: Callable[[Any], None],
                 parent: QObject) -> None:
        super().__init__(parent)
        self._look, self._show = look, show
        self._answer: "Optional[list]" = None
        self._thread: "Optional[threading.Thread]" = None
        self._timer = QTimer(self)
        self._timer.setInterval(LOOK_MS)
        self._timer.timeout.connect(self.take)

    @property
    def looking(self) -> bool:
        return self._answer is not None

    def ask(self, *args: Any) -> None:
        self._answer = answer = []
        self._thread = threading.Thread(
            target=_answer, args=(answer, self._look, args), daemon=True,
            name="flograph-look")
        self._thread.start()
        self._timer.start()

    def wait(self, seconds: float) -> None:
        """For an answer that may well be there in a moment. `take` it then."""
        if self._thread is not None:
            self._thread.join(seconds)

    def forget(self) -> None:
        """Nobody waits for the answer any more."""
        self._answer = None
        self._timer.stop()

    def take(self) -> None:
        """Show the answer if it is there. It comes by itself as well."""
        if not self._answer:
            return                      # still looking
        [answer] = self._answer
        self.forget()
        if answer is not None:
            self._show(answer)


def _answer(answer: list, look: Callable[..., Any], args: tuple) -> None:
    said = None
    try:
        said = look(*args)
    finally:
        answer.append(said)
