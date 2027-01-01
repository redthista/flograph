"""The window's half of crash recovery (flograph issue #1): when the copy of
unsaved work is written, and what is asked about one found at the next start.
The file itself is ``core.recovery``.
"""
from __future__ import annotations

import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton,
                               QVBoxLayout)

from flograph import allowed
from flograph.core import recovery, serialization
from flograph.core.graph import GraphError
from flograph.core.recovery import Leftover

from .aside import Aside
from .busy import busy


class RecoveryKeeper(QObject):
    """Keeps the window's recovery copy in step with its undo history.

    Every change to a project is a command on that history, and `isClean` is
    already what "unsaved changes" means everywhere else, so nothing has to
    be told about saving, undoing back to the saved state, or opening
    something else: each leaves the history clean, and clean means no copy.

    A change starts a timer that later ones do not push back, so steady
    typing is still written every couple of seconds. The snapshot is taken
    here, as a save takes its own; encoding and writing it are done on a
    thread. One snapshot at a time, and further apart when a flow is large
    enough for them to cost something.
    """

    WAIT_S = 2.0
    LONGEST_WAIT_S = 60.0

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        self._stack = window.undo_stack
        self._copy = recovery.RecoveryCopy()
        self._pool = ThreadPoolExecutor(
            1, thread_name_prefix="flograph-recovery")
        self._writing: Optional[Future] = None
        self._told_failure = False
        self._wait_s = self.WAIT_S
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._take_snapshot)
        self._stack.indexChanged.connect(self._on_history_changed)
        self._stack.cleanChanged.connect(self._on_history_changed)

    def _on_history_changed(self, _=None) -> None:
        if self._stack.isClean():
            self._timer.stop()
            self._copy.discard()
        elif not self._timer.isActive():
            self._timer.start(int(self._wait_s * 1000))

    def saved(self) -> None:
        """The project's file is another one now. What was typed during the
        save is a change to that one, and the copy still names the last."""
        self._timer.stop()
        self._take_snapshot()

    def _take_snapshot(self) -> None:
        if self._stack.isClean():
            return
        if self._writing is not None:
            if not self._writing.done():
                self._timer.start(int(self._wait_s * 1000))
                return
            self._note_failure(self._writing)
        self._write()

    def _write(self) -> Future:
        began = time.perf_counter()
        graph = self._window.graph
        # as a save does, or the copy would say what the frames held then
        graph.frame_holds = self._window.scene.flagged_frame_members()
        # without what somebody only looked at, which no save would have either
        project = serialization.graph_to_dict(self._window.page_stack.flow())
        here = time.perf_counter() - began
        turn, path = self._copy.next_turn(), self._window._project_path
        stamp = self._window.keeping.expected(path)

        def write() -> bool:
            started = time.perf_counter()
            written = self._copy.write(turn, project, path, stamp)
            there = time.perf_counter() - started
            self._wait_s = min(self.LONGEST_WAIT_S,
                               max(self.WAIT_S, 50 * here, 20 * there))
            return written

        self._writing = self._pool.submit(write)
        return self._writing

    def _note_failure(self, done: Future) -> None:
        """Say once that there is no copy — a full disk, most likely. Not
        again and not in a dialog: nothing the user has made is lost yet."""
        problem = done.exception()
        if problem is not None and not self._told_failure:
            self._told_failure = True
            self._window.show_status(
                f"Couldn't keep a recovery copy of unsaved changes: {problem}",
                8000)

    def keep_now(self) -> bool:
        """Write the copy before returning. True if it is on disk."""
        self._timer.stop()
        try:
            return self._write().result()
        except Exception:
            return False

    def finish(self) -> None:
        """The window is closing and its work is saved or let go."""
        self._stack.indexChanged.disconnect(self._on_history_changed)
        self._stack.cleanChanged.disconnect(self._on_history_changed)
        self._timer.stop()
        self._copy.discard()
        self._pool.shutdown(wait=True)


def _when(moment: float) -> str:
    then = datetime.fromtimestamp(moment)
    days = (datetime.now().date() - then.date()).days
    day = {0: "today", 1: "yesterday"}.get(days, f"{then:%d %b %Y}")
    return f"{day} at {then:%H:%M}"


