"""The light of a running step brightens and dims, so that a step which says
nothing of how far it is still looks alive.

One timer moves all of them, a few times a second. An animation for each at
full frame rate was most of what the window did during a run, and with eight
steps going row by row it made them take three times as long: every repaint
has to wait for its turn many times over, and takes the turn from the steps.

A light asks for its next picture while it is being painted. One that nobody
can see is not painted, so it costs nothing until it comes into view.
"""
from __future__ import annotations

import time
import weakref

import shiboken6
from PySide6.QtCore import QObject, QRectF, QTimer

FRAME_MS = 200
#: From dim to bright and back: eight pictures.
BREATH_S = 1.6


class RunningLights(QObject):
    """The running lights of one scene."""

    def __init__(self, scene) -> None:
        super().__init__(scene)
        # The items painted since the last picture, and which part of each is
        # its light. Weak: an item may be gone before the next one.
        self._painted: dict[weakref.ref, QRectF] = {}
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._next_picture)

    def breathe(self, item, light: QRectF) -> float:
        """How bright to paint the light now, 0..1. For `item` to ask while it
        is painted; an empty `light` stands for the whole of it."""
        self._painted[weakref.ref(item)] = light
        if not self._timer.isActive():
            self._timer.start()
        phase = time.monotonic() % BREATH_S / BREATH_S
        return phase * 2 if phase <= 0.5 else (1 - phase) * 2

    def _next_picture(self) -> None:
        painted, self._painted = self._painted, {}
        if not painted:
            self._timer.stop()
        for ref, light in painted.items():
            item = ref()
            if item is not None and shiboken6.isValid(item):
                item.update(light)


def breathe(item, light: QRectF = QRectF()) -> float:
    """RunningLights.breathe of the scene `item` is in. Steady in any other
    scene than the canvas's."""
    lights = getattr(item.scene(), "running_lights", None)
    return lights.breathe(item, light) if lights is not None else 1.0
