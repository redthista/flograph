"""The window as whoever is handed a flow sees it: its pages, locked, with
Refresh, and none of what the flow is made with. `sync` says in one place what
can be done at the moment, in both views.
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING, Iterable, Iterator, Optional

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QMenu, QMessageBox
from shiboken6 import isValid

from flograph.core.page_nav import (
    CANVAS_KIND, PAGE_SCHEME, page_for_link, reader_pages)
from flograph.core.page_needs import shown
from flograph.core.report_lint import _PAGE_LINK_RE
from flograph.core.usage import BODY_PARAM, REPORT_CARD
from flograph.core.varlinks import NOTE_CARD
from flograph.engine import data_read, pressure

from .app_bar import AppBar, ViewSwitch
from .app_refresh import PageRefresh, each_refresh_asks, not_run_by_refresh
from .commands import SetOpenPageCommand, SetOpensAsAppCommand

if TYPE_CHECKING:
    from flograph.core import Page

#: The menu of the app view, and so the commands there are in it, by their
#: names in AppView or the window. "" is a line
MENU = ("action_refresh", "action_stop", "",
        "action_undo", "action_redo", "",
        "action_cut", "action_copy", "action_paste", "",
        "action_open", "_recent_menu", "action_save", "action_save_as", "",
        "action_files_read", "action_what_changed", "action_docs", "",
        "action_quit")


class AppView(QObject):

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        self.on = False
        #: Refresh, its words, and which pages have something behind
        self.fresh = PageRefresh(window)
        self.fresh.changed.connect(self.show_state)
        #: the pages, over everything else, and the buttons that go with them
        self.bar = AppBar()
        self._switches: list[ViewSwitch] = []
        self.add_switch(self.bar.switch)
        self.bar.hide()
        self.bar.page_chosen.connect(window.page_bar.select_page)
        self.bar.refresh.clicked.connect(self._refresh_or_stop)
        self.bar.save.clicked.connect(window.keeping.save)
        self.bar.export.menu().aboutToShow.connect(self._fill_export)
        #: the page in front when it was entered, None for the canvas, and
        #: the one in front when it was last left
        self._came_from: Optional[str] = None
        self._was_on = ""
        #: whether anything was changed in editing since the flow was opened
        self._edited = False
        #: the commands `sync` switched off that were on
        self._refused: set[QAction] = set()
        self.action_refresh = QAction("Refresh", self)
        self.action_refresh.setAutoRepeat(False)    # a key that is held down
        self.action_refresh.triggered.connect(self.refresh)
        self.action_stop = QAction("Stop", self)
        self.action_stop.triggered.connect(self._stop)
        self._look = QTimer(self, singleShot=True, interval=0)
        self._look.timeout.connect(self.show_state)

        pages = window.page_bar
        pages.may_select = self.may_show
        pages.set_open_page_requested.connect(self._set_open_page)
        pages.set_opens_as_app_requested.connect(self._set_opens_as_app)
        events = window.graph.events
        events.opening_changed.connect(self._show_ticks)
        events.page_changed.connect(lambda _: self.sync())
        for event in (events.page_added, events.page_removed,
                      events.pages_reordered):
            event.connect(lambda _: self._look.start())
        window.undo_stack.indexChanged.connect(self._note_edit)

    # ------------------------------------------------------ on and off

    def add_switch(self, switch: ViewSwitch) -> ViewSwitch:
        """One more place to go from one view to the other."""
        self._switches.append(switch)
        switch.chosen.connect(self._go_to)
        return switch

    def _go_to(self, app: bool) -> None:
        if app:
            self.enter()
        else:
            self.leave()
        self._show_switch()

    def _show_switch(self) -> None:
        there = bool(self.pages())
        for switch in self._switches:
            switch.show_view(self.on, there)

    def opened(self, path: str, forced: str = "") -> None:
        """A flow is in the window, "" for one without a file of its own. Show
        the page to begin with. `forced` is "app" or "edit" where the command
        line said so."""
        window = self._window
        # an unsaved version of a file goes by what was chosen for the file
        path = path or window._project_path or ""
        self._was_on, self._edited = "", False
        self.fresh.forget()
        self._show_ticks()
        self._show_switch()
        if self._opens_as_app(path, forced):
            if self.pages():
                self.enter()
                return
            window.page_notice.say_once(
                "no-page", "This flow has no page to show yet.")
        last = f"active_page/{path}"
        page = (window.settings.value(last) if path
                and window.settings.contains(last) else window.graph.open_page)
        if page and page in window.graph.pages:
            window.page_bar.select_page(page)

    def enter(self) -> None:
        window, pages = self._window, self.pages()
        if self.on or not pages:
            return
        window._take_in_edits()
        self._came_from, self.on = window._current_page_id, True
        window.page_stack.begin_reading()
        self._fill_menu()
        self._lock_and_fit()
        self.fresh.begin()
        window.page_bar.select_page(self._first_page(pages))
        window._sync_start_screen_chrome()
        window.stopped_steps.retell()
        self.show_state()

    def leave(self, quietly: bool = False) -> None:
        """`quietly`: the flow itself is going, so there is nothing to show
        and nothing to say."""
        window = self._window
        if not self.on:
            return
        self.on, self._was_on = False, window._current_page_id or ""
        self.fresh.end(for_good=quietly)
        if not quietly:
            window.page_stack.end_reading()
            self._lock_and_fit()
        # the bar goes first, so that the panels come back into the room
        # they had
        window._sync_start_screen_chrome()
        if not quietly:
            page = (self._came_from if self._came_from in window.graph.pages
                    else None)
            window.page_bar.select_page(page)
            if window._current_page_id != page:
                # its tab came to the front as the last page went, when that
                # was not to be gone to
                window._on_current_page_changed(page)
            window.stopped_steps.retell()

    def _first_page(self, pages: "list[Page]") -> str:
        ids = [page.id for page in pages]
        return next(filter(ids.__contains__, (
            self._window._current_page_id, self._was_on,
            self._window.graph.open_page)), ids[0])

    def pages(self) -> "list[Page]":
        """The pages there are to read, in their order."""
        return reader_pages(self._window.graph.pages)

    def _lock_and_fit(self) -> None:
        """Have every page ask `locks` and `fits` again."""
        for page in list(self._window.graph.pages.values()):
            self._window._on_page_changed(page)

    # -------------------------------------------- how this PC opens a flow

    def _opens_as_app(self, path: str, forced: str) -> bool:
        """What the command line says, then what was done on this PC, then
        what the file says. A flow without a file was made here."""
        if forced:
            return forced == "app"
        if not path or self._window.settings.value(_own_choice(path)):
            return False
        return self._window.graph.opens_as_app

    def _note_edit(self, _index: int) -> None:
        if not self.on:
            self._edited = True

    def saved(self) -> None:
        """The flow was saved, in either view. Whoever changes how it is made
        goes on seeing that."""
        if self._edited:
            self._edited = False
            self._open_for_editing()

    def _open_for_editing(self) -> None:
        if path := self._window._project_path:
            self._window.settings.setValue(_own_choice(path), "edit")

    def saved_as(self, old_path: Optional[str]) -> None:
        """The flow has another file from now on. `old_path` was the last."""
        if old_path and self._window.settings.value(_own_choice(old_path)):
            self._open_for_editing()

    # --------------------------------------------- the ticks of a page's tab

    def _set_open_page(self, page_id: str) -> None:
        self._window.undo_stack.push(
            SetOpenPageCommand(self._window.graph, page_id))

    def _set_opens_as_app(self, on: bool) -> None:
        self._window.undo_stack.push(
            SetOpensAsAppCommand(self._window.graph, on))
        if on:
            self._open_for_editing()
            box = self.about_others()
            box.exec()
            if box.clickedButton() == box.look:
                self.enter()

    def _show_ticks(self) -> None:
        window, graph = self._window, self._window.graph
        window.page_bar.open_page = graph.open_page
        window.page_bar.opens_as_app = graph.opens_as_app

    def about_others(self) -> QMessageBox:
        """What there is to know when a flow is to open as an app."""
        graph = self._window.graph
        said = ["Others will see only the pages. On this PC it goes on "
                "opening for editing."]
        if left := not_run_by_refresh(graph):
            them = "it" if len(left) == 1 else "them"
            said.append(
                f"For them, Refresh doesn't run {_in_words(left)}, because "
                f"no page shows {them}. Put a button on the page to let "
                f"readers run {them}.")
        if again := each_refresh_asks(graph):
            said.append(
                f"Each Refresh runs {_in_words(again)} again, whether there "
                f"is anything new or not. That can take time, and some "
                f"services charge for it.")
        for page, by in _to_no_page_of_theirs(graph).items():
            said.append(
                f"For them, {_in_words(by)} {'leads' if len(by) == 1 else 'lead'}"
                f" nowhere: {page} is not among the pages they see.")
        box = QMessageBox(self._window)
        box.setWindowTitle("Opens as an App")
        box.setIcon(QMessageBox.Information)
        box.setTextFormat(Qt.PlainText)
        box.setText("\n\n".join(said))
        box.look = box.addButton("See What They See",
                                 QMessageBox.AcceptRole)
        box.setDefaultButton(box.addButton(QMessageBox.Ok))
        return box

    # ------------------------------------------------------ while it is on

    def refresh(self) -> None:
        """Bring what the pages show up to date."""
        self._window._take_in_edits()
        self.fresh.start()

    def _refresh_or_stop(self) -> None:
        if self.fresh.running:
            self.fresh.stop()
        else:
            self.refresh()

    def _stop(self) -> None:
        """Esc: a Refresh, or what a pick or a button on the page started."""
        if self.fresh.running:
            self.fresh.stop()
        else:
            self._window.engine.cancel()

    def show_state(self) -> None:
        """Say on the bar what is so now."""
        self._show_switch()
        if not self.on:
            return
        window, fresh, pages = self._window, self.fresh, self.pages()
        if not pages:
            self.leave()        # Undo has taken away the last one
            self._show_switch()
            return
        self.bar.pages.set_pages(pages if len(pages) > 1 else ())
        if window._current_page_id not in (page.id for page in pages):
            window.page_bar.select_page(self._first_page(pages))
        front = window.graph.pages.get(window._current_page_id)
        self.bar.pages.show_state(front.id if front else "", [
            page.id for page in pages if fresh.behind(page.id)])
        self.bar.show_words(
            data_read.behind(window.graph, window.engine.cache,
                             shown(window.graph, front)).sentence()
            if front else "", fresh.words, fresh.amber)
        self.bar.show_refresh(fresh.running, fresh.percent,
                              *(action.shortcut().toString(
                                  QKeySequence.NativeText)
                                for action in (self.action_refresh,
                                               self.action_stop)))
        self.bar.show_save(self.unsaved())

    def unsaved(self) -> bool:
        """Whether there is anything that the file doesn't have."""
        return (bool(self._window.keeping.to_keep())
                or not self._window.undo_stack.isClean())

    def locks(self, page: "Page") -> bool:
        """Whether this page can't be rearranged."""
        return self.on or page.view_mode

    def fits(self, page: "Page") -> bool:
        """Whether this page is scaled to the window."""
        return page.fit_to_window

    def may_show(self, page_id: Optional[str]) -> bool:
        """Whether this page can be gone to, None for the model's canvas."""
        return not self.on or page_id in (page.id for page in self.pages())

    def running_only(self, node_ids: Iterable[str]) -> list[str]:
        """Of the steps a change on a page would run, those that may."""
        return (self.fresh.running_only(node_ids) if self.on
                else list(node_ids))

    def to_read(self, registered: list[str]) -> list[str]:
        """Of the results in the file, those to have in memory: what the
        pages show, the one in front first and the others as far as there is
        room. A figure that is here stays, wherever the file goes."""
        cache, there = self._window.engine.cache, set(registered)
        front = self._window._current_page_id
        used, total, free = pressure.read_memory()
        wanted: dict[str, None] = {}
        for page in sorted(self.pages(), key=lambda p: p.id != front):
            for node_id in self._read_by(page):
                if node_id in wanted or node_id not in there:
                    continue
                entry = cache.get(node_id)
                size = entry.memory_bytes if entry is not None else 0
                if page.id == front or not pressure.machine_is_tight(
                        used + size, total, free - size):
                    wanted[node_id] = None
                    used, free = used + size, free - size
        return list(wanted)

    def _read_by(self, page: "Page") -> Iterator[str]:
        """What a page shows, and what feeds those of its cards that show
        what they are given."""
        from .canvas.node_item import card_kind
        graph = self._window.graph
        for node_id in shown(graph, page):
            yield node_id
            if card_kind(graph.nodes[node_id]) \
                    in self._window._CARD_READS_INPUTS:
                for port in graph.nodes[node_id].spec.inputs:
                    wire = graph.input_connection(node_id, port.name)
                    if wire is not None:
                        yield wire.src_node
                yield from graph.var_sources(node_id)

    def show_step(self, node_id: str) -> None:
        """Bring the page to the front that shows this step, which was
        clicked in a list."""
        window = self._window
        front, graph = window._current_page_id, window.graph
        for page in sorted(self.pages(), key=lambda page: page.id != front):
            if node_id in shown(graph, page):
                window.page_bar.select_page(page.id)
                return
        window.show_status(
            f"No page shows {window.graph.nodes[node_id].label}.", 4000)

    # ----------------------------------------------------------- the menus

    def _fill_menu(self) -> None:
        """The menu with what is allowed. Its keys only work from here: those
        of the window's own menu go with the button it hangs on."""
        window, menu = self._window, self.bar.menu
        for own, theirs in ((self.action_refresh, window.action_run),
                            (self.action_stop, window.action_cancel)):
            own.setShortcuts(theirs.shortcuts())
        if menu.actions():
            return
        for name in MENU:
            if not name:
                menu.addSeparator()
                continue
            entry = getattr(self, name, None) or getattr(window, name)
            menu.addAction(entry.menuAction() if isinstance(entry, QMenu)
                           else entry)

    def _fill_export(self) -> None:
        from .dashboard.page_export import fill_export_menu
        menu = self.bar.export.menu()
        menu.clear()
        fill_export_menu(menu, self._window, self._window._current_page_id)

    # ---------------------------------------------------- what can be done

    def sync(self) -> None:
        """Switch every command on or off. Run's among them: with the start
        screen up, F5 must not run a flow that nobody can see, nor Ctrl+V
        paste into it."""
        window = self._window
        busy, there = window.engine.active, not window.front_page_visible
        rules = self._rules(busy, there)
        if self.on:
            # all but what is in the menu of the app view, so that a command
            # somebody adds to the window is off here until it is put in
            allowed = self._below(self.bar.menu.actions())
            for action in self._commands().difference(allowed):
                if action not in rules and action.isEnabled():
                    self._refused.add(action)
                rules[action] = False
        else:
            rules = {**dict.fromkeys(filter(isValid, self._refused), True),
                     **rules}
            self._refused.clear()
        for action, may in rules.items():
            action.setEnabled(may)
        # while one is going it says so
        self.action_refresh.setEnabled(
            self.on and there and (not busy or self.fresh.running))
        self.action_stop.setEnabled(self.on and busy)
        self._look.start()

    def _rules(self, busy: bool, there: bool) -> dict[QAction, bool]:
        """The commands that come and go with what is on show, and whether
        each can be given."""
        window = self._window
        rules = dict.fromkeys(self._below([
            window.action_next_stopped, window.action_reset_caches,
            window.action_reset_selected_caches,
            window._edit_menu.menuAction(), window._dates_menu.menuAction(),
        ]), there)
        page = window.graph.pages.get(window._current_page_id)
        if page is not None and page.view_mode:
            # they change the canvas behind it, or the page
            rules.update(dict.fromkeys(self._below([
                window.action_add_frame, window.action_bypass,
                window._shape_menu.menuAction(),
                window._align_menu.menuAction(),
                window._dates_menu.menuAction()]), False))
        rules[window.action_run] = there and not busy
        rules[window.action_run_selected] = there and not busy
        rules[window.action_cancel] = busy
        return rules

    def _commands(self) -> set[QAction]:
        """Every command of the window: in its menus, and on the window and
        the canvas by themselves."""
        window = self._window
        return self._below([*window._menu_root.actions(), *window.actions(),
                            *window.view.actions()])

    def _below(self, actions: Iterable[QAction]) -> set[QAction]:
        """These, and what is in the menus among them. An action isn't asked
        for its menu: in PySide 6.11 the menu is gone afterwards."""
        menus = {menu.menuAction(): menu
                 for menu in self._window.findChildren(QMenu)}
        found, left = set(), list(actions)
        while left:
            action = left.pop()
            if action not in found and not action.isSeparator():
                found.add(action)
                if action in menus:
                    left.extend(menus[action].actions())
        return found


