"""Node discovery UI: the Tab search popup and the persistent library tree."""
from __future__ import annotations

import weakref
from typing import Callable, Optional

from PySide6.QtCore import QMimeData, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QKeyEvent
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QSizePolicy, QToolButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from flograph.core import NodeRegistry, NodeSpec
from flograph.core.find_node import NEAR, Match
from flograph.core.wire_fit import EXACT, LOOSE
from flograph.ui import theme
from flograph.ui.canvas import marks
from flograph.ui.favorites import Favorites

STAR = "★"
FAVORITE_SECTION = "Favorites"

NODE_TYPE_MIME = "application/x-flograph-node-type"
#: A saved frame (see core.user_frames) drags as its own kind. It is not a
#: node type — nothing instantiates it — so sharing NODE_TYPE_MIME would put
#: an id through the registry that could never resolve.
FRAME_ID_MIME = "application/x-flograph-frame-id"
#: Item roles: the type_id a row adds, the section marker, and the component
#: id for rows in the Components section.
TYPE_ID_ROLE = Qt.UserRole
SECTION_ROLE = Qt.UserRole + 1
FRAME_ID_ROLE = Qt.UserRole + 2
#: Rows in the popup that are not nodes at all — "Frame", "Paste" — carry
#: their key here instead of a type_id. See NodePalettePopup.popup_at.
EXTRA_ROLE = Qt.UserRole + 3
#: A library row's own text, without the word a search found it by.
LABEL_ROLE = Qt.UserRole + 4

# The mark beside each library row: the same glyph the node will wear on the
# canvas, so a node is recognised in the list by the shape you will then look
# for in the graph.
MARK_ICON_SIZE = 16
_icon_cache: dict[tuple[str, float, str], QIcon] = {}


def _mark_icon(name: str, color: QColor) -> QIcon:
    """A mark as an icon, cached per (mark, dpr, colour). The colour is in
    the key because themes switch live: a cache keyed on the mark alone
    kept the first theme's colour for the rest of the session."""
    screen = QApplication.primaryScreen()
    ratio = screen.devicePixelRatio() if screen is not None else 1.0
    key = (name, ratio, color.name())
    icon = _icon_cache.get(key)
    if icon is None:
        icon = marks.mark_icon(name, MARK_ICON_SIZE, color, ratio)
        _icon_cache[key] = icon
    return icon


def spec_icon(spec: NodeSpec) -> QIcon:
    """The category mark for a library row.

    Cached because reload() rebuilds every row on every favourites change and
    there are only ever a handful of distinct marks — rasterising the same
    seven paths a hundred times would be pure waste.
    """
    return _mark_icon(marks.mark_for_category(spec.category),
                      QColor(theme.NODE_SUBTEXT))


def category_icon(category: str) -> QIcon:
    """A category heading's mark, in the accent colour: the heading says
    which mark the rows under it wear."""
    return _mark_icon(marks.mark_for_category(category),
                      theme.color("ui", "accent"))


#: every live library tree, so a theme switch can recolour their marks
_TREES: "weakref.WeakSet" = weakref.WeakSet()


def _recolour_trees() -> None:
    for tree in list(_TREES):
        try:
            tree.recolour()
        except RuntimeError:            # its C++ side is already gone
            pass


theme.on_change(_recolour_trees)

#: Rows a little roomier than Qt's default and a soft hover, in palette
#: roles so every theme (and a switch between them) gets them for free.
_TREE_QSS = """
    QTreeView::item { padding: 2px 0; }
    QTreeView::item:hover:!selected { background: palette(midlight); }
"""


