"""Properties panel: a resizable property/value table built from a node's
ParamSpecs.

Every ParamSpec type maps to exactly one widget, embedded in the value
column of a two-column QTreeWidget; edits push SetParamCommand (mergeable
while typing), and graph events flow back into the widgets so undo/redo
keeps the table in sync. The property column is user-resizable (drag the
header divider) so a node with long labels doesn't force the whole panel
wider -- unlike a plain form layout, the column split is the user's choice,
not something the widest label dictates. 'columns' params get a picker fed
by the cached output of connected upstream nodes (see
flograph.engine.introspect).
"""
from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any, Callable, Optional

from PySide6.QtCore import QEvent, QPoint, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QFontMetrics, QKeySequence, QPainter, QPalette, QShortcut,
    QTextCursor, QUndoStack,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractSpinBox, QApplication, QCheckBox, QComboBox,
    QFileDialog, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMenu, QPlainTextEdit, QPushButton,
    QSizePolicy, QSpinBox, QToolButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from flograph import places, secrets, sources
from flograph.core import Graph, ParamSpec, dates, headings, varlinks
from flograph.core.params import controllers

from . import typed_secrets, var_completion
from .colour_row import ColourRow
from .flow_panel import FlowPanel
from .typed_secrets import TypedSecrets
from .where_found import WhereFound
from ..canvas.node_item import card_kind
from ..controls import UNCAPPED_TEXT, follow_order
from ..edit_commands import goes_to_the_flow
from ..number_box import NumberBox
from ..commands import (
    AddNodeCommand, ResetCodeCommand, SetCodeCommand, SetDescriptionCommand,
    SetLabelCommand, SetParamCommand,
)
from flograph.ui import theme as _theme  # noqa: E402

# How long typing has to pause before a text param reaches the graph. Long
# enough that a normal typing rate never commits mid-word, short enough that
# it feels immediate on release. A run flushes it regardless, so this delays
# nothing the user then asks for.
TYPING_IDLE_MS = 200


class _NodeRefCombo(QComboBox):
    """Combo whose items are rebuilt each time it opens — the set of nodes it
    can point at changes while the panel stays put."""

    def __init__(self, refresh: Callable[[], None], parent=None) -> None:
        super().__init__(parent)
        self._refresh = refresh

    def showPopup(self) -> None:
        self._refresh()
        super().showPopup()


#: What a wheel only scrolls past (see ParamsPanel.eventFilter).
_WHEEL_GUARDED = (QComboBox, QAbstractSpinBox)

_ORG = "flograph"
_APP = "flograph"
#: Whether the ⓘ paragraph is open — one choice for every node.
_SHOW_ABOUT = "properties/show_about"
#: Per node type and section: "1" open, "0" folded.
_SECTION_KEY = "properties/sections/{type_id}/{section}"
#: Settings > General: whether a wheel over a closed drop-down or a number
#: box changes it.
WHEEL_CHOICES_SETTING = "properties/wheel_changes_choices"

#: Item data: which param a row edits, or which section a heading heads.
_PARAM_ROLE = Qt.UserRole
_SECTION_ROLE = Qt.UserRole + 1
#: The Name row isn't a param; it answers to this in `_rows`.
_LABEL_ROW = "__label__"


def _setting(key: str, default: bool) -> bool:
    value = QSettings(_ORG, _APP).value(key, None)
    if value is None:
        return default
    return str(value).lower() in ("1", "true")


def wheel_changes_choices() -> bool:
    """Settings > General: a wheel over a drop-down or number box in
    Properties picks the next option or steps the number. Off by default —
    scrolling the panel past a row of them would otherwise quietly rewrite
    whichever one the pointer crossed."""
    return _setting(WHEEL_CHOICES_SETTING, False)


def set_wheel_changes_choices(enabled: bool) -> None:
    QSettings(_ORG, _APP).setValue(WHEEL_CHOICES_SETTING, bool(enabled))


def _store_setting(key: str, value: bool) -> None:
    QSettings(_ORG, _APP).setValue(key, "1" if value else "0")


#: A file box holding more than this, all base64 characters, is a bare
#: base64 blob rather than a path anyone typed.
_EMBEDDED_MIN = 4096
_BASE64_HEAD = re.compile(r"[A-Za-z0-9+/=\s]+")


def _embedded_summary(text: str) -> str:
    """"Embedded GIF image · 8.3 MB" for a file box holding a picture's own
    data (a `data:` URI or bare base64) rather than a path, else ""."""
    head = text[:64].lstrip()
    if head[:5].lower() == "data:":
        kind = head[5:].split(";", 1)[0].split(",", 1)[0]
        sub = kind.split("/", 1)[-1].split("+", 1)[0].upper() if kind else ""
        what = f"Embedded {sub} image" if sub else "Embedded data"
    elif len(text) > _EMBEDDED_MIN and _BASE64_HEAD.fullmatch(head):
        what = "Embedded image"
    else:
        return ""
    size = len(text) * 3 / 4   # base64 carries 3 bytes in 4 characters
    shown = (f"{size / 1e6:.1f} MB" if size >= 1e6
             else f"{max(1, round(size / 1e3))} KB")
    return f"{what} · {shown} — stored in the flow"


def _about(doc: str) -> str:
    """What a node does, from its docstring: the first paragraph after the
    title line. A docstring opens with the node's name, which the node's
    own header already says."""
    paragraphs = [p.strip() for p in (doc or "").split("\n\n") if p.strip()]
    if len(paragraphs) > 1 and "\n" not in paragraphs[0] \
            and not paragraphs[0].endswith("."):
        paragraphs = paragraphs[1:]
    return paragraphs[0] if paragraphs else ""


class _DimElidedLabel(QLabel):
    """One dim line that ends in an ellipsis rather than widening the dock;
    the whole text stays readable in its tooltip."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def setText(self, text: str) -> None:       # noqa: N802 — Qt override
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, event) -> None:        # noqa: N802 — Qt override
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.Mid))
        metrics = QFontMetrics(self.font())
        painter.drawText(
            self.rect(), int(Qt.AlignLeft | Qt.AlignVCenter),
            metrics.elidedText(self.text(), Qt.ElideRight, self.width()))
        painter.end()


class _StickySection(QLabel):
    """The heading of the section being scrolled through, pinned to the top
    of the grid once its own row has scrolled away — so the middle of a
    long section still says which section it is. Clicking it folds the
    section, the quickest way out of one."""

    clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAutoFillBackground(True)
        self.setContentsMargins(6, 0, 6, 0)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Fold this section")
        font = self.font()
        font.setBold(True)
        self.setFont(font)

    def mousePressEvent(self, event) -> None:   # noqa: N802 — Qt override
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


# Marks the actions in a column picker that should leave the menu showing
# when they fire, rather than closing it the way a normal menu entry does.
_STAYS_OPEN = "flograph_stays_open"


def _mapping_key(line: str) -> str:
    """Which column a `column = value` line is about — what a tick in a
    mapping picker stands for.

    Blank lines and comments key to nothing, so they match no column and
    are carried through every edit untouched. A line still being typed
    (`revenue = `, or just `revenue`) keys the same as a finished one, so
    the tick is right the moment it is made rather than once the value
    arrives. A name in backticks is the name inside them, as Rename Columns
    reads it."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return ""
    if named := re.match(r"`([^`]+)`\s*(?:=|$)", stripped):
        return named[1]
    return stripped.partition("=")[0].strip()


def _mapping_column(line: str, columns: list[str]) -> str:
    """The column of the table that a line is about, found the way a step
    does, or the name as it is typed."""
    key = _mapping_key(line)
    try:
        return key and headings.find(SimpleNamespace(columns=columns), key,
                                     each=True)
    except ValueError:
        return key


def _mapping_line(column: str) -> str:
    """The start of a line for a column: in backticks where the = or the #
    in its name would be read as the line's own."""
    if "=" in column or column.lstrip().startswith("#"):
        column = f"`{column}`"
    return f"{column} = "


class _ColumnTextEdit(QPlainTextEdit):
    """Multiline editor that knows whether its caret is the user's.

    A freshly built editor has its caret at position 0, and that is a real
    position — indistinguishable from one somebody chose. So "insert at the
    cursor" put the name *in front of everything already written* until the
    box had been clicked into, which reads as the picker being broken. Once
    the box has been focused the caret means something and is honoured.
    """

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(text, parent)
        self.caret_placed = False

    def focusInEvent(self, event) -> None:
        self.caret_placed = True
        super().focusInEvent(event)


