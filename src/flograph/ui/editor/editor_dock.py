"""The per-node code editing panel: explicit Apply (Ctrl+Enter), fork badge,
reset-to-library, and error markers fed by the engine."""
from __future__ import annotations

import re
from typing import Callable, Optional

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QFontMetrics, QKeySequence, QPalette, QShortcut, QTextCursor,
    QTextDocument, QUndoStack,
)
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QInputDialog, QLabel, QPushButton,
    QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from flograph.core import Graph, NodeRegistry, NodeScriptError, parse_spec
from flograph.engine import NodeError
from flograph.secrets import typed, values

from ..ai_settings_dialog import load_llm_config
from ..commands import ResetCodeCommand, SetCodeCommand
from .ai_worker import AiAssistantController
from .code_editor import CodeEditor
from .completion import CompletionController
from .find_bar import FindBar
from flograph.ui import theme as _theme  # noqa: E402

_SYNTAX_LINE = re.compile(r"syntax error on line (\d+)")

# The header title shows "<label> — <type_id>", and type_id can run long
# (e.g. "flograph.scripting.python_script"). It's elided to fit whatever
# width the title label actually has (recomputed on resize, see
# resizeEvent()) rather than a fixed cap, so it uses all the room the header
# gives it; the full text is always available as a tooltip. Used only
# before the label has ever been laid out (width() == 0).
_TITLE_FALLBACK_WIDTH = 220

# The message row grows with its text up to this many lines, then scrolls.
MESSAGE_MAX_LINES = 6


def _same_code(shown: str, source: str) -> bool:
    """Whether an editor shows just this code. It gives a few characters back
    as others, a hard space as a space for one, and that is no edit."""
    return shown == source or shown == QTextDocument(source).toPlainText()