class SearchNote(QLabel):
    """The line under a search box: that nothing matched, and what the list
    shows instead. Gone while there is nothing to say.

    Not a row of the list, so that Up, Down and Enter have nothing to step
    over.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setTextFormat(Qt.PlainText)    # what was typed, as it was typed
        self.setWordWrap(True)
        # A long word in it is cut off. It must not make the dock wider.
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setContentsMargins(4, 3, 4, 3)
        theme.set_qss(self, "color: palette(mid);")
        self.hide()

    def say(self, text: str) -> None:
        self.setText(text)
        self.setVisible(bool(text))


def _quoted(query: str) -> str:
    return f"“{query if len(query) <= 40 else query[:39] + '…'}”"


def _nearest_note(query: str) -> str:
    return f"Nothing matches {_quoted(query)}. The nearest:"


def _nothing_note(query: str) -> str:
    return (f"Nothing matches {_quoted(query)}. Try a word for what it does, "
            "such as “sort” or “chart”.")


def _wrong_wire_note(matches: list[Match]) -> str:
    first, more = matches[0].spec.label, len(matches) - 1
    who = f"{first} and {more} more match" if more else f"{first} matches"
    return f"{who}, but can't take this wire."


class NodePalettePopup(QFrame):
    """Blueprint-style Tab popup: type what it does, Enter to place.

    Opened three ways, and the differences are all in what it is given:
    Tab offers the whole library, dropping a wire offers only the nodes
    that can take it (a rank — see core.wire_fit), and right-clicking the
    canvas offers
    the library plus the handful of things that are not nodes — a frame,
    a paste — as `extras`.
    """

    chosen = Signal(str)        # type_id
    extra_chosen = Signal(str)  # the key of a non-node row

    def __init__(self, registry: NodeRegistry, favorites: Favorites,
                 parent=None) -> None:
        super().__init__(parent, Qt.Popup)
        self._registry = registry
        self._favorites = favorites
        self._rank: Optional[Callable[[NodeSpec], Optional[int]]] = None
        self._extras: list[tuple[str, str]] = []
        self._favorites.changed.connect(self._refresh_if_open)
        self.setFixedSize(280, 320)
        self.setFrameShape(QFrame.StyledPanel)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search nodes…")
        self._note = SearchNote()
        self._list = QListWidget()
        layout.addWidget(self._search)
        layout.addWidget(self._note)
        layout.addWidget(self._list, 1)

        self._search.textChanged.connect(self._refresh)
        self._search.returnPressed.connect(self._accept_current)
        self._search.installEventFilter(self)
        self._list.itemActivated.connect(lambda item: self._accept(item))

    def _refresh_if_open(self) -> None:
        if self.isVisible():
            self._refresh(self._search.text())

    def popup_at(self, global_pos: QPoint,
                 rank: Optional[Callable[[NodeSpec], Optional[int]]] = None,
                 extras: tuple = ()) -> None:
        """Show the popup. `extras` are (label, key) rows that are not nodes;
        choosing one emits extra_chosen(key) rather than chosen(type_id).

        `rank` gives each node a tier — `core.wire_fit`'s SUGGESTED, EXACT
        or LOOSE — or None to leave it out. With nothing typed the list is
        in tier order, favourites first within each; once there is a query
        it is in match order, because then you know what you are after, and
        favourites lead only among equally good matches.
        LOOSE rows are drawn dimmer either way."""
        self._rank = rank
        self._extras = list(extras)
        self._search.clear()
        self._refresh("")
        self.move(global_pos)
        self.show()
        self._search.setFocus()

    def _refresh(self, query: str) -> None:
        query = query.strip()
        self._list.clear()
        for label, key in self._extras:
            if query.lower() not in label.lower():
                continue
            # the same shape as a node row, so the list reads as one list
            item = QListWidgetItem(f"{label}    (canvas)")
            item.setData(EXTRA_ROLE, key)
            self._list.addItem(item)
        first_node = self._list.count()
        matches = self._registry.find(query)
        guessed = bool(matches) and matches[0].how >= NEAR
        if guessed and first_node:      # it is Frame: no need to guess
            matches, guessed = [], False
        rows = []
        for match in matches:
            tier = self._rank(match.spec) if self._rank is not None else EXACT
            if tier is not None:
                rows.append((tier, match))

        def favorite(match: Match) -> bool:
            return self._favorites.contains(match.spec.type_id)
        # stable sorts, so what they don't decide stays in match order
        if not query:
            rows.sort(key=lambda row: (row[0], not favorite(row[1])))
        elif not guessed:
            rows.sort(key=lambda row: (row[1].how, not favorite(row[1])))
        for tier, match in rows:
            self._add_row(tier, match, favorite(match))
        if self._list.count():
            self._list.setCurrentRow(self._starting_row(query, first_node))
            self._note.say(_nearest_note(query) if guessed else "")
        elif matches and not guessed:
            self._note.say(_wrong_wire_note(matches))
        else:
            self._note.say(_nothing_note(query))

    def _add_row(self, tier: int, match: Match, favorite: bool) -> None:
        spec = match.spec
        # The word it was found by says why it is here. The category still
        # shows in the icon.
        found_by = f"· {match.why}" if match.why else f"({spec.category})"
        item = QListWidgetItem(
            f"{STAR if favorite else ''} {spec.label}    {found_by}")
        item.setIcon(spec_icon(spec))
        item.setData(Qt.UserRole, spec.type_id)
        if tier == LOOSE:
            # fits only through an `any` port or by widening to object
            item.setForeground(QColor(theme.NODE_SUBTEXT))
            item.setToolTip("Takes this wire only loosely — through a "
                            "port that accepts anything")
        self._list.addItem(item)

    def _starting_row(self, query: str, first_node: int) -> int:
        """Which row is selected once the list has been rebuilt.

        The top of it — except on an empty search, where the extras are
        stepped over: the popup is here to add a node, and Enter on an
        empty search should mean that rather than whatever extra the
        caller happened to pass in. Once something is typed an extra is
        only listed if that is inside its label, so "fr" means Frame and
        not Filter Rows under it.
        """
        if query:
            return 0
        return first_node if first_node < self._list.count() else 0

    def _accept_current(self) -> None:
        self._accept(self._list.currentItem())

    def _accept(self, item: Optional[QListWidgetItem]) -> None:
        if item is None:
            return
        self.hide()
        extra = item.data(EXTRA_ROLE)
        if extra:
            self.extra_chosen.emit(extra)
            return
        self.chosen.emit(item.data(TYPE_ID_ROLE))

    def eventFilter(self, obj, event) -> bool:
        if obj is self._search and isinstance(event, QKeyEvent) \
                and event.type() == QKeyEvent.Type.KeyPress:
            if event.key() in (Qt.Key_Down, Qt.Key_Up):
                row = self._list.currentRow()
                delta = 1 if event.key() == Qt.Key_Down else -1
                self._list.setCurrentRow(
                    max(0, min(self._list.count() - 1, row + delta)))
                return True
        return super().eventFilter(obj, event)


class LibraryTree(QTreeWidget):
    """Persistent dock: built-in node types by category, plus a User Nodes
    section (grouped by folder). Drag onto the canvas or double-click to add;
    right-click user entries to manage them. A pinned Favorites section sits
    on top; Ctrl+Shift+F stars the selected row."""

    USER_SECTION = "User Nodes"
    COMPONENTS_SECTION = "Components"
    FAVORITE_SECTION = FAVORITE_SECTION

    add_requested = Signal(str)            # type_id
    new_group_requested = Signal()
    rename_user_node_requested = Signal(str)   # type_id
    delete_user_node_requested = Signal(str)   # type_id
    move_user_node_requested = Signal(str)     # type_id
    insert_frame_requested = Signal(str)       # component id
    rename_user_frame_requested = Signal(str)  # component id
    delete_user_frame_requested = Signal(str)  # component id
    move_user_frame_requested = Signal(str)    # component id
    noted = Signal(str)     # what a search has to say, "" for nothing

    def __init__(self, registry: NodeRegistry, favorites: Favorites,
                 parent=None) -> None:
        super().__init__(parent)
        self._registry = registry
        self._favorites = favorites
        self._favorites_only = False
        self._last_query = ""
        self._components: list[str] = []    # their names, for the search
        self.setHeaderHidden(True)
        # Compact rows: uniform height, no room to grow.
        self.setUniformRowHeights(True)
        # Set explicitly because of that: with uniform heights Qt measures one
        # row and applies it everywhere, and the row it happens to measure may
        # be an icon-less section header — which would then clip every mark
        # below it. Naming the size takes the guess out of it.
        self.setIconSize(QSize(MARK_ICON_SIZE, MARK_ICON_SIZE))
        self.setStyleSheet(_TREE_QSS)
        _TREES.add(self)
        self.setDragEnabled(True)
        self.itemActivated.connect(self._on_activated)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)
        self._favorites.changed.connect(self.reload)
        self.reload()

    def reload(self) -> None:
        self.clear()
        builtin: dict[str, list[NodeSpec]] = {}
        user: dict[Optional[str], list[NodeSpec]] = {}
        # pack id -> category -> specs: a pack is its own section, so an
        # add-on never mixes into the builtin categories it happens to share
        # a name with, and removing one takes its whole section with it
        packed: dict[str, dict[str, list[NodeSpec]]] = {}
        for spec in self._registry.all():
            if spec.builtin:
                builtin.setdefault(spec.category, []).append(spec)
            elif spec.pack:
                packed.setdefault(spec.pack, {}).setdefault(
                    spec.category, []).append(spec)
            else:
                user.setdefault(spec.group or None, []).append(spec)

        favorites = self._favorites
        fav_specs = [self._registry.get(tid) for tid in favorites.ids()
                     if self._registry.maybe_get(tid) is not None]
        if fav_specs:
            fav_specs.sort(key=lambda s: (s.category, s.label))
            fav_top = self._section(self.FAVORITE_SECTION, marker=STAR)
            fav_top.setData(0, Qt.UserRole + 1, self.FAVORITE_SECTION)
            for spec in fav_specs:
                fav_top.addChild(self._node_item(spec, favorite=False))
            fav_top.setExpanded(True)

        for category in sorted(builtin):
            top = self._section(category)
            top.setIcon(0, category_icon(category))
            top.setData(0, SECTION_ROLE, category)
            for spec in builtin[category]:
                top.addChild(self._node_item(spec, favorite=True))
            top.setExpanded(True)

        self._build_pack_sections(packed)

        user_top = self._section(self.USER_SECTION)
        user_top.setData(0, Qt.UserRole + 1, self.USER_SECTION)  # section marker
        for group in sorted(user, key=lambda g: (g is not None, g or "")):
            specs = user[group]
            parent = user_top
            if group is not None:
                parent = QTreeWidgetItem([group])
                parent.setFlags(parent.flags() & ~Qt.ItemIsDragEnabled)
                user_top.addChild(parent)
                parent.setExpanded(True)
            for spec in specs:
                parent.addChild(self._node_item(spec, favorite=True))
        user_top.setExpanded(True)

        self._build_frames_section()

        # re-apply whatever search / favorites-only filter was active
        self.filter(self._last_query)

    def _build_pack_sections(
            self, packed: "dict[str, dict[str, list[NodeSpec]]]") -> None:
        """One section per node pack, titled with the pack's name.

        A pack with one category lists its nodes straight under the
        section; with several, each category is a branch — the same two
        shapes the User Nodes section takes with and without groups.
        """
        infos = getattr(self._registry, "packs", {}) or {}

        def title(pack_id: str) -> str:
            info = infos.get(pack_id)
            return info.name if info is not None else pack_id

        for pack_id in sorted(packed, key=lambda p: title(p).lower()):
            top = self._section(title(pack_id))
            top.setData(0, SECTION_ROLE, f"pack:{pack_id}")
            info = infos.get(pack_id)
            if info is not None:
                top.setToolTip(0, "\n".join(filter(None, (
                    f"{info.name} {info.version} — node pack",
                    info.description, str(info.root)))))
            categories = packed[pack_id]
            for category in sorted(categories):
                parent = top
                if len(categories) > 1:
                    parent = QTreeWidgetItem([category])
                    parent.setFlags(parent.flags() & ~Qt.ItemIsDragEnabled)
                    top.addChild(parent)
                    parent.setExpanded(True)
                for spec in sorted(categories[category],
                                   key=lambda s: s.label.lower()):
                    parent.addChild(self._node_item(spec, favorite=True))
            top.setExpanded(True)

    def _build_frames_section(self) -> None:
        """Saved frames, grouped by folder like the user nodes above.

        Built from its own scan of the library rather than from the registry:
        a component is a fragment of a flow, not a node type, so there is no
        NodeSpec for one and nothing in `registry.all()` will ever list it.
        """
        from flograph.core import user_frames
        from flograph.paths import user_frames_dir
        entries = user_frames.scan(user_frames_dir())
        self._components = [entry["name"] for entry in entries]
        if not entries:
            return          # no empty section on a canvas that has none
        top = self._section(self.COMPONENTS_SECTION)
        top.setData(0, SECTION_ROLE, self.COMPONENTS_SECTION)
        groups: dict = {}
        for entry in entries:
            groups.setdefault(entry["group"], []).append(entry)
        for group in sorted(groups, key=lambda g: (g is not None, g or "")):
            parent = top
            if group is not None:
                parent = QTreeWidgetItem([group])
                parent.setFlags(parent.flags() & ~Qt.ItemIsDragEnabled)
                top.addChild(parent)
                parent.setExpanded(True)
            for entry in groups[group]:
                child = QTreeWidgetItem([entry["name"]])
                child.setData(0, FRAME_ID_ROLE, entry["id"])
                child.setToolTip(0, f"Component · {entry['id']}")
                parent.addChild(child)
        top.setExpanded(True)

    def recolour(self) -> None:
        """The theme changed: repaint the marks in its colours, without
        rebuilding the rows (and losing what is expanded and selected)."""
        def walk(item: QTreeWidgetItem) -> None:
            type_id = item.data(0, TYPE_ID_ROLE)
            if type_id:
                try:
                    spec = self._registry.get(type_id)
                except KeyError:        # removed since the rows were built
                    spec = None
                if spec is not None:
                    item.setIcon(0, spec_icon(spec))
            elif item.parent() is None and isinstance(
                    item.data(0, SECTION_ROLE), str) \
                    and not item.icon(0).isNull():
                item.setIcon(0, category_icon(item.data(0, SECTION_ROLE)))
            for i in range(item.childCount()):
                walk(item.child(i))
        for i in range(self.topLevelItemCount()):
            walk(self.topLevelItem(i))

    def _section(self, title: str, marker: str = "") -> QTreeWidgetItem:
        top = QTreeWidgetItem([f"{marker} {title}" if marker else title])
        font = top.font(0)
        font.setWeight(QFont.DemiBold)
        top.setFont(0, font)
        top.setFlags(top.flags() & ~Qt.ItemIsDragEnabled)
        self.addTopLevelItem(top)
        return top

    def _node_item(self, spec: NodeSpec, favorite: bool) -> QTreeWidgetItem:
        starred = favorite and self._favorites.contains(spec.type_id)
        label = f"{STAR} {spec.label}" if starred else spec.label
        child = QTreeWidgetItem([label])
        child.setData(0, LABEL_ROLE, label)
        child.setIcon(0, spec_icon(spec))
        child.setData(0, Qt.UserRole, spec.type_id)
        tip = spec.doc or spec.type_id
        if spec.version:
            tip = f"{tip}\n\nversion {spec.version}"
        child.setToolTip(0, tip)
        return child

    def _on_activated(self, item: QTreeWidgetItem, column: int) -> None:
        type_id = item.data(0, TYPE_ID_ROLE)
        if type_id:
            self.add_requested.emit(type_id)
            return
        frame_id = item.data(0, FRAME_ID_ROLE)
        if frame_id:
            self.insert_frame_requested.emit(frame_id)

    def _on_context_menu(self, pos: QPoint) -> None:
        from flograph.ui import menu_guard
        if menu_guard.settling():
            # The leftovers of a menu that has just closed somewhere else —
            # the page bar's, which drops over this dock — delivered here
            # by the platform. The position is no help: it lands inside the
            # tree, which is why a lone "New group…" kept appearing after
            # folding the canvases away. See ui/menu_guard.
            return
        menu = self._context_menu_for(pos)
        if menu is not None:
            menu.exec(self.viewport().mapToGlobal(pos))

    def _context_menu_for(self, pos: QPoint) -> "QMenu | None":
        """The menu for a right-click at `pos`, or None when the click was
        never on this tree.

        The same guard the canvas views carry, for the same platform
        behaviour: on Wayland the context event a right press brings is
        delivered to the *focus* widget, and only after the handler that
        opened our own menu has returned. So closing a menu somewhere else
        — the page bar's, folding its canvases away — could be followed by
        this dock opening its own, at a position taken from somebody else's
        coordinates. On empty space that menu is a lone "New group…", which
        is exactly how it was found.
        """
        if not self.rect().contains(pos):
            return None
        item = self.itemAt(pos)
        menu = QMenu(self)
        frame_id = item.data(0, FRAME_ID_ROLE) if item else None
        if frame_id:
            # A component is managed, not favourited: favourites are node
            # types and the palette's star filter is built from those.
            menu.addAction("Insert",
                           lambda: self.insert_frame_requested.emit(frame_id))
            menu.addSeparator()
            menu.addAction("Rename…",
                           lambda: self.rename_user_frame_requested.emit(frame_id))
            menu.addAction("Move to group…",
                           lambda: self.move_user_frame_requested.emit(frame_id))
            menu.addAction("Delete",
                           lambda: self.delete_user_frame_requested.emit(frame_id))
            return menu
        type_id = item.data(0, TYPE_ID_ROLE) if item else None
        if type_id:
            fav_label = ("Remove from Favorites" if
                         self._favorites.contains(type_id)
                         else "Add to Favorites")
            menu.addAction(fav_label,
                           lambda tid=type_id: self._favorites.toggle(tid))
            menu.addSeparator()
        is_user_node = bool(type_id) and type_id.startswith("user.")
        if is_user_node:
            menu.addAction("Rename…",
                           lambda: self.rename_user_node_requested.emit(type_id))
            menu.addAction("Move to group…",
                           lambda: self.move_user_node_requested.emit(type_id))
            menu.addAction("Delete",
                           lambda: self.delete_user_node_requested.emit(type_id))
            menu.addSeparator()
        menu.addAction("New group…", self.new_group_requested.emit)
        return menu

    def keyPressEvent(self, event) -> None:
        if (event.modifiers() == (Qt.ControlModifier | Qt.ShiftModifier)
                and event.key() == Qt.Key_F):
            item = self.currentItem()
            type_id = item.data(0, Qt.UserRole) if item else None
            if type_id:
                self._favorites.toggle(type_id)
                return
        super().keyPressEvent(event)

    def mimeData(self, items) -> QMimeData:
        mime = QMimeData()
        for item in items:
            type_id = item.data(0, TYPE_ID_ROLE)
            if type_id:
                mime.setData(NODE_TYPE_MIME, type_id.encode())
                break
            frame_id = item.data(0, FRAME_ID_ROLE)
            if frame_id:
                mime.setData(FRAME_ID_MIME, frame_id.encode())
                break
        return mime

    def mimeTypes(self) -> list[str]:
        return [NODE_TYPE_MIME, FRAME_ID_MIME]

    def set_favorites_only(self, on: bool) -> None:
        self._favorites_only = on
        self.filter(self._last_query)

    def filter(self, query: str) -> None:
        """Hide items that don't match query, in place (structure untouched),
        and write the word that found it beside each one found by a word.
        With favorites-only on, every section except Favorites is dropped."""
        self._last_query = query = query.strip()
        matches = self._registry.find(query)
        guessed = bool(matches) and matches[0].how >= NEAR
        if guessed and not self._favorites_only and any(
                query.lower() in name.lower() for name in self._components):
            matches, guessed = [], False    # it is a component
        matched = {m.spec.type_id: m.why for m in matches} if query else None
        shown = False
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            if self._favorites_only:
                is_fav_section = (top.data(0, Qt.UserRole + 1)
                                  == self.FAVORITE_SECTION)
                if not is_fav_section and not top.data(0, Qt.UserRole):
                    top.setHidden(True)
                    continue
            shown = self._filter_item(top, matched) or shown
        if not query:
            self.noted.emit("")
        elif shown:
            self.noted.emit(_nearest_note(query) if guessed else "")
        elif self._favorites_only:
            self.noted.emit(
                f"Nothing in your favorites matches {_quoted(query)}.")
        else:
            self.noted.emit(_nothing_note(query))

    def _filter_item(self, item: QTreeWidgetItem,
                     matched: Optional[dict[str, str]]) -> bool:
        type_id = item.data(0, Qt.UserRole)
        if type_id:
            visible = matched is None or type_id in matched
            item.setHidden(not visible)
            label = item.data(0, LABEL_ROLE)
            why = matched.get(type_id) if matched else ""
            text = f"{label}  · {why}" if why else label
            if item.text(0) != text:
                item.setText(0, text)
            return visible
        frame_id = item.data(0, FRAME_ID_ROLE)
        if frame_id:
            # A component is a leaf with no NodeSpec, so `matched` — built
            # from a registry search — can never contain one. Match its
            # display name instead, or it hides itself and its section.
            visible = (matched is None
                       or self._last_query.lower() in item.text(0).lower())
            item.setHidden(not visible)
            return visible
        any_visible = False
        for i in range(item.childCount()):
            if self._filter_item(item.child(i), matched):
                any_visible = True
        item.setHidden(not any_visible)
        if any_visible:
            item.setExpanded(True)
        return any_visible


class LibraryPanel(QWidget):
    """Node Library dock content: a search box above the persistent tree,
    with a favorites-only toggle beside it."""

    def __init__(self, registry: NodeRegistry, favorites: Favorites,
                 parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = QWidget(self)
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(0, 0, 0, 0)
        bar_layout.setSpacing(4)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search nodes…")
        self.favs_only = QToolButton()
        self.favs_only.setText(STAR)
        self.favs_only.setCheckable(True)
        self.favs_only.setToolTip("Show favorites only")
        self.favs_only.setMaximumWidth(22)
        bar_layout.addWidget(self.search, 1)
        bar_layout.addWidget(self.favs_only, 0, Qt.AlignRight)
        self.tree = LibraryTree(registry, favorites)
        self.note = SearchNote()
        layout.addWidget(bar)
        layout.addWidget(self.note)
        layout.addWidget(self.tree, 1)
        self.tree.noted.connect(self.note.say)
        self.search.textChanged.connect(self.tree.filter)
        self.favs_only.toggled.connect(self.tree.set_favorites_only)
