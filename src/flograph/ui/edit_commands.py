"""Who gets Edit > Cut, Copy, Paste and the like.

Their shortcuts are the window's, so Qt runs them before the widget with the
keyboard sees the key, and what they do on the canvas is done to steps: Cut
takes them out of the flow. So whatever has the keyboard is asked first, and
the canvas gets a command only while it is what is on show.

A table takes one by a method `edit_command(what)`, which says whether the
command was for it.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QAbstractSlider, QAbstractSpinBox,
    QApplication, QComboBox, QGraphicsProxyWidget, QGraphicsView, QLabel,
    QLineEdit, QPlainTextEdit, QTextEdit, QWidget,
)

from .table_copy import SAID_MS

#: What each is called in "Nothing cut: …", for those that act on steps.
DONE = {"cut": "cut", "copy": "copied", "paste": "pasted",
        "duplicate": "duplicated", "rename": "renamed"}

#: What has the keyboard after a click in it, on a card or in a panel. A step
#: selected on the canvas may be another one than it is about.
_CONTROLS = (QAbstractItemView, QAbstractButton, QAbstractSlider,
             QAbstractSpinBox, QComboBox, QLabel)

#: Set on a box of Properties once Ctrl+Z in it has gone on to the flow.
_WENT_ON = "undo_went_on"


def keyboard_widget() -> "QWidget | None":
    """The widget that keys go to. To Qt it is the view that draws them, for
    one on a card or a dashboard tile."""
    widget = QApplication.focusWidget()
    if isinstance(widget, QGraphicsView) and widget.scene() is not None:
        item = widget.scene().focusItem()
        if isinstance(item, QGraphicsProxyWidget) and item.widget() is not None:
            return item.widget().focusWidget() or widget
    return widget


def taken(window, what: str) -> bool:
    """Give `what` to the widget with the keyboard, or say on the status line
    of `window` why nothing came of it. False if it is the canvas's."""
    widget = keyboard_widget()
    if _by_text(window, widget, what):
        return True
    above = widget
    while above is not None:
        if hasattr(above, "edit_command") and above.edit_command(what):
            return True
        if hasattr(above, "triggerPageAction") and _by_web_page(above, what):
            return True
        above = above.parentWidget()
    why = _why_not_the_canvas(window, widget, what) if what in DONE else ""
    if why:
        window.show_status(f"Nothing {DONE[what]}{why}", SAID_MS)
    return bool(why)


def _text_box(widget) -> "QWidget | None":
    """The text box that `widget` is, or the one in a box for a number, a date
    or a choice that is typed into."""
    if isinstance(widget, (QAbstractSpinBox, QComboBox)):
        return widget.findChild(QLineEdit)
    return widget if isinstance(
        widget, (QPlainTextEdit, QTextEdit, QLineEdit)) else None


def _has_own(box, what: str) -> bool:
    """Has a text box something of its own to undo, or to redo?"""
    history = box if isinstance(box, QLineEdit) else box.document()
    return history.isUndoAvailable() if what == "undo" \
        else history.isRedoAvailable()


def _is_the_flows(stack, box, what: str) -> bool:
    """Is Undo or Redo in a box of Properties for the flow? When the box has
    nothing left of its own. And what was undone last is redone first: a redo
    in the box is a new change, and the flow would have nothing left to
    redo after it."""
    return not _has_own(box, what) or (
        what == "redo" and bool(box.property(_WENT_ON)) and stack.canRedo())


def _loses_a_redo(window, box) -> bool:
    """Would the flow's Undo write a box of Properties anew while the box
    can still redo something? That would be lost: the flow knows nothing of
    it."""
    if _has_own(box, "undo") or not _has_own(box, "redo"):
        return False
    panel, stack = window.params_panel, window.undo_stack
    panel.flush_pending()
    return stack.canUndo() and panel.undo_rewrites(
        box, stack.command(stack.index() - 1))


def goes_to_the_flow(stack, widget, event) -> bool:
    """Is `event` a box of Properties asking to keep Ctrl+Z or Ctrl+Y from
    the window, when it is for the flow? It does so by nature, so the key
    did nothing in a box that was made anew while someone typed into it."""
    if event.type() != QEvent.ShortcutOverride:
        return False
    what = "undo" if event.matches(QKeySequence.Undo) else \
        "redo" if event.matches(QKeySequence.Redo) else ""
    box = _text_box(widget) if what else None
    return box is not None and _is_the_flows(stack, box, what)


def _by_text(window, widget, what: str) -> bool:
    label = widget if isinstance(widget, QLabel) \
        and widget.hasSelectedText() else None
    box = _text_box(widget)
    if label is not None and what == "copy":
        QApplication.clipboard().setText(label.selectedText())
        return True
    if what in ("cut", "paste") and (
            label is not None or box is not None and box.isReadOnly()):
        window.show_status(f"Nothing {DONE[what]}: this text is only to read.",
                           SAID_MS)
        return True
    if box is None or what in ("duplicate", "rename"):
        return False
    if what in ("undo", "redo"):
        # text that is only for reading has nothing to undo, and must not
        # stand between Ctrl+Z and the flow because it was clicked on
        if box.isReadOnly():
            return False
        in_properties = window.params_panel.isAncestorOf(widget)
        if what == "undo" and in_properties and _loses_a_redo(window, box):
            window.show_status(
                "Nothing undone: Redo can still bring back what was typed "
                "here. To undo more, click the canvas first.", SAID_MS)
            return True
        if box is not widget and not _has_own(box, what):
            return False
        if in_properties and _is_the_flows(window.undo_stack, box, what):
            box.setProperty(_WENT_ON, True)
            return False
    getattr(box, what)()
    return True


def _by_web_page(view, what: str) -> bool:
    from PySide6.QtWebEngineCore import QWebEnginePage
    action = {"cut": "Cut", "copy": "Copy", "paste": "Paste",
              "selectAll": "SelectAll"}.get(what)
    if action is not None:
        view.triggerPageAction(getattr(QWebEnginePage.WebAction, action))
    return action is not None


def _why_not_the_canvas(window, widget, what: str) -> str:
    """The rest of "Nothing copied…", or "" where steps are what is meant."""
    if window._docks_away():
        page = window.graph.pages.get(window._current_page_id)
        if page is not None and window.app_view.locks(page):
            return ": this page is locked."
        if page is None or page.kind != "dashboard" or what == "rename":
            return ": the canvas is not on show."
        return (". Right-click the page to paste a tile." if what == "paste"
                else ". Right-click a tile to copy it.")
    # the lists of steps are another way to pick them on the canvas
    if isinstance(widget, _CONTROLS) and what in (
            "cut", "copy", "paste") and not any(
            panel.isAncestorOf(widget)
            for panel in (window.navigator_panel, window.selection_panel)):
        return ": click the canvas first."
    return ""
