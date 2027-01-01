"""ReportPage: one report tab — markdown source beside a live preview.

The counterpart to DashboardPage. A dashboard is arranged by dragging; a
report is *written*, so this is an editor and a rendered view of what it
will print as, not a canvas.

Like DashboardPage it owns its Qt objects and must be dispose()d when the
page is removed — core events hold strong references to the callbacks.
"""
from __future__ import annotations

import time
from dataclasses import replace
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont, QTextCursor, QUndoStack
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QMenu, QPlainTextEdit, QPushButton,
    QSplitter, QStackedWidget, QTabWidget, QTextEdit, QToolButton,
    QVBoxLayout, QWidget,
)

from flograph.core import perf
from flograph.core import Graph
from flograph.core.app_facts import given, state_for

from ..commands import (SetPageBodyCommand, SetPageCustomCssCommand,
                        SetPagePreviewModeCommand,
                        SetPagePreviewViewCommand, SetPageWebCommand)
from .preview import PagedPreview
from . import settle
from .render import finish_body, render_report, stage_report
from .web_preview import PREVIEW_PLOTLY, WebPreview

# How long typing has to pause before the preview re-renders. Re-rendering
# is cheap for text but redraws every embedded chart, so it is not something
# to do on each keystroke.
PREVIEW_DELAY_MS = 350
#: The longest the pause is stretched to. A page whose embeds take a while
#: to resolve waits for a longer pause — see _note_stage_cost.
MAX_PREVIEW_DELAY_MS = 1500

STARTER_BODY = """# New report

Write in markdown. Pull anything the flow produced in by name:

    ![[Node Label]]         a chart, a table, a number, or markdown text
    ![[Node Label|port]]    a particular output port
    ::: details Title       a section that folds on the web page (end it with :::)
    ::: tabs                one part at a time, each starting == Name

A node that *returns markdown* is inlined as written — so a whole section
can be built by a Python Script node rather than typed here.

Use **Save HTML…** for the web page, or **Export PDF…** for paper, when it
reads the way you want.
"""


#: How long typing has to pause before the editors are linted again.
LINT_DELAY_MS = 300


def _is_dark(editor) -> bool:
    """Whether an editor's page is dark — which of syntax.py's palettes
    reads on it."""
    return editor.palette().base().color().lightness() < 128


def _quoted(message: str) -> str:
    """The first “name” a problem mentions — the embed it is about."""
    import re
    found = re.search(r"“([^”]+)”", message or "")
    return found.group(1) if found else ""


#: What ReportPage._layout_job holds while the embeds are being resolved.
_STAGING = object()