class _ColumnsMenu(QMenu):
    """Column picker menu that stays up while columns are ticked.

    A plain QMenu closes on every pick, so choosing six columns out of a
    multi-select param meant opening the menu six times. Actions carrying
    the `_STAYS_OPEN` property fire in place and leave the menu showing;
    everything else (a disabled placeholder, a single-select column) keeps
    the ordinary close-on-choose behaviour, because there the pick is the
    whole interaction.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # Was there a press *inside* the menu that this release completes?
        # A tall menu (a wide table has many columns) gets nudged by Qt so it
        # fits on screen, which can drop an item right under the cursor. The
        # button-release that ends the click that opened the menu then lands
        # on that item. Qt's own QMenu guards this by only acting on a release
        # whose press it also saw; our override has to do the same or the
        # first click ticks a column instead of just opening the list.
        self._press_seen = False

    def showEvent(self, event) -> None:
        self._press_seen = False
        super().showEvent(event)

    def mousePressEvent(self, event) -> None:
        self._press_seen = True
        super().mousePressEvent(event)

    @staticmethod
    def _stays_open(action) -> bool:
        return (action is not None and action.isEnabled()
                and bool(action.property(_STAYS_OPEN)))

    def mouseReleaseEvent(self, event) -> None:
        press_seen, self._press_seen = self._press_seen, False
        if press_seen:
            action = self.actionAt(event.position().toPoint())
            if self._stays_open(action):
                action.trigger()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        # keyboard users get the same deal: Space/Enter ticks without
        # dismissing, so a menu walked with the arrow keys behaves like one
        # clicked through
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            action = self.activeAction()
            if self._stays_open(action):
                action.trigger()
                event.accept()
                return
        super().keyPressEvent(event)


def named_columns(columns: list[str], setting: str) -> list[str]:
    """The columns a comma list names, read as the step will read it. While
    one of them is not in the table the step will stop: then each name by
    itself, and the missing one as it is typed."""
    table = SimpleNamespace(columns=columns)
    try:
        return headings.find_all(table, setting, each=True)
    except ValueError:
        found: dict[str, None] = {}
        for name in headings.split(setting):
            try:
                name = headings.find(table, name, each=True)
            except ValueError:
                pass
            found.setdefault(name)
        return list(found)


class ParamsPanel(QWidget):
    def __init__(self, graph: Graph, undo_stack: QUndoStack, parent=None,
                 cache=None, this_flow: bool = False) -> None:
        super().__init__(parent)
        self._this_flow = this_flow     # what is set for the flow, with no
        self._graph = graph             # node selected: the main window's
        self._undo_stack = undo_stack
        self._cache = cache  # engine's OutputCache; enables column pickers
        self._node_id: Optional[str] = None
        self._setters: dict[str, Callable[[Any], None]] = {}
        self._updating = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        # One line about the node, its first sentence elided, and an ⓘ that
        # opens the whole paragraph and the version beneath it. The
        # paragraph used to sit above every node's settings in full, pushing
        # the first of them down the panel on every selection.
        self._header = QWidget()
        header_row = QHBoxLayout(self._header)
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(4)
        self._summary = _DimElidedLabel()
        header_row.addWidget(self._summary, 1)
        self._info_button = QToolButton()
        self._info_button.setText("\N{CIRCLED LATIN SMALL LETTER I}")
        self._info_button.setCheckable(True)
        self._info_button.setAutoRaise(True)
        self._info_button.setToolTip("Show what this node does, and its version")
        self._info_button.setChecked(_setting(_SHOW_ABOUT, False))
        self._info_button.toggled.connect(self._on_info_toggled)
        header_row.addWidget(self._info_button)
        self._header.hide()
        layout.addWidget(self._header)

        self._details = QWidget()
        details = QVBoxLayout(self._details)
        details.setContentsMargins(0, 0, 0, 2)
        details.setSpacing(2)
        self._doc_label = QLabel()
        self._doc_label.setWordWrap(True)
        _theme.set_qss(self._doc_label, "color: palette(mid); font-size: 8pt;")
        self._doc_label.hide()
        details.addWidget(self._doc_label)

        # Which *edition* of the node type this is -- see NodeSpec.version.
        # Dimmer than the doc and below it: you only look for it when you are
        # asking "have I got the new one?", and it should not compete the
        # rest of the time.
        self._version_label = QLabel()
        _theme.set_qss(self._version_label, "color: palette(mid); font-size: 8pt;")
        self._version_label.hide()
        details.addWidget(self._version_label)
        self._details.hide()
        layout.addWidget(self._details)

        # nothing selected: a short, calm line saying how to get settings
        # here, at the top where the eye lands, not a label adrift mid-panel
        self._placeholder = QLabel(
            "<b>No node selected</b><br>Click a node on the canvas to see "
            "and change its settings here.")
        self._placeholder.setWordWrap(True)
        self._placeholder.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self._placeholder.setContentsMargins(4, 8, 4, 0)
        _theme.set_qss(self._placeholder, "color: palette(mid);")
        layout.addWidget(self._placeholder, 0, Qt.AlignTop)
        # under it, what is set for the whole flow. Made when it is first to
        # be seen: a node's own window never shows it.
        self.flow_panel: Optional[FlowPanel] = None

        self._locked_label = QLabel(
            "\N{LOCK} Locked — right-click the node and choose Unlock to edit.")
        self._locked_label.setWordWrap(True)
        _theme.set_qss(self._locked_label, "color: palette(mid); font-size: 8pt;")
        self._locked_label.hide()
        layout.addWidget(self._locked_label)

        # Search and "changed only" narrow the rows; both survive moving to
        # another node, the way a filter box does in any editor, so comparing
        # the same setting across six charts is one word typed once.
        self._filter_bar = QWidget()
        filter_row = QHBoxLayout(self._filter_bar)
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(4)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search properties")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self.search, 1)
        self.changed_only = QToolButton()
        self.changed_only.setText("Changed")
        self.changed_only.setCheckable(True)
        self.changed_only.setToolTip(
            "Show only the settings changed from their defaults")
        self.changed_only.toggled.connect(self._apply_filter)
        filter_row.addWidget(self.changed_only)
        # Only for a node with sections; a flat list has nothing to fold.
        self.expand_all = QToolButton()
        self.expand_all.setText("\N{DOWNWARDS PAIRED ARROWS}")
        self.expand_all.setToolTip("Expand all sections")
        self.expand_all.clicked.connect(
            lambda: self.set_all_sections_expanded(True))
        filter_row.addWidget(self.expand_all)
        self.collapse_all = QToolButton()
        self.collapse_all.setText("\N{UPWARDS PAIRED ARROWS}")
        self.collapse_all.setToolTip("Collapse all sections")
        self.collapse_all.clicked.connect(
            lambda: self.set_all_sections_expanded(False))
        filter_row.addWidget(self.collapse_all)
        self._filter_bar.hide()
        layout.addWidget(self._filter_bar)

        self._no_match = QLabel()
        _theme.set_qss(self._no_match, "color: palette(mid);")
        self._no_match.setWordWrap(True)
        self._no_match.hide()
        layout.addWidget(self._no_match)

        find = QShortcut(QKeySequence.Find, self)
        find.setContext(Qt.WidgetWithChildrenShortcut)
        find.activated.connect(self._focus_search)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["Property", "Value"])
        self.tree.setRootIsDecorated(False)
        # Section rows carry their own arrow; indenting their children would
        # only take width from the value column.
        self.tree.setIndentation(0)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(QHeaderView.Interactive)
        self.tree.header().setStretchLastSection(True)
        self.tree.setColumnWidth(0, 140)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_row_menu)
        self.tree.itemClicked.connect(self._on_item_clicked)
        self.tree.itemExpanded.connect(self._on_section_toggled)
        self.tree.itemCollapsed.connect(self._on_section_toggled)
        self.tree.verticalScrollBar().valueChanged.connect(self._update_sticky)
        self.tree.hide()
        layout.addWidget(self.tree, 1)

        self._sticky = _StickySection(self.tree.viewport())
        self._sticky.clicked.connect(self._fold_sticky_section)
        self._sticky.hide()

        # param name (or _LABEL_ROW) -> its row; section title -> its heading
        self._rows: dict[str, QTreeWidgetItem] = {}
        self._sections: dict[str, QTreeWidgetItem] = {}
        self._where = WhereFound(self, self._use_another, self._make_room)
        self._typed_secrets = TypedSecrets(self, self._keep_in_secrets,
                                           self._make_room)
        self.tree.header().sectionResized.connect(self._make_room_again)
        # Set while the panel itself expands or folds a section (restoring
        # the remembered state, or opening one to show a search match), so
        # only a person's click is remembered.
        self._arranging = False

        # Typed params land here first and reach the graph once typing
        # pauses — see _commit_typed. One timer for the panel, not one per
        # widget: only one field can have the keyboard at a time.
        self._pending: dict[str, Any] = {}
        self._typing = QTimer(self)
        self._typing.setSingleShot(True)
        self._typing.setInterval(TYPING_IDLE_MS)
        self._typing.timeout.connect(self.flush_pending)

        graph.events.param_changed.connect(self._on_param_changed)
        follow_order(graph, self)
        graph.events.code_changed.connect(self._on_code_changed)
        graph.events.locked_changed.connect(self._on_locked_changed)
        graph.events.label_changed.connect(self._on_label_changed)
        graph.events.node_removed.connect(self._on_node_removed)

    def minimumSizeHint(self) -> QSize:
        # Rows are only as tall as the embedded widgets demand, and a node
        # with many params just grows the tree's scroll content -- but pin a
        # small floor regardless so the dock is never forced wider/taller
        # than the user left it.
        return QSize(200, 100)

    # -------------------------------------------------------------- binding

    def set_node(self, node_id: Optional[str]) -> None:
        # anything half-typed belongs to the node being left, so it has to
        # land before _node_id moves
        self.flush_pending()
        # flograph issue #112: a search belongs to the node it was typed
        # for. Clear it on picking another node, without letting its
        # textChanged filter the old node's rows on the way out.
        if node_id != self._node_id and self.search.text():
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
        self._node_id = node_id
        self._rebuild()

    def _on_locked_changed(self, node_id: str, locked: bool) -> None:
        if node_id == self._node_id:
            self._apply_locked(locked)

    def _apply_locked(self, locked: bool) -> None:
        """Grey the whole grid rather than each widget in turn.

        Disabling the tree reaches every embedded editor at once, including
        the ones built by _make_widget for param types added later — a
        per-widget loop would silently miss those."""
        self.tree.setEnabled(not locked)
        self._locked_label.setVisible(locked)

    def _clear(self) -> None:
        self._sticky.hide()
        self._where.clear()
        self._typed_secrets.clear()
        self.tree.clear()
        self._setters = {}
        self._rows = {}
        self._sections = {}

    def _rebuild(self) -> None:
        self._clear()
        if self._node_id is None or self._node_id not in self._graph.nodes:
            self._header.hide()
            self._details.hide()
            self._doc_label.hide()
            self._version_label.hide()
            self._locked_label.hide()
            self._filter_bar.hide()
            self._no_match.hide()
            self._placeholder.show()
            if self.flow_panel is None and self._this_flow:
                self.flow_panel = FlowPanel(self._graph, self._undo_stack)
                layout = self.layout()
                layout.insertWidget(layout.indexOf(self._placeholder) + 1,
                                    self.flow_panel, 1)
            if self.flow_panel is not None:
                self.flow_panel.show()
            self.tree.hide()
            return
        node = self._graph.node(self._node_id)
        self._placeholder.hide()
        if self.flow_panel is not None:
            self.flow_panel.hide()
        self._filter_bar.show()
        self.tree.show()
        self._apply_locked(node.locked)

        about = _about(node.spec.doc)
        if about:
            self._doc_label.setText(about)
            self._doc_label.show()
            # the first sentence, on one line, as a line to glance at
            self._summary.setText(" ".join(about.split()))
        else:
            self._doc_label.hide()
            self._summary.setText(node.spec.label)

        if node.spec.version:
            self._version_label.setText(f"version {node.spec.version}")
            self._version_label.setToolTip(
                f"{node.spec.type_id} \N{EN DASH} version "
                f"{node.spec.version}. Declared by the node's own code as "
                f"NODE['version'], so it travels with the node.")
            self._version_label.show()
        else:
            self._version_label.hide()
        self._header.show()
        self._details.setVisible(self._info_button.isChecked())

        label_edit = QLineEdit(node.label_override or "")
        label_edit.setPlaceholderText(node.spec.label)
        label_edit.editingFinished.connect(
            lambda: self._commit_label(label_edit.text()))
        self._label_edit = label_edit
        item = self._add_row("Name", label_edit)
        item.setData(0, _PARAM_ROLE, _LABEL_ROW)
        self._rows[_LABEL_ROW] = item
        self._mark_changed(item, bool(node.label_override))

        if card_kind(node) == "reroute":
            desc_edit = QPlainTextEdit(node.description)
            desc_edit.setMaximumHeight(60)
            desc_edit.setPlaceholderText("Shown as a tooltip when hovering the reroute")
            desc_edit.textChanged.connect(
                lambda: self._commit_description(desc_edit.toPlainText()))
            self._add_row("Description", desc_edit)

        folded_by_default = {spec.section for spec in node.spec.params
                             if spec.section and spec.folded}
        for spec in node.spec.params:
            # hidden (edited elsewhere, e.g. the Table node's grid) or not
            # applicable to what the sibling params currently say
            if not spec.visible_for(node.params):
                continue
            value = node.params.get(spec.name)
            if (varlinks.bindable(node, spec)
                    and varlinks.binding_of(value) is not None):
                # a spin box or tick box cannot show "${threshold}", so a
                # bound param gets a chip saying what it is bound to
                widget, setter = self._make_bound_widget(spec, value)
            else:
                widget, setter = self._make_widget(spec, value)
            if (spec.type in ("file_open", "folder_open", "file_save")
                    or sources.named_in_text(node.type_id) == spec.name):
                widget = self._where.below(widget, spec.name)
            if self._typed_secrets.wanted(node, spec, value):
                widget = self._typed_secrets.below(widget, spec.name)
            self._setters[spec.name] = setter
            parent = None
            if spec.section:
                parent = self._section_item(
                    node.type_id, spec.section,
                    spec.section in folded_by_default)
            item = self._add_row(spec.label or spec.name, widget, parent)
            item.setData(0, _PARAM_ROLE, spec.name)
            self._rows[spec.name] = item
            self._annotate_variables(item, node, spec, value)
            self._mark_changed(item, self._is_changed(spec, node.params))
            if varlinks.substitutable(node, spec):
                # Read through a callable, not a snapshot: the panel outlives
                # edits to the Variables node, and a stale list would offer
                # names that no longer exist.
                var_completion.attach(
                    widget, lambda: varlinks.completion_names(self._graph))

        # A heading with every row hidden by `visible_when` never got made,
        # so every section here has something in it.
        for header in self._sections.values():
            self._refresh_section(header)
        self.expand_all.setVisible(bool(self._sections))
        self.collapse_all.setVisible(bool(self._sections))
        self._apply_filter()
        self.look_for_files()
        self._typed_secrets.look(node)

    # ------------------------------------------------------------ sections

    def _section_item(self, type_id: str, title: str,
                      folded: bool) -> QTreeWidgetItem:
        """The heading for `title`, made on first use.

        A section named again further down the list gathers under its first
        heading rather than making a second one with the same name.
        """
        header = self._sections.get(title)
        if header is not None:
            return header
        header = QTreeWidgetItem([title, ""])
        header.setData(0, _SECTION_ROLE, title)
        header.setFlags(Qt.ItemIsEnabled)
        font = header.font(0)
        font.setBold(True)
        header.setFont(0, font)
        brush = QBrush(self.palette().color(QPalette.Button))
        header.setBackground(0, brush)
        header.setBackground(1, brush)
        header.setSizeHint(0, QSize(0, 24))
        self.tree.addTopLevelItem(header)
        header.setFirstColumnSpanned(True)
        self._sections[title] = header
        key = _SECTION_KEY.format(type_id=type_id, section=title)
        self._arranging = True
        try:
            header.setExpanded(_setting(key, not folded))
        finally:
            self._arranging = False
        return header

    def _refresh_section(self, header: QTreeWidgetItem) -> None:
        """Arrow, title, and how many of its settings are changed."""
        title = header.data(0, _SECTION_ROLE)
        changed = sum(
            1 for i in range(header.childCount())
            if header.child(i).font(0).bold())
        arrow = ("\N{BLACK DOWN-POINTING SMALL TRIANGLE}" if header.isExpanded()
                 else "\N{BLACK RIGHT-POINTING SMALL TRIANGLE}")
        text = f"{arrow}  {title}"
        if changed:
            text += f"  \N{MIDDLE DOT} {changed} changed"
        header.setText(0, text)
        header.setToolTip(
            0, f"{title}: click to {'fold' if header.isExpanded() else 'open'}")
        if self._sticky.isVisible() and self._sticky.property("section") == title:
            self._sticky.setText(text)

    def _on_item_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        if item.data(0, _SECTION_ROLE):
            item.setExpanded(not item.isExpanded())

    def _on_section_toggled(self, item: QTreeWidgetItem) -> None:
        title = item.data(0, _SECTION_ROLE)
        if not title:
            return
        self._refresh_section(item)
        if not self._arranging and not self._filtering() and self._node_id:
            node = self._graph.nodes.get(self._node_id)
            if node is not None:
                _store_setting(_SECTION_KEY.format(
                    type_id=node.type_id, section=title), item.isExpanded())
        QTimer.singleShot(0, self._update_sticky)

    def set_all_sections_expanded(self, expanded: bool) -> None:
        """Expand or collapse every section. Remembered like a click on each
        — except during a search, which puts them back when it ends."""
        for header in self._sections.values():
            header.setExpanded(expanded)

    def _update_sticky(self, *_args) -> None:
        """Pin the heading of the section whose rows are at the top."""
        top = self.tree.itemAt(QPoint(4, 1))
        header = top.parent() if top is not None else None
        if header is None or not header.data(0, _SECTION_ROLE):
            self._sticky.hide()
            return
        self._sticky.setProperty("section", header.data(0, _SECTION_ROLE))
        self._sticky.setText(header.text(0))
        palette = self._sticky.palette()
        palette.setColor(QPalette.Window, self.palette().color(QPalette.Button))
        self._sticky.setPalette(palette)
        height = max(24, self.tree.visualItemRect(header).height())
        self._sticky.setGeometry(0, 0, self.tree.viewport().width(), height)
        self._sticky.show()
        self._sticky.raise_()

    def _fold_sticky_section(self) -> None:
        header = self._sections.get(self._sticky.property("section"))
        if header is None:
            return
        header.setExpanded(False)
        self.tree.scrollToItem(header, QAbstractItemView.PositionAtTop)

    def resizeEvent(self, event) -> None:       # noqa: N802 — Qt override
        super().resizeEvent(event)
        QTimer.singleShot(0, self._update_sticky)

    def changeEvent(self, event) -> None:       # noqa: N802 — Qt override
        super().changeEvent(event)
        # section headings are painted in the palette's colours as they were
        # when the grid was built; a theme switch rebuilds them
        if event.type() == QEvent.PaletteChange and self._sections:
            QTimer.singleShot(0, self._rebuild_if_live)

    # -------------------------------------------------- changed and filter

    @staticmethod
    def _is_changed(spec: ParamSpec, params: dict[str, Any]) -> bool:
        return params.get(spec.name, spec.default) != spec.default

    @staticmethod
    def _mark_changed(item: QTreeWidgetItem, changed: bool) -> None:
        font = item.font(0)
        if font.bold() != changed:
            font.setBold(changed)
            item.setFont(0, font)

    def show_setting(self, name: str) -> bool:
        """Scroll to a setting's row and mark it, for Find on the canvas.
        False when the grid has no such row."""
        item = self._rows.get(name)
        if item is None:
            return False
        if item.isHidden():
            self.search.clear()     # it isn't what was searched for in here
        header = item.parent()
        if header is not None:
            # Opened to show one row, so not remembered as a click on it is
            self._arranging = True
            try:
                header.setExpanded(True)
            finally:
                self._arranging = False
        self.tree.setCurrentItem(item)
        # not at the top, where the pinned heading would cover it
        self.tree.scrollToItem(item, QAbstractItemView.PositionAtCenter)
        return True

    def rows(self) -> dict[str, QTreeWidgetItem]:
        """Every setting's row by its label, sections included — what a
        test or a caller means by "the rows", headings left out."""
        out: dict[str, QTreeWidgetItem] = {}

        def walk(item: QTreeWidgetItem) -> None:
            if item.data(0, _SECTION_ROLE):
                for i in range(item.childCount()):
                    walk(item.child(i))
            else:
                out.setdefault(item.text(0), item)

        for i in range(self.tree.topLevelItemCount()):
            walk(self.tree.topLevelItem(i))
        return out

    def _filtering(self) -> bool:
        return bool(self.search.text().strip()) or self.changed_only.isChecked()

    def _focus_search(self) -> None:
        if self._filter_bar.isVisible():
            self.search.setFocus(Qt.ShortcutFocusReason)
            self.search.selectAll()

    def _row_matches(self, item: QTreeWidgetItem, words: list[str],
                     specs: dict[str, ParamSpec]) -> bool:
        if self.changed_only.isChecked() and not item.font(0).bold():
            return False
        if not words:
            return True
        spec = specs.get(item.data(0, _PARAM_ROLE))
        parent = item.parent()
        haystack = [item.text(0)]
        if parent is not None:
            haystack.append(parent.data(0, _SECTION_ROLE) or "")
        if spec is not None:
            haystack += [spec.name, spec.placeholder, *map(str, spec.options)]
        text = " ".join(haystack).casefold()
        return all(word in text for word in words)

    def _apply_filter(self, *_args) -> None:
        """Hide the rows the search box and the Changed button rule out.

        Every word has to match somewhere in a row's label, its param name,
        its placeholder, its choices or its section's title — so "legend"
        finds the whole Legend section and `color_discrete` finds the map
        by the name plotly gives it. A match inside a folded section opens
        it for as long as the search lasts; clearing the search puts every
        section back the way it was left.
        """
        if self._node_id is None or self._node_id not in self._graph.nodes:
            return
        node = self._graph.node(self._node_id)
        specs = {spec.name: spec for spec in node.spec.params}
        words = self.search.text().casefold().split()
        filtering = self._filtering()
        shown = 0
        self._arranging = True
        try:
            for i in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(i)
                title = item.data(0, _SECTION_ROLE)
                if not title:
                    hit = not filtering or self._row_matches(item, words, specs)
                    item.setHidden(not hit)
                    shown += hit
                    continue
                visible = 0
                for j in range(item.childCount()):
                    child = item.child(j)
                    hit = not filtering or self._row_matches(child, words, specs)
                    child.setHidden(not hit)
                    visible += hit
                item.setHidden(visible == 0)
                shown += visible
                if filtering:
                    item.setExpanded(True)
                else:
                    item.setExpanded(_setting(_SECTION_KEY.format(
                        type_id=node.type_id, section=title),
                        not any(s.folded for s in node.spec.params
                                if s.section == title)))
        finally:
            self._arranging = False
        if filtering and not shown:
            self._no_match.setText(
                "No changed settings match." if self.changed_only.isChecked()
                else "No settings match.")
            self._no_match.show()
        else:
            self._no_match.hide()
        QTimer.singleShot(0, self._update_sticky)

    # ---------------------------------------------------------- row menu

    def _show_row_menu(self, pos) -> None:
        from .. import menu_guard
        if menu_guard.settling() or self._node_id is None:
            return
        item = self.tree.itemAt(pos)
        node = self._graph.node(self._node_id)
        menu = QMenu(self)
        if item is not None and item.data(0, _SECTION_ROLE):
            title = item.data(0, _SECTION_ROLE)
            names = [item.child(i).data(0, _PARAM_ROLE)
                     for i in range(item.childCount())
                     if item.child(i).font(0).bold()]
            action = menu.addAction(f"Reset {title} to Defaults")
            action.setEnabled(bool(names) and not node.locked)
            action.triggered.connect(
                lambda: self.reset_to_defaults(names, f"Reset {title}"))
        elif item is not None and item.data(0, _PARAM_ROLE):
            name = item.data(0, _PARAM_ROLE)
            action = menu.addAction("Reset to Default")
            action.setEnabled(item.font(0).bold() and not node.locked)
            action.triggered.connect(lambda: self.reset_to_defaults([name]))
            spec = node.spec.param(name)
            if spec is not None and varlinks.bindable(node, spec):
                self._add_bind_menu(menu, node, spec)
        if self._sections:
            if not menu.isEmpty():
                menu.addSeparator()
            menu.addAction("Expand All").triggered.connect(
                lambda: self.set_all_sections_expanded(True))
            menu.addAction("Collapse All").triggered.connect(
                lambda: self.set_all_sections_expanded(False))
        if menu.isEmpty():
            return
        try:
            menu.exec(self.tree.viewport().mapToGlobal(pos))
        finally:
            menu_guard.menu_closed()

    def _add_bind_menu(self, menu: QMenu, node, spec: ParamSpec) -> None:
        """Use Variable ▸ — bind a typed param to a flow variable. The
        param then holds `${name}` as its whole value and takes the
        variable's value at each run (core.varlinks.coerce_bound)."""
        bound = varlinks.binding_of(node.params.get(spec.name))
        names = [n for n in varlinks.completion_names(self._graph)
                 if not n.startswith(varlinks.ENV_PREFIX)]
        sub = menu.addMenu("Use Variable")
        sub.setEnabled(not node.locked)
        if not names:
            hint = sub.addAction("No variables yet — name an input control's "
                                 "Variable, or add a Variables node")
            hint.setEnabled(False)
        for var in names:
            act = sub.addAction(f"${{{var}}}")
            act.setCheckable(True)
            act.setChecked(var == bound)
            act.triggered.connect(
                lambda _c=False, v=var: self._commit(
                    spec.name, f"${{{v}}}", merge=False))
        if bound is not None:
            menu.addAction("Stop Using Variable").triggered.connect(
                lambda: self._commit(spec.name, spec.default, merge=False))

    def _make_bound_widget(self, spec: ParamSpec, value: Any):
        """A bound param's row: what it is bound to, what that is now, and
        a ✕ that unbinds it (back to the default)."""
        name = spec.name
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        label = QLabel()
        label.setObjectName(f"param_{name}_binding")
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row.addWidget(label, 1)
        unbind = QToolButton()
        unbind.setText("✕")
        unbind.setAutoRaise(True)
        unbind.setToolTip("Stop using the variable")
        unbind.clicked.connect(
            lambda: self._commit(name, spec.default, merge=False))
        row.addWidget(unbind)

        def show(v) -> None:
            ref = varlinks.binding_of(v) or ""
            current = varlinks.declared_values(self._graph).get(ref)
            source = varlinks.provider_label(self._graph, ref)
            text = f"${{{ref}}}"
            if current is not None:
                text += f"  =  {current}"
            label.setText(text)
            label.setToolTip(
                f"Bound to the flow variable {ref!r}"
                + (f", set by {source!r}" if source else "")
                + ". Its value is used here at each run; right-click the row "
                  "▸ Use Variable to pick another."
                if current is not None else
                f"No variable named {ref!r} — this node will not run until "
                f"one exists.")
        show(value)
        return box, show

    def reset_to_defaults(self, names: list[str],
                          text: str = "Reset to Default") -> None:
        """Put these settings back to their defaults, as one undo step."""
        if self._node_id is None or not names:
            return
        self.flush_pending()
        node = self._graph.node(self._node_id)
        if node.locked:
            return
        specs = {spec.name: spec for spec in node.spec.params}
        self._undo_stack.beginMacro(text)
        try:
            for name in names:
                if name == _LABEL_ROW:
                    self._commit_label("")
                elif name in specs:
                    self._commit(name, specs[name].default, merge=False)
        finally:
            self._undo_stack.endMacro()

    def _on_info_toggled(self, checked: bool) -> None:
        _store_setting(_SHOW_ABOUT, checked)
        if self._node_id is not None:
            self._details.setVisible(checked)

    def _annotate_variables(self, item: QTreeWidgetItem, node,
                            spec: ParamSpec, value: Any) -> None:
        """Mark a param that holds a ${name} and say what it resolves to.

        A reference is invisible otherwise — the box shows "${data_dir}/x.csv"
        and nothing says whether that name exists or what is in it. Hovering
        is the cheapest place to answer both.
        """
        if (not varlinks.substitutable(node, spec)
                or not isinstance(value, str) or varlinks.MARKER not in value):
            return
        lines = varlinks.describe(self._graph, node)
        if not lines:
            return
        tip = "Flow variables:\n" + "\n".join(lines)
        font = item.font(0)
        font.setItalic(True)
        item.setFont(0, font)
        item.setToolTip(0, tip)
        widget = self.tree.itemWidget(item, 1)
        if widget is not None:
            widget.setToolTip(tip)

    def eventFilter(self, obj, event) -> bool:
        # A wheel over a closed drop-down or a number box scrolls the panel
        # instead of changing it, unless Settings > General says otherwise. An open
        # list is its own popup, so scrolling through it is unaffected.
        if (event.type() == QEvent.Wheel
                and isinstance(obj, _WHEEL_GUARDED)
                and not wheel_changes_choices()):
            QApplication.sendEvent(self.tree.viewport(), event)
            return True
        if goes_to_the_flow(self._undo_stack, obj, event):
            event.ignore()          # the window's own Undo takes the key
            return True
        return super().eventFilter(obj, event)

    def _add_row(self, label: str, widget: QWidget,
                 parent: Optional[QTreeWidgetItem] = None) -> QTreeWidgetItem:
        item = QTreeWidgetItem([label, ""])
        item.setToolTip(0, label)
        if parent is None:
            self.tree.addTopLevelItem(item)
        else:
            parent.addChild(item)
        self.tree.setItemWidget(item, 1, widget)
        # one may also sit inside a composite row (a picker's box)
        guarded = widget.findChildren(QWidget)
        guarded.append(widget)
        for child in guarded:
            if isinstance(child, (*_WHEEL_GUARDED, QLineEdit,
                                  QPlainTextEdit)):
                child.installEventFilter(self)
        # rows default to a single text line's height -- taller widgets
        # (the multiline "text" editor) would get clipped without this, but
        # respect any maximumHeight the widget set on itself (e.g. the "text"
        # editor caps at 90px; its sizeHint() alone would ask for ~190px).
        # QSize requires a non-negative width to count as valid, or the
        # whole hint (including the height we actually care about) is
        # silently discarded -- so pass the widget's own preferred width.
        height = max(24, min(widget.sizeHint().height(), widget.maximumHeight()))
        item.setSizeHint(1, QSize(widget.sizeHint().width(), height))
        return item

    def _make_room(self, line: QLabel, width: int = 0) -> None:
        """For the line under a path, which has more or less to say by now, or
        a column of this `width` to say it in."""
        for item in self._rows.values():
            host = self.tree.itemWidget(item, 1)
            if host is not None and host.isAncestorOf(line):
                line.setMinimumHeight(0)    # or it asks for no less than that
                line.setFixedHeight(line.heightForWidth(
                    width or self.tree.columnWidth(1)))
                item.setSizeHint(1, host.sizeHint())
                self.tree.doItemsLayout()
                return

    def _make_room_again(self, column: int, _old: int, width: int) -> None:
        for line in (*self._where.lines.values(), *(
                line.words for line in self._typed_secrets.lines.values())):
            if column == 1 and not line.isHidden():
                self._make_room(line, width)

    def look_for_files(self) -> None:
        """Say below each path where its file is, if there is something to
        say. After a run too: the step may have read another one."""
        if self._node_id in self._graph.nodes:
            record = self._cache and self._cache.reads.get(self._node_id)
            node = self._graph.node(self._node_id)
            self._where.ask(self._graph, node, sources.as_read(
                self._graph.place, record))

    def _use_another(self, setting: str, path: str, another: str) -> None:
        node = self._graph.node(self._node_id)
        self._commit(setting, places.with_another(
            node, setting, path, another, self._graph.place), merge=False)

    def _keep_in_secrets(self, setting: str) -> None:
        """The button under a password that was typed into a setting."""
        self.flush_pending()
        text = typed_secrets.keep(
            self._graph, self._graph.node(self._node_id), setting, self)
        if text is not None:
            self._commit(setting, text, merge=False)

    # -------------------------------------------------------------- widgets

    def _make_widget(self, spec: ParamSpec, value: Any):
        name = spec.name
        if spec.type == "bool":
            box = QCheckBox()
            box.setChecked(bool(value))
            box.toggled.connect(lambda v: self._commit(name, bool(v)))
            return box, lambda v: self._silently(box.setChecked, bool(v))

        if spec.type == "int":
            spin = QSpinBox()
            spin.setRange(int(spec.minimum) if spec.minimum is not None else -2**31,
                          int(spec.maximum) if spec.maximum is not None else 2**31 - 1)
            spin.setValue(int(value or 0))
            # one commit per number typed, not one per digit
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(lambda v: self._commit(name, int(v)))
            return spin, lambda v: self._silently(spin.setValue, int(v or 0))

        if spec.type == "float":
            spin = NumberBox()
            spin.setDecimals(6)
            spin.setRange(spec.minimum if spec.minimum is not None else -1e18,
                          spec.maximum if spec.maximum is not None else 1e18)
            spin.setValue(float(value or 0.0))
            spin.valueChanged.connect(lambda v: self._commit(name, float(v)))
            return spin, lambda v: self._silently(spin.setValue, float(v or 0.0))

        if spec.type == "choice":
            combo = QComboBox()
            # Carry the real value as item data so a sentinel option can be
            # shown under a friendlier label (spec.unset_label) without the
            # stored value changing.
            for option in spec.options:
                option = str(option)
                label = (spec.unset_label
                         if spec.unset_label and option == str(spec.default)
                         else option)
                combo.addItem(label, option)
            if (value is not None and str(value)
                    and combo.findData(str(value)) < 0):
                # A value this machine does not offer — a model file a
                # shared flow names, an option a newer node version dropped.
                # Listed as itself rather than shown as the first option, so
                # the panel never claims a setting the node will not use.
                combo.addItem(f"{value} (not found)", str(value))
            if value is not None and combo.findData(str(value)) >= 0:
                combo.setCurrentIndex(combo.findData(str(value)))
            combo.currentIndexChanged.connect(
                lambda _i, c=combo: self._commit(name, c.currentData()))
            return combo, lambda v: self._silently(
                combo.setCurrentIndex, combo.findData(str(v)))

        if spec.type == "text":
            text = _ColumnTextEdit(str(value or ""))
            text.setObjectName(f"param_{name}")
            text.setMaximumHeight(90)
            self._attach_assist(spec, text)
            if spec.placeholder:
                text.setPlaceholderText(spec.placeholder)
            text.textChanged.connect(
                lambda owner=self._node_id: self._commit_typed(
                    name, text.toPlainText(), owner))

            def set_text(v, text=text):
                # echoing the user's own keystroke back through setPlainText
                # would reset the cursor to the start — only sync real changes
                if text.toPlainText() != str(v or ""):
                    self._silently(text.setPlainText, str(v or ""))
            if spec.wizard == "chart":
                widget = self._with_rule_wizard(spec, text, "chart")
            elif spec.wizard == "panel":
                widget = self._with_panel_wizard(spec, text)
            elif spec.wizard == "results":
                widget = self._with_panel_wizard(
                    spec, text, "Set Up Results…", self._open_results_wizard)
            elif spec.rule_wizard:
                widget = self._with_rule_wizard(spec, text)
            elif spec.insert_columns:
                widget = self._with_column_inserter(spec, text)
            else:
                widget = text
            return self._with_pop_out(spec, text, widget), set_text

        if spec.type in ("file_open", "file_save", "folder_open"):
            host = QWidget()
            row = QHBoxLayout(host)
            row.setContentsMargins(0, 0, 0, 0)
            edit = QLineEdit()
            edit.setObjectName(f"param_{name}")
            # An Image node's "file" may be a whole base64-encoded picture,
            # which the default cap would silently cut to 32767 characters.
            edit.setMaxLength(UNCAPPED_TEXT)
            placeholder = spec.placeholder or ""
            # An embedded picture is held here rather than shown: laid out as
            # one line of text, megabytes of base64 took seconds to build
            # every time the node was selected — and nobody reads it. The box
            # stays empty with a one-line summary as its placeholder; typing
            # a path or picking a file replaces the picture as before.
            held = {"embedded": ""}

            def show(v) -> None:
                text = str(v or "")
                summary = _embedded_summary(text)
                held["embedded"] = text if summary else ""
                edit.setPlaceholderText(summary or placeholder)
                shown = "" if summary else text
                if edit.text() != shown:
                    edit.setText(shown)

            def finished() -> None:
                text = edit.text()
                if not text and held["embedded"]:
                    return   # left untouched: keep the picture it stands for
                self._commit(name, text)

            show(value)
            browse = QToolButton()
            browse.setObjectName(f"param_{name}_browse")
            browse.setText("…")

            def pick() -> None:
                from ..file_start import remember, start_path
                start = start_path(edit.text(),
                                   folder=spec.type == "folder_open",
                                   place=self._graph.place,
                                   to_write=spec.type == "file_save")
                if spec.type == "file_open":
                    path, _ = QFileDialog.getOpenFileName(
                        self, spec.label or name, start)
                elif spec.type == "folder_open":
                    # a folder param wants the directory itself, so the file
                    # dialog must not offer files that would never be valid
                    path = QFileDialog.getExistingDirectory(
                        self, spec.label or name, start)
                else:
                    path, _ = QFileDialog.getSaveFileName(
                        self, spec.label or name, start)
                if path:
                    remember(path)
                    edit.setText(path)
                    self._commit(name, path)

            browse.clicked.connect(pick)
            edit.editingFinished.connect(finished)
            row.addWidget(edit, 1)
            row.addWidget(browse)
            return host, lambda v: self._silently(show, v)

        if spec.type == "password":
            host = QWidget()
            row = QHBoxLayout(host)
            row.setContentsMargins(0, 0, 0, 0)
            edit = QLineEdit(str(value or ""))
            edit.setObjectName(f"param_{name}")
            edit.setEchoMode(QLineEdit.Password)
            if spec.placeholder:
                edit.setPlaceholderText(spec.placeholder)
            edit.textEdited.connect(
                lambda v, owner=self._node_id: self._commit_typed(
                    name, v, owner))
            # leaving the field (focus-out or Enter) is a settled
            # value — don't make it wait out the timer
            edit.editingFinished.connect(self.flush_pending)
            # a reference is where the password is, and not what it is
            edit.textChanged.connect(
                lambda _text: self._show_dots(edit, reveal))
            reveal = QToolButton()
            reveal.setObjectName(f"param_{name}_reveal")
            reveal.setText("Show")
            reveal.setCheckable(True)
            reveal.toggled.connect(lambda checked, edit=edit, reveal=reveal:
                                    self._toggle_password_reveal(edit, reveal, checked))
            row.addWidget(edit, 1)
            row.addWidget(reveal)
            self._show_dots(edit, reveal)
            return host, self._line_setter(edit)

        if spec.type == "color":
            # blank is a real value here, not an empty field: it means "use
            # the theme's own colour", which is what a node should do until
            # someone deliberately overrides it. spec.placeholder names that
            # state on the swatch ("Theme", "None") so the button says what
            # empty *means* rather than just looking unset.
            none_label = spec.placeholder or "Theme"
            row = ColourRow(lambda c: self._commit(name, c),
                            lambda: self._commit(name, ""),
                            clear_tip=f"Back to {none_label.lower()}")
            row.set_colour(str(value or ""), none_label=none_label)
            return row, lambda v: self._silently(
                lambda c: row.set_colour(str(c or ""), none_label=none_label),
                v)

        if spec.type == "date":
            return self._make_date_widget(spec, value)

        if spec.type == "range":
            return self._make_range_widget(spec, value)

        if spec.type == "columns":
            return self._make_columns_widget(spec, value)

        if spec.type == "node_ref":
            return self._make_node_ref_widget(spec, value)

        if spec.type == "page_ref":
            if spec.multi:
                return self._make_page_set_widget(spec, value)
            return self._make_page_ref_widget(spec, value)

        # string / anything else -> line edit
        edit = QLineEdit(str(value or ""))
        edit.setMaxLength(UNCAPPED_TEXT)  # never silently truncate a value
        if spec.placeholder:
            edit.setPlaceholderText(spec.placeholder)
        edit.textEdited.connect(
            lambda v, owner=self._node_id: self._commit_typed(name, v, owner))
        # leaving the field (focus-out or Enter) is a settled
        # value — don't make it wait out the timer
        edit.editingFinished.connect(self.flush_pending)
        return edit, self._line_setter(edit)

    def _with_rule_wizard(self, spec: ParamSpec, text: QPlainTextEdit,
                          which: str = "table") -> QWidget:
        """A multiline rules box with a 'Rules…' button under it that opens
        the rule manager — a list of the applied rules with add / edit /
        remove — and writes the box back."""
        from flograph.ui.emoji_font import apply_emoji_font

        host = QWidget()
        col = QVBoxLayout(host)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(3)
        # rules carry typed glyphs (`breach=🔥`), and an emoji the UI font
        # cannot draw would leave the line looking like it lost a character
        apply_emoji_font(text)
        col.addWidget(text)
        button = QPushButton("Chart Rules…" if which == "chart" else "Rules…")
        button.setObjectName(f"param_{spec.name}_wizard")
        button.clicked.connect(
            lambda: self._open_rule_wizard(spec, text, which))
        col.addWidget(button, 0, Qt.AlignLeft)
        return host

    def _with_panel_wizard(self, spec: ParamSpec, text: QPlainTextEdit,
                           says: str = "Set Up Fields…",
                           opens: Optional[Callable] = None) -> QWidget:
        """An Input Panel's Fields box with "Set Up Fields…" under it — the
        setup wizard, which writes the same lines into the box. Group By's
        Results box has a window of its own."""
        host = QWidget()
        col = QVBoxLayout(host)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(3)
        col.addWidget(text)
        button = QPushButton(says)
        button.setObjectName(f"param_{spec.name}_wizard")
        button.clicked.connect(opens or self._open_panel_wizard)
        col.addWidget(button, 0, Qt.AlignLeft)
        return host

    def _open_panel_wizard(self) -> None:
        from ..panel_wizard import open_panel_wizard
        if self._node_id is None:
            return
        self.flush_pending()     # half-typed field lines belong in first
        open_panel_wizard(self, self._graph, self._undo_stack, self._cache,
                          self._node_id)

    def _open_results_wizard(self) -> None:
        from .results_wizard import open_results_wizard
        if self._node_id is None:
            return
        self.flush_pending()
        open_results_wizard(self, self._graph, self._undo_stack,
                            self._resident_sample(self._node_id),
                            self._node_id)

    def _wizard_columns(self) -> list:
        """Column names to offer the rule wizard: the table feeding this
        node, or — for a Table Style node with no input — the table feeding
        a Show Table it is wired into."""
        from flograph.engine import upstream_columns
        if self._cache is None or self._node_id is None:
            return []
        columns = upstream_columns(self._graph, self._cache, self._node_id)
        if columns:
            return columns
        node = self._graph.nodes.get(self._node_id)
        if node is not None and node.spec.param("data") is not None \
                and node.spec.param("rules") is not None:
            # a Table: its own columns (as edited, if edits are held)
            from flograph.core.sheet import parse_sheet
            sheet = parse_sheet(node.params.get("draft")
                                or node.params.get("data"))
            return sheet.column_names()
        for conn in self._graph.connections.values():
            if conn.src_node == self._node_id and conn.src_port == "style":
                columns = upstream_columns(
                    self._graph, self._cache, conn.dst_node)
                if columns:
                    return columns
        return []

    def _open_rule_wizard(self, spec: ParamSpec, text: QPlainTextEdit,
                          which: str = "table") -> None:
        from PySide6.QtWidgets import QDialog

        if which == "chart":
            from .chart_rule_wizard import ChartRuleManager as Manager
        else:
            from .table_rule_wizard import RuleManager as Manager

        dlg = Manager(text.toPlainText(), self._wizard_columns(), self)
        if dlg.exec() == QDialog.Accepted:
            new_text = dlg.result_text()
            if new_text != text.toPlainText():
                text.setPlainText(new_text)
                self._commit(spec.name, new_text)

    def _with_column_inserter(self, spec: ParamSpec,
                              text: QPlainTextEdit) -> QWidget:
        """Put an upstream-column picker beside a multiline text box.

        The box holds free text — a rename mapping, a set of expressions —
        so the picker cannot own the value the way a 'columns' param's does.
        All it does is type the name in, which is the part that was sending
        people back to a table view to copy from. Where it lands is the
        param's own choice (spec.insert_columns), because a line means
        different things in the two boxes that want this."""
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        pick = QToolButton()
        pick.setObjectName(f"param_{spec.name}_columns")
        pick.setText("▾")
        pick.setToolTip(
            "Tick a column to add its line, untick to remove it "
            "(needs an upstream run)"
            if spec.insert_columns == "mapping"
            else "Insert an upstream column name (needs an upstream run)")
        pick.setPopupMode(QToolButton.InstantPopup)
        # a mapping's ticks are toggled several at a time, so it wants the
        # same stay-open menu the 'columns' picker uses; an inline insert is
        # one name at a time and closing after it is right
        menu = (_ColumnsMenu(pick) if spec.insert_columns == "mapping"
                else QMenu(pick))
        pick.setMenu(menu)
        # built on demand, like the 'columns' picker: whatever the cache
        # holds at click time, with no refresh wiring when upstream re-runs
        menu.aboutToShow.connect(
            lambda: self._fill_insert_menu(menu, text, spec,
                                           spec.insert_columns))
        row.addWidget(text, 1)
        # top-aligned: centred, the button floats halfway down a 90px box
        # with nothing to relate it to. A column of its own, so the ⤢ that
        # every multiline box gets stacks under it (_with_pop_out) instead of
        # taking a second button's width out of a narrow dock.
        buttons = QVBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(2)
        buttons.addWidget(pick)
        buttons.addStretch(1)
        row.addLayout(buttons)
        host.button_column = buttons
        host.setMaximumHeight(text.maximumHeight())
        return host

    def _fill_insert_menu(self, menu: QMenu, text: QPlainTextEdit,
                          spec: Optional[ParamSpec] = None,
                          mode: str = "inline") -> None:
        from flograph.engine import upstream_columns
        menu.clear()
        columns = (upstream_columns(self._graph, self._cache, self._node_id)
                   if self._cache is not None and self._node_id else [])
        if not columns:
            action = menu.addAction("run upstream nodes to list columns")
            action.setEnabled(False)
            return
        mapped = ({_mapping_column(line, columns)
                   for line in text.toPlainText().split("\n")}
                  if mode == "mapping" else set())
        for column in columns:
            action = menu.addAction(column)
            action.setData(column)
            if mode == "mapping":
                # a tick means "this column has a line"; the box is the
                # value, so the state is read back off the text rather than
                # remembered here
                action.setCheckable(True)
                action.setChecked(column in mapped)
                action.setProperty(_STAYS_OPEN, True)
                action.triggered.connect(
                    lambda _checked=False, c=column:
                    self._toggle_mapping(text, spec, c))
            else:
                action.triggered.connect(
                    lambda _checked=False, c=column:
                    self._insert_column(text, c, quote=self._quote_for(spec)))

    def _toggle_mapping(self, text: QPlainTextEdit, spec: ParamSpec,
                        column: str) -> None:
        """Tick a column into the mapping, or untick it back out.

        Ticking writes `column = ` and leaves the caret after it, because
        the half you have to supply is the new name. Unticking takes the
        whole line away — the point of a tick is that it undoes itself."""
        body = text.toPlainText()
        lines, columns = body.split("\n"), self._upstream_columns()
        kept = [line for line in lines
                if _mapping_column(line, columns) != column]
        if len(kept) != len(lines):
            new = "\n".join(kept)
        else:
            # a trailing newline is where the user is about to type, not a
            # line to preserve — otherwise the gap grows with every tick
            head = body.rstrip("\n")
            line = _mapping_line(column)
            new = f"{head}\n{line}" if head.strip() else line
        self._silently(text.setPlainText, new)
        self._commit(spec.name, new, merge=False)
        cursor = text.textCursor()
        cursor.movePosition(QTextCursor.End)
        text.setTextCursor(cursor)
        # carry on typing the new name rather than back in the menu
        text.setFocus()

    def _with_pop_out(self, spec: ParamSpec, text: QPlainTextEdit,
                      widget: QWidget) -> QWidget:
        """Put a ⤢ button beside a multiline box that opens it in a big,
        resizable editor (text_popout). The box is 90px tall in a narrow
        dock, and a page of rules or expressions needs more room than that.
        `widget` is the box as already wrapped — picker, Rules… button."""
        from PySide6.QtGui import QPalette

        from .text_popout import expand_icon

        button = QToolButton()
        button.setObjectName(f"param_{spec.name}_popout")
        button.setIcon(expand_icon(self.palette().color(QPalette.ButtonText)))
        button.setToolTip("Open in a bigger editor")
        button.clicked.connect(lambda: self._open_pop_out(spec, text))
        column = getattr(widget, "button_column", None)
        if column is not None:
            # under the column picker, at its width: one button's width out
            # of a narrow dock rather than two side by side
            pick = column.itemAt(0).widget()
            width = max(pick.sizeHint().width(), button.sizeHint().width())
            pick.setFixedWidth(width)
            button.setFixedWidth(width)
            column.insertWidget(1, button)
            return widget
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        row.addWidget(widget, 1)
        row.addWidget(button, 0, Qt.AlignTop)
        # the row sizing in _add_row reads maximumHeight off the widget it is
        # given, so the wrapper carries whatever cap the box inside it has
        host.setMaximumHeight(widget.maximumHeight())
        return host

    def _open_pop_out(self, spec: ParamSpec, text: QPlainTextEdit) -> None:
        from PySide6.QtWidgets import QDialog

        from .text_popout import TextPopOut

        from flograph.core.text_assist import assist_for
        from flograph.engine import upstream_columns

        # anything typed and not yet settled is part of what opens
        self.flush_pending()
        node_id = self._node_id
        if node_id is None:
            return
        node = self._graph.node(node_id)
        picker = menu = None
        if spec.insert_columns:
            picker = QToolButton()
            picker.setObjectName("popout_columns")
            picker.setText("Insert column ▾")
            picker.setPopupMode(QToolButton.InstantPopup)
            menu = QMenu(picker)
            picker.setMenu(menu)
        columns = (upstream_columns(self._graph, self._cache, node_id)
                   if self._cache is not None else [])
        if spec.rule_wizard and not columns:
            columns = self._wizard_columns()
        read_only = text.isReadOnly() or not text.isEnabled()
        dialog = TextPopOut(
            f"{node.label} — {spec.label or spec.name}", text.toPlainText(),
            placeholder=spec.placeholder or "",
            assist=assist_for(node.type_id, spec.name, spec.rule_wizard),
            columns=columns, sample=self._upstream_sample(node_id),
            picker=picker, read_only=read_only, parent=self)
        editor = dialog.editor
        # The window edits the box live, not a copy: each pause in typing
        # lands in the param, and the box follows through param_changed.
        # Through the graph rather than the box, since a run finishing can
        # rebuild the panel (and the box) while the window is up. One token
        # for the visit, so it is one undo step of its own.
        original = node.params.get(spec.name)
        visit = object()

        def follow(value: str) -> None:
            if self._node_id == node_id:
                self._commit(spec.name, value, merge=visit)
        if not read_only:
            dialog.edited.connect(follow)
        if menu is not None:
            menu.aboutToShow.connect(
                lambda: self._fill_pop_out_menu(menu, editor, spec))
        if spec.rule_wizard:
            from flograph.ui.emoji_font import apply_emoji_font
            apply_emoji_font(editor)
        accepted = dialog.exec() == QDialog.Accepted
        new = editor.toPlainText()
        dialog.deleteLater()
        # the panel moving to another node while the window was up leaves
        # the text as far as it got; it isn't the new node's to change
        if read_only or self._node_id != node_id:
            return
        self._commit(spec.name, new if accepted else original, merge=visit)

    def date_order_changed(self) -> None:
        """What a box says of a date depends on it (_attach_assist)."""
        for text in self.findChildren(QPlainTextEdit):
            if hasattr(text, "run_lint"):
                text.run_lint()

    def _attach_assist(self, spec: ParamSpec, text: QPlainTextEdit) -> None:
        """The pop-out's help, in the box itself: completion of the box's
        own words and the columns coming in, and the lint's wavy underlines
        with the problems listed on the box's tooltip.

        Completion only where the box has something to offer — a language
        of its own, or a column picker — so a note or a prompt doesn't pop
        suggestions up at every word typed. The lint runs as the box appears
        and again once typing pauses, against the incoming table only if it
        is already in memory (_resident_sample)."""
        from flograph.core.text_assist import assist_for

        from ..editor.diagnostics import summary, underline_selections
        from ..editor.word_completion import WordCompleter

        node_id = self._node_id
        if node_id is None or node_id not in self._graph.nodes:
            return
        assist = assist_for(self._graph.node(node_id).type_id, spec.name,
                            spec.rule_wizard)
        if assist.keywords or spec.insert_columns or spec.rule_wizard:
            def columns() -> list:
                from flograph.engine import upstream_columns
                if self._node_id != node_id or self._cache is None:
                    return []
                found = upstream_columns(self._graph, self._cache, node_id)
                return found or (self._wizard_columns() if spec.rule_wizard
                                 else [])
            text.completer = WordCompleter(text, assist.keywords, columns,
                                           assist.quote)
        if assist.lint is None:
            return
        from PySide6.QtGui import QBrush, QIcon

        from ..editor.diagnostics import DIAGNOSTIC_COLORS, dot_icon

        own_tip = text.toolTip()
        row_look: dict = {}

        def row() -> Optional[QTreeWidgetItem]:
            for index in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(index)
                host = self.tree.itemWidget(item, 1)
                if host is not None and (host is text or host.isAncestorOf(text)):
                    return item
            return None

        def mark_row(found: list) -> None:
            """The row's label in the lint's colour, with a dot: the underline
            alone is a thin line in a small box, and easy to miss."""
            item = row()
            if item is None:
                return      # not in its row yet; the run queued below marks it
            if not row_look:
                row_look.update(ink=item.foreground(0), tip=item.toolTip(0))
            if found:
                worst = ("error" if any(d.severity == "error" for d in found)
                         else "warning")
                item.setForeground(0, QBrush(DIAGNOSTIC_COLORS[worst]))
                item.setIcon(0, dot_icon(DIAGNOSTIC_COLORS[worst]))
                item.setToolTip(0, summary(found))
            else:
                item.setForeground(0, row_look["ink"])
                item.setIcon(0, QIcon())
                item.setToolTip(0, row_look["tip"])

        def run_lint() -> None:
            try:
                with dates.using(self._graph.date_order):
                    found = list(assist.lint(text.toPlainText(),
                                             self._resident_sample(node_id)))
            except Exception:   # a lint must never cost the user the box
                found = []
            text.diagnostics = found
            text.setExtraSelections(underline_selections(text.document(), found))
            text.setToolTip("\n\n".join(tip for tip in (own_tip, summary(found))
                                        if tip))
            mark_row(found)

        timer = QTimer(text)
        timer.setSingleShot(True)
        timer.setInterval(400)
        timer.timeout.connect(run_lint)
        text.textChanged.connect(timer.start)
        text.run_lint = run_lint
        run_lint()
        # the box is built before _rebuild puts it in its row: run once more
        # after, to mark the label. Tied to the box, so a panel rebuilt in
        # between drops it rather than reaching for a deleted widget.
        QTimer.singleShot(0, text, run_lint)

    def _resident_sample(self, node_id: str, rows: int = 200):
        """_upstream_sample from memory only. The box lints as the panel is
        built, which happens on every click of a node, and reading a spilled
        table back from disk for that would make selecting slow."""
        import pandas as pd

        if self._cache is None or node_id not in self._graph.nodes:
            return None
        inputs = {p.name for p in self._graph.node(node_id).spec.inputs}
        for conn in self._graph.connections.values():
            if conn.dst_node != node_id or conn.dst_port not in inputs:
                continue
            entry = self._cache.get(conn.src_node)
            if entry is None or not entry.resident:
                continue
            value = entry.outputs.get(conn.src_port)
            if isinstance(value, pd.DataFrame):
                return value.head(rows)
        # Nothing in memory — the usual state just after opening a project.
        # The cache still has the column names on record, and an empty table
        # carrying them is enough for the lint to catch a column that isn't
        # there; with no rows, it checks names rather than evaluating.
        from flograph.engine import upstream_columns
        names = upstream_columns(self._graph, self._cache, node_id)
        if names:
            return pd.DataFrame({name: pd.Series(dtype=object) for name in names})
        return None

    def _upstream_sample(self, node_id: str, rows: int = 200):
        """The first rows of the table feeding this node, for the pop-out's
        lint to try the text against — None when nothing upstream has run.
        A head, not the table: the lint re-runs as you type."""
        import pandas as pd

        if self._cache is None or node_id not in self._graph.nodes:
            return None
        inputs = {p.name for p in self._graph.node(node_id).spec.inputs}
        for conn in self._graph.connections.values():
            if conn.dst_node != node_id or conn.dst_port not in inputs:
                continue
            try:
                outputs = self._cache.outputs_for(conn.src_node) or {}
            except Exception:
                continue
            value = (outputs.get(conn.src_port)
                     if isinstance(outputs, dict) else None)
            if isinstance(value, pd.DataFrame):
                return value.head(rows)
        return None

    def _fill_pop_out_menu(self, menu: QMenu, editor: QPlainTextEdit,
                           spec: ParamSpec) -> None:
        """The column picker, inside the pop-out. It types into the copy and
        commits nothing, so Cancel still means cancel — which is why this
        isn't _fill_insert_menu, whose mapping ticks commit as they go. A
        mapping box gets `column = `, the half you then finish."""
        from flograph.engine import upstream_columns
        menu.clear()
        columns = (upstream_columns(self._graph, self._cache, self._node_id)
                   if self._cache is not None and self._node_id else [])
        if not columns:
            menu.addAction("run upstream nodes to list columns").setEnabled(False)
            return
        mapping = spec.insert_columns == "mapping"
        quote = self._quote_for(spec)
        for column in columns:
            menu.addAction(column).triggered.connect(
                lambda _checked=False, c=column: self._insert_column(
                    editor, _mapping_line(c) if mapping else c, raw=mapping,
                    quote=quote))

    def _quote_for(self, spec: Optional[ParamSpec]):
        """How this box spells a column it is handed — the quoting its
        TextAssist gives its completer, so a picked name and a completed one
        come out the same: `"Last Year"` in chart rules, bare in an
        expression. None leaves _insert_column to its default."""
        from flograph.core.text_assist import assist_for
        node_id = self._node_id
        if spec is None or node_id is None or node_id not in self._graph.nodes:
            return None
        return assist_for(self._graph.node(node_id).type_id, spec.name,
                          spec.rule_wizard).quote

    @staticmethod
    def _insert_column(text: QPlainTextEdit, column: str,
                       raw: bool = False, quote=None) -> None:
        cursor = text.textCursor()
        if not getattr(text, "caret_placed", False):
            # nobody has put the caret anywhere, so its position 0 is where
            # the widget was built rather than a choice — inserting there
            # would push the name in front of everything already written.
            # Start a fresh line at the end instead, which for both boxes
            # that use this is the next entry.
            cursor.movePosition(QTextCursor.End)
            if cursor.block().text().strip():
                cursor.insertText("\n")
        # the box's own spelling (`quote`, from its TextAssist); without
        # one, bare the way the name is spelled — an expression puts in the
        # backticks a name with spaces needs — except one like `price($)`,
        # which it can only read in backticks
        from flograph.core.column_refs import as_typed
        cursor.insertText(column if raw else (quote or as_typed)(column))
        text.setTextCursor(cursor)
        # carry on typing where the name landed rather than back in the menu
        text.setFocus()

    def _make_range_widget(self, spec: ParamSpec, value: Any):
        """Low and high as two boxes — a range typed as `[10, 50]` was the
        one setting in the panel you had to know JSON to change. Both
        empty is the whole range (stored ""), which is what an untouched
        Between means."""
        import json

        name = spec.name
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        low, high = QLineEdit(), QLineEdit()
        for edit, hint in ((low, "low"), (high, "high")):
            edit.setObjectName(f"param_{name}_{hint}")
            edit.setPlaceholderText(f"{hint} (whole range)")
        dash = QLabel("–")
        row.addWidget(low, 1)
        row.addWidget(dash)
        row.addWidget(high, 1)

        def show(v) -> None:
            pair = None
            try:
                parsed = json.loads(v) if isinstance(v, str) and v.strip() else v
                if isinstance(parsed, (list, tuple)) and len(parsed) == 2:
                    pair = parsed
            except ValueError:
                pass
            for edit, part in zip((low, high), pair or ("", "")):
                text = "" if part in ("", None) else f"{part:g}" \
                    if isinstance(part, (int, float)) else str(part)
                if edit.text() != text:
                    self._silently(edit.setText, text)

        def commit() -> None:
            texts = [low.text().strip(), high.text().strip()]
            if not any(texts):
                self._commit(name, "")
                return
            numbers = []
            for text in texts:
                try:
                    number = float(text) if text else None
                except ValueError:
                    return          # leave a half-typed number alone
                numbers.append(number)
            # one end left empty: that end is where the control's own
            # range ends (its minimum / maximum)
            from flograph.core.controls import as_number, range_values
            params = self._graph.node(self._node_id).params
            current = range_values(
                "", as_number(params.get("minimum"), 0.0),
                as_number(params.get("maximum"), 100.0))
            pair = [current[i] if numbers[i] is None else numbers[i]
                    for i in (0, 1)]
            pair = [int(p) if float(p).is_integer() else p for p in pair]
            self._commit(name, json.dumps(sorted(pair)))

        low.editingFinished.connect(commit)
        high.editingFinished.connect(commit)
        show(value)
        return box, show

    def _make_date_widget(self, spec: ParamSpec, value: Any):
        """Calendar picker storing an ISO "YYYY-MM-DD" string. A blank param
        is a real state (no date chosen), so the editor stays empty until
        something is picked rather than silently committing today."""
        from PySide6.QtWidgets import QDateEdit

        from ..controls import iso_to_qdate, qdate_to_iso

        name = spec.name
        edit = QDateEdit()
        edit.setObjectName(f"param_{name}")
        edit.setCalendarPopup(True)
        edit.setDisplayFormat("yyyy-MM-dd")
        stored = iso_to_qdate(value)
        if stored is not None:
            edit.setDate(stored)
        edit.dateChanged.connect(
            lambda d: self._commit(name, qdate_to_iso(d)))

        def set_date(v, edit=edit):
            parsed = iso_to_qdate(v)
            if parsed is not None and parsed != edit.date():
                blocked = edit.blockSignals(True)
                try:
                    edit.setDate(parsed)
                finally:
                    edit.blockSignals(blocked)
        return edit, set_date

    def _make_columns_widget(self, spec: ParamSpec, value: Any):
        """Line edit plus a picker button listing the columns of whatever
        cached DataFrames feed this node. Free text still works — the picker
        only fills once upstream has run."""
        name = spec.name
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        edit = QLineEdit(str(value or ""))
        edit.setMaxLength(UNCAPPED_TEXT)  # a wide table's column list is long
        edit.setPlaceholderText(self._if_empty(spec))
        edit.textEdited.connect(
            lambda v, owner=self._node_id: self._commit_typed(name, v, owner))
        # leaving the field (focus-out or Enter) is a settled
        # value — don't make it wait out the timer
        edit.editingFinished.connect(self.flush_pending)

        pick = QToolButton()
        pick.setText("▾")
        pick.setToolTip("Pick from upstream columns (needs an upstream run)")
        pick.setPopupMode(QToolButton.InstantPopup)
        menu = _ColumnsMenu(pick)
        pick.setMenu(menu)
        # built on demand: always reflects the cache at click time, so no
        # refresh wiring is needed when upstream re-runs
        menu.aboutToShow.connect(
            lambda: self._fill_columns_menu(menu, edit, spec))
        row.addWidget(edit, 1)
        row.addWidget(pick)
        return host, self._line_setter(edit)

    def _if_empty(self, spec: ParamSpec) -> str:
        """The grey text of an empty box of columns: for the rows of a Table,
        the ones that flograph has chosen."""
        node = self._graph.node(self._node_id)
        if node.type_id == "flograph.io.table" and spec.name == "known_by":
            from ..spreadsheet.binding import key_in
            chosen = key_in(node.params.get("draft")
                            or node.params.get("data"))
            if chosen:
                return f"{', '.join(chosen)}, chosen by flograph"
        return spec.placeholder or ""

    def _make_node_ref_widget(self, spec: ParamSpec, value: Any):
        """Combo of the graph's nodes whose card kind matches spec.ref_kind,
        storing the chosen node's *id* while showing its current name (the
        From node's Goto picker). Refilled every time it drops down, so a Goto
        added or renamed while this node stays selected still shows up."""
        combo = _NodeRefCombo(lambda: self._fill_node_refs(combo, spec))
        self._fill_node_refs(combo, spec, str(value or ""))
        # `activated` fires on user choice only — programmatic refills (below,
        # and the setter) must never look like edits
        combo.activated.connect(
            lambda _i: self._commit(spec.name, combo.currentData() or ""))

        def set_ref(v, combo=combo, spec=spec):
            self._fill_node_refs(combo, spec, str(v or ""))
        return combo, set_ref

    def _fill_node_refs(self, combo: QComboBox, spec: ParamSpec,
                        value: Optional[str] = None) -> None:
        from flograph.core.links import link_label

        if value is None:
            value = combo.currentData() or ""
            if self._node_id in self._graph.nodes:
                value = self._graph.node(self._node_id).params.get(spec.name) or value
        self._updating = True
        try:
            combo.clear()
            combo.addItem("— none —", "")
            candidates = [node for node in self._graph.nodes.values()
                          if node.spec.card == spec.ref_kind
                          and node.id != self._node_id]
            # alphabetical, not insertion order: a graph with a dozen Gotos is
            # unusable if the list is ordered by whenever each was dropped
            for node in sorted(candidates, key=lambda n: link_label(n).lower()):
                combo.addItem(link_label(node), node.id)
            index = combo.findData(value)
            if index < 0 and value:
                # the target was deleted: keep the dangling choice visible
                # rather than silently showing (and later committing) another
                combo.addItem("⚠ missing", value)
                index = combo.count() - 1
            combo.setCurrentIndex(max(0, index))
        finally:
            self._updating = False

    def _make_page_ref_widget(self, spec: ParamSpec, value: Any):
        """Combo of the project's pages, storing the chosen page's *id*
        while showing its title — the Action Button's Go to page (AB2). The
        node_ref combo's rules: refilled every time it drops down, and a
        page that has since been deleted stays visible as missing."""
        kind = spec.ref_kind   # "report" for Save Report; "" is any page
        combo = _NodeRefCombo(lambda: self._fill_page_refs(combo, kind=kind))
        self._fill_page_refs(combo, str(value or ""), kind=kind)
        combo.activated.connect(
            lambda _i: self._commit(spec.name, combo.currentData() or ""))

        def set_ref(v, combo=combo):
            self._fill_page_refs(combo, str(v or ""), kind=kind)
        return combo, set_ref

    def _fill_page_refs(self, combo: QComboBox,
                        value: Optional[str] = None, kind: str = "") -> None:
        if value is None:
            value = combo.currentData() or ""
        self._updating = True
        try:
            combo.clear()
            combo.addItem("— none —", "")
            # tab order, the order anyone reading the dashboard knows them by
            from flograph.core.page_nav import reader_pages
            for page in reader_pages(self._graph.pages):
                if not kind or page.kind == kind:
                    combo.addItem(page.title, page.id)
            index = combo.findData(value)
            if index < 0 and value:
                combo.addItem("⚠ missing", value)
                index = combo.count() - 1
            combo.setCurrentIndex(max(0, index))
        finally:
            self._updating = False

    def _make_page_set_widget(self, spec: ParamSpec, value: Any):
        """Ticks over the project's pages, for a param that names several
        (Page Links, AB3). Nothing ticked means every page, which is also
        what keeps up by itself when a page is added — so the button says
        so rather than looking empty. Stored as a comma list of ids."""
        from flograph.core.page_nav import join_page_ids, split_page_ids
        name = spec.name
        everything = spec.placeholder or "Every page"
        button = QToolButton()
        button.setPopupMode(QToolButton.InstantPopup)
        button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        menu = _ColumnsMenu(button)
        button.setMenu(menu)
        held = {"ids": split_page_ids(value)}

        def show(v) -> None:
            held["ids"] = split_page_ids(v)
            live = [self._graph.pages[i] for i in held["ids"]
                    if i in self._graph.pages]
            if not held["ids"]:
                button.setText(everything)
            elif len(live) == 1:
                button.setText(live[0].title)
            else:
                button.setText(f"{len(live)} pages")
            button.setToolTip("\n".join(p.title for p in live) or everything)

        def toggle(page_id: str, checked: bool) -> None:
            ids = [i for i in held["ids"] if i != page_id]
            if checked:
                ids.append(page_id)
            # kept in tab order, not in the order they were ticked
            order = list(self._graph.pages)
            ids.sort(key=lambda i: order.index(i) if i in order else len(order))
            new = join_page_ids(ids)
            show(new)
            self._commit(name, new)

        def every() -> None:
            show("")
            self._commit(name, "")

        def fill() -> None:
            from flograph.core.page_nav import reader_pages
            menu.clear()
            pages = reader_pages(self._graph.pages)
            if not pages:
                action = menu.addAction("no pages yet")
                action.setEnabled(False)
                return
            action = menu.addAction(everything)
            action.setCheckable(True)
            action.setChecked(not held["ids"])
            action.triggered.connect(lambda _c=False: every())
            menu.addSeparator()
            for page in pages:
                action = menu.addAction(page.title)
                action.setCheckable(True)
                action.setChecked(page.id in held["ids"])
                action.setProperty(_STAYS_OPEN, True)
                action.toggled.connect(
                    lambda checked, page_id=page.id: toggle(page_id, checked))

        menu.aboutToShow.connect(fill)
        show(value)
        return button, show

    def _upstream_columns(self) -> list[str]:
        from flograph.engine import upstream_columns
        return (upstream_columns(self._graph, self._cache, self._node_id)
                if self._cache is not None and self._node_id else [])

    def _fill_columns_menu(self, menu: QMenu, edit: QLineEdit,
                           spec: ParamSpec) -> None:
        menu.clear()
        columns = self._upstream_columns()
        if not columns:
            action = menu.addAction("run upstream nodes to list columns")
            action.setEnabled(False)
            return
        if spec.multi:
            # picking six of eight columns is the common case, and doing it
            # one tick at a time is what the stay-open menu is for; these
            # two turn the other common case into a single click
            for label, wanted in (("Select all", columns), ("Select none", [])):
                action = menu.addAction(label)
                action.setProperty(_STAYS_OPEN, True)
                action.triggered.connect(
                    lambda _checked=False, cols=wanted:
                    self._set_columns(menu, edit, spec, cols))
            menu.addSeparator()
        chosen = named_columns(columns, edit.text()) if spec.multi else []
        for column in columns:
            action = menu.addAction(column)
            action.setData(column)
            if spec.multi:
                action.setCheckable(True)
                action.setChecked(column in chosen)
                action.setProperty(_STAYS_OPEN, True)
            action.triggered.connect(
                lambda _checked=False, c=column:
                self._pick_column(edit, spec, c))

    def _set_columns(self, menu: QMenu, edit: QLineEdit, spec: ParamSpec,
                     columns: list[str]) -> None:
        """Select all / select none. The menu is still up, so its ticks have
        to be brought back in line with the value by hand — nothing is going
        to rebuild them until it is next opened."""
        text = headings.join(columns)
        edit.setText(text)
        self._commit(spec.name, text, merge=False)
        wanted = set(columns)
        for action in menu.actions():
            column = action.data()
            if action.isCheckable() and column is not None:
                action.setChecked(column in wanted)

    def _pick_column(self, edit: QLineEdit, spec: ParamSpec, column: str) -> None:
        if spec.multi:
            chosen = named_columns(self._upstream_columns(), edit.text())
            if column in chosen:
                chosen.remove(column)
            else:
                chosen.append(column)
            text = headings.join(chosen)
        else:
            text = column
        edit.setText(text)
        self._commit(spec.name, text, merge=False)

    @staticmethod
    def _toggle_password_reveal(edit: QLineEdit, reveal: QToolButton,
                                checked: bool) -> None:
        reveal.setText("Hide" if checked else "Show")
        ParamsPanel._show_dots(edit, reveal)

    @staticmethod
    def _show_dots(edit: QLineEdit, reveal: QToolButton) -> None:
        refers = secrets.only_refers(edit.text())
        reveal.setEnabled(not refers)
        edit.setEchoMode(QLineEdit.Normal if reveal.isChecked() or refers
                         else QLineEdit.Password)

    def _line_setter(self, edit: QLineEdit) -> Callable[[Any], None]:
        def set_line(v):
            # skip no-op echoes so the cursor stays where the user left it
            if edit.text() != str(v or ""):
                self._silently(edit.setText, str(v or ""))
        return set_line

    # --------------------------------------------------------------- commit

    def _commit_typed(self, name: str, value: Any,
                      owner: Optional[str] = None) -> None:
        """A keystroke. Held back until typing pauses.

        Committing per character is what a QLineEdit invites, and it is far
        from free: every commit pushes an undo command, marks the node and
        its whole downstream cone dirty, evicts that cone from the cache and
        re-renders the report cards. On a large graph that is milliseconds of
        model work per character, before anything repaints.

        Undo behaviour is unchanged — SetParamCommand already merges
        consecutive edits of the same param into one step.
        """
        if self._updating or self._node_id is None:
            return
        # `owner` is the node the box was built for. A box the panel has
        # moved on from can still be typed into — a completion list left
        # open holds the keyboard — and its text is no other node's.
        if owner is not None and owner != self._node_id:
            return
        self._pending[name] = value
        self._typing.start()

    def flush_pending(self) -> None:
        """Commit anything typed but not yet settled.

        Called on the idle timer, when the panel moves to another node, and
        by MainWindow before every run — a run reading a param the user has
        just typed but not paused after is exactly the stale-value bug that
        `_flush_pending_edits` exists to prevent for grid cells.
        """
        self._typing.stop()
        if not self._pending:
            return
        pending, self._pending = self._pending, {}
        for name, value in pending.items():
            self._commit(name, value)

    def _commit(self, name: str, value: Any, *, merge: bool = True) -> None:
        """Settle a param. `merge=False` keeps this edit its own undo step,
        for a discrete click rather than a run of keystrokes — six ticks in
        a picker are six things the user did, and one Ctrl+Z that took them
        all back would be a surprise."""
        if self._updating or self._node_id is None:
            return
        # a settled value supersedes a keystroke still waiting on the timer
        self._pending.pop(name, None)
        node = self._graph.node(self._node_id)
        if node.params.get(name) == value:
            return
        self._undo_stack.push(
            SetParamCommand(self._graph, self._node_id, name, value,
                            merge=merge))

    def _commit_label(self, text: str) -> None:
        if self._node_id is None:
            return
        node = self._graph.node(self._node_id)
        new = text.strip() or None
        if new != node.label_override:
            self._undo_stack.push(SetLabelCommand(self._graph, self._node_id, new))

    def _commit_description(self, text: str) -> None:
        if self._updating or self._node_id is None:
            return
        node = self._graph.node(self._node_id)
        if node.description == text:
            return
        self._undo_stack.push(SetDescriptionCommand(self._graph, self._node_id, text))

    def _silently(self, setter: Callable, value: Any) -> None:
        self._updating = True
        try:
            setter(value)
        finally:
            self._updating = False

    # --------------------------------------------------------------- events

    def _on_param_changed(self, node_id: str, name: str, value: Any) -> None:
        if node_id != self._node_id:
            return
        node = self._graph.node(node_id)
        spec = node.spec.param(name)
        if spec is not None and varlinks.bindable(node, spec):
            widget = self.tree.itemWidget(self._rows[name], 1) \
                if name in self._rows else None
            shows_binding = widget is not None and widget.findChild(
                QLabel, f"param_{name}_binding") is not None
            if shows_binding != (varlinks.binding_of(value) is not None):
                # bound <-> literal swaps the row's widget: rebuild, but
                # not from inside the signal of the widget being replaced
                QTimer.singleShot(0, self._rebuild_if_live)
                return
        if name in self._setters:
            self._setters[name](value)
        if name in ("data", "draft") and "known_by" in self._rows:
            box = self.tree.itemWidget(self._rows["known_by"], 1)
            for edit in box.findChildren(QLineEdit):
                edit.setPlaceholderText(self._if_empty(
                    node.spec.param("known_by")))
        if name in self._where.lines:
            self.look_for_files()
        if name in self._typed_secrets.lines:
            self._typed_secrets.look(node)
        elif name in self._rows and spec is not None \
                and self._typed_secrets.wanted(node, spec, value):
            # now there is something to say below it: as above
            QTimer.singleShot(0, self._rebuild_if_live)
            return
        item = self._rows.get(name)
        spec = node.spec.param(name) if item is not None else None
        if spec is not None:
            self._mark_changed(item, self._is_changed(spec, node.params))
            if item.parent() is not None:
                self._refresh_section(item.parent())
        if name in controllers(node.spec.params):
            # This one decides which other rows exist, so the grid has to be
            # rebuilt — but never from inside the signal of the widget that
            # the rebuild is about to delete. Qt would be left holding a
            # combo it destroyed mid-emit. Next event loop turn is soon
            # enough and the widget has finished by then.
            QTimer.singleShot(0, self._rebuild_if_rows_differ)

    def _on_label_changed(self, node_id: str) -> None:
        item = self._rows.get(_LABEL_ROW)
        if node_id != self._node_id or item is None:
            return
        label = self._graph.node(node_id).label_override
        if self._label_edit.text() != (label or ""):
            self._silently(self._label_edit.setText, label or "")
        self._mark_changed(item, bool(label))

    def undo_rewrites(self, box: QWidget, command) -> bool:
        """Would undoing this command of the flow write `box` here anew, or
        take it away? Either way it forgets what it could redo."""
        parts = command.childCount()
        if parts:
            return any(self.undo_rewrites(box, command.child(i))
                       for i in range(parts))
        if isinstance(command, AddNodeCommand):
            return command._node.id == self._node_id
        if getattr(command, "_node_id", None) != self._node_id:
            return False
        if not isinstance(command, SetParamCommand):
            return isinstance(command, (SetCodeCommand, ResetCodeCommand))
        old, new = command._old, command._new
        if old == new:      # typed, and undone in its box again
            return False
        row = self._rows.get(command._name)
        editor = self.tree.itemWidget(row, 1) if row is not None else None
        if editor is not None and (editor is box or editor.isAncestorOf(box)):
            return True
        # another setting makes all of them anew if other rows come of it
        node = self._graph.node(self._node_id)
        before = {**node.params, command._name: old}
        spec = node.spec.param(command._name)
        if (spec is not None and command._name in self._rows
                and command._name not in self._typed_secrets.lines
                and self._typed_secrets.wanted(node, spec, old)):
            return True
        return (varlinks.binding_of(old) != varlinks.binding_of(new)
                or any(spec.visible_for(before) != spec.visible_for(node.params)
                       for spec in node.spec.params))

    def _rebuild_if_live(self) -> None:
        """Deferred rebuild — the node may have been deselected or deleted
        between scheduling and firing. Whoever is typing goes on typing."""
        if self._node_id is not None and self._node_id in self._graph.nodes:
            self.flush_pending()    # a key pressed since then
            typing = self._typing_in()
            scrolled = self.tree.verticalScrollBar().value()
            self._rebuild()
            self.tree.doItemsLayout()       # or there is nothing to scroll
            self.tree.verticalScrollBar().setValue(scrolled)
            if typing is not None:
                self._type_on(*typing)

    def _rebuild_if_rows_differ(self) -> None:
        """Most letters typed into a box that decides which rows there are
        change nothing about the rows."""
        node = self._graph.nodes.get(self._node_id)
        if node is not None and {
                spec.name for spec in node.spec.params
                if spec.visible_for(node.params)} != set(self._rows) - {
                _LABEL_ROW}:
            self._rebuild_if_live()

    def _typing_in(self) -> Optional[tuple]:
        """The setting that has the keyboard, its editor, where the caret of
        a text box is (anchor, position), and whether its list of words is
        open."""
        editor = self.window().focusWidget()
        if editor is None or not self.tree.isAncestorOf(editor):
            return None
        caret, listed = (0, 0), False
        if isinstance(editor, QPlainTextEdit):
            cursor = editor.textCursor()
            caret = cursor.anchor(), cursor.position()
            words = getattr(editor, "completer", None)
            listed = words is not None and words.popup.isVisible()
        elif isinstance(editor, QLineEdit):
            caret = (editor.cursorPosition(),) * 2
        for name, item in self._rows.items():
            widget = self.tree.itemWidget(item, 1)
            if widget is not None and (widget is editor
                                       or widget.isAncestorOf(editor)):
                return name, editor, caret, listed
        return None

    def _type_on(self, name: str, old: QWidget, caret: tuple,
                 listed: bool) -> None:
        """Take up again in the setting's new editor what `_typing_in` found
        in the old one."""
        widget = self.tree.itemWidget(self._rows[name], 1) \
            if name in self._rows else None
        # asked of the row, as the old one is in the panel until Qt deletes it
        new = widget if widget is None or type(widget) is type(old) \
            else widget.findChild(type(old), old.objectName())
        if new is None:
            return
        new.setFocus()
        if isinstance(new, QLineEdit):
            new.setCursorPosition(caret[1])
        if not isinstance(new, QPlainTextEdit):
            return
        cursor, end = new.textCursor(), len(new.toPlainText())
        cursor.setPosition(min(caret[0], end))
        cursor.setPosition(min(caret[1], end), QTextCursor.KeepAnchor)
        new.setTextCursor(cursor)
        if listed:
            new.completer.show()

    def _on_code_changed(self, node_id: str) -> None:
        if node_id == self._node_id:
            self._rebuild()  # params may have changed shape

    def _on_node_removed(self, node_id: str) -> None:
        if node_id == self._node_id:
            self.set_node(None)
