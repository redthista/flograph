"""Update check — a read-only "is there a newer flograph?" probe and the
small notice it can raise.

Design constraints, straight from the request:
  * **Informative only.** It never installs anything and never runs pip on
    the user's behalf — the most it shows is a command to copy.
  * **Off by default.** The once-a-day check on startup runs only when the
    user has ticked Settings ▸ General ▸ Updates.
  * **Never in the way.** The startup notice is a non-modal toast in the
    corner of the window that dismisses itself; it appears at most once per
    new version, never twice for the same one.
  * **Safe in a locked-down environment.** Every failure path is silent — an
    air-gapped machine, or one pinned to a private mirror that has no route
    to pypi.org, simply sees nothing.

The manual "Check for updates" button in Settings ▸ About calls the same
probe with the throttle bypassed and shows its result inline, not as a toast.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from PySide6.QtCore import (
    QObject, QRunnable, Qt, QThreadPool, QTimer, Signal,
)
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget,
)

from flograph import packages
from flograph.ui import theme as _theme  # noqa: E402

CHECK_INTERVAL_HOURS = 24
SETTINGS_ENABLED = "updates/notify"
SETTINGS_LAST_CHECK = "updates/last_check"
SETTINGS_LAST_NOTIFIED = "updates/last_notified_version"


def due_for_check(last_iso: "str | None", now: datetime,
                  min_hours: float = CHECK_INTERVAL_HOURS) -> bool:
    """Whether a startup check should run: never checked before, an
    unreadable timestamp, or more than `min_hours` since the last one."""
    if not last_iso:
        return True
    try:
        last = datetime.fromisoformat(last_iso)
        if last.tzinfo is None:              # older / hand-set stamps
            last = last.replace(tzinfo=timezone.utc)
        return now - last >= timedelta(hours=min_hours)
    except (ValueError, TypeError):
        return True


class _ProbeSignals(QObject):
    done = Signal(str, object, bool)      # current, latest | None, newer


class _Probe(QRunnable):
    """Runs `packages.update_status()` off the UI thread. The status call
    swallows its own exceptions, but the belt-and-braces guard here means a
    probe can never take the event loop down with it. `index` is Settings ▸
    Packages' index, read on the UI thread before the probe starts."""

    def __init__(self, index=None) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self._index = index
        self.signals = _ProbeSignals()

    def run(self) -> None:
        try:
            current, latest, newer = packages.update_status(self._index)
        except Exception:
            current, latest, newer = packages.installed_version(), None, False
        self.signals.done.emit(current, latest, newer)


#: probes in flight — a queued result can arrive after the local reference
#: is gone, so the runnable and its signals are pinned here until it does.
_live_probes: "set[_Probe]" = set()


def run_probe(on_done, index=None) -> None:
    """Start a background probe. `on_done(current, latest, newer)` is called
    on the UI thread when it finishes — `latest` is None when the check
    could not reach any index. `index` is the configured package index, if
    Settings ▸ Packages has one."""
    probe = _Probe(index)
    _live_probes.add(probe)

    def _finished(current: str, latest, newer: bool) -> None:
        _live_probes.discard(probe)
        on_done(current, latest, newer)

    probe.signals.done.connect(_finished, Qt.QueuedConnection)
    QThreadPool.globalInstance().start(probe)