class ReportPage(QWidget):
    #: the user asked to export — the window owns the file dialog
    export_requested = Signal(str)   # page_id
    #: Page Setup… was clicked; the window owns the dialog and the undo stack
    page_setup_requested = Signal(str)   # page_id
    #: Save as HTML… was clicked — the window owns the file dialog
    export_html_requested = Signal(str)   # page_id
    #: Tables as Excel… was clicked
    export_tables_requested = Signal(str)   # page_id
    #: Schedule… was clicked — the window has the schedules
    schedule_requested = Signal(str)   # page_id
    #: a `page:` link was clicked in the preview — the window decides which
    #: page the words mean, as it does for a Note's
    page_link_clicked = Signal(str)   # the link, as written
    #: an Action Button embedded in the page was clicked: its node id
    button_clicked = Signal(str)
    #: the zoom on show moved: Pages or Web, by gesture, resize or mode
    #: switch — for the status bar's % (flograph issue #12)
    zoom_shown = Signal()

    def __init__(self, graph: Graph, engine, undo_stack: QUndoStack,
                 page_id: str, parent=None) -> None:
        super().__init__(parent)
        self.page_id = page_id
        self._graph = graph
        self._engine = engine
        self._undo_stack = undo_stack
        self._loading = False
        self.problems: list[str] = []
        self.out_of_date: list[str] = []
        self.advice: list[str] = []
        #: some node went out of date, or came back, since the last render
        self._freshness_moved = False
        #: drives animated images in the preview; rebuilt on every render
        self._animator = None
        self._view_mode = False
        #: a PageSetup the Page Setup dialog is trying out, or None for the
        #: page's own — see preview_setup
        self._setup_override = None
        #: dispose() has run — it may be asked twice
        self._disposed = False

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("report_source")
        font = QFont("monospace")
        font.setStyleHint(QFont.Monospace)
        font.setPointSizeF(10.0)
        self.editor.setFont(font)
        self.editor.setTabChangesFocus(True)
        self.editor.setPlaceholderText(
            "Write the report in markdown, and ![[embed]] what the flow made…")
        # Spell check, on the source box only. The preview, the PDF and the
        # exported HTML are built from the text, never from this widget, so
        # "never on the final output" needs no rule of its own — and in
        # view mode the box is hidden, which is the other half of the ask.
        # The Markdown in colour (syntax.py) — a heading, an embed, a
        # ::: block reads as what it is — with the spell check on top: the
        # highlighter is the spell highlighter, since a document takes one.
        from ..editor.spell_check import SpellingMenu
        from .syntax import MarkdownHighlighter
        self._speller = MarkdownHighlighter(self.editor.document(),
                                            dark=_is_dark(self.editor))
        SpellingMenu(self.editor, self._speller, self._learn_word)
        self.css_editor = QPlainTextEdit()
        self.css_editor.setObjectName("report_css_source")
        self.css_editor.setFont(font)
        from .syntax import CssHighlighter
        self._css_colours = CssHighlighter(self.css_editor.document(),
                                           dark=_is_dark(self.css_editor))
        # double-click a colour (or right-click it) for the colour dialog
        self._css_picking = False
        from .css_colour_pick import CssColourPicker
        self._css_picker = CssColourPicker(self.css_editor,
                                           step=self._css_own_step)
        self.css_editor.setPlaceholderText(
            "CSS used by Web preview and saved HTML, for example:\n\n"
            "body { font-family: sans-serif; }\n"
            ".flograph-table th { background: #1d4ed8; color: white; }")
        from .html import CSS_TEMPLATES
        from .css_snippets import list_snippets, read_snippet
        self._css_template = QComboBox()
        self._css_template.addItem("Choose a starter theme…")
        self._css_sources = {}
        for name, css in sorted(CSS_TEMPLATES.items(),
                                key=lambda item: item[0].casefold()):
            self._css_template.addItem(name)
            self._css_sources[name] = css
        for path in list_snippets():
            label = f"Saved: {path.stem}"
            self._css_template.addItem(label)
            self._css_sources[label] = read_snippet(path)
        self._css_apply = QPushButton("Insert")
        self._css_apply.setToolTip(
            "Insert the selected CSS at the editor cursor")
        self._css_apply.clicked.connect(self._insert_css_template)
        self._css_save = QPushButton("Save snippet…")
        self._css_save.setToolTip("Save the current CSS for reuse in another report")
        self._css_save.clicked.connect(self._save_css_snippet)
        css_panel = QWidget()
        css_layout = QVBoxLayout(css_panel)
        css_layout.setContentsMargins(0, 0, 0, 0)
        css_toolbar = QHBoxLayout()
        css_toolbar.addWidget(QLabel("Starter theme:"))
        css_toolbar.addWidget(self._css_template)
        css_toolbar.addWidget(self._css_apply)
        css_toolbar.addWidget(self._css_save)
        css_toolbar.addStretch(1)
        css_layout.addLayout(css_toolbar)
        css_layout.addWidget(self.css_editor, 1)
        self._editor_tabs = QTabWidget()
        self._editor_tabs.addTab(self.editor, "Markdown")
        self._editor_tabs.addTab(css_panel, "CSS")
        # names as you type: labels after ![[, ports and options after |,
        # page titles in a (page:) link — Ctrl+Space anywhere
        from .completion import ReportCompleter, page_vocabulary
        self.completer = ReportCompleter(
            self.editor, lambda: page_vocabulary(graph, engine.cache))

        # Paper, not a scroll of rich text: everything page setup adds — the
        # cover, the running header and footer, where a page actually ends —
        # is invisible in a continuous view until the PDF comes out.
        self.preview = PagedPreview()
        self.preview.link_activated.connect(self._follow_link)
        self.web_preview = WebPreview()
        self.web_preview.link_activated.connect(self._follow_link)
        self._preview_stack = QStackedWidget()
        self._preview_stack.addWidget(self.preview)
        self._preview_stack.addWidget(self.web_preview)
        preview_pane = QWidget()
        preview_layout = QVBoxLayout(preview_pane)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(0)
        preview_layout.addWidget(self._preview_stack, 1)
        # "The preview is catching up": on from the first key after a render
        # to the moment the new one is on screen. It floats over the
        # preview, so turning it on and off moves nothing (see busy.py).
        from .busy import BusyOverlay
        self._busy_bar = BusyOverlay(preview_pane)
        self._preview_mode = QComboBox()
        self._preview_mode.addItem("Pages", "pages")
        self._preview_mode.addItem("Web", "web")
        self._preview_mode.setToolTip(
            "Choose the PDF-faithful paged preview or the scrolling browser preview")
        self._preview_mode.currentIndexChanged.connect(
            self._preview_mode_changed)

        self._insert_btn = QToolButton()
        self._insert_btn.setText("Insert embed ▾")
        self._insert_btn.setToolTip(
            "Insert an ![[embed]] for a node that has produced something")
        self._insert_btn.clicked.connect(self._show_insert_menu)
        self._setup_btn = QToolButton()
        self._setup_btn.setText("Page Setup…")
        self._setup_btn.setToolTip(
            "Paper size, orientation, margins, a cover page, and running "
            "headers and footers")
        self._setup_btn.clicked.connect(
            lambda: self.page_setup_requested.emit(self.page_id))
        # The Web preview's own settings, where Page Setup sits on Pages:
        # paper means nothing to a page read in a browser until it is
        # printed, and what does mean something — a sidebar, a bar across
        # the top, how wide the text runs — has no place on paper. A menu
        # rather than a dialog: each is one choice, seen at once.
        self._web_btn = QToolButton()
        self._web_btn.setText("Web Layout ▾")
        self._web_btn.setToolTip(
            "How the web page is laid out: a sidebar of its headings, a "
            "bar across the top, how wide the text runs, and whether the "
            "address keeps the open tab and sections")
        self._web_btn.clicked.connect(self._show_web_menu)
        # A view option, not a page setting: it changes how the pages are
        # arranged on screen and nothing about what prints, so it belongs on
        # the toolbar rather than in Page Setup.
        self._flow_btn = QToolButton()
        self._flow_btn.setCheckable(True)
        self._flow_btn.setText("▦")
        self._flow_btn.setToolTip(
            "Lay the pages out left-to-right instead of in one column — "
            "the contact sheet, for seeing where everything falls at once")
        self._flow_btn.toggled.connect(self._flow_toggled)

        # Live, the preview follows the editor; off, it waits to be asked —
        # Update preview or Ctrl+Enter — so a page too big to re-render on
        # every keystroke can still be typed into. Saved with the page.
        from ..switch import Switch
        self._live_btn = Switch("Live")
        self._live_btn.setChecked(True)
        self._live_btn.setToolTip(
            "On: the preview follows your typing.\n"
            "Off: it waits until you press Update preview (Ctrl+Enter) — "
            "for a page too big to re-render on every keystroke. A run of "
            "the flow still refreshes it.")
        self._live_btn.toggled.connect(self._live_toggled)
        self._update_btn = QToolButton()
        self._update_btn.setText("⟳ Update preview")
        self._update_btn.setToolTip("Show what you have written (Ctrl+Enter)")
        self._update_btn.clicked.connect(self._submit)
        self._update_btn.setVisible(False)
        self._update_btn.setEnabled(False)
        from PySide6.QtGui import QKeySequence, QShortcut
        for keys in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self._submit)
        #: edits typed since the preview last rendered, with Live off
        self._pending = False
        #: an edit typed here is being pushed — see _push_typed
        self._own_edit = False

        self._help_btn = QToolButton()
        self._help_btn.setText("?")
        self._help_btn.setToolTip("What you can write in a report")
        self._help_btn.clicked.connect(self.show_help)
        self._html_btn = QToolButton()
        self._html_btn.setText("Save HTML…")
        self._html_btn.setToolTip(
            "Save the report as one self-contained HTML file — pictures "
            "included, so it travels as a single file")
        self._html_btn.clicked.connect(
            lambda: self.export_html_requested.emit(self.page_id))
        self._export_btn = QPushButton("Export PDF…")
        self._export_btn.clicked.connect(
            lambda: self.export_requested.emit(self.page_id))
        self._tables_btn = QToolButton()
        self._tables_btn.setText("Tables as Excel…")
        self._tables_btn.setToolTip(
            "Save every table on the page as an Excel workbook, a sheet for "
            "each: all its rows, the way they look here and with their real "
            "values")
        self._tables_btn.clicked.connect(
            lambda: self.export_tables_requested.emit(self.page_id))
        self._schedule_btn = QToolButton()
        self._schedule_btn.setText("Schedule…")
        self._schedule_btn.setToolTip(
            "Have the flow run by itself, and save this report each time")
        self._schedule_btn.clicked.connect(
            lambda: self.schedule_requested.emit(self.page_id))
        self._schedule_btn.hide()       # see MainWindow.set_schedules_enabled
        # What is wrong with the page — the lint's finds as you type and the
        # render's — as one row under the editor that opens into a list
        # (problems_bar.py); it used to be an orange sentence up here.
        from .problems_bar import ProblemsBar
        self._problems_bar = ProblemsBar()
        self._problems_bar.jump.connect(self._jump_to)
        self._lint = {"markdown": [], "css": []}
        #: what is marked in the source: the lint's finds, and a place that
        #: Find went to, until the cursor is moved
        self._underlined: list = []
        self._marked: Optional[QTextCursor] = None
        self.editor.cursorPositionChanged.connect(self._forget_place)
        self._lint_timer = QTimer(self)
        self._lint_timer.setSingleShot(True)
        self._lint_timer.setInterval(LINT_DELAY_MS)
        self._lint_timer.timeout.connect(self.run_lint)

        # A widget, not a bare layout, so locked mode can hide the strip
        # whole — a layout has no visibility of its own.
        self._toolbar = QWidget()
        toolbar = QHBoxLayout(self._toolbar)
        toolbar.setContentsMargins(6, 4, 6, 0)
        toolbar.addWidget(self._insert_btn)
        toolbar.addWidget(self._flow_btn)
        toolbar.addWidget(QLabel("Preview:"))
        toolbar.addWidget(self._preview_mode)
        toolbar.addWidget(self._live_btn)
        toolbar.addWidget(self._update_btn)
        toolbar.addWidget(self._help_btn)
        toolbar.addStretch(1)
        toolbar.addWidget(self._setup_btn)
        toolbar.addWidget(self._web_btn)
        toolbar.addWidget(self._tables_btn)
        toolbar.addWidget(self._html_btn)
        toolbar.addWidget(self._export_btn)
        toolbar.addWidget(self._schedule_btn)

        # the editors, and their problems under them
        self._editor_pane = QWidget()
        pane = QVBoxLayout(self._editor_pane)
        pane.setContentsMargins(0, 0, 0, 0)
        pane.setSpacing(0)
        pane.addWidget(self._editor_tabs, 1)
        pane.addWidget(self._problems_bar)

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._editor_pane)
        splitter.addWidget(preview_pane)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([520, 620])
        self._splitter = splitter

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._toolbar)
        layout.addWidget(splitter, 1)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(PREVIEW_DELAY_MS)
        self._timer.timeout.connect(self.request_preview)
        #: something changed while the page was hidden — see _schedule_preview
        self._preview_stale = False
        #: preview generations: the newest asked for, and the one on screen.
        #: A layout finishing for anything older than _wanted is dropped.
        self._wanted = 0
        self._shown = 0
        #: the background layout in flight, if any — see request_preview
        self._layout_job = None

        # Locking lives on the page tab's right-click menu and nowhere else.
        # There used to be a 🔒 here as well, which put the control that
        # *removes the toolbar* on the toolbar: it could only ever be used
        # once, and getting back needed the tab menu anyway. One door in and
        # the same door out.
        self.editor.textChanged.connect(self._on_text_changed)
        self.css_editor.textChanged.connect(self._on_css_changed)
        self.editor.textChanged.connect(self._lint_timer.start)
        self.css_editor.textChanged.connect(self._lint_timer.start)
        from .lint_tips import LintTips
        self._lint_tips = [LintTips(self.editor, lambda: self._lint["markdown"]),
                           LintTips(self.css_editor, lambda: self._lint["css"])]

        self._event_subs = [
            (graph.events.page_body_changed, self._on_body_changed),
            # An embedded node's params can change what the report shows
            # without changing what it *computed* — chart layout being the
            # case in point. Those are declared cosmetic, so no run happens
            # and node_succeeded never fires; without this the page would
            # keep showing the old arrangement.
            (graph.events.param_changed, self._on_param_changed),
            # a table is put in order, and coloured, as it is drawn
            (graph.events.date_order_changed, self._on_param_changed),
            # the page says so beside whatever is out of date
            (graph.events.dirty_changed, self._on_dirty_changed),
            # Page setup arrives on page_changed, and it decides how wide
            # the body is — which is the width every embedded chart is
            # rasterised at. Without this the preview would keep the
            # proportions of the paper size the page used to be.
            (graph.events.page_changed, self._on_page_changed),
        ]
        for event, callback in self._event_subs:
            event.connect(callback)
        engine.node_succeeded.connect(self._on_node_ran)
        engine.node_failed.connect(self._on_node_ran)
        engine.run_started.connect(self._on_run_state)
        engine.run_finished.connect(self._on_run_state)

        self.preview.zoom_changed.connect(self._zoom_changed)
        self.preview.scale_shown.connect(self.zoom_shown)
        self.web_preview.zoom_changed.connect(self.zoom_shown)

        self._load_from_model()
        page = self._page()
        self.set_view_mode(page.view_mode if page is not None else False)
        self._set_preview_mode(page.preview_mode if page is not None else "pages")
        self._apply_preview_view(page)
        if page is not None and page.preview_mode == "web":
            # when it is first looked at, not now: a web preview starts
            # Chromium, and a project whose reports all open on Web would
            # otherwise start it for every report page as the file opens
            self._schedule_preview()

    # ------------------------------------------------------------- the mode

    def set_view_mode(self, view_mode: bool) -> None:
        """Locked mode is the rendered report and nothing else.

        The whole toolbar goes, not just the editor: every control on it —
        insert an embed, page setup, the unresolved-embed warning — is for
        *writing* the report, and a strip of writing tools above a finished
        document is exactly the chrome locking is meant to remove.

        That leaves no visible way back, which is deliberate rather than an
        oversight: locking and unlocking both live on the page tab's
        right-click menu, and so do Page Setup and the exports while locked,
        so the one surface that is always reachable carries all of it.
        """
        self._view_mode = bool(view_mode)
        self._editor_pane.setVisible(not self._view_mode)
        self._toolbar.setVisible(not self._view_mode)

    def view_mode(self) -> bool:
        return self._view_mode

    def dispose(self) -> None:
        """Mandatory on page removal: core events hold strong refs and would
        keep calling into this widget after its Qt side is deleted."""
        import shiboken6

        if self._disposed:
            return
        self._disposed = True
        for event, callback in self._event_subs:
            event.disconnect(callback)
        self._event_subs = []
        self._engine.node_succeeded.disconnect(self._on_node_ran)
        self._engine.node_failed.disconnect(self._on_node_ran)
        self._engine.run_started.disconnect(self._on_run_state)
        self._engine.run_finished.disconnect(self._on_run_state)
        self._timer.stop()
        # a layout still running finds the page gone and drops its result
        self._layout_job = None
        self._stop_animations()
        # Let go of here, on the window's thread. The page itself is left to
        # Python's collector, which runs on whichever thread comes to it: a
        # step's, more often than not, while one is looping.
        if shiboken6.isValid(self.preview):
            self.preview.set_report(None, None)

    # ------------------------------------------------------------- the body

    def _page(self):
        return self._graph.pages.get(self.page_id)

    def _load_from_model(self) -> None:
        page = self._page()
        if page is None:
            return
        self._loading = True
        self.editor.setPlainText(page.body)
        self.css_editor.setPlainText(page.custom_css)
        self._loading = False
        self.refresh_preview()

    def _on_text_changed(self) -> None:
        if self._loading:
            return
        page = self._page()
        text = self.editor.toPlainText()
        if page is None or text == page.body:
            return
        # merged, so a burst of typing is one undo step
        self._push_typed(SetPageBodyCommand(self._graph, self.page_id, text))

    def _on_css_changed(self) -> None:
        if self._loading:
            return
        page = self._page()
        text = self.css_editor.toPlainText()
        if page is None or text == page.custom_css:
            return
        self._push_typed(
            SetPageCustomCssCommand(self._graph, self.page_id, text,
                                    merge=not self._css_picking))

    def _css_own_step(self, edit) -> None:
        """Make the CSS edit `edit` does an undo step of its own — a colour
        picked from the dialog, which should not merge with typing."""
        self._css_picking = True
        try:
            edit()
        finally:
            self._css_picking = False

    def _push_typed(self, command) -> None:
        """Push an edit typed into this page's editor, then let `_edited`
        decide about the preview — which is what honours Live being off."""
        self._push_own(command)
        self._edited()

    def _push_own(self, command) -> None:
        """Push a change this page made itself. The model tells every
        listener about it, this page included; while `_own_edit` is set
        this page's own handlers leave the preview alone, since the caller
        knows whether one is wanted (typing: `_edited`; the Live toggle:
        none at all)."""
        self._own_edit = True
        try:
            self._undo_stack.push(command)
        finally:
            self._own_edit = False

    def _edited(self) -> None:
        """The Markdown or the CSS was typed into: re-render soon, or —
        with Live off — note that the preview is behind and wait."""
        if self._live_btn.isChecked():
            self._busy_bar.show()
            self._timer.start()
            return
        self._pending = True
        self._update_btn.setEnabled(True)

    def _submit(self) -> None:
        """Update preview / Ctrl+Enter: render what has been written."""
        self._timer.stop()
        self.request_preview()

    def _caught_up(self) -> None:
        """A render has started from the page as it is now, so nothing
        typed is waiting any more."""
        self._pending = False
        self._freshness_moved = False
        self._update_btn.setEnabled(False)

    def _live_toggled(self, live: bool) -> None:
        self._update_btn.setVisible(not live)
        page = self._page()
        if page is not None and page.preview_live != bool(live):
            self._push_own(SetPagePreviewViewCommand(
                self._graph, self.page_id, live=bool(live)))
        if live and self._pending:
            self._submit()      # back to live: show what was waiting

    def _learn_word(self, word: str) -> None:
        """Remember a word — a column name, a product, a surname. It goes
        in *your* dictionary beside your settings, not in the project: the
        same jargon follows you from one flow to the next."""
        from ..editor.spell_check import learn_word

        learn_word(word)

    def _insert_css_template(self) -> None:
        name = self._css_template.currentText()
        css = self._css_sources.get(name)
        if css is None:
            return
        cursor = self.css_editor.textCursor()
        prefix = "" if cursor.atBlockStart() else "\n\n"
        cursor.insertText(prefix + css.rstrip() + "\n")
        self.css_editor.setFocus()

    def _save_css_snippet(self) -> None:
        from PySide6.QtWidgets import QInputDialog, QMessageBox
        from .css_snippets import save_snippet
        css = self.css_editor.toPlainText()
        if not css.strip():
            QMessageBox.information(self, "Save CSS snippet",
                                    "Add some CSS before saving a snippet.")
            return
        name, accepted = QInputDialog.getText(
            self, "Save CSS snippet", "Snippet name:")
        if not accepted or not name.strip():
            return
        try:
            path = save_snippet(name, css)
        except OSError as exc:
            QMessageBox.warning(self, "Save CSS snippet", str(exc))
            return
        label = f"Saved: {path.stem}"
        self._css_sources[label] = css
        if self._css_template.findText(label) < 0:
            self._css_template.addItem(label)
        self._css_template.setCurrentText(label)

    def _on_body_changed(self, page) -> None:
        """An undo, a redo, or a load changed the body under us. Only touch
        the editor when the text really differs — setPlainText resets the
        cursor to the top, which mid-typing would be unusable."""
        if page.id != self.page_id or self._loading or self._own_edit:
            return
        if self.editor.toPlainText() != page.body:
            cursor = self.editor.textCursor().position()
            self._loading = True
            self.editor.setPlainText(page.body)
            self._loading = False
            moved = self.editor.textCursor()
            moved.setPosition(min(cursor, len(page.body)))
            self.editor.setTextCursor(moved)
        # an undo is an edit too: live, it shows; otherwise it waits
        if self._live_btn.isChecked():
            self._schedule_preview()
        else:
            self._edited()

    def _on_node_ran(self, *_args) -> None:
        """A run finished, so the embeds have new content to show."""
        self._schedule_preview()

    def _on_run_state(self, *_args) -> None:
        """A run started or ended: a page showing `flograph.status` (or any
        app fact) has something new to say, even if no node it embeds ran."""
        from flograph.core.app_facts import PREFIX
        page = self._page()
        moved = self._freshness_moved and not self._engine.running
        if page is not None and (moved or
                                 PREFIX in (page.body or "").casefold()):
            self._schedule_preview()

    def _on_dirty_changed(self, *_args) -> None:
        """Reset, or an edit nobody ran: no run will end to show it. During
        a run it waits for the end. One edit can be hundreds of these."""
        self._freshness_moved = True
        if not (self._preview_stale or self._timer.isActive()
                or self._engine.running):
            self._schedule_preview()

    def look_again(self) -> None:
        """What the page says beside a result is different: that it is old, or
        why there is none."""
        self._on_dirty_changed()

    def _on_param_changed(self, *_args) -> None:
        """Any node's param changed — it may be one this report embeds."""
        self._schedule_preview()

    def _on_page_changed(self, page) -> None:
        """This page's own settings changed — page setup, most of all."""
        if page.id == self.page_id and self._own_edit:
            return      # typed CSS, or the Live toggle: the caller has it
        if page.id == self.page_id:
            if self._live_btn.isChecked() != page.preview_live:
                self._live_btn.setChecked(page.preview_live)   # an undo
            if self.css_editor.toPlainText() != page.custom_css:
                self._loading = True
                self.css_editor.setPlainText(page.custom_css)
                self._loading = False
            self._set_preview_mode(page.preview_mode)
            self._schedule_preview()

    def _pictures_ready(self) -> None:
        import shiboken6
        if shiboken6.isValid(self):
            self._schedule_preview()

    def set_schedule_shown(self, shown: bool) -> None:
        """Schedules are off unless somebody turned them on."""
        self._schedule_btn.setVisible(shown)

    def _schedule_preview(self) -> None:
        """Re-render soon — or, on a page nobody is looking at, once it is
        looked at. Every param typed into Properties lands here, for every
        report page in the project, and rendering one that is out of sight
        was all cost and nothing to see."""
        if self.isVisible():
            self._busy_bar.show()
            self._timer.start()
        else:
            self._preview_stale = True

    # ---------------------------------------------------------- the preview

    @perf.timed('report page')
    def refresh_preview(self) -> None:
        """Render the preview now, on this thread, and show it before
        returning — for the callers that need it there at once: Page
        Setup's live paper, switching the preview mode, tests. Whatever a
        background layout was doing is overtaken by it (see
        request_preview)."""
        import shiboken6

        page = self._page()
        if page is None or not shiboken6.isValid(self.preview):
            return
        self._wanted += 1
        generation = self._wanted
        self._caught_up()
        staged = self._stage(page)
        if staged is None:
            return
        setup, mode, staged = staged
        rendered = finish_body(staged)
        self._show(generation, page, setup, mode, rendered)

    def request_preview(self) -> None:
        """Render the preview in the background and show it when it is
        done. What typing, a run finishing and a param changing all come
        to: the editor stays live while a page with a big table is laid
        out, and the thin bar over the preview says it is catching up.

        One layout at a time. Asking again while one runs just marks the
        preview wanted again; when the running one lands it is dropped as
        out of date and the newest text is laid out instead."""
        self._wanted += 1
        self._caught_up()
        self._busy_bar.show()
        if self._layout_job is None:
            self._start_layout()

    def preview_busy(self) -> bool:
        """Whether the preview is behind the page: a render waiting on a
        pause in typing, or one under way."""
        return self._timer.isActive() or self._shown < self._wanted

    def _stage(self, page):
        """Resolve the embeds — the part of a render that stays on this
        thread. None when the page went away while it ran."""
        import shiboken6

        setup = self._setup_override or page.setup
        mode = self.preview_mode()
        # No page_break_rule any more: the preview is paginated, so a forced
        # break shows as the page actually ending — which is better feedback
        # than a rule standing in for one, and it is what will print.
        # page_links: this is the one render a click can follow a `page:`
        # link from; paper and HTML get the plain words
        # Charts not drawn yet come back as placeholders and are drawn in the
        # background; the preview renders again when they are in, rather
        # than the window waiting on Chromium with its input shut off (AE4).
        from .plotly_snapshot import deferred
        started = time.perf_counter()
        with deferred(self._pictures_ready):
            staged = stage_report(page.body, self._graph, self._engine.cache,
                                  setup=setup, page_links=True,
                                  live=mode == "web", in_app=True)
        # `stage_report` **re-enters the event loop** — a web-view embed is
        # printed to PDF, and that waits. So the window can close while this
        # method is part-way through, and the preview we checked above can be
        # gone by now. Check it again rather than painting into a dead widget.
        if not shiboken6.isValid(self) or not shiboken6.isValid(self.preview):
            return None
        self._note_stage_cost(time.perf_counter() - started)
        return setup, mode, staged

    def _note_stage_cost(self, seconds: float) -> None:
        """Wait for a longer pause in typing on a page whose embeds are slow
        to resolve. That part cannot leave this thread, so on a heavy page
        each render is a moment the editor does not answer; three times its
        cost keeps one from landing between two words."""
        delay = max(PREVIEW_DELAY_MS, int(seconds * 3000))
        self._timer.setInterval(min(delay, MAX_PREVIEW_DELAY_MS))

    def _start_layout(self) -> None:
        from .layout_job import LayoutJob

        page = self._page()
        if page is None:
            self._layout_job = None
            self._busy_bar.hide()
            return
        generation = self._wanted
        # Held while staging, which can re-enter the event loop: a request
        # arriving meanwhile must mark the preview wanted, not start a
        # second layout inside this one.
        self._layout_job = _STAGING
        staged = self._stage(page)
        if staged is None:
            return
        self._layout_job = None
        setup, mode, staged = staged
        title, css, web = page.title, page.custom_css, page.web.copy()

        def work(staged):
            return _lay_out(staged, setup, mode, title, css, web)

        self._layout_job = LayoutJob(generation, staged, work,
                                     self._layout_done, lays_out=True)
        self._layout_job.start()

    def _layout_done(self, job) -> None:
        import shiboken6

        # Taken out of the job, so the job does not keep the document
        # alive; and the job's thread told to last as long as the document
        # does, shown or dropped (see layout_job).
        result, job.result = job.result, None
        if result is None:
            job.release()
        else:
            job.keep_for(result[0].document)
        if not shiboken6.isValid(self) or job is not self._layout_job:
            return
        self._layout_job = None
        if job.error is not None:
            # The background half failed; do it again here, where the error
            # reaches the console the way a render's always has.
            self.refresh_preview()
            return
        page = self._page()
        if page is None:
            self._busy_bar.hide()
        elif job.generation == self._wanted:
            rendered, pages, html = result
            setup, mode = self._setup_override or page.setup, self.preview_mode()
            self._show(job.generation, page, setup, mode, rendered,
                       pages=pages, html=html)
        elif self.preview_busy():
            # typed on while it ran: lay out what is there now
            self._start_layout()

    def _show(self, generation: int, page, setup, mode: str, rendered,
              pages=None, html=None) -> None:
        """Put a finished render on screen, unless something newer already
        is."""
        if generation < self._shown:
            return
        self._shown = generation
        if not self.preview_busy():
            self._busy_bar.hide()
        self.problems = rendered.problems
        self.out_of_date = rendered.out_of_date
        self.advice = [*rendered.unreadable, *rendered.advice]
        if mode == "web":
            from .html import report_html
            self._stop_animations()
            if html is None:
                html = report_html(rendered, page.title, setup=setup,
                                   custom_css=page.custom_css,
                                   plotly_src=PREVIEW_PLOTLY, web=page.web)
            self.web_preview.set_html(html)
            self.run_lint()
            return
        # the reader may have scrolled while the layout ran — keep that
        position = self.preview.verticalScrollBar().value()
        # Before the old document goes: a running QMovie writing frames into
        # a deleted document is a crash, not a stale picture.
        self._stop_animations()
        self.preview.set_report(rendered.document, setup, page.title,
                                pages=pages)
        self.problems = [*self.problems, *settle.cut_off(rendered.document)]
        self._start_animations(rendered)
        # a re-render on every keystroke that jumped to the top would make
        # the preview useless while writing past the first screenful
        self.preview.verticalScrollBar().setValue(position)
        self.run_lint()

    def preview_mode(self) -> str:
        return self._preview_mode.currentData() or "pages"

    def _set_preview_mode(self, mode: str) -> None:
        mode = "web" if mode == "web" else "pages"
        index = self._preview_mode.findData(mode)
        if index >= 0:
            self._preview_mode.blockSignals(True)
            self._preview_mode.setCurrentIndex(index)
            self._preview_mode.blockSignals(False)
        self._preview_stack.setCurrentIndex(1 if mode == "web" else 0)
        self._flow_btn.setVisible(mode == "pages")
        self._setup_btn.setVisible(mode == "pages")
        self._web_btn.setVisible(mode == "web")
        self._editor_tabs.tabBar().setVisible(mode == "web")
        self._editor_tabs.tabBar().setTabVisible(1, mode == "web")
        if mode == "pages" and self._editor_tabs.currentIndex() == 1:
            self._editor_tabs.setCurrentIndex(0)
        self.zoom_shown.emit()

    def _apply_preview_view(self, page) -> None:
        """Show the paper the way this page was last set up to be read.

        Nothing is saved back for it. Both handlers below only push a
        command when the value they are given *differs* from the page's,
        and here it is the page's — which is a better guard than muting
        the signals would be, because it holds for every route to them and
        not just this one. Applying a saved value has to be silent: a
        command pushed here would be an undo step for something nobody
        did, writing the page's own setting back over itself.
        """
        if page is None:
            return
        self._flow_btn.setChecked(page.preview_flow)
        self.preview.set_flow(page.preview_flow)
        self._live_btn.setChecked(page.preview_live)
        self._update_btn.setVisible(not page.preview_live)
        self.preview.set_zoom(page.preview_zoom)

    def _flow_toggled(self, flow: bool) -> None:
        self.preview.set_flow(flow)
        page = self._page()
        if page is not None and page.preview_flow != bool(flow):
            self._undo_stack.push(SetPagePreviewViewCommand(
                self._graph, self.page_id, flow=bool(flow)))

    def _zoom_changed(self) -> None:
        """The reader zoomed with Ctrl+wheel. Saved with the page, and
        merged with the notches either side of it — see the command."""
        page = self._page()
        zoom = self.preview.user_zoom()
        if page is not None and page.preview_zoom != zoom:
            self._undo_stack.push(SetPagePreviewViewCommand(
                self._graph, self.page_id, zoom=zoom))

    def shown_zoom(self) -> float:
        """The zoom of the preview on show, 1.0 = 100%."""
        if self.preview_mode() == "web":
            return self.web_preview.zoom()
        return self.preview.zoom()

    def zoom_tip(self) -> str:
        if self.preview_mode() == "web":
            return "Web preview zoom — Ctrl+wheel to change, click to reset to 100%"
        if self.preview.user_zoom() is None:
            return "Page zoom, fitted to the width — Ctrl+wheel to change"
        return "Page zoom — Ctrl+wheel to change, click to fit the width"

    def reset_zoom(self) -> None:
        """Web goes back to 100%; paper back to fitting the width, its own
        default — saved like any other change to the page's zoom."""
        if self.preview_mode() == "web":
            self.web_preview.reset_zoom()
            return
        self.preview.set_zoom(None)
        self._zoom_changed()
        self.zoom_shown.emit()

    def _preview_mode_changed(self, _index: int) -> None:
        page = self._page()
        if page is None:
            return
        mode = self.preview_mode()
        if page.preview_mode != mode:
            self._undo_stack.push(
                SetPagePreviewModeCommand(self._graph, self.page_id, mode))
        self._set_preview_mode(mode)
        self.refresh_preview()

    def _follow_link(self, href: str) -> None:
        """A link clicked in the preview: `page:` to another page of this
        project, an Action Button to whatever it does, web and mail links to
        the browser, anything else nowhere."""
        from flograph.core.page_nav import is_page_link
        from flograph.core.report import button_target
        if is_page_link(href):
            self.page_link_clicked.emit(href)
            return
        node_id = button_target(href)
        if node_id:
            self.button_clicked.emit(node_id)
            return
        from ..web_links import open_web_link
        open_web_link(href)

    def preview_setup(self, setup) -> None:
        """Show the report on `setup`'s paper without committing it.

        This is what makes Page Setup live: the dialog hands its
        work-in-progress here on every change, so the paper resizes and the
        header appears while the spin box is still being dragged. None puts
        the page's own setup back — which is all Cancel has to do.
        """
        self._setup_override = setup
        self.refresh_preview()

    def _stop_animations(self) -> None:
        if self._animator is not None:
            self._animator.dispose()
            self._animator = None

    def _start_animations(self, rendered) -> None:
        """Play any animated images the render found. Paper can't animate,
        so this only ever runs for the on-screen preview."""
        if not rendered.animations:
            return
        from .animate import ReportAnimator
        self._animator = ReportAnimator(
            rendered.document, rendered.animations, rendered.image_widths,
            on_frame=self.preview.viewport().update, parent=self)
        self._animator.set_playing(self.isVisible())

    def showEvent(self, event) -> None:
        """Switching to this tab resumes its animations, and away pauses
        them — a report nobody is looking at should cost nothing. Anything
        that changed while it was away is rendered now."""
        super().showEvent(event)
        if self._preview_stale:
            self._preview_stale = False
            self._busy_bar.show()
            self._timer.start()
        if self._animator is not None:
            self._animator.set_playing(True)

    def changeEvent(self, event) -> None:
        """The app went light or dark: the editors' colours follow."""
        super().changeEvent(event)
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.PaletteChange and hasattr(self, "_css_colours"):
            self._speller.set_dark(_is_dark(self.editor))
            self._css_colours.set_dark(_is_dark(self.css_editor))

    def contextMenuEvent(self, event) -> None:
        """A right-click that reached the page itself, past the editors and
        the preview, which have menus of their own. Passed on it reaches
        the dock host, whose menu is the list of docks — which is what
        locking this page from its tab's menu opened over it on Wayland,
        the menu's leftover right-click arriving here (ui/menu_guard). The
        dashboard page stops it the same way."""
        event.accept()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if self._animator is not None:
            self._animator.set_playing(False)

    # ------------------------------------------------------------- problems

    def run_lint(self) -> None:
        """Lint both editors, mark what is found, and show it with the
        render's own problems in the bar under the editor."""
        import shiboken6
        if not shiboken6.isValid(self):
            return
        from flograph.core.report_lint import lint_css, lint_report
        from ..editor.diagnostics import underline_selections
        from .completion import page_vocabulary
        vocabulary = page_vocabulary(self._graph, self._engine.cache)
        labels = {name.label: (tuple(name.ports) or None)
                  for name in vocabulary.names}
        markdown = lint_report(self.editor.toPlainText(), labels,
                               vocabulary.pages)
        web = self.preview_mode() == "web"
        # the CSS is the web page's; on Pages it does nothing to lint for
        css = lint_css(self.css_editor.toPlainText()) if web else []
        self._lint = {"markdown": markdown, "css": css}
        self._underlined = underline_selections(
            self.editor.document(), markdown)
        self._show_marks()
        self.css_editor.setExtraSelections(
            underline_selections(self.css_editor.document(), css))
        self._problems_bar.set_problems(self._all_problems())

    def mark_place(self, place: QTextCursor) -> None:
        """Bring what `place` selects into view and mark it. It isn't selected
        in the editor, where the next key would replace it, and the keyboard
        stays where it is."""
        self._editor_tabs.setCurrentWidget(self.editor)
        start = QTextCursor(place)
        start.setPosition(place.selectionStart())
        self.editor.setTextCursor(start)
        self.editor.centerCursor()
        self._marked = place
        self._show_marks()

    def _show_marks(self) -> None:
        marks = list(self._underlined)
        if self._marked is not None:
            from ..editor.code_editor import CURRENT_MATCH_BG
            mark = QTextEdit.ExtraSelection()
            mark.format.setBackground(CURRENT_MATCH_BG)
            mark.cursor = self._marked
            marks.append(mark)
        self.editor.setExtraSelections(marks)

    def _forget_place(self) -> None:
        if self._marked is not None:
            self._marked = None
            self._show_marks()

    def _all_problems(self) -> list:
        from .problems_bar import Problem
        found = [Problem(source, d.message, d.line, d.severity)
                 for source in ("markdown", "css")
                 for d in self._lint[source]]
        linted = " ".join(d.message for d in self._lint["markdown"])
        lines = self.editor.toPlainText().split("\n")
        said = [(m, "warning") for m in self.out_of_date] + [
            (m, "error") for m in self.problems] + [
            (m, "advice") for m in self.advice]
        for message, severity in dict.fromkeys(said):
            ref = _quoted(message)
            # the lint already marked this embed, at its line
            if ref and f"“{ref}”" in linted:
                continue
            line = next((i + 1 for i, text in enumerate(lines)
                         if ref and f"![[{ref}" in text.replace("![[ ", "![[")),
                        None)
            found.append(Problem("preview", message, line, severity))
        return found

    def _jump_to(self, source: str, line: int) -> None:
        """A problem was clicked: its editor, at its line."""
        from PySide6.QtGui import QTextCursor
        editor = self.css_editor if source == "css" else self.editor
        self._editor_tabs.setCurrentIndex(1 if source == "css" else 0)
        block = editor.document().findBlockByNumber(max(0, line - 1))
        if not block.isValid():
            return
        cursor = QTextCursor(block)
        editor.setTextCursor(cursor)
        editor.centerCursor()
        editor.setFocus()

    def problem_list(self) -> list:
        """Every problem the bar shows — for tests."""
        return self._problems_bar.problems()

    # ----------------------------------------------------------- insert menu

    def embeddable_nodes(self) -> list:
        """Nodes worth offering here — shared with the Report card's own
        insert menu, so the two offer the same things."""
        from .render import embeddable_nodes
        return embeddable_nodes(self._graph, self._engine.cache)

    def duplicate_labels(self) -> set:
        from .render import duplicate_labels
        return duplicate_labels(self._graph)

    def web_menu(self) -> QMenu:
        """Web Layout ▾ — every web setting, each applied as it is picked
        (one undo step each)."""
        from flograph.core.web_layout import FULL_WIDTH, WIDTHS
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        page = self._page()
        if page is None:
            return menu
        web = page.web

        def submenu(parent, title):
            # made with its parent, not addMenu(title): the menu is shown
            # after this returns, and PySide lets the Python side own one
            # addMenu makes — deleted with this frame, an empty submenu
            child = QMenu(title, parent)
            parent.addMenu(child)
            return child

        def choose(submenu, options, current, name):
            for label, value in options:
                action = submenu.addAction(label)
                action.setCheckable(True)
                action.setChecked(value == current)
                action.triggered.connect(
                    lambda _=False, v=value: self._set_web(**{name: v}))

        def toggle(parent, label, on, name, tip, enabled=True):
            action = parent.addAction(label)
            action.setCheckable(True)
            action.setChecked(on)
            action.setEnabled(enabled)
            action.setToolTip(tip)
            action.triggered.connect(
                lambda checked, n=name: self._set_web(**{n: bool(checked)}))
            return action

        names = menu.addAction("Title, heading and icon…")
        names.setToolTip(
            "What the browser's tab calls the page, the name in the top "
            "bar, and the tab's icon — front matter at the top of the page "
            "overrides these")
        names.triggered.connect(self.edit_web_names)
        menu.addSeparator()

        side = submenu(menu, "Sidebar of headings")
        side.setToolTipsVisible(True)
        choose(side, [("Off", "off"), ("Shown", "open"),
                      ("Hidden behind a button", "closed")],
               web.sidebar, "sidebar")
        side.addSeparator()
        depth = submenu(side, "Heading levels listed")
        hashes = "######"
        choose(depth, [("Auto (every level)", 0)] +
               [(f"{n} (down to {hashes[:n]})", n) for n in range(1, 7)],
               web.depth, "depth")
        toggle(side, "Only what is under the top bar's section", web.split,
               "split",
               "With a top bar: the bar lists the top-level sections and the "
               "sidebar the one being read — its heading and the headings "
               "inside it",
               enabled=web.topbar)
        toggle(menu, "Top bar of the top-level sections", web.topbar,
               "topbar",
               "The page's title and its top-level sections across the top")
        toggle(menu, "Drop-down of each section's headings", web.menus,
               "menus",
               "Each section in the top bar opens a menu of the headings "
               "inside it — on hover, or its arrow",
               enabled=web.topbar)
        pages = submenu(menu, "Pages")
        pages.setEnabled(web.has_nav())
        pages.setToolTipsVisible(True)
        choose(pages, [("Off (one long page)", "off"),
                       ("One per top-level section", "sections"),
                       ("One per heading", "headings")],
               web.paged, "paged")
        pages.addSeparator()
        toggle(pages, "Previous / Next at the foot of each page", web.pager,
               "pager",
               "Each page ends on links to the page before and after it",
               enabled=web.paged != "off")
        pages.menuAction().setToolTip(
            "Show one page at a time, like a website, gone between from "
            "the sidebar or the top bar — needs one of them")
        width = submenu(menu, "Text width")
        names = {0: "The theme's width", FULL_WIDTH: "The whole window",
                 1400: "Wide (1400 px)", 1100: "Medium (1100 px)",
                 820: "Reading column (820 px)"}
        options = [(names[w], w) for w in WIDTHS]
        if web.width not in WIDTHS:
            options.append((f"{web.width} px", web.width))
        choose(width, options, web.width, "width")
        menu.addSeparator()
        share = menu.addAction("Keep the view in the page address")
        share.setCheckable(True)
        share.setChecked(web.share_state)
        share.setToolTip(
            "The open tab, page and sections, and the heading being read, "
            "go in the address, so a copied link opens the page as it was")
        share.triggered.connect(
            lambda on: self._set_web(share_state=bool(on)))
        menu.addSeparator()
        menu.addAction("Page Setup (printing and PDF)…").triggered.connect(
            lambda: self.page_setup_requested.emit(self.page_id))
        return menu

    def edit_web_names(self) -> None:
        """Title, heading and icon…: the three names a web page goes by,
        in one undo step."""
        from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout,
                                       QLineEdit)
        page = self._page()
        if page is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Title, heading and icon")
        form = QFormLayout(dialog)
        title = QLineEdit(page.web.title)
        title.setPlaceholderText(page.title)
        heading = QLineEdit(page.web.heading)
        heading.setPlaceholderText("the title")
        icon = QLineEdit(page.web.icon)
        icon.setPlaceholderText("an emoji or a letter or two — 📊, Q3")
        form.addRow("Browser tab title:", title)
        form.addRow("Top bar heading:", heading)
        form.addRow("Tab icon:", icon)
        note = QLabel(
            "Empty keeps the default. Front matter at the top of the page "
            "(<code>title:</code>, <code>heading:</code>, <code>icon:</code> "
            "between two <code>---</code> lines) overrides these.")
        note.setWordWrap(True)
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        self._names_dialog = dialog      # for tests
        if dialog.exec() == QDialog.Accepted:
            self._set_web(title=title.text().strip(),
                          heading=heading.text().strip(),
                          icon=icon.text().strip())

    def _show_web_menu(self) -> None:
        self.web_menu().exec(self._web_btn.mapToGlobal(
            self._web_btn.rect().bottomLeft()))

    def _set_web(self, **changes) -> None:
        page = self._page()
        if page is None:
            return
        web = page.web.copy()
        for name, value in changes.items():
            setattr(web, name, value)
        if web != page.web:
            self._undo_stack.push(
                SetPageWebCommand(self._graph, self.page_id, web))

    def _show_insert_menu(self) -> None:
        menu = QMenu(self)
        nodes = self.embeddable_nodes()
        if not nodes:
            menu.addAction("Run the flow first — nothing has output yet"
                           ).setEnabled(False)
        ambiguous = self.duplicate_labels()
        actions = {}
        for node in nodes:
            duplicated = node.label.casefold() in ambiguous
            entry = menu.addAction(
                f"{node.label}  — duplicate name, rename one first"
                if duplicated else node.label)
            entry.setEnabled(not duplicated)
            if not duplicated:
                actions[entry] = node.label
        chosen = menu.exec(self._insert_btn.mapToGlobal(
            self._insert_btn.rect().bottomLeft()))
        if chosen in actions:
            self.insert_embed(actions[chosen])

    def insert_embed(self, label: str) -> None:
        """Drop an embed at the cursor, on its own line — an embed sharing a
        line with a paragraph would render inline, which is almost never
        what someone picking a chart from a menu means."""
        from .render import embed_line
        cursor = self.editor.textCursor()
        cursor.insertText(embed_line(label, cursor.atBlockStart()))
        self.editor.setTextCursor(cursor)
        self.editor.setFocus()

    # ------------------------------------------------------------- exporting

    def rendered(self, for_print: bool = False, live: bool = False):
        """The document as it would print, freshly rendered.

        `for_print` rasterises the charts to PRINT_DPI — same layout, same
        text, same page breaks, just enough pixels that a chart doesn't read
        as fuzzy on paper. It also drops the preview's page-break rules: on
        paper the break is the break, and a line drawn at the bottom of the
        previous page would be a leftover from a preview trick.

        `live` keeps the figures and frames behind the charts and tables,
        for Save HTML to make them live again (ui/report/live.py).
        """
        page = self._page()
        # whoever reads that has no Model tab to look at
        state = replace(state_for(self._graph), model_tab=False)
        with given(self._graph, state):
            return render_report(page.body if page else "", self._graph,
                                 self._engine.cache,
                                 image_scale=2.0 if for_print else 1.0,
                                 setup=page.setup if page else None,
                                 page_break_rule=not for_print, live=live)

    def show_help(self) -> None:
        """The report reference. Kept on the page rather than the window so
        it opens beside the report it is about, and reused rather than
        re-created so clicking "?" twice raises the one that is open."""
        from .help import ReportHelpDialog
        if getattr(self, "_help_dialog", None) is None:
            self._help_dialog = ReportHelpDialog(self)
        self._help_dialog.show()
        self._help_dialog.raise_()
        self._help_dialog.activateWindow()

    def page_setup(self):
        """The page's geometry — what the window hands to export_pdf."""
        page = self._page()
        from flograph.core.page_setup import PageSetup
        return page.setup if page is not None else PageSetup()


def _lay_out(staged, setup, mode: str, title: str, css: str, web=None):
    """The background half of a preview render: finish the document, then
    paginate it for the paper or write it out for the browser. Runs on the
    layout pool's thread (see layout_job), and hands the document back to
    the UI thread before it returns."""
    from .layout_job import adopt
    from .preview import paginate_in_background

    rendered = finish_body(staged)
    pages = html = None
    try:
        if mode == "web":
            from .html import report_html
            html = report_html(rendered, title, setup=setup, custom_css=css,
                               plotly_src=PREVIEW_PLOTLY, web=web)
        else:
            pages = paginate_in_background(rendered.document, setup)
    finally:
        adopt(rendered.document)
    return rendered, pages, html