class RecoverDialog(QDialog):
    """What earlier sessions left unsaved, to restore, delete or leave.

    A dialog, where most notices here are a corner toast that goes away by
    itself: it only ever appears after work was lost, and missing it would
    mean losing the work a second time."""

    def __init__(self, window, items: list[Leftover]) -> None:
        super().__init__(window)
        self.setWindowTitle("Restore Unsaved Work")
        self.resize(560, 260)
        self.chosen: Optional[Leftover] = None
        # Whether they can go back into their files is asked on a thread: one
        # may be on a drive that isn't there.
        self._separate: frozenset[Path] = frozenset()
        self._asking = Aside(_not_of_their_files, self._note_separate, self)

        intro = QLabel("flograph closed before these changes were saved. "
                       "Restoring one doesn't touch any file until you "
                       "save it.")
        intro.setWordWrap(True)

        self.list = QListWidget()
        self.list.setObjectName("recovery_list")
        for item in items:
            self._add_row(item)
        self.list.currentRowChanged.connect(self._sync)
        self.list.itemDoubleClicked.connect(lambda _item: self._restore())

        self._note = QLabel()
        self._note.setObjectName("recovery_note")
        self._note.setWordWrap(True)

        self.restore_btn = QPushButton("Restore")
        self.restore_btn.setObjectName("recovery_restore")
        self.restore_btn.setDefault(True)
        self.restore_btn.clicked.connect(self._restore)
        self.delete_btn = QPushButton("Delete…")
        self.delete_btn.setObjectName("recovery_delete")
        self.delete_btn.clicked.connect(self._delete)
        later_btn = QPushButton("Not Now")
        later_btn.setToolTip("Keep these and ask again next time")
        later_btn.clicked.connect(self.reject)

        buttons = QHBoxLayout()
        buttons.addWidget(self.delete_btn)
        buttons.addStretch(1)
        buttons.addWidget(later_btn)
        buttons.addWidget(self.restore_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.list, 1)
        layout.addWidget(self._note)
        layout.addLayout(buttons)
        self.list.setCurrentRow(0)
        self._sync()
        self._asking.ask(items)

    def _note_separate(self, paths: frozenset[Path]) -> None:
        self._separate = paths
        self._sync()

    def _add_row(self, item: Leftover) -> None:
        nodes = f"{item.nodes} node{'' if item.nodes == 1 else 's'}"
        row = QListWidgetItem(f"{item.name}  ·  {_when(item.saved_at)}  ·  "
                              f"{nodes}")
        row.setData(Qt.UserRole, item)
        if item.project_path:
            row.setToolTip(item.project_path)
        self.list.addItem(row)

    def _current(self) -> Optional[Leftover]:
        row = self.list.currentItem()
        return row.data(Qt.UserRole) if row is not None else None

    def _sync(self, _row: int = 0) -> None:
        item = self._current()
        self.restore_btn.setEnabled(item is not None)
        self.delete_btn.setEnabled(item is not None)
        self._note.setText(
            "" if item is None or item.path not in self._separate else
            "This opens as a separate copy: the project file has been saved, "
            "moved or deleted since, or nobody can say whether it was.")

    def _restore(self) -> None:
        self.chosen = self._current()
        if self.chosen is not None:
            self.accept()

    def _delete(self) -> None:
        item = self._current()
        if item is None:
            return
        if QMessageBox.question(
                self, "Delete unsaved work",
                f"Delete the unsaved changes to {item.name}? This can't be "
                f"undone.",
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel) != QMessageBox.Yes:
            return
        item.delete()
        self.list.takeItem(self.list.currentRow())
        if not self.list.count():
            self.reject()


def _not_of_their_files(items: list[Leftover]) -> frozenset[Path]:
    return frozenset(item.path for item in items
                     if item.project_path and not item.belongs_to_file)


def offer(window) -> bool:
    """Ask about work left behind by an earlier session, if there is any.
    True if some was restored."""
    items = recovery.leftovers()
    if not items:
        return False
    if window._cache_load_signals is not None:
        # a project named on the command line is still bringing its results
        # in, and those must not land in a different graph
        QTimer.singleShot(500, window.offer_recovery)
        return False
    dialog = RecoverDialog(window, items)
    try:
        if dialog.exec() != QDialog.Accepted or dialog.chosen is None:
            return False
        return restore(window, dialog.chosen)
    finally:
        dialog.deleteLater()


def restore(window, item: Leftover) -> bool:
    """Put one back in the window, unsaved, as it was when it was lost. The
    old copy is deleted only once this window has one of its own."""
    # nearly always nothing to ask at launch, but what was opened with the
    # app may itself be unsaved: the graph out of a damaged file
    if not window._confirm_discard():
        return False
    with busy(window):
        path = item.project_path if item.belongs_to_file else None
    if path:        # its steps can import what lies beside it, as before
        allowed.find_beside(str(Path(path).absolute().parent))
    try:
        graph = serialization.bind_loaded(
            serialization.graph_from_dict(item.project(), window.registry),
            path)
    except (GraphError, OSError, KeyError, ValueError, TypeError) as exc:
        QMessageBox.critical(window, "Restore failed",
                             f"The unsaved changes to {item.name} couldn't be "
                             f"read: {exc}")
        return False
    window.show_unsaved_graph(
        graph, path, f"{Path(item.name).stem} (recovered).flograph",
        f"Restored unsaved changes to {item.name} from {_when(item.saved_at)}"
        f" — save to keep them")
    known = window.keeping.stamp
    if path and (known is None or not known.is_same(item.stamp)):
        # Of the file as it was then, not as it is by now: a save compares.
        window.keeping.opened(item.stamp)
    keeper = window.recovery_keeper
    if keeper is not None and keeper.keep_now():
        item.delete()
    return True