class NoticeToast(QFrame):
    """A small, non-modal notice in the corner of the main window. It
    closes itself after a while, or when the user clicks it away; clicking
    the body calls `on_click` — the place to read more.

    Deliberately not a QMessageBox: a modal dialog on startup or on opening
    a file is exactly the "bugs the user" behaviour these notices avoid.

    One that comes while another is open goes above it, and moves down when
    that one goes: opening a flow can have two things to say.
    """

    DISMISS_MS = 20_000
    MARGIN, GAP = 18, 8
    #: A longer line goes on in the next one, or a small window cuts it off,
    #: and the button that closes it as well.
    WIDEST = 500

    def __init__(self, window: QWidget, headline: str, sub: str = "",
                 on_click=None, name: str = "notice_toast") -> None:
        super().__init__(window)
        self._window = window
        self._on_click = on_click
        self.setObjectName(name)
        self.setFrameShape(QFrame.StyledPanel)
        self.setCursor(Qt.PointingHandCursor)
        _theme.set_qss(self, 
            f"#{name} {{ background: palette(window); "
            "border: 1px solid palette(mid); border-radius: 8px; }"
            f"#{name} QLabel {{ border: none; background: transparent; }}"
            f"#{name} #notice_sub {{ color: #9ca3af; }}")

        # The second line is shown before it is in the layout: without a
        # parent it would be a window of its own for that moment, and take
        # the keyboard from the one the user is typing in.
        headline, self.sub = QLabel(headline, self), QLabel(self)
        # the name of a step can have a < in it
        headline.setTextFormat(Qt.PlainText)
        self.sub.setTextFormat(Qt.PlainText)
        font = self.sub.font()
        font.setPointSizeF(font.pointSizeF() * 0.9)
        self.sub.setFont(font)
        self.sub.setObjectName("notice_sub")
        self._fit(headline)

        close = QToolButton()
        close.setText("×")
        close.setAutoRaise(True)
        close.setCursor(Qt.ArrowCursor)
        close.setToolTip("Dismiss")
        close.clicked.connect(self.close)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(1)
        column.addWidget(headline)
        column.addWidget(self.sub)
        self.set_sub(sub)

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 8, 8)
        row.setSpacing(10)
        row.addLayout(column, 1)
        row.addWidget(close, 0, Qt.AlignTop)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.close)

    def _fit(self, label: QLabel) -> None:
        label.setWordWrap(False)
        long = label.sizeHint().width() > self.WIDEST
        label.setWordWrap(long)
        label.setMinimumWidth(self.WIDEST if long else 0)
        label.setMaximumWidth(self.WIDEST)

    def set_sub(self, text: str) -> None:
        """What the second line says, also when it is open already."""
        self.sub.setText(text)
        self.sub.setVisible(bool(text))
        self._fit(self.sub)
        if self.isVisible():
            self.layout().activate()
            self.adjustSize()
            self._reposition()

    def show_in_corner(self) -> None:
        self.adjustSize()
        self.show()
        self.raise_()
        self._reposition()
        self._timer.start(self.DISMISS_MS)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._reposition()

    def _reposition(self) -> None:
        """Put every notice that is open in its place, the oldest at the
        bottom."""
        parent = self.parentWidget()
        if parent is None:
            return
        lift = 0
        status = getattr(self._window, "statusBar", None)
        if callable(status):
            try:
                lift = status().height()
            except Exception:
                lift = 0
        bottom = parent.height() - self.MARGIN - lift
        for notice in parent.findChildren(
                NoticeToast, options=Qt.FindDirectChildrenOnly):
            if notice.isHidden():
                continue
            notice.move(
                max(self.MARGIN, parent.width() - notice.width() - self.MARGIN),
                max(self.MARGIN, bottom - notice.height()))
            bottom -= notice.height() + self.GAP

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            if callable(self._on_click):
                self._on_click()
            self.close()
        else:
            super().mouseReleaseEvent(event)


class UpdateToast(NoticeToast):
    """The "new version available" notice; clicking it opens Settings ▸
    About for the how-to."""

    def __init__(self, window: QWidget, latest: str) -> None:
        super().__init__(window, f"flograph {latest} is available",
                         "Click for how to update",
                         on_click=getattr(window, "show_update_details", None),
                         name="update_toast")


def maybe_check_on_startup(window) -> None:
    """Run the once-a-day check, if the user opted in and a day has passed.

    Called once, when the main window is first shown. Stamps the last-check
    time whatever the outcome — a machine that is offline at launch waits
    until tomorrow rather than probing on every window show.
    """
    settings = window.settings
    if not settings.value(SETTINGS_ENABLED, False, type=bool):
        return
    last = settings.value(SETTINGS_LAST_CHECK, "", type=str)
    if not due_for_check(last, datetime.now(timezone.utc)):
        return

    def handle(_current: str, latest, newer: bool) -> None:
        settings.setValue(SETTINGS_LAST_CHECK,
                          datetime.now(timezone.utc).isoformat())
        if not newer or latest is None:
            return
        if settings.value(SETTINGS_LAST_NOTIFIED, "", type=str) == latest:
            return                       # already told them about this one
        settings.setValue(SETTINGS_LAST_NOTIFIED, latest)
        if window.isVisible():
            UpdateToast(window, latest).show_in_corner()

    from .packages_dialog import configured_index
    run_probe(handle, index=configured_index(settings))