def _own_choice(path: str) -> str:
    """Where it is kept that this PC opens this flow for editing."""
    path = os.path.normcase(os.path.abspath(path)).replace("\\", "/")
    return f"opens_in/{path}"


def _to_no_page_of_theirs(graph) -> dict[str, list[str]]:
    """What on the pages leads to a tab that readers don't have: `{the tab:
    [the buttons and links to it]}`."""
    found: dict[str, dict[str, None]] = {}
    for page in reader_pages(graph.pages):
        steps = [graph.nodes[nid] for nid in shown(graph, page)]
        there = [(node.label, str(node.params.get("page") or ""))
                 for node in steps if node.spec.card == "button"
                 and node.params.get("action") == "Go to page"]
        texts = [(page.title, page.body)] + [
            (node.label, str(node.params.get(BODY_PARAM) or ""))
            for node in steps if node.spec.card in (NOTE_CARD, REPORT_CARD)]
        there += [(f"a link on {name}", page_for_link(
            graph.pages, PAGE_SCHEME + target))
            for name, text in texts for target in _PAGE_LINK_RE.findall(text)]
        for what, to in there:
            if to in graph.pages and graph.pages[to].kind == CANVAS_KIND:
                found.setdefault(graph.pages[to].title, {})[what] = None
    return {title: [*whats] for title, whats in found.items()}


def _in_words(names: list[str]) -> str:
    """"A, B and C", and no more than five."""
    if len(names) > 5:
        names = [*names[:4], f"{len(names) - 4} others"]
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
