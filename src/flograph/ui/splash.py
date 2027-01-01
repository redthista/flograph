"""The small picture that is up while flograph starts: "Opening Sales.flograph…".

Most of a start is Python reading its modules, a second or two of it here and
many times that on a slow PC with a virus scanner. Whoever double-clicked a
file sees nothing happen all that time, and does it again. So the picture
comes first, and what it needs is read before the rest (app.main).
"""
from __future__ import annotations

import os
import time

from PySide6.QtCore import QEvent, QEventLoop, QRectF, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontInfo, QFontMetricsF, QPainter, QPen, QPixmap,
)
from PySide6.QtWidgets import QApplication, QSplashScreen, QWidget

from . import theme
from .window_frame import paint_app_mark

_WIDTH, _HEIGHT, _EDGE, _MARK = 400, 104, 22, 56
#: It is there after a moment, or nobody can see the screen
_PATIENCE_S = 1.0


class _Splash(QSplashScreen):
    drawn = False

    def event(self, event: QEvent) -> bool:
        """QSplashScreen waits for its window to be on the screen before it
        lets it be put there: a second in which nothing is seen."""
        if event.type() == QEvent.Show:
            return QWidget.event(self, event)
        done = super().event(event)
        self.drawn = self.drawn or event.type() == QEvent.Paint
        return done


def show_splash(file: str) -> QSplashScreen:
    """Up and drawn, in the middle of the screen. `finish(window)` takes it
    away as soon as the window can be seen. `file` is the flow that is about
    to be opened, or ""."""
    splash = _Splash(picture(words(file)))
    splash.show()
    until = time.monotonic() + _PATIENCE_S
    while not splash.drawn and time.monotonic() < until:
        QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
        time.sleep(0 if splash.drawn else 0.005)
    return splash


def words(file: str) -> str:
    return (f"Opening {os.path.basename(file)}…" if file
            else "Starting flograph…")


def picture(text: str) -> QPixmap:
    ratio = QApplication.primaryScreen().devicePixelRatio()
    pixmap = QPixmap(round(_WIDTH * ratio), round(_HEIGHT * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(QColor(theme.chrome("panel")))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(QPen(QColor(theme.chrome("panel_line")), 1))
    painter.drawRect(QRectF(0.5, 0.5, _WIDTH - 1, _HEIGHT - 1))
    paint_app_mark(painter, QRectF(_EDGE, (_HEIGHT - _MARK) / 2, _MARK, _MARK))

    line = QFont(QApplication.font())
    name = QFont(line)
    name.setPointSizeF(QFontInfo(line).pointSizeF() * 1.6)
    name.setBold(True)
    left = _EDGE + _MARK + 16
    room = QRectF(left, 0, _WIDTH - left - _EDGE, _HEIGHT)
    text = QFontMetricsF(line).elidedText(text, Qt.ElideMiddle, room.width())
    painter.setFont(name)
    painter.setPen(QColor(theme.chrome("fg_strong")))
    painter.drawText(room.adjusted(0, 0, 0, -_HEIGHT / 2),
                     Qt.AlignLeft | Qt.AlignBottom, "flograph")
    painter.setFont(line)
    painter.setPen(QColor(theme.chrome("fg")))
    painter.drawText(room.adjusted(0, _HEIGHT / 2 + 4, 0, 0),
                     Qt.AlignLeft | Qt.AlignTop, text)
    painter.end()
    return pixmap