class _ClickableLabel(QLabel):
    """A QLabel that reports clicks — the error line under the editor, so a
    traceback can be lifted out with one click instead of being retyped."""

    clicked = Signal()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class EditorPanel(QWidget):
    # emitted when the user asks to save the bound node as a library user node;
    # MainWindow owns the dialog + filesystem + registry reload
    save_as_user_node_requested = Signal(str)  # node_id

    def __init__(self, graph: Graph, undo_stack: QUndoStack,
                 registry: NodeRegistry, parent=None) -> None:
        super().__init__(parent)
        self._graph = graph
        self._undo_stack = undo_stack
        self._registry = registry
        self._node_id: Optional[str] = None
        self._loading = False
        # Cache unsaved edits keyed by node_id so switching away and back restores them.
        self._temp_edits: dict[str, str] = {}
        # node id -> who wrote the code waiting in _temp_edits ("Flo"), so
        # coming back to the node still says it is someone else's to review
        self._suggested: dict[str, str] = {}
        # Why a node stopped, the line of its code and the whole of it to
        # copy, or None if it didn't. The window's to say.
        self.failure_of: Callable[[str], Optional[tuple]] = lambda _id: None

        self._full_title = "No node selected"
        self._title = QLabel(self._full_title)
        _theme.set_qss(self._title, "font-weight: bold;")
        self._badge = QLabel("modified from library")
        _theme.set_qss(self._badge, "color: #eab308;")
        self._badge.hide()
        self._reset_btn = QPushButton("Reset to library")
        self._reset_btn.hide()
        self._reset_btn.clicked.connect(self._reset_to_library)
        self._save_user_btn = QPushButton("Save as user node…")
        self._save_user_btn.setToolTip(
            "Save this node's current code to your library as a reusable node")
        self._save_user_btn.hide()
        self._save_user_btn.clicked.connect(self._save_as_user_node)
        self._ask_ai_btn = QPushButton("Ask AI…")
        self._ask_ai_btn.setToolTip(
            "Describe a change in plain English (e.g. \"format the date "
            "column as YYYY-MM-DD\") and the AI will rewrite this "
            "node's code for you to review — nothing is applied "
            "automatically.")
        self._ask_ai_btn.hide()
        self._ask_ai_btn.clicked.connect(self._ask_ai)

        # a lazy import: text_popout lives in ui.properties, whose package
        # pulls in the params panel
        from ..properties.text_popout import expand_icon
        self._popout_btn = QToolButton()
        self._popout_btn.setObjectName("code_popout_button")
        self._popout_btn.setIcon(
            expand_icon(self.palette().color(QPalette.ButtonText)))
        self._popout_btn.setToolTip("Open the code in a bigger editor")
        self._popout_btn.hide()
        self._popout_btn.clicked.connect(self.open_pop_out)

        header = QHBoxLayout()
        header.addWidget(self._title, 1)
        header.addWidget(self._badge)
        header.addWidget(self._popout_btn)

        self.editor = CodeEditor(self)
        self.editor.setEnabled(False)
        self.completion = CompletionController(self.editor)
        self.find_bar = FindBar(self.editor, self)

        self._ai_request_id = 0
        self.ai = AiAssistantController(self.editor)
        self.ai.succeeded.connect(self._on_ai_succeeded)
        self.ai.failed.connect(self._on_ai_failed)

        self._message = _ClickableLabel("")
        self._message.setWordWrap(True)
        self._message.clicked.connect(self._copy_message)
        # what a click puts on the clipboard: the full traceback when the
        # engine gave us one, so the copy is worth more than the one line
        # that fits in the footer. "" = nothing worth copying.
        self._copy_text = ""
        self._restore_message: Optional[tuple[str, bool]] = None
        self._apply_btn = QPushButton("Apply  (Ctrl+Enter)")
        self._apply_btn.setEnabled(False)
        self._apply_btn.clicked.connect(self.apply_code)

        # Unsaved indicator — amber dot shown when temp edits differ from graph.
        self._unsaved_indicator = QLabel("●")
        _theme.set_qss(self._unsaved_indicator, 
            "color: #eab308; font-size: 14px; font-weight: bold;")
        self._unsaved_indicator.hide()

        # The message gets its own row above the buttons: a word-wrapped
        # traceback from a failed run needs the full width, and sharing the
        # row with the buttons squeezed both. It sits in a scroll area whose
        # height is fitted to the text (see _fit_message_row): one line for a
        # one-line message so there is no gap above the buttons, growing with
        # the text up to MESSAGE_MAX_LINES and then scrolling — so a long
        # traceback is all reachable and the editor is never pushed away. A
        # click still copies the whole thing.
        self._message.setVisible(False)
        self._message.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        _msg_sp = self._message.sizePolicy()
        _msg_sp.setHeightForWidth(True)  # wrap to width, grow in height
        self._message.setSizePolicy(_msg_sp)
        self._message_area = QScrollArea()
        self._message_area.setWidget(self._message)
        self._message_area.setWidgetResizable(True)
        self._message_area.setFrameShape(QFrame.NoFrame)
        self._message_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._message_area.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._message_area.setVisible(False)

        buttons = QHBoxLayout()
        buttons.addWidget(self._unsaved_indicator)
        buttons.addStretch(1)
        buttons.addWidget(self._ask_ai_btn)
        buttons.addWidget(self._save_user_btn)
        buttons.addWidget(self._reset_btn)
        buttons.addWidget(self._apply_btn)

        footer = QVBoxLayout()
        footer.setSpacing(4)
        footer.addWidget(self._message_area)
        footer.addLayout(buttons)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addLayout(header)
        layout.addWidget(self.editor, 1)
        layout.addWidget(self.find_bar)
        layout.addLayout(footer)

        QShortcut(QKeySequence("Ctrl+Return"), self.editor, self.apply_code)
        # WidgetWithChildren, so Ctrl+F in the canvas or a table doesn't get
        # swallowed by a code panel that merely happens to be open
        for keys, slot in (
                ("Ctrl+F", lambda: self.find_bar.open_bar()),
                ("Ctrl+H", lambda: self.find_bar.open_bar(replace=True)),
                ("F3", lambda: self._find_again()),
                ("Shift+F3", lambda: self._find_again(backwards=True))):
            shortcut = QShortcut(QKeySequence(keys), self, slot)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)

        graph.events.code_changed.connect(self._on_code_changed)
        graph.events.label_changed.connect(self._refresh_header)
        graph.events.locked_changed.connect(self._on_locked_changed)
        graph.events.node_removed.connect(self._on_node_removed)

    def _find_again(self, backwards: bool = False) -> None:
        """F3 with the bar shut opens it rather than searching invisibly —
        highlighting matches nobody asked to see, with no ✕ to clear them."""
        if self.find_bar.isHidden():
            self.find_bar.open_bar()
        else:
            self.find_bar.find_next(backwards=backwards)

    def minimumSizeHint(self) -> QSize:
        return QSize(200, 100)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_title()
        self._fit_message_row()

    def _fit_message_row(self) -> None:
        """Height the message row to its wrapped text — one line when that is
        all there is (no gap above the buttons), up to MESSAGE_MAX_LINES, then
        let it scroll. Re-run whenever the text or the width changes."""
        if not self._message_area.isVisibleTo(self):
            return
        line = self._message.fontMetrics().lineSpacing()
        width = self._message_area.viewport().width()
        wrapped = self._message.heightForWidth(width) if width > 0 else line
        if wrapped <= 0:
            wrapped = line
        rows = max(1, min(MESSAGE_MAX_LINES, round(wrapped / line)))
        self._message_area.setFixedHeight(rows * line + 4)

    def _update_title(self) -> None:
        width = self._title.width() or _TITLE_FALLBACK_WIDTH
        metrics = QFontMetrics(self._title.font())
        self._title.setText(
            metrics.elidedText(self._full_title, Qt.ElideRight, width))
        self._title.setToolTip(self._full_title)

    # -------------------------------------------------------------- binding

    def set_node(self, node_id: Optional[str]) -> None:
        # Before switching away from the current node, save any unsaved edits.
        # The node may already be gone (e.g. deletion triggered this switch).
        prev_node = self._graph.nodes.get(self._node_id)
        if prev_node is not None and self.editor.toPlainText():
            current = self.editor.toPlainText()
            if _same_code(current, prev_node.source or ""):
                # nothing to keep, and it would look like an edit once the
                # step's code is changed from somewhere else
                self._temp_edits.pop(self._node_id, None)
            else:
                # Node has temp edits — mark it for canvas indicator.
                prev_node._temp_edit = True
                self._graph.events.temp_edit_changed.emit(
                    self._node_id, True)
                self._temp_edits[self._node_id] = current

        self._node_id = node_id
        self.editor.set_error_line(None)
        # highlights point into the document we're about to replace
        if not self.find_bar.isHidden():
            self.find_bar.close_bar()
        self._show_message("")
        if node_id is None:
            self.editor.setPlainText("")
            self.editor.setEnabled(False)
            self._apply_btn.setEnabled(False)
            self._unsaved_indicator.hide()
            self._full_title = "No node selected"
            self._update_title()
            self._badge.hide()
            self._reset_btn.hide()
            self._save_user_btn.hide()
            self._ask_ai_btn.hide()
            self._popout_btn.hide()
            return

        # Check if we have cached temp edits for this node.
        cached = self._temp_edits.get(node_id)
        if cached is not None:
            source_to_load = cached
        else:
            # No cached edits - load from the actual node source.
            node = self._graph.node(node_id)
            source_to_load = node.source

        self._loading = True
        self.editor.setPlainText(source_to_load or "")
        self._loading = False
        self.editor.setEnabled(True)
        self._apply_locked(self._graph.node(node_id).locked)
        # Show unsaved indicator if the cached edit differs from graph.
        if source_to_load != self._graph.node(node_id).source:
            self._unsaved_indicator.show()
            self._graph.node(node_id)._temp_edit = True
            self._graph.events.temp_edit_changed.emit(node_id, True)
        else:
            self._unsaved_indicator.hide()
            if self._graph.node(node_id)._temp_edit:
                self._graph.node(node_id)._temp_edit = False
                self._graph.events.temp_edit_changed.emit(node_id, False)
        if node_id in self._suggested and source_to_load != self._graph.node(node_id).source:
            self._show_message(self._review_note(node_id))
        else:
            self.show_failure()
        self._refresh_header(node_id)

    def _refresh_header(self, node_id: str) -> None:
        if node_id != self._node_id or self._node_id is None:
            return
        node = self._graph.node(node_id)
        self._full_title = f"{node.label}  —  {node.type_id}"
        self._update_title()
        library = self._registry.maybe_get(node.type_id)
        self._badge.setVisible(node.forked)
        self._reset_btn.setVisible(node.forked and library is not None
                                   and (library.builtin or bool(library.pack)))
        # any bound node's current code can be promoted to a user library node
        self._save_user_btn.setVisible(not node.spec.broken)
        self._ask_ai_btn.setVisible(True)
        self._popout_btn.setVisible(True)

    # ------------------------------------------------------------- unapplied

    def unapplied(self) -> dict[str, str]:
        """The code typed here and not applied, by step. It is no part of the
        flow yet, so no file has it."""
        waiting = dict(self._temp_edits)
        if self._node_id is not None:
            waiting[self._node_id] = self.editor.toPlainText()
        nodes = self._graph.nodes
        return {node_id: code for node_id, code in waiting.items()
                if node_id in nodes
                and not _same_code(code, nodes[node_id].source or "")}

    def take_over(self, node_id: str, code: str) -> None:
        """Go on holding code that was typed in the step's own window, which
        is closing, and not applied there."""
        self._temp_edits[node_id] = code
        self._suggested.pop(node_id, None)
        if node_id == self._node_id:
            self.editor.setPlainText(code)
            self._unsaved_indicator.show()
        self._graph.nodes[node_id]._temp_edit = True
        self._graph.events.temp_edit_changed.emit(node_id, True)

    def forget_unapplied(self) -> None:
        """The flow it was typed for has gone. Opened again, that flow has the
        same ids, and its steps would show code that was let go."""
        self._temp_edits.clear()
        self._suggested.clear()

    # --------------------------------------------------------------- apply

    def apply_code(self) -> None:
        if self._node_id is None:
            return
        node = self._graph.node(self._node_id)
        source = self.editor.toPlainText()
        if source == node.source and not node.spec.broken:
            self._show_message("No changes to apply.")
            return
        # ...a broken node is the exception: its code never loaded, so
        # re-applying it unchanged is exactly the retry you want after
        # installing the package it was missing
        try:
            parse_spec(source, node.type_id)
        except NodeScriptError as exc:
            self._show_message(str(exc), error=True)
            match = _SYNTAX_LINE.search(str(exc))
            self.editor.set_error_line(int(match.group(1)) if match else None)
            return
        self.editor.set_error_line(None)
        self._undo_stack.push(SetCodeCommand(self._graph, self._node_id, source))
        self._show_message("Applied.")

    def open_pop_out(self) -> None:
        """The code in a window as big as the work needs (code_popout). It
        opens with what the panel holds, unapplied edits and all, at the same
        place. What is typed there shows here as you go, unapplied, so the
        panel never disagrees with the window; OK applies it, one undo step,
        the way Apply does, and Cancel puts back what the panel held."""
        from PySide6.QtWidgets import QDialog

        from .code_popout import CodePopOut

        node_id = self._node_id
        if node_id is None:
            return
        node = self._graph.node(node_id)
        read_only = self.editor.isReadOnly()
        dialog = CodePopOut(f"{node.label} — code", self.editor.toPlainText(),
                            type_id=node.type_id, read_only=read_only,
                            parent=self)
        cursor = dialog.editor.textCursor()
        cursor.setPosition(min(self.editor.textCursor().position(),
                               dialog.editor.document().characterCount() - 1))
        dialog.editor.setTextCursor(cursor)
        dialog.editor.centerCursor()
        dialog.editor.set_error_line(self.editor.error_line)
        original = self.editor.toPlainText()

        def follow(value: str) -> None:
            if self._node_id == node_id and self.editor.toPlainText() != value:
                self.editor.setPlainText(value)
        if not read_only:
            dialog.edited.connect(follow)
        accepted = dialog.exec() == QDialog.Accepted
        new = dialog.editor.toPlainText()
        dialog.deleteLater()
        # the node can have gone while the window was up (a run's error
        # doesn't move the panel, but a delete from elsewhere does)
        if read_only or self._node_id != node_id:
            return
        if not accepted:
            follow(original)
            return
        follow(new)
        self.apply_code()

    def _save_as_user_node(self) -> None:
        if self._node_id is not None:
            self.save_as_user_node_requested.emit(self._node_id)

    def _reset_to_library(self) -> None:
        if self._node_id is None:
            return
        node = self._graph.node(self._node_id)
        library = self._registry.maybe_get(node.type_id)
        if library is not None:
            self._undo_stack.push(
                ResetCodeCommand(self._graph, self._node_id, library))

    # ------------------------------------------------------------------ ai

    def _ask_ai(self) -> None:
        if self._node_id is None:
            return
        instruction, ok = QInputDialog.getMultiLineText(
            self, "Ask AI",
            "Describe the change, e.g. \"format the date column as "
            "YYYY-MM-DD\" or \"filter out rows where price is negative\":")
        if not ok or not instruction.strip():
            return
        node = self._graph.node(self._node_id)
        self._ai_request_id += 1
        self._ask_ai_btn.setEnabled(False)
        self._show_message("Asking the AI…")
        self.ai.request_suggestion(
            self._ai_request_id, self.editor.toPlainText(),
            instruction, node.type_id, load_llm_config(),
            values(self._graph) | typed(self._graph))

    def _on_ai_succeeded(self, request_id: int, code: str) -> None:
        self._ask_ai_btn.setEnabled(True)
        if request_id != self._ai_request_id or self._node_id is None:
            return  # stale reply, or the user switched nodes meanwhile
        # Populate the editor as if the user had typed it themselves — this
        # is a suggestion for review, never applied automatically. The user
        # still has to read it and press Apply.
        self.editor.setPlainText(code)
        if code != self._graph.node(self._node_id).source:
            self._unsaved_indicator.show()
        self._show_message(
            "AI suggestion loaded — review the code, then Apply.")

    def _on_ai_failed(self, request_id: int, message: str) -> None:
        self._ask_ai_btn.setEnabled(True)
        if request_id != self._ai_request_id:
            return
        self._show_message(message, error=True)

    # ------------------------------------------------------ others' code

    def suggest_code(self, node_id: str, code: str, by: str = "Flo") -> None:
        """Put code someone else wrote (the Flo Assistant) in a node's editor
        as an unapplied edit — exactly where Ask AI's suggestion goes. It is
        not applied and so never runs: the user reads it and presses Apply,
        and until then the node keeps the code it had."""
        node = self._graph.nodes.get(node_id)
        if node is None:
            return
        self._suggested[node_id] = by
        self._temp_edits[node_id] = code
        if node_id == self._node_id:
            self._loading = True
            self.editor.setPlainText(code)
            self._loading = False
            self._unsaved_indicator.show()
            self._show_message(self._review_note(node_id))
        node._temp_edit = True
        self._graph.events.temp_edit_changed.emit(node_id, True)

    def discard_suggestion(self, node_id: str, code: str) -> None:
        """Take back code `suggest_code` put there (its chat turn was
        undone) — unless the user has changed it since, which makes it
        theirs."""
        node = self._graph.nodes.get(node_id)
        if node is None:
            return
        if node_id == self._node_id:
            if self.editor.toPlainText() != code:
                return
            self._loading = True
            self.editor.setPlainText(node.source or "")
            self._loading = False
            self._unsaved_indicator.hide()
            self._show_message("")
        elif self._temp_edits.get(node_id) != code:
            return
        self._temp_edits.pop(node_id, None)
        self._suggested.pop(node_id, None)
        if node._temp_edit:
            node._temp_edit = False
            self._graph.events.temp_edit_changed.emit(node_id, False)

    def _review_note(self, node_id: str) -> str:
        return (f"{self._suggested.get(node_id, 'Flo')} wrote this code — "
                "it is not applied yet. Read it, then Apply.")

    # -------------------------------------------------------------- events

    def _on_code_changed(self, node_id: str) -> None:
        """Graph-side code change (apply, undo/redo, reset) — reload text."""
        if node_id != self._node_id or self._loading:
            return
        # Clear cached temp edit since the graph now owns this version.
        self._temp_edits.pop(node_id, None)
        self._suggested.pop(node_id, None)
        self._graph.node(node_id)._temp_edit = False
        self._unsaved_indicator.hide()
        node = self._graph.node(node_id)
        if self.editor.toPlainText() != node.source:
            self._loading = True
            self.editor.setPlainText(node.source)
            self._loading = False
        self.editor.set_error_line(None)
        self._refresh_header(node_id)

    def _on_node_removed(self, node_id: str) -> None:
        if node_id == self._node_id:
            self.set_node(None)

    def on_node_failed(self, node_id: str, error: NodeError) -> None:
        if node_id == self._node_id:
            self._show_failure(error.message, error.script_line,
                               error.formatted_tb)

    def show_failure(self) -> None:
        """Say why the node shown stopped, if it did: it may have been
        selected long after."""
        if self._node_id and (failure := self.failure_of(self._node_id)):
            self._show_failure(*failure)

    def _show_failure(self, why: str, line: Optional[int], whole: str) -> None:
        # with edits that aren't applied, that line may be another one here
        if self.editor.toPlainText() == self._graph.node(self._node_id).source:
            self.editor.set_error_line(line)
        self._show_message(why, error=True, copy_text=whole or why)

    def go_to_error(self) -> None:
        """Bring the marked line into view, if there is one."""
        if self.editor.error_line:
            self.editor.setTextCursor(QTextCursor(
                self.editor.document().findBlockByNumber(
                    self.editor.error_line - 1)))
            self.editor.centerCursor()

    def on_node_succeeded(self, node_id: str) -> None:
        if node_id == self._node_id:
            self.editor.set_error_line(None)
            self._show_message("")

    def _on_locked_changed(self, node_id: str, locked: bool) -> None:
        if node_id == self._node_id:
            self._apply_locked(locked)

    def _apply_locked(self, locked: bool) -> None:
        """Read-only, not disabled: the code of a locked node is still worth
        reading, scrolling and copying out of — it is only editing that the
        lock is there to stop."""
        self.editor.setReadOnly(locked)
        self._apply_btn.setEnabled(not locked)
        if locked:
            self._show_message("\N{LOCK} Locked — right-click the node and "
                               "choose Unlock to edit.")
        elif self._message.text().startswith("\N{LOCK}"):
            self._show_message("")

    def _show_message(self, text: str, error: bool = False,
                      copy_text: Optional[str] = None) -> None:
        self._restore_message = None
        self._message.setText(text)
        self._message.setVisible(bool(text))
        self._message_area.setVisible(bool(text))
        self._fit_message_row()
        # errors are the thing worth lifting out; "Applied." is not
        self._copy_text = copy_text if copy_text is not None \
            else (text if error else "")
        # the tooltip carries the full traceback the one-line label elides
        self._message.setToolTip(f"{self._copy_text}\n\n(click to copy)"
                                 if self._copy_text else "")
        self._message.setCursor(Qt.PointingHandCursor if self._copy_text
                                else Qt.ArrowCursor)
        _theme.set_qss(self._message, 
            "color: #ef4444;" if error else "color: #9ca3af;")

    def _copy_message(self) -> None:
        """Put the current error on the clipboard, confirming in the label
        itself and putting the error back a moment later — a status bar
        message would be nowhere near where the click happened."""
        if not self._copy_text:
            return
        QApplication.clipboard().setText(self._copy_text)
        if self._restore_message is None:
            self._restore_message = (self._message.text(),
                                     "#ef4444" in self._message.styleSheet())
        self._message.setText("Copied to clipboard.")
        QTimer.singleShot(1200, self._restore_after_copy)

    def _restore_after_copy(self) -> None:
        if self._restore_message is None:
            return  # a new message landed meanwhile; leave it alone
        text, error = self._restore_message
        copy_text = self._copy_text
        self._show_message(text, error=error, copy_text=copy_text)
