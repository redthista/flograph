"""Going to what Find (Ctrl+F) found: the part of it that needs the window,
because the place may be on another tab, in Properties or in a report.

Looking through the list, by typing or with the arrows, never changes the
flow. A step folded away in a frame, or in a box whose tab is closed, is shown
by that box, with the step itself in Properties. Choosing a row, by Enter or a
click, goes all the way: it unfolds what is in the way and opens the tab. That
does change the flow, so the status line says so, and how to take it back.
"""
from __future__ import annotations

from PySide6.QtGui import QKeySequence

from flograph import secrets
from flograph.core import search

#: how long the status line says what was unfolded
_SAID_MS = 10_000


def go_to(window, hit: search.Hit, chosen: bool) -> None:
    """Bring the window to a row of the list; `chosen` by Enter or a click."""
    kind, item_id = hit.place
    if kind == "page":
        # Only when asked to: the list itself isn't on a page
        if chosen:
            _open_page(window, hit)
        return
    if chosen:
        _open_up(window, kind, item_id)
    else:
        window._navigate_to(*_on_show(window.graph, kind, item_id))
    if kind != "node":
        return
    if not window.scene.node_items[item_id].isSelected():
        # It is in a box, and that is what is selected
        window.params_panel.set_node(item_id)
        window.editor_panel.set_node(item_id)
        window.inspector_panel.show_node(item_id)
    best = hit.entries[0]
    if best.param:
        window.params_panel.show_setting(best.param)
    elif best.kind == search.CODE and not window.editor_dock.isHidden():
        window.editor_panel.find_bar.look_for(_matched(hit))


def _matched(hit: search.Hit) -> str:
    """What was looked for, as it is written in the text it was found in."""
    best = hit.entries[0]
    at = best.low.find(hit.asked)
    return best.text[at:at + len(hit.asked)]


def _holder(graph, item):
    """The box with the canvas `item` is on, if the tab of it is closed."""
    if not item.canvas or item.canvas in graph.pages:
        return None
    return next((frame for frame in graph.frames.values()
                 if frame.own_canvas == item.canvas), None)


def _on_show(graph, kind: str, item_id: str) -> tuple[str, str]:
    """Where to look without opening a tab: the place, or the box it is in."""
    seen = set()
    while True:
        box = _holder(graph, getattr(graph, f"{kind}s")[item_id])
        if box is None or box.id in seen:
            return kind, item_id
        seen.add(box.id)
        kind, item_id = "frame", box.id


def _open_up(window, kind: str, item_id: str) -> None:
    """Go to a place with whatever is in the way opened, and say what was."""
    # What was typed in Properties just now is a step of its own to undo
    window.params_panel.flush_pending()
    before = window.undo_stack.index()
    item = getattr(window.graph, f"{kind}s")[item_id]
    tab = _holder(window.graph, item)
    window._onto_canvas_of(item)
    unfolded = ([] if kind == "shape"
                else window.scene.unfold_to(kind, item_id))
    window._navigate_to(kind, item_id)
    window.view.search_bar.click_made = before, window.undo_stack.index()

    if tab is not None or unfolded:
        _say_what_was(window, kind, item, tab, unfolded)
    elif kind == "shape" and item.hidden:
        window.show_status(
            "This shape is hidden. The Selection panel shows it again.",
            _SAID_MS)


def _say_what_was(window, kind: str, item, tab, unfolded: list[str]) -> None:
    """What was opened and unfolded on the way to `item`, and how to take it
    back, for as long as that is so."""
    known = secrets.typed(window.graph) | secrets.values(window.graph)

    def called(name: str, else_: str) -> str:
        return secrets.hide(name, known) if name else else_

    said = []
    if tab is not None:
        said.append(f"opened the tab {called(tab.title, 'of a frame')}")
    if unfolded:
        said.append("unfolded " + " and ".join(
            called(title, "a frame") for title in unfolded))
    # A shape has no name
    name = called("" if kind == "shape" else
                  item.label if kind == "node" else item.title, "it")
    back = ("folds it again" if len(unfolded) == 1 else
            "folds them again" if unfolded else "closes it again")
    key = window.action_undo.shortcut().toString(QKeySequence.NativeText)
    text = " and ".join(said)
    text = (f"{text[0].upper()}{text[1:]} to show {name}. "
            f"{key or 'Undo'} {back}.")
    window.show_status(text, _SAID_MS)

    def no_longer(_index: int) -> None:
        window.undo_stack.indexChanged.disconnect(no_longer)
        if window.status_message() == text:
            window.show_status("")
    window.undo_stack.indexChanged.connect(no_longer)


def _open_page(window, hit: search.Hit) -> None:
    """The page, and in a report the place in its text."""
    page_id = hit.place[1]
    window.page_bar.select_page(page_id)
    best = hit.entries[0]
    widget = window._dashboard_pages.get(page_id)
    if widget is None:
        return                  # a canvas tab
    # To the page and nothing on it, where a second Enter could press a
    # button or write in the report
    widget.setFocus()
    if best.kind != search.TEXT:
        return
    text = widget.editor.toPlainText()
    at = search.place_in(text, best, best.low.find(hit.asked))
    end = at + len(hit.asked)
    if search.folded(text[at:end]) == hit.asked:    # edited since, it may not
        window._show_in_report(page_id, at, len(hit.asked), select=False)
