from __future__ import annotations

import copy
import json
import re
import sys
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Optional

from PySide6.QtCore import (
    QEventLoop, QPoint, QPointF, QRectF, QSettings, Qt, QThreadPool, QTimer, QUrl,
)
from PySide6.QtGui import (
    QAction, QActionGroup, QColor, QCursor, QDesktopServices, QKeySequence,
    QUndoStack,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import (
    QApplication, QColorDialog, QDockWidget, QFileDialog, QGraphicsItem,
    QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu,
    QMessageBox, QProgressBar, QProgressDialog,
    QSizePolicy, QStackedWidget, QTabWidget,
    QToolBar, QToolButton, QVBoxLayout, QWidget,
)

from flograph import allowed, copied, opening, places, sources
from flograph.core.app_facts import clock
from flograph.core import perf
from flograph.core import (
    Graph, GraphError, NodeInstance, NodeRegistry, NodeStatus, Page,
    PortDirection, PortSpec, PortType, Tile, can_connect, parse_spec,
)
from flograph.core.bypass import can_bypass
from flograph.core.drop_output import can_drop_output, settled_on_open
from flograph.core.losses import in_words
from flograph.core.ports import is_flow
from flograph.core.reportlinks import (
    card_text, embedded_nodes, nodes_by_label,
)
from flograph.core import dotenv
from flograph.core import serialization
from flograph.core.corrections import number as version_number
from flograph.core import boxes
from flograph.core import user_nodes
from flograph.engine import date_order
from flograph.engine import (
    CacheLoadSignals, CacheSaveRunnable, CacheSaveSignals, ExecutionEngine,
    cache_persistence, is_exclusive, meanwhile,
)
from flograph.core.container import (
    FileInUse, LeftAlone, ProjectFile, Stamp, flow_in, flow_to_open,
    is_project_name, is_workflow_name, stamp,
)
from flograph.engine.cache_persistence import save_failure_text
from flograph.paths import user_nodes_dir

from .commands import (
    AddNodeCommand, AddPageCommand, AddTileCommand, ConnectCommand,
    DuplicatePageCommand, RemovePageCommand, RenamePageCommand,
    ReorderPagesCommand, SetPageColorCommand,
    SetActiveCommand, SetExclusiveCommand, SetFrameCanvasCommand,
    SetFrameCollapsedCommand, SetFrameFlagCommand, SetFrameSourceCommand,
    SetItemCanvasCommand,
    SetBypassCommand, SetDropOutputCommand, SetManualCommand,
    SetFrozenCommand, SetLabelCommand, SetLockedCommand, SetParamCommand,
)
from .canvas import ConnectionItem, NodeGraphScene, NodeGraphView
from .canvas.file_drop import resolve_dropped_path
from .canvas import grid
from .canvas import view as canvas_view
from .canvas import base_view
from .canvas.stacking import add_layer_menu
from .canvas.node_item import DEFAULT_LOD_THRESHOLD, IMAGE_TYPE, card_kind
from .canvas.palette import LibraryPanel, NodePalettePopup
from .favorites import Favorites
from .dashboard import (
    DashboardPage, PageBarHost, PageTabBar, default_tile_port,
    default_tile_size,
    is_tile_able, page_export,
)
from . import dock_edges
from .dock_host import DockHost
from .shortcuts import ShortcutRegistry
from .console.log_dock import LogConsole
from .editor.editor_dock import EditorPanel
from .editor.save_user_node_dialog import SaveUserNodeDialog
from .inspector.inspector_dock import InspectorPanel
from .navigator import NavigatorPanel
from .flo import FloPanel
from .selection import SelectionPanel
from .properties import flow_panel
from .properties.params_panel import ParamsPanel
from .properties.shape_panel import ShapePropertiesPanel
from .recent_files import RecentFiles
from .resource_monitor import ResourceMonitorWidget, format_seconds
from flograph.engine.runstats import HISTORY_LIMIT

# How often the run status line re-reads the clock. The interesting cases —
# a slow node, a stuck one — send no events at all, so the line has to be
# driven by something other than the run itself.
RUN_TICK_MS = 500
# Silence longer than this earns a mention. A node reporting progress or
# writing to the log is never called quiet, however slow it is.
QUIET_NODE_AFTER_S = 10.0
# How long a message that was given a time stays on the status line while a run
# has its own line to show there.
MESSAGE_STANDS_S = 4.0
# On the status line while Run waits for a slow drive to say whether the
# source files have changed.
CHECKING_SOURCES = "Checking source files…"

from .stats_window import StatsWindow
from .stopped import StoppedSteps
from .busy import busy
from .settings_dialog import SettingsDialog
from .docs import DocsWindow
from . import theme
from . import toolbar as toolbar_style
from . import update_check
from . import win_frame
from . import window_frame
from . import (
    app_refresh, ask_first, files_read, in_time, schedule_watch, table_save)
from .app_bar import ViewSwitch
from .app_view import AppView
from .found_files import FoundFiles
from .keeping import Keeping, PageStack
from .page_notice import PageNotice
from .schedule_watch import ScheduleWatch
from .what_changed import CHECKING, WhatChanged

MAX_RECENT = 8
PASTE_OFFSET = 30.0
_CLIPBOARD_KEY = copied.KEY


class MainWindow(QMainWindow):
    def __init__(self, registry: NodeRegistry) -> None:
        super().__init__()
        from .proxy_cache import size_pixmap_cache
        size_pixmap_cache()
        self.registry = registry
        self.graph = Graph()
        # The canvas you get on launch is a project like any other, so it
        # reads the per-user secrets file exactly as File > New does. Without
        # this, every `${env:NAME}` in the flow you start on an empty canvas
        # fails with "no secret named ..." — the file is right there, nothing
        # had loaded it — and `${` completes to nothing.
        dotenv.bind(self.graph, dotenv.default_path())
        self.graph.set_date_order(date_order.for_this_pc())
        self.undo_stack = QUndoStack(self)
        # what the pages push on, so that a reader's choices can be told from
        # changes to the flow
        self.page_stack = PageStack(self, self.undo_stack)
        self.scene = NodeGraphScene(self.graph, self.undo_stack,
                                    registry=registry, parent=self)
        self.scene.confirm_collapsed_delete = self._confirm_collapsed_delete
        self.scene.confirm_box_delete = self._confirm_box_delete
        self.view = NodeGraphView(self.scene)
        # Find Node searches every canvas and page; a hit on another tab has
        # to change tabs to be seen, which only the window can do
        self.view.search_bar.go_requested.disconnect(self.view.go_to_hit)
        self.view.search_bar.go_requested.connect(self._go_to_hit)
        self.view.search_bar.page_memory = (
            lambda: self._current_page_id, self._back_to_page)
        self.view.search_bar.results = lambda: self.engine.cache
        self.view.search_bar.on_canvas = self._edit_from_find
        self._canvas_stack = QStackedWidget()
        self._canvas_stack.addWidget(self.view)
        # built the first time it is asked for — see show_start_screen
        self._start_screen = None
        self.page_bar = PageTabBar()
        # the bar, and under it the second row when Settings asks for one
        # (#12). The window goes on talking to page_bar throughout; only
        # the widget that goes in the layout is the host.
        self.page_bar_host = PageBarHost(self.page_bar)
        # docks/toolbars need a real QMainWindow, but the page bar has to
        # live outside that dock system entirely (see _apply_page_bar_position)
        # -- so the docks+canvas live in this nested QMainWindow, and it plus
        # the page bar are arranged in the outer window's central widget.
        self._dock_host = DockHost(self, on_reveal=self._reveal_dock)
        self._dock_host.setDockOptions(
            QMainWindow.AnimatedDocks | QMainWindow.AllowTabbedDocks)
        # a tabbed group of panels shows its tabs along the top, where they
        # read as the group's header, rather than Qt's default underneath
        self._dock_host.setTabPosition(Qt.AllDockWidgetAreas,
                                       QTabWidget.North)
        self._dock_host.setCentralWidget(self._canvas_stack)
        self._dashboard_pages: dict[str, DashboardPage] = {}
        self._restoring_pages = False
        # which page the docks were last arranged for; None is the model
        # canvas. Tracked so a page switch can tell "leaving the model page"
        # from "already on a dashboard page", which look identical by dock
        # visibility alone once every panel is collapsed.
        self._current_page_id = None
        # Whether that page is the canvas: the model tab, or another canvas
        # tab (G12) — the same canvas, whole or fenced to one frame. Kept
        # rather than looked up, because a canvas tab closed while showing is
        # already gone from the graph when the switch away from it arrives.
        self._on_canvas_tab = True
        # Each canvas tab's own zoom and place (see view_state), by page id,
        # None for the model tab: they share one view, so each is put back
        # as it is switched to.
        self._canvas_view_states: dict = {}
        # the canvas tab whose zoom and place the view holds right now
        self._view_shows_tab = None
        self.engine = ExecutionEngine(self.graph, parent=self)
        # Each failed node's error, for the fix it may carry (_fixes_for).
        # Heard before the panels hear of it, which ask for that at once.
        self._errors: dict = {}
        self.engine.node_failed.connect(self._errors.__setitem__)
        # and what each step was run on, since that offer is for no other
        self._ran_on: dict = {}
        self.engine.node_started.connect(
            lambda node_id, *_: self._ran_on.__setitem__(
                node_id, self._runs_on(node_id)))
        # what `![[flograph.status]]` and the other app facts read
        from flograph.core import app_facts
        app_facts.set_provider(self.graph, self._app_state)
        # Save Report nodes render their page through the window: they ask
        # from a worker and this answers on the GUI thread.
        from .report.node_export import ReportNodeExporter
        self._report_exporter = ReportNodeExporter(self.engine, self)
        # A frame's run flags apply to whatever it holds *now*, and only the
        # canvas can answer that — so the engine asks, once per run, rather
        # than being told whenever something is dragged. Through a lambda
        # because opening a project can replace the scene underneath us.
        self.engine.frame_membership = lambda: self.scene.flagged_frame_members()
        # the scene predates the engine, so it gets the cache handed to it
        self.scene.output_cache = self.engine.cache
        self.scene.why_stopped = self._why_stopped
        # Late-arriving cache data. Opening registers spilled entries, so
        # every data-bearing card builds from its placeholder until the
        # value it shows comes back off disk — and until now nothing told a
        # card when that had happened. One event, one batched refresh.
        self._resident_batch: set[str] = set()
        self._resident_timer = QTimer(self)
        self._resident_timer.setSingleShot(True)
        self._resident_timer.setInterval(120)
        self._resident_timer.timeout.connect(self._flush_resident_batch)
        self.engine.cache.became_resident.connect(self._on_cache_became_resident)
        # A warm that never lands (an unreadable blob that also never fails
        # cleanly) must not leave the restore busy-bar spinning forever.
        self._warm_watch_timer = QTimer(self)
        self._warm_watch_timer.setSingleShot(True)
        self._warm_watch_timer.timeout.connect(
            lambda: self._finish_warm_watch(completed=True))
        self.engine.cache_load_failed.connect(self._on_cache_load_failed)
        self.settings = QSettings("flograph", "flograph")
        self.recent_files = RecentFiles(self)
        # Light / dark / system chrome. app.py already themed the app from
        # this value at startup; we keep it so Settings can show and change
        # it, and re-apply on an OS scheme change while it is "system".
        # Dark by default — the canvas is dark and the chrome matching it is
        # flograph's own look; "system" is opt-in.
        self.theme_pref = theme.stored_pref(self.settings)
        if self.theme_pref not in theme.theme_prefs():
            self.theme_pref = "dark"
        app = QApplication.instance()
        if app is not None:
            app.styleHints().colorSchemeChanged.connect(
                self._on_system_color_scheme_changed)
        _themed = self._on_app_theme_changed
        theme.on_change(_themed)
        self.destroyed.connect(lambda *_: theme.off_change(_themed))
        # Our own title bar instead of the OS one. Read here, applied in
        # _build_actions (menus fold into a hamburger, run actions and the
        # window buttons go on the bar); a change needs a restart. The flag
        # has to be set before the window is shown.
        self._custom_frame = self.settings.value(
            "window/custom_frame", True, type=bool)
        self.setWindowIcon(window_frame.app_icon())
        if self._custom_frame:
            self.setWindowFlag(Qt.FramelessWindowHint, True)
        # built before _build_actions(): every action registers itself as
        # it is created, and a saved rebind has to be in force from then on
        self.shortcuts = ShortcutRegistry(self.settings, self)
        self.favorites = Favorites(self.settings, parent=self)
        self._project_path: Optional[str] = None
        self._cache_load_signals: Optional[CacheLoadSignals] = None
        # The background half of a save: writing the cache side-car. None
        # when idle; while up, Save/Open-a-second-save and starting a run
        # wait for it (see _cache_still_writing) rather than racing it.
        self._cache_save_signals: Optional[CacheSaveSignals] = None
        self._save_failed = False
        self._confirming_discard = False
        # Keeps a copy of unsaved work in case of a crash. None until
        # start_recovery, which only the real app calls.
        self.recovery_keeper = None
        # What Save As offers for a flow that has a name but no file of its
        # own: one restored after a crash, or read out of a damaged file.
        self._suggested_name: Optional[str] = None
        # Nodes already told about, this session, as having a result a save
        # could not store — so a flow that always holds one is told once,
        # not on every Ctrl+S.
        self._unsaved_told: set[str] = set()
        # Whether anything changed since the last save took its snapshot of
        # the flow: the file it writes doesn't have that.
        self._edited_since_snapshot = False
        # Counts them, for whoever comes back to the flow later.
        self.edits = 0
        # Nodes whose cached value a just-opened project is still warming for
        # its cards; while the watch is active the restore busy-bar is up.
        # The message to show once it drains.
        self._warm_watch: set[str] = set()
        self._warm_watch_active = False
        self._warm_done_message = ""
        # cached results the open's warm could not read back (they re-run)
        self._warm_failed: list[str] = []
        # set False to close without the unsaved-changes prompt (tests, scripts)
        self.confirm_close = True
        self._gpu_viewport_checked_on_show = False
        self._update_checked_on_show = False
        self._settings_dialog: Optional[SettingsDialog] = None
        self._stats_window: Optional[StatsWindow] = None
        self._docs_window: Optional[DocsWindow] = None
        self.what_changed = WhatChanged(self)
        self.schedules = ScheduleWatch(self)
        # Floating per-node Properties/Code windows, keyed by node id — one
        # per node, several nodes at once. See ui.node_window.
        self._node_windows: dict = {}

        self.stats_bar_enabled = self.settings.value(
            "stats/bar_enabled", True, type=bool)
        self.stats_sampling_enabled = self.settings.value(
            "stats/sampling_enabled", True, type=bool)
        self.stats_history_limit = self.settings.value(
            "stats/history_limit", HISTORY_LIMIT, type=int)
        # 0 = automatic; see engine.scheduler.default_workers.
        self.engine_max_workers = self.settings.value(
            "engine/max_workers", 0, type=int)
        self.lod_enabled = self.settings.value("canvas/lod_enabled", True, type=bool)
        self.lod_threshold = self.settings.value(
            "canvas/lod_threshold", DEFAULT_LOD_THRESHOLD, type=float)
        self._apply_lod_settings()
        self.page_bar_position = self.settings.value(
            "canvas/page_bar_position", "top", type=str)
        if self.page_bar_position not in ("top", "bottom"):
            self.page_bar_position = "top"
        # #12: a group's pages on a row of their own, headers keeping the
        # top one. Off by default — a bar of two small groups reads better
        # on one row, and this is for the project that outgrew that.
        self.page_tabs_second_row = self.settings.value(
            "canvas/page_bar_second_row", False, type=bool)
        self.page_bar.set_second_row(self.page_tabs_second_row)
        self.snap_enabled = self.settings.value("snap/enabled", True, type=bool)
        self.grid_step = float(
            self.settings.value("snap/step", grid.DEFAULT_STEP))
        # a plain canvas by default (AA1); snapping is its own setting and
        # keeps working with the grid out of sight
        self.grid_visible = self.settings.value("grid/visible", False, type=bool)
        self._apply_snap_settings()
        self.minimap_enabled = self.settings.value(
            "canvas/minimap_enabled", True, type=bool)
        self.view.minimap.setVisible(self.minimap_enabled)
        self.view.minimap.set_collapsed(self.settings.value(
            "canvas/minimap_collapsed", False, type=bool))
        self.view.minimap.collapsed_toggled.connect(
            self._remember_minimap_collapsed)
        self.shape_rail_enabled = self.settings.value(
            "canvas/shape_rail", False, type=bool)
        self.view.set_shape_rail_enabled(self.shape_rail_enabled)
        self.port_labels_enabled = self.settings.value(
            "canvas/port_labels", False, type=bool)
        self.scene.set_port_labels_enabled(self.port_labels_enabled)
        self.flow_pins_enabled = self.settings.value(
            "canvas/flow_pins", False, type=bool)
        self.scene.set_flow_pins_enabled(self.flow_pins_enabled)
        self.compact_nodes = self.settings.value(
            "canvas/compact_nodes", True, type=bool)
        self.scene.set_compact_nodes(self.compact_nodes)
        self.reveal_ports_key = int(self.settings.value(
            "canvas/reveal_ports_key", canvas_view.DEFAULT_REVEAL_PORTS_KEY,
            type=int))
        self.view.set_reveal_ports_key(self.reveal_ports_key)
        self.scrollbars_enabled = self.settings.value(
            "canvas/scrollbars", True, type=bool)   # on by default (AA2)
        self.view.set_scrollbars_enabled(self.scrollbars_enabled)
        self.rubber_band_mode = str(self.settings.value(
            "canvas/rubber_band_mode", base_view.DEFAULT_RUBBER_BAND_MODE))
        self.view.set_rubber_band_mode(self.rubber_band_mode)
        self.rubber_band_invert_key = str(self.settings.value(
            "canvas/rubber_band_invert_key",
            base_view.DEFAULT_RUBBER_BAND_INVERT_KEY))
        self.view.set_rubber_band_invert_key(self.rubber_band_invert_key)
        self.left_drag_mode = str(self.settings.value(
            "canvas/left_drag_mode", base_view.DEFAULT_LEFT_DRAG_MODE))
        self.view.set_left_drag_mode(self.left_drag_mode)
        self.wheel_action = str(self.settings.value(
            "canvas/wheel_action", base_view.DEFAULT_WHEEL_ACTION))
        self.view.set_wheel_action(self.wheel_action)
        # zlib on the cache side-car trades a little save-time CPU for a lot
        # of disk (flograph issue #26). Off writes raw pickles; both eras
        # read forever either way — load_blob sniffs each blob.
        self.cache_compression_enabled = self.settings.value(
            "saving/compress_cache", True, type=bool)
        self.double_click_action = str(self.settings.value(
            "canvas/double_click_action", "properties"))
        self.tint_soft = self.settings.value(
            "canvas/tint_soft", theme.DEFAULT_TINT_SOFT, type=float)
        self.tint_strong = self.settings.value(
            "canvas/tint_strong", theme.DEFAULT_TINT_STRONG, type=float)
        theme.set_tints(self.tint_soft, self.tint_strong)
        # dashboard pages open with the visuals panel closed; the last thing
        # the user did with the toggle becomes the start state for new pages
        self.visuals_visible = self.settings.value(
            "dashboard/visuals_visible", False, type=bool)
        self.format_visible = self.settings.value(
            "dashboard/format_visible", False, type=bool)

        self._palette_popup = NodePalettePopup(registry, self.favorites, self)
        self._palette_scene_pos = QPointF()
        self._pending_wire = None
        self._palette_popup.chosen.connect(self._add_node_from_palette)
        self._palette_popup.extra_chosen.connect(self._palette_extra_chosen)

        # Run status: what is running, how far in, how long it has been, and
        # whether it has gone quiet. Driven by a tick rather than only by
        # events, because the interesting cases — a slow node, a stuck one —
        # are exactly the ones that send nothing.
        self._run_index = 0
        self._run_total = 0
        self._run_fraction = 0.0
        self._run_node_label = ""
        self._run_node_started = 0.0
        # node_id -> when it started, for every node in flight. Several can be,
        # so the line has to be composed from the set rather than from whichever
        # node started most recently; the per-node detail below is kept for the
        # common case where there is only one, which is the case where naming a
        # node is useful.
        self._run_inflight: dict[str, float] = {}
        self._run_last_output = 0.0
        # Whether the running node has said anything at all yet — a node that
        # has never spoken gets different wording from one that fell silent.
        self._run_had_output = False
        # Carried on the run line while memory is tight. Set and cleared by
        # the resource monitor's pressure signal, not by the run — the
        # machine does not stop being full because a run ended.
        self._run_pressure_note = ""
        # The same treatment for disk space, from the monitor's other signal.
        self._disk_note = ""
        self._run_prior: Optional[float] = None
        self._run_tick = QTimer(self)
        self._run_tick.setInterval(RUN_TICK_MS)
        self._run_tick.timeout.connect(self._update_run_status)

        # Coalesces a burst of param edits into one report re-render — see
        # _refresh_report_cards. Before _wire_engine, which connects to it.
        self._report_refresh = QTimer(self)
        self._report_refresh.setSingleShot(True)
        self._report_refresh.setInterval(120)
        self._report_refresh.timeout.connect(self._refresh_changed_reports)
        # Nodes whose output or params changed since report cards last
        # looked — a card re-renders only when something it shows is in
        # here (see _report_card_affected). None means "assume everything".
        self._report_changes: "Optional[set]" = set()
        # nodes that finished during the current run
        self._ran_this_run: set = set()
        # nodes that went out of date, or came back, since report cards last
        # looked: a card says so beside what it shows of one
        self._report_freshness: set = set()

        self.keeping = Keeping(self)
        self.app_view = AppView(self)
        # above the docks and out of their layout, which is saved
        self._dock_host.setMenuWidget(self.app_view.bar)
        self._build_docks()
        self._build_actions()
        self._wire_engine()
        self._wire_canvas()
        self._wire_pages()
        # bound method (not a lambda): Qt auto-disconnects it on deletion
        self.undo_stack.cleanChanged.connect(self._on_clean_changed)
        self.undo_stack.indexChanged.connect(self._on_edited)
        self._zoom_indicator = QToolButton(self)
        self._zoom_indicator.setAutoRaise(True)
        self._zoom_indicator.setText("100%")
        self._zoom_indicator.setToolTip(
            "Canvas zoom — click to reset to 100%")
        self._zoom_indicator.clicked.connect(self._on_zoom_indicator_clicked)
        self.view.zoom_changed.connect(self._on_canvas_zoom_changed)
        self.statusBar().addPermanentWidget(self._zoom_indicator)
        # Progress across the plan, shown only while a run is on. Narrow,
        # thin and text-free: the message beside it already says what is
        # running, and this only has to answer "how much is left". The fixed
        # height keeps it a hairline track rather than the chunky default,
        # which otherwise sets the height of the whole status bar.
        self._run_bar = QProgressBar(self)
        self._run_bar.setRange(0, 100)
        self._run_bar.setTextVisible(False)
        self._run_bar.setFixedSize(80, 8)
        self._run_bar.hide()
        # The bar reads as the head of the run's own message, so the two sit
        # together at the bottom left: [====----]  Running: Group By · 3 of 8.
        # That is why the message is a label of ours rather than QStatusBar's
        # showMessage() -- a temporary message is painted from the left edge
        # of the bar, straight through any widget parked there, and it hides
        # the left-hand widgets while it is up. Owning the text is what lets
        # the bar live next to it. Everything goes through show_status().
        self.statusBar().addWidget(self._run_bar)
        # Its twin for saving: how far through writing the cache side-car a
        # save is. Same shape and parking place, so "the app is doing
        # something long" always looks the same in this window.
        self._save_bar = QProgressBar(self)
        self._save_bar.setRange(0, 100)
        self._save_bar.setTextVisible(False)
        self._save_bar.setFixedSize(80, 8)
        self._save_bar.hide()
        self.statusBar().addWidget(self._save_bar)
        # And a third: the busy bar shown while a just-opened project's
        # cached results rehydrate behind the window (opening is instant, a
        # large cached frame filling its cards is not — see _restore_cache).
        self._restore_bar = QProgressBar(self)
        self._restore_bar.setRange(0, 0)          # indeterminate
        self._restore_bar.setTextVisible(False)
        self._restore_bar.setFixedSize(80, 8)
        self._restore_bar.hide()
        self.statusBar().addWidget(self._restore_bar)
        self._status_label = QLabel(self)
        # Ignored, so a long message clips instead of widening the window's
        # minimum -- the behaviour showMessage() had.
        self._status_label.setSizePolicy(QSizePolicy.Ignored,
                                         QSizePolicy.Preferred)
        self.statusBar().addWidget(self._status_label, 1)
        # one timer, restarted per message: a timed message clears itself,
        # and a newer message always outlives an older one's countdown
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda: self.show_status(""))
        self._status_stands_until = 0.0     # on the monotonic clock
        self._update_title()
        # captured before any saved layout is applied, so "reset window
        # layout" has a real default to go back to rather than a guess --
        # after the tab groups have shed their repeated title bars, which
        # would otherwise land a moment later and differ from the snapshot
        self._dock_host.sync_titles()
        self._default_dock_state = self._dock_host.saveState()
        self._restore_window_state()
        # before the open docks are noted below: a Flo dock the last session
        # left open stays shut while the Flo Assistant is turned off
        self.set_flo_enabled(self.flo_enabled())
        self._show_schedules_or_not()
        # restoreState() carries dock visibility, so a dock closed last
        # session comes back closed -- and its reveal arrow with it
        self._docks_open_on_model_page = [
            dock for dock in self._model_docks if not dock.isHidden()]
        self._on_current_page_changed(self.page_bar.current_page_id())
        self.resource_monitor = ResourceMonitorWidget(self.engine, self)
        self.resource_monitor.clicked.connect(self._show_stats)
        self.resource_monitor.pressure_changed.connect(self._on_memory_pressure)
        self.resource_monitor.disk_changed.connect(self._on_disk_pressure)
        self.statusBar().addPermanentWidget(self.resource_monitor)
        self._apply_stats_settings()
        self.show_status("Ready")

    def start_recovery(self) -> None:
        """Keep a copy of unsaved work, in case flograph does not get to
        close properly (ui/recovery.py). The real app only: a test window
        has nothing to lose, and its timer and thread would outlive it."""
        from .recovery import RecoveryKeeper
        self.recovery_keeper = RecoveryKeeper(self)

    def offer_recovery(self) -> None:
        """Ask about unsaved work an earlier session left behind."""
        from .recovery import offer
        offer(self)

    def show_unsaved_graph(self, loaded: Graph, path: Optional[str],
                           name: str, note: str) -> None:
        """Show a graph that no file holds in this form: unsaved from the
        start, so closing asks about it and nothing on disk changes until it
        is saved. `path` is the project it is an unsaved version of, whose
        results it takes where they still match, or None when Save should
        ask where to put it, suggesting `name`."""
        self._stand_at(loaded, path)
        with busy(self):
            self._replace_graph(loaded)
        self._project_path = path
        self._suggested_name = None if path else name
        self.resource_monitor.set_disk_watch_path(path)
        self.engine.history.clear()
        self.app_view.opened("")
        self._restore_view_state()
        self._restore_unsaved(path)
        self.found_files.opened()
        self.undo_stack.resetClean()
        self.page_stack.others = True
        self._update_title()
        self.show_status(" · ".join(filter(None, (
            note, self._recovered_note(loaded)))), 12000)

    def _restore_unsaved(self, path: Optional[str]) -> None:
        """The results and the runs of the project an unsaved version is of.
        It may be gone, or on a drive that isn't there: then it has none."""
        try:
            file = ProjectFile(path) if path else None
        except OSError:
            file = None
        self.keeping.opened(stamp(file) if file else None)
        if file is None:
            return
        self._restore_cache(file, quiet=True, unsaved=True)
        for record in cache_persistence.load_run_history(file):
            self.engine.history.add(record)

    def watch_for_stalls(self) -> None:
        """Notice when the window stops answering and, once it answers
        again, say for how long and what it was doing (ui/perf.py). Only
        the real app turns this on — a test window has no one to tell. The
        same goes for giving the window its turn beside steps that loop in
        Python (ui/lock_share.py)."""
        from .lock_share import LockShare
        from .perf import StallWatchdog
        self.lock_share = LockShare(self.engine, self)
        self.stall_watchdog = StallWatchdog(self)
        self.stall_watchdog.stalled.connect(self._on_stall)
        self.stall_watchdog.start()

    def _on_stall(self, seconds: float, label: str) -> None:
        # a second is where a pause stops reading as a hitch and starts
        # reading as "has it crashed?"; a run's own line is left alone
        if seconds < 1.0 or self.engine.active:
            return
        what = f" ({label})" if label else ""
        self.show_status(f"The window was busy for {seconds:.1f} s{what}",
                         6000)

    def _say_what_stop_left(self) -> None:
        """The status line while nodes Stop walked away from are still
        running, and a word when the last of them has gone."""
        # not what a project that has since been closed left running, even
        # when it is the same one opened again
        going = self.engine.abandoned_nodes
        self._left_by_last_flow &= going
        left = [n for n in going
                if n in self.graph.nodes and n not in self._left_by_last_flow]
        if left:
            names = sorted(self.graph.nodes[n].label for n in left)
            shown = ", ".join(names[:3]) + (
                f" (+{len(names) - 3})" if len(names) > 3 else "")
            self.show_status(
                f"Stopped — {shown} {'is' if len(names) == 1 else 'are'} "
                f"still finishing in the background; what "
                f"{'it returns' if len(names) == 1 else 'they return'} "
                f"will be thrown away")
            self._stop_left_something = True
        elif self._stop_left_something:
            self._stop_left_something = False
            if not self.engine.active:
                self._show_until_a_run(
                    "Stopped — the background work has finished; nothing "
                    "from it was kept", 5000)

    def show_status(self, message: str, timeout: int = 0) -> None:
        """Say something on the status line, optionally for `timeout` ms.

        Stands in for QStatusBar.showMessage() -- same contract, including
        "a timed message leaves the line blank when it lapses" -- but as a
        widget, so the run bar can sit beside the text instead of being
        painted over by it. A new message always wins, and cancels any
        countdown the last one was running on.
        """
        self._status_timer.stop()
        self._status_stands_until = (
            time.monotonic() + min(timeout / 1000, MESSAGE_STANDS_S))
        self._status_label.setText(message)
        # a narrow window cuts a long line off
        self._status_label.setToolTip(message)
        if timeout > 0:
            self._status_timer.start(timeout)

    def status_message(self) -> str:
        """What the status line currently reads. The counterpart of
        QStatusBar.currentMessage(), which no longer sees our text."""
        return self._status_label.text()

    def _canvas_pages(self) -> list:
        """Pages that actually have a scene and a view. Report pages are
        documents, so every window-wide *canvas* setting — snap, LOD, the
        GPU viewport, colour muting — has nothing on them to apply to."""
        return [page for page in self._dashboard_pages.values()
                if hasattr(page, "view") and hasattr(page, "scene")]

    def _active_canvas_view(self):
        """The zoom-pan view of whatever page is showing: the model canvas,
        or the active dashboard page's view."""
        widget = self._canvas_stack.currentWidget()
        return getattr(widget, "view", None) or self.view

    def _on_canvas_zoom_changed(self, zoom: float) -> None:
        # every page's view reports here; only the visible one drives the label
        if (self.sender() is self._active_canvas_view()
                and self._shown_report() is None):
            self._zoom_indicator.setText(f"{round(zoom * 100)}%")

    def _shown_report(self):
        """The report page on show, which has a zoom but no canvas view."""
        widget = self._canvas_stack.currentWidget()
        return widget if hasattr(widget, "shown_zoom") else None

    def _on_report_zoom_shown(self) -> None:
        if self.sender() is self._shown_report():
            self._refresh_zoom_indicator()

    def _on_zoom_indicator_clicked(self) -> None:
        report = self._shown_report()
        if report is not None:
            report.reset_zoom()
        else:
            self._active_canvas_view().set_zoom(1.0)

    def _refresh_zoom_indicator(self) -> None:
        report = self._shown_report()
        if report is not None:
            self._zoom_indicator.setText(f"{round(report.shown_zoom() * 100)}%")
            self._zoom_indicator.setEnabled(True)
            self._zoom_indicator.setToolTip(report.zoom_tip())
            return
        view = self._active_canvas_view()
        self._zoom_indicator.setText(f"{round(view.zoom * 100)}%")
        # A locked page has no zoom to set, so the one control that would
        # set it says so rather than sitting there doing nothing when
        # clicked.
        locked = bool(getattr(view, "navigation_locked", False))
        self._zoom_indicator.setEnabled(not locked)
        self._zoom_indicator.setToolTip(
            "This page is locked — unlock it to zoom or pan"
            if locked else "Canvas zoom — click to reset to 100%")

    # ---------------------------------------------------------------- docks

    def _build_docks(self) -> None:
        """Plain QDockWidgets: drag, float, tab and close all come from Qt.

        Collapsing is closing (dock.setVisible(False)), not shrinking -- a
        tabified dock cannot be shrunk narrower than its own tab bar, which
        is what made an earlier custom-rail attempt bottom out at a ~26px
        strip of rotated labels. Closed is 0px and needs no custom layout
        code at all. dock_edges collapses an edge whose border is dragged away;
        a dock's own X still closes just that one panel.
        """
        host = self._dock_host

        # -------------------------------------------------------- library
        self.library_panel = LibraryPanel(self.registry, self.favorites)
        # a floor, not just a fresh-install default: restoreState() below
        # can only shrink a dock down to its widget's minimum, so this also
        # rescues anyone whose saved layout already pinned it thin.
        self.library_panel.setMinimumWidth(180)
        self.library_tree = self.library_panel.tree
        self.library_dock = QDockWidget("Node Library", host)
        self.library_dock.setObjectName("dock_library")
        self.library_dock.setWidget(self.library_panel)
        host.addDockWidget(Qt.LeftDockWidgetArea, self.library_dock)
        self.library_tree.add_requested.connect(self._add_node_at_view_center)
        self.library_tree.new_group_requested.connect(self._new_user_group)
        self.library_tree.rename_user_node_requested.connect(
            self._rename_user_node)
        self.library_tree.move_user_node_requested.connect(self._move_user_node)
        self.library_tree.delete_user_node_requested.connect(
            self._delete_user_node)
        self.library_tree.insert_frame_requested.connect(
            self._insert_component_at_view_center)
        self.library_tree.rename_user_frame_requested.connect(
            self._rename_user_frame)
        self.library_tree.move_user_frame_requested.connect(
            self._move_user_frame)
        self.library_tree.delete_user_frame_requested.connect(
            self._delete_user_frame)

        # ----------------------------------------------- properties/code/log
        # one tab group: all three answer "what is this node doing", and the
        # right-hand column is the only place tall enough for a code editor
        self.params_panel = ParamsPanel(self.graph, self.undo_stack,
                                        cache=self.engine.cache,
                                        this_flow=True)
        self.params_panel.set_node(None)    # so, what is set for the flow
        self.shape_panel = ShapePropertiesPanel(self.graph, self.scene)
        # one dock, two faces: a node's params, or a selected shape's style.
        # Nodes and shapes are never both the sole selection, so the stack
        # just follows the selection.
        self._properties_stack = QStackedWidget()
        self._properties_stack.addWidget(self.params_panel)
        self._properties_stack.addWidget(self.shape_panel)
        self.properties_dock = QDockWidget("Properties", host)
        self.properties_dock.setObjectName("dock_properties")
        self.properties_dock.setWidget(self._properties_stack)
        host.addDockWidget(Qt.RightDockWidgetArea, self.properties_dock)

        self.editor_panel = EditorPanel(self.graph, self.undo_stack, self.registry)
        self.editor_panel.save_as_user_node_requested.connect(
            self._save_as_user_node)
        self.editor_dock = QDockWidget("Code", host)
        self.editor_dock.setObjectName("dock_editor")
        self.editor_dock.setWidget(self.editor_panel)
        host.addDockWidget(Qt.RightDockWidgetArea, self.editor_dock)

        self.log_console = LogConsole(self.graph, self.engine)
        # a node's name in the log is a link to the node
        self.log_console.node_requested.connect(self._go_to_node)
        self.log_console.fixes_for = self._fixes_for
        self.log_console.why_stopped = self._why_stopped
        self.log_console.fix_requested.connect(self._put_fix_in_front)
        self.log_dock = QDockWidget("Log", host)
        self.log_dock.setObjectName("dock_log")
        self.log_dock.setWidget(self.log_console)
        host.addDockWidget(Qt.RightDockWidgetArea, self.log_dock)

        host.tabifyDockWidget(self.properties_dock, self.editor_dock)
        host.tabifyDockWidget(self.editor_dock, self.log_dock)
        self.properties_dock.raise_()
        host.resizeDocks([self.properties_dock], [420], Qt.Horizontal)

        # -------------------------------------------------------- navigator
        # a tree of the canvas layout — frames as groups. Rides in the same
        # right-hand tab group as Properties/Code/Log (the other "what is
        # this node / where is it" panels) and starts closed: it is an
        # occasional orientation aid, not part of the default working set.
        # View ▸ Navigator, or the right edge's reveal arrow, brings it up.
        self.navigator_panel = NavigatorPanel(self.graph, self.scene, self.engine)
        self.navigator_panel.navigate_requested.connect(self._navigate_to)
        self.navigator_dock = QDockWidget("Navigator", host)
        self.navigator_dock.setObjectName("dock_navigator")
        self.navigator_dock.setWidget(self.navigator_panel)
        host.addDockWidget(Qt.RightDockWidgetArea, self.navigator_dock)
        # show it before tabifying, or the tab relationship does not take on a
        # dock that has never been visible and the first View ▸ Navigator
        # opens it as a loose pane instead of into the group
        self.navigator_dock.show()
        host.tabifyDockWidget(self.log_dock, self.navigator_dock)
        self.properties_dock.raise_()
        self.navigator_dock.hide()

        # -------------------------------------------------------- selection
        # Power BI-style: the shapes and frames on the canvas, top-to-bottom in
        # drawing order, with an eye toggle and drag-to-restack. Rides the same
        # tab group and starts closed, like the Navigator beside it.
        self.selection_panel = SelectionPanel(self.graph, self.scene)
        self.selection_panel.navigate_requested.connect(self._navigate_to)
        self.selection_dock = QDockWidget("Selection", host)
        self.selection_dock.setObjectName("dock_selection")
        self.selection_dock.setWidget(self.selection_panel)
        host.addDockWidget(Qt.RightDockWidgetArea, self.selection_dock)
        self.selection_dock.show()
        host.tabifyDockWidget(self.navigator_dock, self.selection_dock)
        self.properties_dock.raise_()
        self.selection_dock.hide()

        # ------------------------------------------------------ flo assistant
        # the AI chat that reads and changes the flow. Same tab group, closed
        # until asked for: Tools ▸ Flo Assistant, Ctrl+Shift+A, or the title
        # bar's button.
        self.flo_panel = FloPanel(self.graph, self.registry, self.undo_stack,
                                  self.engine.cache, settings=self.settings,
                                  engine=self.engine)
        self.flo_panel.navigate_requested.connect(self._navigate_to)
        self.flo_panel.settings_requested.connect(self._show_ai_settings)
        self.flo_panel.on_screen = lambda: self.page_bar.current_page_id() or ""
        # Flo's code goes where Ask AI's does: the editor, unapplied
        self.flo_panel.suggest_code = self.editor_panel.suggest_code
        self.flo_panel.discard_code = self.editor_panel.discard_suggestion
        self.flo_panel.review_code_requested.connect(self._review_code)
        self.flo_dock = QDockWidget("Flo Assistant", host)
        self.flo_dock.setObjectName("dock_flo")
        self.flo_dock.setWidget(self.flo_panel)
        host.addDockWidget(Qt.RightDockWidgetArea, self.flo_dock)
        self.flo_dock.show()
        host.tabifyDockWidget(self.selection_dock, self.flo_dock)
        self.properties_dock.raise_()
        self.flo_dock.hide()

        # ------------------------------------------------------ inspector
        # on its own at the bottom: it is a wide, table-shaped panel, so it
        # wants the window's full width rather than a 420px column
        self.inspector_panel = InspectorPanel(self.graph, self.engine)
        self.inspector_panel.fixes_for = self._fixes_for
        self.inspector_panel.why_stopped = self._why_stopped
        self.inspector_panel.fix_requested.connect(self._put_fix_in_front)
        self.stopped_steps = StoppedSteps(self)
        self.inspector_panel.stopped_rows = self.stopped_steps.rows
        self.inspector_panel.own_line = self.stopped_steps.own_line
        self.inspector_panel.go_requested.connect(self.stopped_steps.go_to)
        self.inspector_panel.code_requested.connect(
            self.stopped_steps.show_code)
        self.editor_panel.failure_of = self.stopped_steps.in_code
        self.inspector_dock = QDockWidget("Inspector", host)
        self.inspector_dock.setObjectName("dock_inspector")
        self.inspector_dock.setWidget(self.inspector_panel)
        host.addDockWidget(Qt.BottomDockWidgetArea, self.inspector_dock)
        # enough for a data preview; when idle it says so in two lines, so
        # the canvas above gets the room rather than a blank panel
        host.resizeDocks([self.inspector_dock], [200], Qt.Vertical)

        # every dock that belongs to the model canvas alone, in the order a
        # reset should put them back
        self._model_docks = [
            self.library_dock, self.properties_dock, self.editor_dock,
            self.log_dock, self.navigator_dock, self.selection_dock,
            self.flo_dock, self.inspector_dock,
        ]
        # docks that start closed on a fresh install (no saved layout) and
        # stay closed through a layout reset -- an occasional aid, not the
        # default working set
        self._docks_closed_by_default = [self.navigator_dock,
                                         self.selection_dock, self.flo_dock]
        # a tab group is named by its tabs; drop the title bar Qt would
        # repeat under them (see DockHost.sync_titles)
        for dock in self._model_docks:
            host.watch(dock)
        # which of them to restore on the way back from a dashboard page --
        # switching pages must not reopen what someone deliberately closed
        self._docks_open_on_model_page = [
            dock for dock in self._model_docks
            if dock not in self._docks_closed_by_default]
        # a theme with [style] panel_borders paints each dock's content as a
        # card from the app stylesheet; a QWidget subclass draws a styled
        # background only when asked to, or the Inspector stays bare
        for dock in self._model_docks:
            dock.widget().setAttribute(Qt.WA_StyledBackground, True)

        # the edge strips go inside the dock ring, so takeCentralWidget()
        # first: setCentralWidget() deletes whatever it replaces, and the
        # canvas stack is about to be a child of the replacement
        host.takeCentralWidget()
        self.page_notice = PageNotice(self)
        self.found_files = FoundFiles(self)
        center = QWidget()
        layout = QVBoxLayout(center)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.page_notice)
        layout.addWidget(self._canvas_stack, 1)
        container, self._edge_strips = dock_edges.install(
            center, host, self._model_docks)
        host.setCentralWidget(container)

        self._apply_page_bar_position(self.page_bar_position)

    def set_page_tabs_second_row(self, on: bool) -> None:
        """Put a group's pages on a second row, or take the row away."""
        on = bool(on)
        if on == self.page_tabs_second_row:
            return
        self.page_tabs_second_row = on
        self.settings.setValue("canvas/page_bar_second_row", on)
        self.page_bar.set_second_row(on)

    def set_page_bar_position(self, position: str) -> None:
        if position not in ("top", "bottom"):
            return
        if position == self.page_bar_position:
            return
        self.page_bar_position = position
        self.settings.setValue("canvas/page_bar_position", position)
        self._apply_page_bar_position(position)

    def _apply_page_bar_position(self, position: str) -> None:
        """Arrange the page bar (the page switcher -- stays put and
        full-size even when every other dock is hidden, e.g. on a dashboard
        page) against the given edge of the *window*, with the dock host
        (canvas + every other dock) filling the rest.

        This is deliberately a plain QBoxLayout, not another dock: a
        QDockWidget here would need to sit in the *same* dock area as
        Inspector/Log or Properties/Code to reach the window edge, and
        splitDockWidget() against an anchor that already has a tab group
        reliably corrupts that group the first time it's called more than
        once on the same anchor (verified empirically -- not a timing or
        ordering issue, a real limitation). A plain layout has no such
        failure mode, and also has no resize handle to fight with -- a
        boxed-in widget with a stretch-0 layout slot just can't be dragged.

        Only top/bottom are supported -- left/right (vertical, rotated-label)
        was pulled after the rotated text couldn't be made to render reliably
        centered on real screens (offscreen pixel-grab tests kept passing
        while the user still saw it broken, so trust the user's eyes over
        that harness here)."""
        old_container = self.centralWidget()
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        ordered = ([self.page_bar_host, self._dock_host] if position == "top"
                  else [self._dock_host, self.page_bar_host])
        for widget in ordered:
            layout.addWidget(widget, 1 if widget is self._dock_host else 0)
        # the 1px line between the tabs and the canvas, on the tabs' own
        # side of them
        self.page_bar_host.set_rule_edge("bottom" if position == "top"
                                         else "top")
        self.setCentralWidget(container)
        if old_container is not None:
            old_container.deleteLater()
        # a fresh central widget stacks above the resize grips — put them back
        frameless = getattr(self, "_frameless", None)
        if frameless is not None:
            frameless.raise_grips()

    # -------------------------------------------------------------- actions

    def _build_actions(self) -> None:
        # The menus hang off the real menu bar with a native frame, or off a
        # plain QMenu (shown from the title bar's hamburger) with ours. Both
        # answer addMenu()/actions() the same way, so the building code below
        # does not care which it got — see self._menu_root.
        self._menu_root = QMenu(self) if self._custom_frame else self.menuBar()

        # the group each act() below lands in on the Keyboard Shortcuts page;
        # rebound as the sections go by, so no call has to name its own
        section = {"name": "File"}

        def act(text: str, shortcut, slot, menu_only: bool = True) -> QAction:
            action = QAction(text, self)
            if shortcut is not None:
                action.setShortcut(QKeySequence(shortcut))
            action.triggered.connect(slot)
            # registering applies any saved rebind, so it has to happen
            # before the action is ever reachable from a menu
            self.shortcuts.register(action, section["name"])
            return action

        # --- file
        self.action_new = act("&New", QKeySequence.New, self._new_project)
        self.action_open = act("&Open…", QKeySequence.Open, self._open_dialog)
        self.action_save = act("&Save", QKeySequence.Save, self.keeping.save)
        self.action_save_as = act("Save &As…", QKeySequence("Ctrl+Shift+S"),
                                  self._save_as)
        self.action_export_workflow = act(
            "&Export Workflow…", None, self._export_workflow)
        self.action_desktop_shortcut = act(
            "Create &Desktop Shortcut…", None, self._create_desktop_shortcut)
        self.action_start_screen = act(
            "Start Scree&n", None, self.show_start_screen)
        self.action_quit = act("&Quit", QKeySequence.Quit, self.close)

        section["name"] = "Edit"
        # --- edit (focus-aware so the code editor keeps its own undo/copy)
        self.action_undo = act("Undo", QKeySequence.Undo,
                               lambda: self._smart_edit("undo", self.page_stack.undo))
        self.action_redo = act("Redo", QKeySequence.Redo,
                               lambda: self._smart_edit("redo", self.page_stack.redo))
        self.action_cut = act("Cut", QKeySequence.Cut,
                              lambda: self._smart_edit("cut", self._cut_selection))
        self.action_copy = act("Copy", QKeySequence.Copy,
                               lambda: self._smart_edit("copy", self._copy_selection))
        self.action_paste = act("Paste", QKeySequence.Paste,
                                lambda: self._smart_edit(
                                    "paste", lambda: self._paste(
                                        self._cursor_scene_pos())))
        self.action_duplicate = act("Duplicate", QKeySequence("Ctrl+D"),
                                    lambda: self._smart_edit(
                                        "duplicate", self._duplicate))
        self.action_rename = act("Rename Node", Qt.Key_F2,
                                 lambda: self._smart_edit(
                                     "rename", self._rename_selected))
        self.action_bypass = act("Bypass Node", QKeySequence("Ctrl+B"),
                                 self._toggle_bypass_selected)
        # canvas only, like Select All: Ctrl+B belongs to whatever text box
        # has the focus everywhere else
        self.action_bypass.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.view.addAction(self.action_bypass)
        self.action_select_all = act(
            "Select All", QKeySequence.SelectAll,
            lambda: self._smart_edit("selectAll", self._select_all_nodes))
        # scoped to the canvas so Ctrl+A keeps selecting text in the code
        # editor, the data table, and any other focused widget
        self.action_select_all.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.view.addAction(self.action_select_all)
        self.action_find_node = act("Find Node…", QKeySequence("Ctrl+F"),
                                    self._find_node)
        # scoped to the canvas, the same way the code editor scopes its own
        # Ctrl+F: two window-wide Ctrl+Fs would be an ambiguous overload and
        # neither would fire. Focus decides which find you get.
        self.action_find_node.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.view.addAction(self.action_find_node)
        self.action_add_frame = act("Add Frame", QKeySequence("Ctrl+G"),
                                    self._add_frame)
        self.action_align_left = act("Align Left", None,
                                     lambda: self._align("left"))
        self.action_align_top = act("Align Top", None,
                                    lambda: self._align("top"))
        self.action_dist_h = act("Distribute Horizontally", None,
                                 lambda: self._align("dist_h"))
        self.action_dist_v = act("Distribute Vertically", None,
                                 lambda: self._align("dist_v"))

        section["name"] = "Run"
        # --- run
        self.action_run = act("Run All", Qt.Key_F5, self._run_all)
        self.action_run_selected = act("Run Selected", Qt.Key_F6,
                                       self._run_selected)
        self.action_cancel = act("Cancel", Qt.Key_Escape, self.engine.cancel)
        self.action_cancel.setEnabled(False)
        self.action_next_stopped = act("Next Stopped Step", Qt.Key_F8,
                                       self.stopped_steps.go_next)
        self.action_schedule = act("&Schedule…", None, self._show_schedule)
        self.action_reset_caches = act("Reset Caches", QKeySequence("Ctrl+Shift+R"),
                                       self._reset_caches)
        self.action_reset_selected_caches = act(
            "Reset Selected Caches", QKeySequence("Ctrl+R"),
            self._reset_caches_for_selection)

        self.action_run.setIcon(toolbar_style.toolbar_icon("run_all"))
        self.action_run_selected.setIcon(
            toolbar_style.toolbar_icon("run_selected"))
        self.action_cancel.setIcon(toolbar_style.toolbar_icon("cancel"))
        self.action_reset_caches.setIcon(
            toolbar_style.toolbar_icon("reset_caches"))
        self.action_reset_selected_caches.setIcon(
            toolbar_style.toolbar_icon("reset_caches"))

        section["name"] = "Tools"
        # --- tools
        self.action_settings = act("&Settings…", QKeySequence("Ctrl+,"),
                                   self._show_settings)
        self.action_stats = act("&Statistics…", QKeySequence("Ctrl+Shift+I"),
                                self._show_stats)
        self.action_packages = act("Manage &Packages…", None,
                                   self._show_packages)
        self.action_weblibs = act("&Web Libraries…", None,
                                  self._show_weblibs)
        self.action_node_packs = act("Node Pac&ks…", None,
                                     self._show_node_packs)
        self.action_requirements = act("What This Flow &Needs…", None,
                                       self._show_requirements)
        self.action_files_read = act("Files This Flow &Reads…", None,
                                     lambda: files_read.show(self))
        self.action_what_changed = act("What &Changed…", None,
                                       self.what_changed.show)
        self.action_ai_settings = act("AI Assistant &Settings…", None,
                                      self._show_ai_settings)
        self.action_flo = act("&Flo Assistant", QKeySequence("Ctrl+Shift+A"),
                              self.toggle_flo)
        self.action_secrets = act("Sec&rets…", None, self._show_secrets)
        self.action_theme_editor = act("&Theme Customiser…", None,
                                       self._show_theme_editor)

        file_menu = self._menu_root.addMenu("&File")
        for action in (self.action_new, self.action_open, self.action_save,
                       self.action_save_as, self.action_export_workflow):
            file_menu.addAction(action)
        self._recent_menu = file_menu.addMenu("Open &Recent")
        self._rebuild_recent_menu()
        file_menu.aboutToShow.connect(self._rebuild_recent_menu)
        self.recent_files.changed.connect(self._note_recent_menu)
        self._build_examples_menu(file_menu)
        file_menu.addAction(self.action_start_screen)
        file_menu.addSeparator()
        file_menu.addAction(self.action_desktop_shortcut)
        file_menu.addSeparator()
        file_menu.addAction(self.action_quit)

        edit_menu = self._edit_menu = self._menu_root.addMenu("&Edit")
        for action in (self.action_undo, self.action_redo):
            edit_menu.addAction(action)
        edit_menu.addSeparator()
        for action in (self.action_cut, self.action_copy, self.action_paste,
                       self.action_duplicate, self.action_rename,
                       self.action_bypass, self.action_select_all):
            edit_menu.addAction(action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.action_find_node)
        edit_menu.addAction(self.action_add_frame)
        self._build_shape_menu(edit_menu)
        align_menu = self._align_menu = edit_menu.addMenu("Align")
        for action in (self.action_align_left, self.action_align_top,
                       self.action_dist_h, self.action_dist_v):
            align_menu.addAction(action)

        run_menu = self._menu_root.addMenu("&Run")
        for action in (self.action_run, self.action_run_selected,
                       self.action_cancel, self.action_next_stopped):
            run_menu.addAction(action)
        run_menu.addSeparator()
        run_menu.addAction(self.action_schedule)
        run_menu.addSeparator()
        for action in (self.action_reset_selected_caches,
                       self.action_reset_caches):
            run_menu.addAction(action)

        tools_menu = self._menu_root.addMenu("&Tools")
        tools_menu.addAction(self.action_stats)
        tools_menu.addAction(self.action_settings)
        tools_menu.addSeparator()
        tools_menu.addAction(self.action_packages)
        tools_menu.addAction(self.action_weblibs)
        tools_menu.addAction(self.action_node_packs)
        tools_menu.addAction(self.action_requirements)
        tools_menu.addAction(self.action_files_read)
        tools_menu.addAction(self.action_what_changed)
        self._build_dates_menu(tools_menu)
        tools_menu.addAction(self.action_flo)
        tools_menu.addAction(self.action_ai_settings)
        tools_menu.addAction(self.action_secrets)
        tools_menu.addAction(self.action_theme_editor)

        section["name"] = "View"
        view_menu = self._menu_root.addMenu("&View")
        self.action_toggle_panels = act(
            "Hide All Panels", QKeySequence("Ctrl+Shift+H"),
            self.toggle_all_panels)
        view_menu.addAction(self.action_toggle_panels)
        # the label has to say which way the toggle goes, and the panels can
        # be collapsed by dragging their own edge away without this ever firing
        view_menu.aboutToShow.connect(self._sync_toggle_panels_action)
        if self._custom_frame:
            self.action_titlebar_shortcuts = QAction(
                "Shortcuts on Title-Bar Buttons", self)
            self.action_titlebar_shortcuts.setCheckable(True)
            self.action_titlebar_shortcuts.setChecked(self.settings.value(
                "window/titlebar_shortcuts", True, type=bool))
            self.action_titlebar_shortcuts.toggled.connect(
                self._set_titlebar_shortcuts)
            view_menu.addAction(self.action_titlebar_shortcuts)
        self._theme_menu = view_menu.addMenu("&Theme")
        self._theme_menu.aboutToShow.connect(self._fill_theme_menu)
        view_menu.addSeparator()
        for dock in self.findChildren(QDockWidget):
            view_menu.addAction(dock.toggleViewAction())

        section["name"] = "Help"
        self.action_docs = act("&Documentation", Qt.Key_F1, self._show_docs)
        self.action_github = act("flograph on &GitHub", None, self._open_github)
        help_menu = self._menu_root.addMenu("&Help")
        help_menu.addAction(self.action_docs)
        help_menu.addSeparator()
        help_menu.addAction(self.action_github)

        # GPU-Accelerated Canvas lives in Tools > Settings… (SettingsDialog),
        # not directly in a menu — this QAction is just its state/signal
        # holder, reused as-is by the dialog's checkbox.
        self.action_gpu_viewport = QAction("GPU-Accelerated Canvas (experimental)", self)
        self.action_gpu_viewport.setCheckable(True)
        self.action_gpu_viewport.setToolTip(
            "Render the canvas through an OpenGL viewport instead of "
            "software rasterizing — off by default. If a card (figure, "
            "table, webview) looks wrong after enabling, switch it back "
            "off here; it also falls back on its own if this machine "
            "can't actually provide GL.")
        self.action_gpu_viewport.setChecked(
            self.settings.value("canvas/gpu_viewport", False, type=bool))
        self.action_gpu_viewport.toggled.connect(self._on_gpu_viewport_toggled)
        self._apply_gpu_viewport_setting()

        self._build_window_chrome()
        self.app_view.sync()

    def _build_window_chrome(self) -> None:
        """The run actions plus (with a custom frame) our title bar. Native
        frame: a plain toolbar carries the run actions, exactly as before."""
        self._run_toolbar = None
        if self._custom_frame:
            self._title_bar = window_frame.TitleBar(self, self._menu_root)
            self.app_view.bar.move_up(self._title_bar)
            self.setMenuWidget(self._title_bar)
            self._frameless = window_frame.FramelessResizer(
                self, self._title_bar)
            # Windows only: hand snapping / tiling back to the OS. Qt's
            # frameless window drops the styles the DWM needs to offer it,
            # so the edge-drag / drag-to-top / Snap-Assist gestures do
            # nothing until we put them back. No-op elsewhere.
            self._win_snap = win_frame.enable_windows_snap(
                self, self._title_bar, window_frame.RESIZE_MARGIN)
            self._title_bar.set_compact(self.settings.value(
                "window/titlebar_compact", False, type=bool))
            self._title_bar.set_show_shortcuts(self.settings.value(
                "window/titlebar_shortcuts", True, type=bool))
            self._title_bar.refresh_title()
        else:
            toolbar = QToolBar("Main", self)
            toolbar_style.style_toolbar(toolbar)
            self.addToolBar(toolbar)
            toolbar.addWidget(self.app_view.add_switch(ViewSwitch()))
            toolbar.addSeparator()
            for action in (self.action_run, self.action_run_selected,
                           self.action_cancel):
                toolbar.addAction(action)
            toolbar.addSeparator()
            toolbar.addAction(self.action_reset_selected_caches)
            toolbar.addAction(self.action_reset_caches)
            self._clock_action = toolbar.addAction("")
            self._clock_action.setVisible(False)
            self._clock_action.triggered.connect(self._show_schedule)
            self._run_toolbar = toolbar

    def show_schedule_clock(self, light: str, tip: str) -> None:
        """The clock of a flow with a schedule, in the colour of its last run.
        Without a `light` there is none."""
        title_bar = getattr(self, "_title_bar", None)
        if title_bar is not None:
            title_bar.set_schedule(light, tip)
        elif self._run_toolbar is not None:
            self._clock_action.setVisible(bool(light))
            self._clock_action.setIcon(window_frame.schedule_icon(light))
            self._clock_action.setToolTip(tip)

    def _show_schedule(self) -> None:
        """Run ▸ Schedule: at the open flow, or at the list where there is
        none on show."""
        self.schedules.show(all_of_them=self.front_page_visible)

    def schedules_enabled(self) -> bool:
        """Settings ▸ General ▸ Schedules. Off by default: each one puts a
        task into Windows, and many a work computer doesn't allow that."""
        return self.schedules.on

    def set_schedules_enabled(self, enabled: bool) -> None:
        """Turn the ways in to schedules on or off together: Run ▸ Schedule,
        the button on a report page, the clock in the title bar and what the
        start screen says. They can't go while a flow has a schedule on this
        PC, since that would go on running with nothing here to stop it."""
        why_not = "" if enabled else self.schedules.why_not_off()
        if not why_not:
            self.settings.setValue(schedule_watch.ON, bool(enabled))
        self._show_schedules_or_not()
        if self.schedules.on and not enabled and not why_not:
            why_not = self.schedules.why_not_off()  # one has just been made
        dialog = self._settings_dialog
        if dialog is not None and self.schedules.on != bool(enabled):
            QTimer.singleShot(0, lambda: dialog.refresh_from(self))
        if why_not:
            QMessageBox.information(
                dialog if dialog is not None and dialog.isVisible() else self,
                "Schedules", why_not)
            self.schedules.show(all_of_them=True)

    def _show_schedules_or_not(self) -> None:
        on = self.schedules.settle()
        dialog = self._settings_dialog      # its tick says the same
        if dialog is not None and on != self.action_schedule.isEnabled():
            QTimer.singleShot(0, lambda: dialog.refresh_from(self))
        self.action_schedule.setVisible(on)
        self.action_schedule.setEnabled(on)
        for page in self._dashboard_pages.values():
            if hasattr(page, "set_schedule_shown"):     # a report page
                page.set_schedule_shown(on)

    def _recent_files_existing(self) -> list[str]:
        """Recent workflow paths, without those known to be gone — for the
        start screen, the title bar's project switcher and the Open Recent
        menu. They are looked for from now on (ui/recent_files)."""
        return self.recent_files.listed(self._recent_files())[:MAX_RECENT]

    def set_custom_frame(self, enabled: bool) -> None:
        """Stored now, applied at next launch — swapping the window flags and
        re-parenting the whole menu tree live is not worth the fragility."""
        self.settings.setValue("window/custom_frame", bool(enabled))
        self.show_status(
            "Custom window frame — restart flograph to apply", 5000)

    def set_titlebar_compact(self, compact: bool) -> None:
        """Icon-only title-bar buttons. Applies at once — no restart.
        Reached from Settings and the title bar's right-click menu."""
        self.settings.setValue("window/titlebar_compact", bool(compact))
        title_bar = getattr(self, "_title_bar", None)
        if title_bar is not None:
            title_bar.set_compact(bool(compact))
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            QTimer.singleShot(
                0, lambda: self._settings_dialog.refresh_from(self))

    def _set_titlebar_shortcuts(self, show: bool) -> None:
        """Show/hide the (F5)/(F6)/(Esc) suffixes on the title-bar run
        buttons. Reached from the View menu and the title bar's own
        right-click menu, so it keeps the View action's tick in step."""
        self.settings.setValue("window/titlebar_shortcuts", bool(show))
        action = getattr(self, "action_titlebar_shortcuts", None)
        if action is not None and action.isChecked() != bool(show):
            action.blockSignals(True)
            action.setChecked(bool(show))
            action.blockSignals(False)
        title_bar = getattr(self, "_title_bar", None)
        if title_bar is not None:
            title_bar.set_show_shortcuts(bool(show))

    def set_snap_enabled(self, enabled: bool) -> None:
        self.snap_enabled = enabled
        self.settings.setValue("snap/enabled", enabled)
        self._apply_snap_settings()

    def set_grid_step(self, step: float) -> None:
        self.grid_step = step
        self.settings.setValue("snap/step", step)
        self._apply_snap_settings()

    def set_grid_visible(self, visible: bool) -> None:
        """Draw (or hide) the background grid on the canvas and every
        dashboard page. Snapping is a separate setting and is left alone."""
        self.grid_visible = visible
        self.settings.setValue("grid/visible", visible)
        self._apply_snap_settings()

    def set_minimap_enabled(self, enabled: bool) -> None:
        self.minimap_enabled = enabled
        self.settings.setValue("canvas/minimap_enabled", enabled)
        # a frame's tab keeps it put away: it maps the whole flow, and
        # clicking it would pan out to what the tab is there to hide
        self.view.minimap.setVisible(enabled and self.view.fence_frame is None)

    def _remember_minimap_collapsed(self, collapsed: bool) -> None:
        """The map's own corner toggle folded or opened it: keep that for
        the next start, as the Settings toggle keeps on/off."""
        self.settings.setValue("canvas/minimap_collapsed", collapsed)

    def set_minimap_collapsed(self, collapsed: bool) -> None:
        self.view.minimap.set_collapsed(collapsed)
        self._remember_minimap_collapsed(collapsed)

    def set_shape_rail_enabled(self, enabled: bool) -> None:
        """Show the Miro-style shape tool rail over the model canvas. Off by
        default; the Edit menu and canvas right-click add shapes either way."""
        self.shape_rail_enabled = enabled
        self.settings.setValue("canvas/shape_rail", enabled)
        self.view.set_shape_rail_enabled(enabled)

    def set_port_labels_enabled(self, enabled: bool) -> None:
        """Canvas-wide: float every port's name beside its pin. Nodes that
        have been toggled on their own keep their own setting."""
        self.port_labels_enabled = enabled
        self.settings.setValue("canvas/port_labels", enabled)
        self.scene.set_port_labels_enabled(enabled)

    def set_flow_pins_enabled(self, enabled: bool) -> None:
        """Canvas-wide: show every node's flow pins, the ones an order edge
        joins. Nodes that have been set on their own keep their own setting,
        and a pin with a wire on it is drawn either way."""
        self.flow_pins_enabled = enabled
        self.settings.setValue("canvas/flow_pins", enabled)
        self.scene.set_flow_pins_enabled(enabled)

    def set_double_click_action(self, action: str) -> None:
        """What a plain double-click on a node's body opens: "properties",
        "code" or "rename"."""
        self.double_click_action = action
        self.settings.setValue("canvas/double_click_action", action)

    def set_reveal_ports_key(self, key: int) -> None:
        """Which key, held over the canvas, floats every port's name."""
        self.reveal_ports_key = int(key)
        self.settings.setValue("canvas/reveal_ports_key", int(key))
        self.view.set_reveal_ports_key(int(key))

    def set_scrollbars_enabled(self, enabled: bool) -> None:
        """Show the canvas scroll bars, on the main view and every
        dashboard page's view."""
        self.scrollbars_enabled = enabled
        self.settings.setValue("canvas/scrollbars", enabled)
        views = [self.view] + [page.view for page in self._canvas_pages()]
        for view in views:
            view.set_scrollbars_enabled(enabled)

    def set_rubber_band_mode(self, mode: str) -> None:
        """Whether a drag-select catches what it touches or only what it
        fully contains, on the main view and every dashboard page's view."""
        self.rubber_band_mode = mode
        self.settings.setValue("canvas/rubber_band_mode", mode)
        views = [self.view] + [page.view for page in self._canvas_pages()]
        for view in views:
            view.set_rubber_band_mode(mode)

    def set_rubber_band_invert_key(self, name: str) -> None:
        """Which modifier, held as the drag starts, gets the other mode for
        that one drag."""
        self.rubber_band_invert_key = name
        self.settings.setValue("canvas/rubber_band_invert_key", name)
        views = [self.view] + [page.view for page in self._canvas_pages()]
        for view in views:
            view.set_rubber_band_invert_key(name)

    def set_left_drag_mode(self, mode: str) -> None:
        """Whether a left-drag on empty canvas draws a selection band or
        moves the canvas, on the main view and every dashboard page's."""
        self.left_drag_mode = mode
        self.settings.setValue("canvas/left_drag_mode", mode)
        views = [self.view] + [page.view for page in self._canvas_pages()]
        for view in views:
            view.set_left_drag_mode(mode)

    def set_wheel_action(self, action: str) -> None:
        """Whether a plain wheel tick zooms or scrolls, on the main view and
        every dashboard page's."""
        self.wheel_action = action
        self.settings.setValue("canvas/wheel_action", action)
        views = [self.view] + [page.view for page in self._canvas_pages()]
        for view in views:
            view.set_wheel_action(action)

    def set_cache_compression_enabled(self, enabled: bool) -> None:
        """Whether saving zlib-compresses the cache side-car's blobs.

        Read at the moment a save starts, so flipping it mid-session applies
        to the next save; blobs already on disk keep whatever era wrote them,
        and load_blob sniffs each one, so nothing needs migrating."""
        self.cache_compression_enabled = bool(enabled)
        self.settings.setValue("saving/compress_cache", bool(enabled))

    def set_compact_nodes(self, enabled: bool) -> None:
        """Canvas-wide: draw plain nodes as a fixed square with the name
        above, rather than the wide labelled box. Cards keep their size —
        their content is the point of them."""
        self.compact_nodes = enabled
        self.settings.setValue("canvas/compact_nodes", enabled)
        self.scene.set_compact_nodes(enabled)

    def _build_dates_menu(self, tools_menu: QMenu) -> None:
        """Tools: the flow's date order, as the Properties panel has it while
        no node is selected (properties/flow_panel.py)."""
        menu = self._dates_menu = tools_menu.addMenu(
            "&Dates Like 03/04/2026 Are")
        group = QActionGroup(menu)
        for order, text in flow_panel.ORDERS.items():
            action = group.addAction(menu.addAction(text))
            action.setCheckable(True)
            action.setData(order)
            action.triggered.connect(
                lambda _checked=False, order=order: flow_panel.choose_order(
                    self.graph, self.undo_stack, order))
        menu.aboutToShow.connect(lambda: [
            action.setChecked(action.data() == flow_panel.order_of(self.graph))
            for action in group.actions()])

    def _fill_theme_menu(self) -> None:
        """View ▸ Theme: one tick-one-of list. Rebuilt each time it opens,
        because a theme file dropped into the user folder should be there
        without a restart."""
        menu = self._theme_menu
        menu.clear()
        for old in menu.findChildren(QActionGroup):
            old.deleteLater()
        group = QActionGroup(menu)
        group.setExclusive(True)
        for pref in theme.theme_prefs():
            action = menu.addAction(theme.theme_label(pref))
            action.setCheckable(True)
            action.setChecked(pref == self.theme_pref)
            group.addAction(action)
            action.triggered.connect(
                lambda _checked=False, p=pref: self.set_theme_pref(p))
        menu.addSeparator()
        menu.addAction(self.action_theme_editor)

    def set_theme_pref(self, pref: str) -> None:
        """Switch the chrome between light, dark and following the OS.

        Live: the app palette and stylesheet are re-applied and Qt
        re-polishes every open widget, canvas included. `pref` is "system"
        or the name of any theme `theme.theme_prefs()` lists.
        """
        if pref not in theme.theme_prefs():
            return
        self.theme_pref = pref
        self.settings.setValue("appearance/theme", pref)
        app = QApplication.instance()
        if app is not None:
            theme.apply_theme(app, pref)
        label = ("following the system" if pref == "system"
                 else theme.theme_label(pref))
        self.show_status(f"Theme: {label}.", 3000)

    def _on_app_theme_changed(self) -> None:
        """The palette and the canvas colours have just been swapped. What
        paints from them at paint time needs only a repaint; what was drawn
        once into a pixmap (the toolbar glyphs) has to be drawn again."""
        for action, kind in (
                (self.action_run, "run_all"),
                (self.action_run_selected, "run_selected"),
                (self.action_cancel, "cancel"),
                (self.action_reset_caches, "reset_caches"),
                (self.action_reset_selected_caches, "reset_caches")):
            action.setIcon(toolbar_style.toolbar_icon(kind))
        toolbar = self.findChild(QToolBar, "toolbar_main")
        if toolbar is not None:
            toolbar.setStyleSheet(toolbar_style._stylesheet())
        self._repaint_tinted()
        for view in [self.view] + [p.view for p in self._canvas_pages()]:
            for item in view.scene().items():
                restyle = getattr(item, "restyle", None)
                if callable(restyle):
                    restyle()           # a tile re-resolves its look
                relayout = getattr(item, "relayout_geometry", None)
                if callable(relayout):
                    relayout()          # a node takes the theme's sizes
                shadow = getattr(item, "_shadow", None)
                if shadow is not None:
                    shadow.setVisible(bool(theme.style("node_shadow")))
                mode = item.cacheMode()
                if mode != QGraphicsItem.NoCache:
                    # a cached item is a picture of the old colours:
                    # update() alone repaints from it
                    item.setCacheMode(QGraphicsItem.NoCache)
                    item.setCacheMode(mode)
            view.scene().update()

    def _on_system_color_scheme_changed(self, _scheme=None) -> None:
        """The OS flipped light/dark. Only act if we are meant to follow it."""
        if self.theme_pref != "system":
            return
        app = QApplication.instance()
        if app is not None:
            theme.apply_theme(app, "system")

    def set_tints(self, soft: float, strong: float) -> None:
        """Retune how strongly user-picked colours are muted against the
        theme, and repaint everything that renders one."""
        self.tint_soft, self.tint_strong = soft, strong
        self.settings.setValue("canvas/tint_soft", soft)
        self.settings.setValue("canvas/tint_strong", strong)
        theme.set_tints(soft, strong)
        self._repaint_tinted()

    def _repaint_tinted(self) -> None:
        """Node cards and the minimap live on the canvas; the page tabs are a
        plain widget. Both have to be told, or half the window keeps the old
        muting until something else happens to invalidate it."""
        views = [self.view] + [page.view for page in self._canvas_pages()]
        for view in views:
            view.viewport().update()
        self.view.minimap.update()
        self.page_bar.update()

    def _apply_snap_settings(self) -> None:
        """Push the current snap toggle/step and grid visibility onto every
        scene and repaint so the grid redraws at the new resolution. Applies
        to node/frame moves and resizes on the canvas and dashboard tiles."""
        views = [self.view]
        scenes = [self.scene]
        for page in self._canvas_pages():
            scenes.append(page.scene)
            views.append(page.view)
        for scene in scenes:
            scene.snap_enabled = self.snap_enabled
            scene.grid_step = self.grid_step
            scene.grid_visible = self.grid_visible
        for view in views:
            view.viewport().update()

    @staticmethod
    def _set_canvas_viewport(view, use_gl: bool) -> None:
        view.setViewport(QOpenGLWidget() if use_gl else QWidget())

    def _on_gpu_viewport_toggled(self, checked: bool) -> None:
        self.settings.setValue("canvas/gpu_viewport", checked)
        self._apply_gpu_viewport_setting()
        # the window is already on screen by the time a user can click this
        # menu action, so a real paint (and thus a GL context, if any) is
        # only ever a repaint() away — safe to verify right now.
        if checked and self.isVisible():
            self._verify_gpu_viewport_soon()

    def contextMenuEvent(self, event) -> None:
        """The outer window's own right-click menu is Qt's list of docks —
        and it lists the dock host's too, so a stray event here opens
        "Node Library, Code, …" just as one reaching the dock host would.
        What lands here is anything outside the dock host: the page bar's
        row, the strips around a page. Locking a page from its tab's menu
        hides the page's side panels and moves what is under the pointer,
        and the menu's leftover right-click (ui/menu_guard) came out here —
        the one window the guard had missed."""
        from . import menu_guard
        if menu_guard.stray(event) or self.app_view.on:
            event.accept()
            return
        super().contextMenuEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # A GL context is only created on first paint, so verifying a
        # persisted-on setting has to wait for the window to actually be
        # shown — checking during __init__ would see no context yet on a
        # perfectly capable machine and wrongly conclude GL is unavailable.
        if not self._gpu_viewport_checked_on_show:
            self._gpu_viewport_checked_on_show = True
            if self.action_gpu_viewport.isChecked():
                self._verify_gpu_viewport_soon()
        if not self._update_checked_on_show:
            self._update_checked_on_show = True
            # deferred so it never competes with the first paint; the check
            # itself is opt-in and no-ops unless a day has passed
            QTimer.singleShot(4000, lambda: update_check.maybe_check_on_startup(self))
            # which scheduled runs went wrong while no window was open
            QTimer.singleShot(4000, lambda: self.schedules.look(tell=True))

    def _apply_gpu_viewport_setting(self) -> None:
        """Push the GPU-viewport toggle onto every canvas view (modeling
        canvas + dashboard pages). Swaps the viewport widget only — whether
        it actually took effect is confirmed separately, see
        _verify_gpu_viewport_soon, since that requires the window to be
        visible. If setViewport itself raises, revert immediately: an
        environment that can't even construct a GL widget should never get
        stuck with a broken canvas just because the setting was on from a
        previous session."""
        enabled = self.action_gpu_viewport.isChecked()
        views = [self.view] + [page.view for page in self._canvas_pages()]
        try:
            for view in views:
                self._set_canvas_viewport(view, enabled)
        except Exception:
            self.action_gpu_viewport.blockSignals(True)
            self.action_gpu_viewport.setChecked(False)
            self.action_gpu_viewport.blockSignals(False)
            self.settings.setValue("canvas/gpu_viewport", False)
            for view in views:
                self._set_canvas_viewport(view, False)
        # setViewport() installs a brand new viewport widget, which lands on
        # top of the minimap (a sibling overlay, not a viewport child) in
        # stacking order — without this it's invisible behind the viewport
        # every time this runs, including the unconditional startup call.
        self.view.minimap.raise_()
        if self.view._shape_rail is not None:
            self.view._shape_rail.raise_()

    def _verify_gpu_viewport_soon(self) -> None:
        """Force a synchronous paint (so a QOpenGLWidget viewport actually
        gets the chance to create its context via initializeGL) before
        checking it a tick later."""
        self.view.viewport().repaint()
        QTimer.singleShot(0, self._verify_gpu_viewport)

    def _verify_gpu_viewport(self) -> None:
        """Confirms the main view actually got a working GL context
        (headless/software-only setups silently fail to, without raising)
        and falls back to the raster viewport if not. This only catches
        "no GL at all" — visual glitches from a GL viewport compositing the
        embedded proxy widgets (figure/table/webview cards) incorrectly, if
        any, aren't detectable this way; that's why the setting stays opt-in
        rather than a guarantee nothing can go wrong."""
        if not self.action_gpu_viewport.isChecked():
            return  # toggled off again before this fired
        viewport = self.view.viewport()
        context = viewport.context() if isinstance(viewport, QOpenGLWidget) else None
        if context is not None and context.isValid():
            return
        self.action_gpu_viewport.setChecked(False)  # -> reverts + persists off
        self.show_status(
            "GPU acceleration isn't available here — reverted to standard "
            "rendering.", 6000)

    # ------------------------------------------------------------ statistics

    def set_stats_bar_enabled(self, enabled: bool) -> None:
        self.stats_bar_enabled = enabled
        self.settings.setValue("stats/bar_enabled", enabled)
        self.resource_monitor.bar.setVisible(enabled)

    def set_stats_sampling_enabled(self, enabled: bool) -> None:
        self.stats_sampling_enabled = enabled
        self.settings.setValue("stats/sampling_enabled", enabled)
        self.engine.sampling_enabled = enabled

    def set_stats_history_limit(self, limit: int) -> None:
        self.stats_history_limit = limit
        self.settings.setValue("stats/history_limit", limit)
        self.engine.history.set_limit(limit)

    def set_engine_max_workers(self, workers: int) -> None:
        """How many nodes may run at once; 0 means let the engine decide.

        Takes effect on the next run rather than the one in flight — the plan
        a run is working through was built and seeded against a limit, and
        moving it underneath would be changing the rules mid-game for no gain
        the user can see.
        """
        self.engine_max_workers = workers
        self.settings.setValue("engine/max_workers", workers)
        self.engine.max_workers = workers

    def _apply_stats_settings(self) -> None:
        self.resource_monitor.bar.setVisible(self.stats_bar_enabled)
        self.engine.sampling_enabled = self.stats_sampling_enabled
        self.engine.history.set_limit(self.stats_history_limit)
        self.engine.max_workers = self.engine_max_workers

    # -------------------------------------------------------- zoom-out LOD

    def set_lod_enabled(self, enabled: bool) -> None:
        self.lod_enabled = enabled
        self.settings.setValue("canvas/lod_enabled", enabled)
        self._apply_lod_settings()

    def set_lod_threshold(self, threshold: float) -> None:
        self.lod_threshold = threshold
        self.settings.setValue("canvas/lod_threshold", threshold)
        self._apply_lod_settings()

    def _apply_lod_settings(self) -> None:
        """Push lod_enabled/lod_threshold onto every scene that supports the
        LOD protocol and re-apply immediately against the current zoom, so a
        Settings-dialog change takes effect without needing to zoom. Only
        NodeGraphScene (the modeling canvas) implements it — DashboardScene
        (report pages) shows tiles, not nodes, and has no LOD concept."""
        scenes = [self.scene] + [page.scene for page in self._canvas_pages()]
        for scene in scenes:
            if not hasattr(scene, "refresh_lod_settings"):
                continue
            scene.lod_enabled = self.lod_enabled
            scene.lod_threshold = self.lod_threshold
            scene.refresh_lod_settings()

    def _smart_edit(self, what: str, canvas_fn) -> None:
        """An Edit command goes to the text box or the table with the
        keyboard, and to the canvas when that is what it is for."""
        from .edit_commands import taken
        if taken(self, what):
            return
        # A param edit still waiting on the typing timer has not reached the
        # undo stack yet, so undoing now would step over it and revert
        # whatever came before instead.
        self.params_panel.flush_pending()
        canvas_fn()

    @staticmethod
    def _take_in_typing() -> None:
        """Have the box with the keyboard hand over what is typed in it, on a
        card or a tile too. A table's cell, a number and most text boxes only
        do so as they lose the keyboard, so it is taken away and given back:
        without it the next Backspace would be for the step on the canvas.
        """
        import shiboken6
        from PySide6.QtWidgets import (QAbstractSpinBox, QComboBox,
                                       QPlainTextEdit)

        from .canvas.node_item import CardTextEditor
        from .edit_commands import keyboard_widget
        from .spreadsheet import SpreadsheetView
        box = back = keyboard_widget()
        if isinstance(box, CardTextEditor):
            return      # it would close; _take_in_edits asks it for its text
        if not isinstance(box, (QAbstractSpinBox, QComboBox, QLineEdit,
                                QPlainTextEdit)):
            return
        while back is not None and not isinstance(back, SpreadsheetView):
            back = back.parentWidget()
        back = back or box      # a cell's box is gone once it is taken in
        holder = QApplication.focusWidget()     # for a card or tile, the view
        holder.clearFocus()
        for widget in (holder, back):
            if shiboken6.isValid(widget) and widget.isVisible():
                widget.setFocus()

    def _take_in_edits(self) -> None:
        """Have the flow hold what is still being typed. F5 and Ctrl+S don't
        touch focus on their own, so without this a run or a save silently
        goes by the value from before."""
        self._take_in_typing()
        # An open note stays open while another program is in front, and no
        # box has the keyboard then.
        for item in self.scene.node_items.values():
            if item._note_editor_widget is not None:
                item._note_editor_widget.take_in()
        # Same hazard, different editor: a text param is held back until
        # typing pauses, so hitting F5 mid-word would otherwise run against
        # the value as it was one keystroke ago. Floating node windows carry
        # their own params panel and the same debounce, so they get the same
        # treatment — a run started from the main window must see what was
        # typed in one of them.
        self.params_panel.flush_pending()
        for window in list(self._node_windows.values()):
            window.flush_pending()

    def _flush_pending_edits(self) -> None:
        """Before a run: take in what is being typed, and say what is held
        back on purpose."""
        self._take_in_edits()
        # A Table holding edits until Submit runs on what was last
        # submitted — on purpose, but it should not look like the edits
        # were lost, so say so.
        from .spreadsheet.binding import has_draft
        held = [n.label for n in self.graph.nodes.values()
                if card_kind(n) == "grid" and has_draft(n)]
        if held:
            names = ", ".join(f"‘{name}’" for name in held[:3])
            self.show_status(
                f"{names} {'has' if len(held) == 1 else 'have'} edits not "
                "submitted — this run uses the table as last submitted. "
                "Press Submit (F9) on the table to send them on.", 8000)
            return
        # ...and an input control holding a change until Apply, likewise
        from flograph.core.control_apply import held_controls
        waiting = [self.graph.nodes[i].label for i in held_controls(self.graph)]
        if waiting:
            names = ", ".join(f"‘{name}’" for name in waiting[:3])
            self.show_status(
                f"{names} {'has a change' if len(waiting) == 1 else 'have changes'}"
                " not applied — this run uses the value as last applied.", 8000)

    def _on_memory_pressure(self, message: str) -> None:
        """Said once, when the project becomes the reason memory is tight.

        A run is when this matters most and it used to be when it was
        dropped: the status line is busy saying what is running, so the
        message was thrown away rather than shown. It is carried into the run
        line instead — the one moment the user is watching that line is the
        moment the flow is filling the machine up.
        """
        self._run_pressure_note = message
        self._mark_heavy_nodes(bool(message))
        if self.engine.active:
            self._update_run_status()
            return
        if message:
            self._show_until_a_run(message, 15000)

    def _on_disk_pressure(self, message: str) -> None:
        """Said once when the project's drive is running out of room.

        Same plumbing as memory pressure — carried on the run line during a
        run rather than dropped — but with no canvas marks: memory names the
        nodes to act on, disk has no per-node answer."""
        self._disk_note = message
        if self.engine.active:
            self._update_run_status()
            return
        if message:
            self._show_until_a_run(message, 15000)

    def _mark_heavy_nodes(self, under_pressure: bool) -> None:
        """Amber the few steps holding the most, or clear every mark.

        The status bar can say memory is short; only the canvas can say
        *which step*, and that is the part somebody can act on without
        knowing how the app works — it is the node to put a Max rows on, or
        to filter earlier. Marks are cleared wholesale rather than tracked,
        because the heaviest set changes as the flow runs and a stale badge
        on a node that is no longer heavy is worse than no badge.
        """
        heavy = set()
        if under_pressure:
            heavy = {nid for nid, _ in self.engine.cache.heaviest(3)}
        for node_id, item in self.scene.node_items.items():
            item.set_heavy(node_id in heavy)

    # ----------------------------------------------------------- run status

    def _run_begin(self) -> None:
        """A run started. Stands until the first node claims the floor,
        which is a moment away — the plan is already built by now."""
        self._run_index = 0
        self._run_total = 0
        self._run_fraction = 0.0
        self._run_node_label = ""
        self._run_node_started = time.monotonic()
        self._run_inflight.clear()
        self._run_last_output = time.monotonic()
        self._run_had_output = False
        self._run_prior = None
        self._run_bar.setValue(0)
        self._run_bar.show()
        self._run_tick.start()
        self._show_run_line("Running…")

    def _run_node_begin(self, node_id: str, label: str,
                        index: int, total: int) -> None:
        self._run_node_label = label
        self._run_index = index
        self._run_total = total
        self._run_fraction = 0.0
        self._run_node_started = time.monotonic()
        self._run_inflight[node_id] = self._run_node_started
        self._run_last_output = self._run_node_started
        self._run_had_output = False
        # What it cost last time it finished, if it has this session. Turns
        # "this is taking a while" into "this is taking longer than usual".
        self._run_prior = self.engine.history.last_wall_time(node_id)
        self._update_run_status()

    def _run_node_end(self, node_id: str) -> None:
        """A node left the floor. Whoever is still on it keeps the line."""
        self._run_inflight.pop(node_id, None)
        if len(self._run_inflight) == 1:
            # Back to a single node: name it again, and start its stopwatch
            # from when *it* started rather than from now.
            remaining = next(iter(self._run_inflight))
            node = self.graph.nodes.get(remaining)
            if node is not None:
                self._run_node_label = node.label
                self._run_node_started = self._run_inflight[remaining]
                self._run_prior = self.engine.history.last_wall_time(remaining)
                self._run_fraction = node.progress
        self._update_run_status()

    def _show_run_line(self, line: str) -> None:
        """What the run is doing, unless something else was said a moment
        ago: written over every half second, nobody could read it."""
        if time.monotonic() >= self._status_stands_until:
            self.show_status(line)

    def _show_until_a_run(self, message: str, timeout: int) -> None:
        """Say what the line of a run may replace at once: how the last run
        ended, or a warning that the line itself carries on."""
        self.show_status(message, timeout)
        self._status_stands_until = 0.0

    def _run_end(self) -> None:
        self._run_tick.stop()
        self._run_bar.hide()
        self._run_node_label = ""
        self._run_inflight.clear()

    def _update_run_status(self) -> None:
        """Compose the one line that says what the run is doing.

        Nodes can run several at a time, and a line naming one of them would
        be picking a favourite — so it names a node only while that is
        unambiguous, and counts them otherwise. The per-node detail (its
        fraction, what it usually costs) goes with the name: attached to a
        count it would be describing something the line has not identified.
        """
        if not self._run_node_label and not self._run_pressure_note \
                and not self._disk_note:
            return
        concurrent = len(self._run_inflight)
        reading = self.app_view.on      # by somebody who knows of no nodes
        if concurrent > 1:
            # Elapsed for the run's oldest node, not the newest: with several
            # in flight, the one worth timing is the one that has been going
            # longest — it is the one that might be stuck.
            elapsed = time.monotonic() - min(self._run_inflight.values())
            parts = [f"Running {self._node_names(list(self._run_inflight))}"
                     if reading else f"Running {concurrent} nodes"]
        elif self._run_node_label:
            elapsed = time.monotonic() - self._run_node_started
            parts = [f"Running {self._run_node_label}"]
        else:
            # Nothing has claimed the floor yet, but there is a pressure note
            # to carry — the line exists for that alone rather than saying
            # "Running" and naming nobody.
            elapsed = 0.0
            parts = []
        if self._run_total:
            parts.append(f"{'' if reading else 'node '}{self._run_index} of "
                         f"{self._run_total}")
        if self._run_fraction and concurrent <= 1:
            parts.append(f"{self._run_fraction:.0%}")
        # Only once it has been going long enough to be worth timing —
        # a stopwatch on a step that takes 200ms is noise.
        if elapsed >= 1.0:
            timing = format_seconds(elapsed)
            if self._run_prior and concurrent <= 1:
                timing += f" (usually {format_seconds(self._run_prior)})"
            parts.append(timing)
        quiet = time.monotonic() - self._run_last_output
        if quiet >= QUIET_NODE_AFTER_S:
            # flograph issue #38: a node that hangs looks exactly like a node that
            # is merely slow. Saying it has gone silent, and that Cancel
            # exists, is the difference between the two.
            stop = "Stop ends it" if reading else "Cancel to stop it"
            if not self._run_had_output:
                # never said anything, so the elapsed time above already is
                # the silence — printing the same number twice reads badly
                parts.append(f"no output yet — {stop}")
            else:
                parts.append(f"quiet for {format_seconds(quiet)} — {stop}")
        if self._run_pressure_note:
            # Last, so it never pushes the thing the user asked for off the
            # front of the line, but present — this used to be dropped during
            # a run, which is the one time it is worth saying.
            parts.append(self._run_pressure_note)
        if self._disk_note:
            parts.append(self._disk_note)
        self._show_run_line("  ·  ".join(parts))
        completion = self._run_completion()
        self._run_bar.setValue(int(100 * completion))
        title_bar = getattr(self, "_title_bar", None)
        if title_bar is not None:
            title_bar.set_run_progress(completion)

    def _run_completion(self) -> float:
        """How far through the plan the run is, 0..1.

        Nodes already finished, plus however far the current one says it
        is. The total is the plan as built, so a run that prunes a failed
        branch can finish ahead of the bar rather than behind it.

        Finished is "started minus still running", which with one node in
        flight is the index behind it and with several is the only honest
        count — the highest index started says nothing about how many of
        them are done.
        """
        if not self._run_total:
            return 0.0
        finished = max(0, self._run_index - max(1, len(self._run_inflight)))
        fraction = self._run_fraction if len(self._run_inflight) <= 1 else 0.0
        return min(1.0, (finished + fraction) / self._run_total)

    def _note_sources(self, check) -> None:
        """What the look at the source files found, kept for the line that
        ends the run: said now, "Running…" would replace it at once. A second
        look in the same run mostly has nothing to add."""
        if self._sources_found is None or check.changed or check.missing:
            self._sources_found = check

    def _sources_note(self) -> str:
        """How the reading went, for the line that ends the run. What could
        not be read goes first: a narrow window cuts the end off."""
        found, self._sources_found = self._sources_found, None
        failed, self._failed_this_run = self._failed_this_run, []
        dated = found.dated if found else []
        elsewhere = found.elsewhere if found else []
        changed = [n for n in found.changed if n not in dated
                   and n not in elsewhere] if found else []
        notes = []
        if found and found.missing:
            notes.append(self._missing_sources(found.missing))
        unread = [n for n in failed if self._kept_without(n, n in changed)]
        if unread:
            notes.append(f"{self._node_names(self._down_the_canvas(unread))} "
                         "could not be read, so the last results were kept")
        changed = [n for n in changed if n in self._ran_this_run]
        again = [n for n in changed if n not in found.unsure]
        if again:
            notes.append("read again because its file had changed: "
                         + self._node_names(self._down_the_canvas(again)))
        unsure = [n for n in changed if n in found.unsure]
        if unsure:
            # the names first: "run again" could be taken for an order
            notes.append(f"{self._node_names(self._down_the_canvas(unsure))} "
                         f"{'was' if len(unsure) == 1 else 'were'} run again, "
                         f"to be sure")
        for why, nodes in (
                ("some rows had failed", [n for n in dated
                                          if n in found.in_part]),
                ("the date has changed", [n for n in dated
                                          if n not in found.in_part])):
            nodes = [n for n in nodes if n in self._ran_this_run]
            if nodes:
                notes.append(f"run again because {why}: "
                             + self._node_names(self._down_the_canvas(nodes)))
        return "".join(f" · {note}" for note in notes)

    def _kept_without(self, node_id: str, reads_file: bool) -> bool:
        """Whether this failed node is a source, and the results it used to
        give, or that were made from them, are still on show."""
        node = self.graph.nodes.get(node_id)
        if node is None or node.spec.reads_report or not (
                reads_file or not any(self.graph.predecessors(node_id))):
            return False
        return any(self.graph.nodes[n].dirty
                   and self.engine.cache.get(n) is not None
                   for n in (node_id, *self.graph.downstream(node_id)))

    def _down_the_canvas(self, node_ids) -> list[str]:
        """Top to bottom, then left to right, as the Navigator lists them."""
        nodes = self.graph.nodes
        return sorted((n for n in dict.fromkeys(node_ids) if n in nodes),
                      key=lambda n: (nodes[n].pos[1], nodes[n].pos[0]))

    def _missing_sources(self, missing: list) -> str:
        """"file not found for Sales, so its last result was kept"."""
        nodes = self._down_the_canvas(node_id for node_id, _path in missing)
        return (f"file not found for {self._node_names(nodes)}, so "
                f"{'its last result was' if len(nodes) == 1 else 'their last results were'}"
                " kept")

    def _on_nothing_to_run(self, why) -> None:
        """Run was pressed and nothing needed to. Silence was taken for a
        run that had done its work (issue #144). A Refresh of the pages says
        it beside its own button, and of the pages alone. If only the last
        part of a run had nothing to do, what was said before that stays."""
        self._sources_found = None
        fresh = self.app_view.fresh
        if self.app_view.on and fresh.running and (
                fresh.press is None or fresh.has_run):
            return
        if not self.graph.nodes:
            self._show_until_a_run("There is nothing to run yet", 4000)
            return
        unasked = app_refresh.not_asked_in_words(self, why.aimed)
        left_out = (
            (why.switched_off, "node is switched off",
             "nodes are switched off"),
            (why.waiting_to_be_asked, "node runs only when asked",
             "nodes run only when asked"),
            (why.proposed, "node from Flo is not kept yet",
             "nodes from Flo are not kept yet"),
            (why.frozen_behind, "frozen node is on an older result",
             "frozen nodes are on older results"))
        reading = self.app_view.on
        aside = [f"part of the flow {words}" for n, words in zip(
                     (n for n, *_ in left_out),
                     ("is switched off", "runs only when asked",
                      "is not kept yet", "is held on an older result")) if n
                 ] if reading else [f"{n} {one if n == 1 else many}"
                                    for n, one, many in left_out if n]
        only_those = not why.aimed and sum(
            n for n, *_ in left_out) >= len(self.graph.nodes)
        if not why.up_to_date or only_those:
            message = f"Nothing ran: {', '.join(aside)}"
            if why.below and not reading:
                message += f", and {why.below} more wait for that"
        elif why.missing or unasked:
            # nobody can say it is up to date without the file, or before
            # the database was asked
            message = " · ".join(["Nothing new to run", *filter(None, [
                unasked, ", ".join(aside) if unasked else ""])])
        else:
            what = "Everything else is" if aside else "Everything is"
            if why.aimed:
                what = (f"{self._node_names(why.aimed)} "
                        f"{'is' if len(why.aimed) == 1 else 'are'}")
            message = f"{what} up to date"
            if why.last_read is not None:
                message += f". Sources last read {clock(why.last_read)}"
            if aside:
                message += f" · {', '.join(aside)}"
        if why.missing:
            message += f" · {self._missing_sources(why.missing)}"
        self._show_until_a_run(message, 15000 if why.missing else 8000)

    # --------------------------------------------------------------- wiring

    def _wire_engine(self) -> None:
        engine = self.engine
        # what the look at the source files found, and which nodes failed,
        # for the end-of-run line
        self._sources_found = None
        self._failed_this_run: list[str] = []
        # what Stop left running: said until it ends (_say_what_stop_left)
        self._stop_left_something = False
        self._left_by_last_flow: frozenset = frozenset()

        def on_started() -> None:
            self.app_view.sync()
            # in the app view several runs can be one: what has failed in
            # those before this is not run again, and is still to be told
            self._failed_this_run = self.app_view.fresh.failed
            self._run_begin()

        def on_node_started(node_id: str, index: int, total: int) -> None:
            node = self.graph.nodes.get(node_id)
            label = node.label if node is not None else node_id
            self._run_node_begin(node_id, label, index, total)

        def on_node_progress(node_id: str, fraction: float) -> None:
            self._run_fraction = fraction
            self._run_last_output = time.monotonic()
            self._run_had_output = True
            self._update_run_status()

        def on_node_logged(node_id: str, lines: list) -> None:
            # A node writing to the log is alive even if it reports no
            # fraction, so it should not be called quiet — see _run_status.
            self._run_last_output = time.monotonic()
            self._run_had_output = True

        def on_finished(ok: bool) -> None:
            # another run may still be waiting to hear about its files, and
            # Run would call that one off instead of starting anything
            busy = engine.active
            self.app_view.sync()
            self._run_end()
            self._failed_this_run = [n for n in self._failed_this_run
                                     if n not in self._ran_this_run]
            message = ("Run finished" if ok and not self._failed_this_run
                       else "Run finished with errors")
            # readers know of no steps and have no F8: they get the names
            reading = self.app_view.on
            named = self._node_names(
                self._down_the_canvas(self._failed_this_run))
            stopped = self.stopped_steps.of_run() if not reading \
                else f": {named} stopped" if named else ""
            message += stopped
            lost = [n for n in self._ran_this_run
                    if n in self.graph.nodes and self.graph.nodes[n].lost]
            if lost:
                message += ", " + (
                    "something was left out in "
                    + self._node_names(self._down_the_canvas(lost))
                    if reading else in_words(len(lost)))
            note = self._sources_note()
            message += note
            # Only pins the graph has moved on from get a mention. A frozen
            # source node — which is most of them — never appears here, so
            # this stays a warning worth reading rather than noise.
            pins = self._refresh_stale_pins()
            if pins and reading:
                message += (
                    f" · {self._node_names(self._down_the_canvas(pins))} "
                    + ("is on an older result" if len(pins) == 1
                       else "are on older results"))
            elif pins:
                message += (
                    f" · {len(pins)} frozen "
                    + ("node is on an older result: " if len(pins) == 1
                       else "nodes are on older results: ")
                    + self._node_names(self._down_the_canvas(pins)))
            if stopped and not reading and (key := self.stopped_steps.key()):
                message += f" · {key} goes through what stopped"
            if busy:
                message += f" · {CHECKING_SOURCES}"
            self._show_until_a_run(message, 0 if busy else 15000
                                   if pins or note or lost or stopped else 5000)
            # Stop ended the run without waiting for what was still running
            # (AE5); say so rather than leave a busy light unexplained.
            self._say_what_stop_left()

        def on_checking(looking: bool) -> None:
            # Only heard when the files take a while to answer, which is a
            # network drive's doing. Stop works on it like on a run.
            self.app_view.sync()
            if looking:
                self.show_status(CHECKING_SOURCES)
            elif self.status_message().endswith(CHECKING_SOURCES):
                self.show_status("")

        engine.sources_checking.connect(on_checking)
        engine.sources_checked.connect(self._note_sources)
        engine.nothing_to_run.connect(self._on_nothing_to_run)

        def on_joined(additions: list) -> None:
            if not additions:
                return
            n = len(additions)
            self.show_status(
                "This runs too, with what is going on already"
                if self.app_view.on else
                f"{n} node{'s' if n > 1 else ''} joined the running "
                "plan", 5000)

        engine.run_started.connect(on_started)
        engine.run_joined.connect(on_joined)
        engine.abandoned_changed.connect(self._say_what_stop_left)
        engine.node_started.connect(on_node_started)
        # Both outcomes take the node off the floor, so the line can go back
        # to naming whoever is left.
        engine.node_succeeded.connect(self._run_node_end)
        engine.node_failed.connect(
            lambda node_id, _error: self._run_node_end(node_id))
        engine.node_failed.connect(
            lambda node_id, _error: self._failed_this_run.append(node_id))
        engine.node_progress.connect(on_node_progress)
        engine.node_lines.connect(on_node_logged)
        engine.run_finished.connect(on_finished)
        engine.run_finished.connect(
            lambda _ok: self.params_panel.look_for_files())
        engine.node_succeeded.connect(self._refresh_managed_files)
        engine.run_finished.connect(self._persist_managed_files)
        QTimer.singleShot(0, lambda: self._refresh_managed_files(""))
        self.graph.events.connected.connect(lambda *_: self._refresh_managed_files(""))
        self.graph.events.param_changed.connect(
            lambda node_id, name, _value: self._refresh_managed_files(node_id, stored=True)
            if name == "_managed_files" else None)

        engine.node_failed.connect(self._on_node_failed)
        engine.node_succeeded.connect(self.editor_panel.on_node_succeeded)
        engine.node_succeeded.connect(self._on_figure_node_succeeded)
        engine.node_succeeded.connect(self._on_plotly_node_succeeded)
        engine.node_succeeded.connect(self._on_table_viewer_node_succeeded)
        engine.node_succeeded.connect(self._on_grid_node_succeeded)
        engine.node_succeeded.connect(self._on_kpi_node_succeeded)
        engine.node_succeeded.connect(self._on_image_node_succeeded)
        engine.node_succeeded.connect(self._on_slicer_node_succeeded)
        engine.node_succeeded.connect(self._on_upstream_node_succeeded)
        engine.node_succeeded.connect(self._on_control_node_succeeded)
        engine.node_succeeded.connect(self._on_browser_node_succeeded)
        # cards fade their output previews while a re-run for them is queued;
        # the engine owns that set, the scene paints from a copy of it
        engine.request_changed.connect(
            lambda: self.scene.set_requested_nodes(engine.requested_nodes))
        # every run: a report card's content lives upstream of it, so the
        # cards that changed are not the ones that ran
        engine.run_started.connect(self._ran_this_run.clear)
        engine.node_succeeded.connect(self._ran_this_run.add)
        engine.run_finished.connect(self._on_run_finished_reports)
        # ...and on a param change, because a *cosmetic* one (chart layout)
        # deliberately never runs anything
        self.graph.events.param_changed.connect(
            lambda node_id, *_: self._note_report_change(node_id))
        self.graph.events.dirty_changed.connect(self._note_report_freshness)
        # a table in a report is put in order, and coloured, as it is drawn
        self.graph.events.date_order_changed.connect(
            lambda _order: self._note_report_change(None))
        self.graph.events.preview_enabled_changed.connect(
            self._on_preview_enabled_changed)

        # A wiki card shows a folder, which changes without anything in the
        # flow changing: it looks again after every Run, and when a wire
        # comes or goes.
        self._wiki_look = QTimer(self)
        self._wiki_look.setSingleShot(True)
        self._wiki_look.setInterval(0)
        self._wiki_look.timeout.connect(self._look_at_wikis)
        for told in (engine.run_finished, engine.nothing_to_run,
                     self.graph.events.connected,
                     self.graph.events.disconnected):
            told.connect(lambda *_: self._wiki_look.start())

    def _wire_canvas(self) -> None:
        self.view.add_node_requested.connect(self._show_add_node_menu)
        self.view.palette_requested.connect(self._show_palette)
        self.view.node_dropped.connect(self._add_node_at)
        self.view.frame_dropped.connect(self._insert_component_at)
        self.view.files_dropped.connect(self._add_reader_nodes_for_files)
        # queued: until the drop is over, the program it came from stands
        # still, and there may be a question to answer first
        self.view.steps_dropped.connect(self._add_dropped_steps,
                                        Qt.QueuedConnection)
        self.view.node_context_requested.connect(self._show_node_menu)
        self.view.frame_context_requested.connect(self._show_frame_menu)
        # a frame's tab (G12): a jump past the frame goes back to the whole
        # canvas first, and a wire's label at the edge goes to its far end
        self.view.fence_escape_requested.connect(
            lambda: self._select_canvas(self.scene.canvas_id))
        self.view.fence_node_requested.connect(self._go_to_node)
        self.view.shape_context_requested.connect(self._show_shape_menu)
        self.view.shape_draw_requested.connect(self._push_new_shape)
        self.view.order_context_requested.connect(self._show_order_edge_menu)
        self.scene.selectionChanged.connect(self._on_selection_changed)
        self.scene.node_double_clicked.connect(self._on_node_double_clicked)
        self.scene.node_window_requested.connect(self.open_node_window)
        self.scene.node_rename_requested.connect(self._rename_node)
        self.scene.wire_dropped.connect(self._on_wire_dropped)
        self.scene.button_fired.connect(self._on_button_fired)
        self.scene.page_link_clicked.connect(self._follow_page_link)
        self.scene.slicer_changed.connect(self._on_slicer_changed)
        self.scene.sheet_submitted.connect(self._on_dashboard_sheet_edited)
        self.scene.helpers_run_requested.connect(self.engine.run_targets)
        self.scene.control_changed.connect(self._on_control_changed)
        self.scene.panel_setup_requested.connect(self._set_up_panel)
        self.scene.view_changed.connect(self._on_view_changed)
        self.scene.view_error.connect(self._on_view_error)
        self.scene.frame_run_requested.connect(self._on_frame_run_requested)
        # a box that stands for a canvas (G13), double-clicked: its tab
        self.scene.frame_canvas_requested.connect(self._open_frame_canvas)
        self.scene.tables_kept.connect(self._on_tables_kept)

    def _on_tables_kept(self, node_ids: list) -> None:
        """Say when cutting a wire wrote the linked data into a Table — it
        is the one disconnect that also edits a node, and undo takes both
        back together."""
        labels = ", ".join(self.graph.nodes[n].label for n in node_ids
                           if n in self.graph.nodes)
        if labels:
            self.show_status(
                f"{labels}: kept the linked contents in the table", 5000)

    @perf.timed('card: figure')
    def _on_figure_node_succeeded(self, node_id: str) -> None:
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) != "figure":
            return
        if not node.canvas_preview_enabled:
            return
        item = self.scene.node_items.get(node_id)
        if item is None:
            return
        # Out of sight, the card waits — it reads the cache when it is
        # scrolled to, so skipping it now loses nothing (AE2).
        if self.scene.defer_refresh(
                item, "output", lambda: self._on_figure_node_succeeded(node_id)):
            return
        entry = self.engine.cache.get(node_id)
        # the node's own first output, not a hardcoded "figure": a figure
        # card is free to name its port anything (Chart per Value emits
        # "figures"), and every other card kind already reads it this way
        port = node.spec.outputs[0].name if node.spec.outputs else "figure"
        item.set_figure(entry.outputs.get(port) if entry else None)

    @perf.timed('card: plotly')
    def _on_plotly_node_succeeded(self, node_id: str) -> None:
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) != "webview":
            return
        if not node.canvas_preview_enabled:
            return
        item = self.scene.node_items.get(node_id)
        if item is None:
            return
        if self.scene.defer_refresh(
                item, "output", lambda: self._on_plotly_node_succeeded(node_id)):
            return
        entry = self.engine.cache.get(node_id)
        # a webview node's rendered output is its first declared output port
        port = node.spec.outputs[0].name if node.spec.outputs else "figure"
        item.set_plotly_figure(entry.outputs.get(port) if entry else None)

    # ------------------------------------------------------ open in browser

    def _can_open_in_browser(self, node_id: str) -> bool:
        """Whether this node has HTML worth handing to a browser.

        Restricted to webview cards rather than "anything that coerces" —
        a raw string always coerces, so the looser rule would offer the
        action on every node that happens to output text."""
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) != "webview":
            return False
        from .browser import can_open
        return can_open(node, self.engine.cache.get(node_id))

    @perf.timed('browser page')
    def _on_browser_node_succeeded(self, node_id: str) -> None:
        """Keep an open browser tab level with the canvas.

        The page is rewritten in place on every run of a node that has been
        opened, so refreshing the tab shows what the card is showing. Without
        this the file was written once and the tab quietly went stale — the
        one failure mode where the user is looking at an old chart with
        nothing on screen to say so."""
        from .browser import refresh_node
        node = self.graph.nodes.get(node_id)
        if node is not None:
            refresh_node(node, self.engine.cache.get(node_id))

    def _open_in_browser(self, node_id: str) -> Optional[str]:
        """Open a webview node's current output in the desktop browser."""
        from .browser import open_node_from
        node = self.graph.nodes.get(node_id)
        if node is None:
            return None
        # Load it back if the project was opened without reading its cache:
        # the user asked for this one node's output, which is exactly when
        # paying for the read is right.
        self.engine.cache.outputs_for(node_id)
        return open_node_from(self, node, self.engine.cache.get(node_id))

    def _note_report_change(self, node_id: "Optional[str]") -> None:
        """Something a report card might show changed; look soon."""
        if self._report_changes is not None:
            if node_id is None:
                self._report_changes = None
            else:
                self._report_changes.add(node_id)
        self._report_refresh.start()

    def _note_report_freshness(self, node_id: str, _dirty: bool) -> None:
        """Reset, or an edit nobody ran, changes what a card should say of a
        node with no run to end. One edit can be hundreds of these."""
        self._report_freshness.add(node_id)
        if not self._report_refresh.isActive() and not self.engine.running:
            self._report_refresh.start()

    def _refresh_changed_reports(self) -> None:
        """The cards an edit or a Reset changed, a moment ago. Mid-run, what
        went out of date may be gone from the cache while it is made again: a
        card showing any of it keeps what it has until the run ends."""
        changed, self._report_changes = self._report_changes, set()
        if self.engine.running:
            self._refresh_report_cards(changed, being_made={
                n for n in self._report_freshness
                if n in self.graph.nodes and self.graph.nodes[n].dirty})
            return
        if changed is not None:
            changed |= self._report_freshness
        self._report_freshness.clear()
        self._refresh_report_cards(changed)

    def _on_run_finished_reports(self, *_) -> None:
        if self._report_changes is not None:
            self._report_changes |= self._ran_this_run
        self._refresh_changed_reports()
        self._ran_this_run.clear()

    def _report_card_affected(self, node, changed: set,
                              labels: dict) -> bool:
        """Could anything this card shows be among `changed`?

        Its own node (the text, or it re-ran because a wire into it did),
        anything upstream of it (a cosmetic chart param changes the picture
        without running anything), or a node it names by label."""
        if node.id in changed:
            return True
        if changed & self.graph.upstream(node.id):
            return True
        return self._report_card_names(node, changed, labels)

    def _report_card_names(self, node, changed: set, labels: dict) -> bool:
        """By label, or in the text of another card that is set in this one,
        which has wires of its own."""
        for shown in embedded_nodes(self.graph, card_text(node), node,
                                    labels):
            if shown in changed or (card_text(self.graph.nodes[shown])
                                    and changed & self.graph.upstream(shown)):
                return True
        return False

    @perf.timed('report cards')
    def _refresh_report_cards(self, changed: "Optional[set]" = None,
                              being_made: "Optional[set]" = None) -> None:
        """Re-render every report card on the canvas. Blunt on purpose:
        working out which cards embed which upstream node would duplicate
        the embed parser for no gain.

        Blunt is not the same as free, though — each card re-renders its
        markdown and re-reads its embeds — so the param-change path goes
        through `_report_refresh` to coalesce a burst of edits into one
        pass. A finished run calls this directly; there is only one of those.
        """
        self._report_refresh.stop()
        cards = [item for item in self.scene.node_items.values()
                 if getattr(item, "report_card", False)]
        if not cards:
            return
        labels = nodes_by_label(self.graph)
        refreshed = set()
        for item in cards:
            if changed is not None and not self._report_card_affected(
                    item.node, changed, labels):
                continue
            # not one whose own text was just typed: that is to be seen
            if being_made and item.node.id not in (changed or ()) \
                    and self._report_card_affected(item.node, being_made,
                                                   labels):
                continue
            refreshed.add(item.node.id)
            # out of sight, it renders when it is scrolled to (AE2)
            if not self.scene.defer_refresh(item, "report",
                                            item.refresh_report):
                item.refresh_report()
        self._refresh_report_tiles(refreshed, changed, labels)
        # Same trigger, same coalescing: a card whose page is open in a
        # browser has that page rewritten here too.
        self._refresh_open_report_cards(refreshed)

    def _refresh_report_tiles(self, cards: set, changed: "Optional[set]",
                              labels: dict) -> None:
        """The same cards, where they are on a dashboard. One that has just
        run was drawn again as it did, after everything wired into it; only
        what it names by label may have finished later."""
        for node_id in cards:
            if (node_id in self._ran_this_run and changed is not None
                    and not self._report_card_names(
                        self.graph.nodes[node_id], changed, labels)):
                continue
            for page in self._dashboard_pages.values():
                scene = getattr(page, "scene", None)
                if scene is not None:
                    scene.refresh_node_tiles(node_id)

    @perf.timed('card: table')
    def _on_table_viewer_node_succeeded(self, node_id: str) -> None:
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) != "table_viewer":
            return
        if not node.canvas_preview_enabled:
            return
        item = self.scene.node_items.get(node_id)
        if item is None:
            return
        if self.scene.defer_refresh(
                item, "output", lambda: self._on_table_viewer_node_succeeded(node_id)):
            return
        entry = self.engine.cache.get(node_id)
        # first output holds the displayed frame: "table" for Show Table,
        # "spec" for Table Spec
        port = node.spec.outputs[0].name if node.spec.outputs else "table"
        style = entry.outputs.get("style") if entry else None
        item.set_table_data(entry.outputs.get(port) if entry else None, style)

    @perf.timed('card: grid')
    def _on_grid_node_succeeded(self, node_id: str) -> None:
        """After a linked Table run, show the merged sheet on the card:
        input-owned columns refreshed, the user's own columns (formula
        sources intact) carried over."""
        node = self.graph.nodes.get(node_id)
        if node is None:
            return
        if card_kind(node) != "grid":
            self._refresh_helper_readers(node_id)
            return
        if not node.canvas_preview_enabled:
            return
        item = self.scene.node_items.get(node_id)
        if item is None:
            return
        # a table with helper tables wired in re-reads its dropdown lists
        # from them (flograph issue #108) — linked or not, so this goes
        # through the card's own source, which merges and reads helpers
        from flograph.engine.introspect import table_helpers
        if table_helpers(self.graph, self.engine.cache, node_id)[1]:
            item.refresh_table_link()
            return
        merged = self._merged_linked_sheet(node_id)
        if merged is not None:
            item.show_linked_sheet(merged)

    def _refresh_helper_readers(self, node_id: str) -> None:
        """A node feeding a Table's helper port finished: the Table's
        dropdown lists read from it straight away, without waiting for the
        Table itself to run (flograph issue #108). Display only — the
        lists are re-read from the cache, nothing is written to the node."""
        from flograph.core.sheet.choice_sources import helper_ports
        for conn in self.graph.out_connections(node_id):
            if not helper_ports([conn.dst_port]):
                continue
            reader = self.graph.nodes.get(conn.dst_node)
            if (reader is None or card_kind(reader) != "grid"
                    or not reader.canvas_preview_enabled):
                continue
            item = self.scene.node_items.get(conn.dst_node)
            if item is not None:
                item.refresh_table_link()

    def _merged_linked_sheet(self, node_id: str):
        """The linked-refresh merge of a Table node's cached input with its
        stored sheet, as a sheet dict — None when there's no usable input."""
        from flograph.engine.introspect import merged_linked_sheet
        return merged_linked_sheet(self.graph, self.engine.cache, node_id)

    def _table_import_source(self, node_id: str):
        """The cached upstream DataFrame feeding a Table node's input, or
        None when unconnected / not run / not a frame."""
        from flograph.engine.introspect import linked_table_source
        return linked_table_source(self.graph, self.engine.cache, node_id)

    def _import_input_into_table(self, node_id: str) -> None:
        """Snapshot the linked data into the node's stored sheet (keeping
        the user's own columns), one undoable step."""
        import json as _json
        merged = self._merged_linked_sheet(node_id)
        if merged is None:
            # With a wire attached, the likeliest reason is an input past
            # what a grid holds — the node's own run says so, but this menu
            # item would otherwise appear to do nothing at all.
            from flograph.core.sheet import MAX_LINKED_ROWS
            source = self._table_import_source(node_id)
            if source is not None and len(source) > MAX_LINKED_ROWS:
                self.show_status(
                    f"Too big for a grid: {len(source):,} rows, and a Table "
                    f"holds {MAX_LINKED_ROWS:,}. Use Show Table to look at "
                    f"it, or filter it down first.", 6000)
            return
        if merged.get("stops"):     # the formulas would be gone for good
            self.show_status(f"Not copied: {merged['stops']}", 9000)
            return
        from flograph.engine.introspect import values_kept_out_of_sight
        gone = values_kept_out_of_sight(self.graph, self.engine.cache, node_id)
        self.undo_stack.push(SetParamCommand(
            self.graph, node_id, "data", _json.dumps(merged), merge=False))
        self.show_status(
            "Input copied into the table — the cells are yours to edit now, "
            "though a run will refresh the input's columns again" + (
                f". {gone:,} value{'s' * (gone != 1)} typed beside rows that "
                f"aren't there now went; Undo brings them back" if gone
                else ""), 9000 if gone else 5000)

    def _image_node_links_a_file(self, node_id: str) -> bool:
        """Whether this Image node points at a picture *on disk* — the case
        where 'Embed Image in the File' has something to do. A data: URI,
        base64 blob, empty or missing path all answer no. Kept cheap (a stat,
        not a read): the node menu asks this on every right-click."""
        node = self.graph.nodes.get(node_id)
        if node is None or node.type_id != IMAGE_TYPE:
            return False
        return bool(self._image_file(node))

    def _image_file(self, node) -> str:
        """The picture on disk that an Image node's setting leads to, or ""."""
        from .canvas.image_card import file_here
        return file_here(
            str(node.params.get("path", "") or "").strip(),
            sources.as_read(self.graph.place,
                            self.engine.cache.reads.get(node.id)))

    def _node_picture(self, node_id: str):
        """What Copy Image would copy for this node — ("source", str) for an
        Image node showing something, ("figure", value) for a matplotlib
        card that has drawn — or None. Cheap: the node menu asks it on
        every right-click, so it reads what the card already holds and
        never decodes or loads anything."""
        node = self.graph.nodes.get(node_id)
        if node is None:
            return None
        if node.type_id == IMAGE_TYPE:
            item = self.scene.node_items.get(node_id)
            source = item.picture() if item is not None else str(
                node.params.get("path", "") or "")
            return ("source", source) if source.strip() else None
        if card_kind(node) == "figure":
            from .image_paste import is_figure
            entry = self.engine.cache.get(node_id)
            port = node.spec.outputs[0].name if node.spec.outputs else "figure"
            value = entry.outputs.get(port) if entry else None
            return ("figure", value) if is_figure(value) else None
        return None

    def _if_out_of_date(self, node_id: str) -> str:
        """What to add when something a node made was copied or saved: it goes
        without the light that says it is out of date."""
        from flograph.core.app_facts import behind
        node = self.graph.nodes.get(node_id)
        if node is None or not behind(self.graph, node):
            return ""
        return " · it is out of date: this is the last result"

    def _copy_node_picture(self, node_id: str,
                           as_base64: bool = False) -> None:
        from .image_paste import copy_base64, copy_figure, copy_picture
        found = self._node_picture(node_id)
        if found is None:
            return
        kind, value = found
        if as_base64:
            ok = copy_base64(kind, value)
            done = "Copied the image as base64 text"
        else:
            ok = copy_picture(value) if kind == "source" \
                else copy_figure(value)
            done = "Copied the image"
        if kind == "figure":
            done += self._if_out_of_date(node_id)
        self.show_status(done if ok
                         else "Couldn't copy the image — it can't be read",
                         4000)

    def _embed_node_image(self, node_id: str) -> None:
        """Replace an Image node's file path with the picture itself, as a
        base64 data: URI, so the flow carries it. One undoable step."""
        node = self.graph.nodes.get(node_id)
        if node is None:
            return
        from flograph.core.images import embed_source
        uri = embed_source(self._image_file(node)
                           or str(node.params.get("path", "") or ""))
        if not uri.startswith("data:"):
            self.show_status("Could not read that image to embed it", 6000)
            return
        self.undo_stack.push(SetParamCommand(
            self.graph, node_id, "path", uri, merge=False))
        self.show_status(
            f"Image embedded ({len(uri) * 3 // 4 >> 10} KB) — it now travels "
            f"with the flow", 5000)

    def _on_image_node_succeeded(self, node_id: str) -> None:
        """Show what the run actually loaded. Only matters when the source
        came in on the wire — one set in the node's own params is already on
        the card, drawn without any run at all."""
        node = self.graph.nodes.get(node_id)
        # A PDF card resolves its source exactly as an image card does — a
        # path, a data: URI or base64 — so one handler serves both.
        if node is None or card_kind(node) not in ("image", "pdf"):
            return
        item = self.scene.node_items.get(node_id)
        if item is None:
            return
        entry = self.engine.cache.get(node_id)
        port = node.spec.outputs[0].name if node.spec.outputs else "image"
        payload = entry.outputs.get(port) if entry else None
        # "source" is what the card can re-resolve: a path, a data: URI or a
        # base64 blob. "path" is None whenever the image never was a file.
        source = payload.get("source") if isinstance(payload, dict) else None
        item.set_image_result(source)

    def _on_kpi_node_succeeded(self, node_id: str) -> None:
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) != "kpi":
            return
        item = self.scene.node_items.get(node_id)
        if item is None:
            return
        entry = self.engine.cache.get(node_id)
        # not there yet: never run, or still in the file
        outputs = entry.outputs if entry is not None else {}
        item.set_card_value(outputs.get("value"), "value" in outputs)

    @perf.timed('card: slicer')
    def _on_slicer_node_succeeded(self, node_id: str) -> None:
        """Populate the slicer's checkbox list with the column's unique
        values, read from the *upstream* cache — the slicer's own output is
        already filtered, so it can't be the source of the options."""
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) != "slicer":
            return
        if not node.canvas_preview_enabled:
            return
        item = self.scene.node_items.get(node_id)
        if item is None:
            return
        from flograph.engine.introspect import slicer_options
        item.set_slicer_options(
            slicer_options(self.graph, self.engine.cache, node_id))

    def _on_upstream_node_succeeded(self, node_id: str) -> None:
        """Refresh a card that shows what feeds it — a Slicer's values, a
        control's range, a linked Table, a report — when that input arrives
        and the card's own node will not run to do it.

        Such a card normally refreshes on its own node's success, reading its
        inputs then. A node that is already clean does not run, so it never
        did: after a reopen that refused a stale pass-through (issue 8) the
        Slicer came back from cache while the nodes feeding it re-ran, and
        its card sat on "Run the graph to load slicer values" until the
        Slicer itself was re-run. A dirty reader is left alone — it is about
        to run and refresh itself, so doing it here would be done twice.
        """
        for conn in self.graph.out_connections(node_id):
            reader = self.graph.nodes.get(conn.dst_node)
            if (reader is not None and not reader.dirty
                    and card_kind(reader) in self._CARD_READS_INPUTS):
                self._refresh_node_card(reader.id)

    def _on_preview_enabled_changed(self, node_id: str, enabled: bool) -> None:
        if enabled:
            self._refresh_node_card(node_id)  # repopulate from cache, no re-run

    def _refresh_node_card(self, node_id: str) -> None:
        """Push the last-known cached output into this node's embedded
        preview widget — shared by the *_node_succeeded handlers (via
        engine.node_succeeded), by re-enabling a disabled preview, and by
        the resident-batch refresh, so a card heals no matter who brought
        its value back."""
        node = self.graph.nodes.get(node_id)
        if node is None:
            return
        kind = card_kind(node)
        if kind == "figure":
            self._on_figure_node_succeeded(node_id)
        elif kind == "webview":
            self._on_plotly_node_succeeded(node_id)
        elif kind == "table_viewer":
            self._on_table_viewer_node_succeeded(node_id)
        elif kind == "slicer":
            self._on_slicer_node_succeeded(node_id)
        elif kind in ("control", "form"):
            self._on_control_node_succeeded(node_id)
        elif kind == "grid":
            self._on_grid_node_succeeded(node_id)
        elif kind == "kpi":
            self._on_kpi_node_succeeded(node_id)
        elif kind in ("image", "pdf"):
            self._on_image_node_succeeded(node_id)
        elif kind == "wiki":
            item = self.scene.node_items.get(node_id)
            if item is not None:
                item.refresh_wiki()
        elif kind == "report":
            # Coalesced: a report re-reads every embed it names, and an open
            # lands a batch of them at once (see _refresh_report_cards).
            self._note_report_change(node_id)

    def _look_at_wikis(self) -> None:
        for node_id, node in self.graph.nodes.items():
            if card_kind(node) == "wiki":
                self._refresh_node_card(node_id)
                for page in self._dashboard_pages.values():
                    scene = getattr(page, "scene", None)
                    if scene is not None:
                        scene.refresh_node_tiles(node_id)

    # ------------------------------------------- cache data arriving late

    def _on_cache_became_resident(self, node_id: str) -> None:
        """One spilled entry is readable again. Batched: an open warms the
        cards' worth of entries in one breath, and each arrival rebuilding
        a web view or a table model on its own would thrash."""
        self._resident_batch.add(node_id)
        self._resident_timer.start()
        self._tick_warm_watch()

    def _flush_resident_batch(self) -> None:
        batch, self._resident_batch = self._resident_batch, set()
        if not batch:
            return
        # A slicer, control, linked Table or report shows what its UPSTREAM
        # entry says, so data arriving upstream has to refresh the readers
        # below it too. Without this a report reopened blank and a linked
        # Table reopened empty, both healing only on a re-run.
        extra = set()
        for node_id in batch:
            for downstream_id in self.graph.downstream(node_id):
                node = self.graph.nodes.get(downstream_id)
                if node is not None and \
                        card_kind(node) in self._CARD_READS_INPUTS:
                    extra.add(downstream_id)
        for node_id in batch | extra:
            self._refresh_node_card(node_id)
            for page in self._dashboard_pages.values():
                scene = getattr(page, "scene", None)
                if scene is not None:
                    scene.refresh_node_tiles(node_id)

    def _refresh_managed_files(self, node_id: str, *, stored=False) -> None:
        from flograph.core.managed_folder import ManagedFolder
        if node_id and not stored:
            entry = self.engine.cache.get(node_id)
            if entry is None or not any(isinstance(v, ManagedFolder) for v in entry.outputs.values()):
                return
        for node in self.graph.nodes.values():
            if node.spec.card not in ("managed_folder", "managed_reader"):
                continue
            item = self.scene.node_items.get(node.id)
            widget = getattr(item, "_control_widget", None)
            if widget is None:
                continue
            source = node.id
            port = "folder"
            if node.spec.card == "managed_reader":
                conn = self.graph.input_connection(node.id, "folder")
                if conn is None:
                    continue
                source, port = conn.src_node, conn.src_port
            if node_id and source != node_id:
                continue
            entry = None if stored else self.engine.cache.get(source)
            folder = entry.outputs.get(port) if entry else None
            if folder is None:
                upstream = self.graph.nodes.get(source)
                if upstream and upstream.spec.card == "managed_folder":
                    folder = ManagedFolder.from_params(upstream.params)
            if isinstance(folder, ManagedFolder) and widget.folder != folder:
                widget.set_folder(folder)

    def _persist_managed_files(self, *args) -> None:
        """Import computed folder snapshots through undo, after workers finish.

        A refresh run verifies the new stored snapshot. Never write
        graph params from a worker, or while downstream nodes are running.
        """
        from flograph.core.managed_folder import ManagedFolder, FILES_PARAM, METADATA_PARAM
        snapshots = []
        for node in self.graph.nodes.values():
            if node.spec.card != "managed_folder" or node.dirty:
                continue
            entry = self.engine.cache.get(node.id)
            folder = entry.outputs.get("folder") if entry else None
            if (isinstance(folder, ManagedFolder)
                    and (folder.to_param() != node.params.get(FILES_PARAM, {})
                         or folder.metadata_param() != node.params.get(METADATA_PARAM, {}))):
                snapshots.append((node.id, folder))
        if snapshots:
            self.page_stack.beginMacro("Import uploaded files")
            try:
                for node_id, folder in snapshots:
                    self.page_stack.push(SetParamCommand(
                        self.graph, node_id, FILES_PARAM, folder.to_param(), merge=False))
                    self.page_stack.push(SetParamCommand(
                        self.graph, node_id, METADATA_PARAM, folder.metadata_param(), merge=False))
            finally:
                self.page_stack.endMacro()
            self.engine.request_run([node_id for node_id, _ in snapshots])

    def _on_control_node_succeeded(self, node_id: str) -> None:
        """Re-read whatever this control's own inputs supplied on that run —
        a Choice's options, a Slider's bounds, a Date's calendar range. What
        makes a control configure itself from the data instead of from
        constants somebody typed."""
        node = self.graph.nodes.get(node_id)
        item = self.scene.node_items.get(node_id)
        if node is None or item is None or card_kind(node) not in ("control", "form"):
            return
        from flograph.engine.introspect import control_upstream, form_upstream
        resolver = form_upstream if card_kind(node) == "form" else control_upstream
        item.set_control_upstream(resolver(self.graph, self.engine.cache,
                                           node_id))

    # ------------------------------------------------------ dashboard pages

    def _wire_pages(self) -> None:
        events = self.graph.events
        events.page_added.connect(self._on_page_added)
        events.page_removed.connect(self._on_page_removed)
        events.page_changed.connect(self._on_page_changed)
        events.pages_reordered.connect(self._on_pages_reordered)
        # a frame's tab follows its frame: moved, resized, folded, deleted,
        # or brought back by an undo (G12). After the scene's own handlers,
        # which were connected first, so the frame's item is already current.
        for signal in (events.frame_added, events.frame_removed,
                       events.frame_changed):
            signal.connect(lambda *_: self.view.refresh_fence())
        self.page_bar.add_page_requested.connect(self._add_page)
        self.page_bar.second_row_requested.connect(
            self.set_page_tabs_second_row)
        self.page_bar.rename_page_requested.connect(self._rename_page)
        self.page_bar.delete_page_requested.connect(self._delete_page)
        self.page_bar.canvas_tab_is_view = self._canvas_tab_is_view
        self.page_bar.duplicate_page_requested.connect(self._duplicate_page)
        self.page_bar.reorder_pages_requested.connect(self._reorder_pages)
        self.page_bar.move_page_requested.connect(self._move_page)
        self.page_bar.recolor_page_requested.connect(self._recolor_page)
        self.page_bar.set_page_group_requested.connect(self._set_page_group)
        self.page_bar.rename_group_requested.connect(self._rename_page_group)
        self.page_bar.recolor_group_requested.connect(self._recolor_page_group)
        self.page_bar.new_group_requested.connect(
            lambda page_id, name, color:
            self._set_page_group(page_id, name, color or None))
        events.page_groups_changed.connect(self._on_page_groups_changed)
        self.page_bar.set_view_mode_requested.connect(self._set_page_view_mode)
        self.page_bar.set_fit_to_window_requested.connect(
            self._set_page_fit_to_window)
        self.page_bar.export_page_requested.connect(self._export_report_pdf)
        self.page_bar.page_setup_requested.connect(self._edit_page_setup)
        self.page_bar.export_html_requested.connect(self._export_report_html)
        self.page_bar.export_tables_requested.connect(self._save_tables)
        self.page_bar.export_menu_wanted.connect(
            lambda menu, page_id:
            page_export.fill_export_menu(menu, self, page_id))
        self.page_bar.current_page_changed.connect(
            self._on_current_page_changed)
        self.page_bar.model_tab_double_clicked.connect(self.toggle_all_panels)

    def _refresh_page_links(self) -> None:
        """Repaint every Page Links card and tile (AB3). They read the page
        list as they paint, so a page added, removed, renamed, recoloured,
        regrouped or moved only has to be drawn again."""
        for item in self.scene.node_items.values():
            if getattr(item, "page_links", False):
                item.update()
        for widget in self._dashboard_pages.values():
            scene = getattr(widget, "scene", None)
            for tile in getattr(scene, "tile_items", {}).values():
                if tile._kind() == "pagelinks":
                    tile.update()

    def _follow_page_link(self, target: str) -> None:
        """Go to a page: a Page Links button hands over its id, a Markdown
        link its `page:` text, which is resolved here, in one place."""
        from flograph.core.page_nav import page_for_link
        page_id = (target if target in self.graph.pages
                   else page_for_link(self.graph.pages, target))
        if page_id is None:
            self.show_status(f"No page for the link “{target}”", 5000)
            return
        self._show_page(page_id)

    def _show_page(self, page_id: str) -> None:
        """Go to the page that a button or a link leads to. One that readers
        don't have says so: a click that does nothing looks broken."""
        if self.app_view.may_show(page_id):
            self.page_bar.select_page(page_id)
        else:
            self.show_status(f"{self.graph.pages[page_id].title} is not one "
                             "of the pages here", 5000)

    def _on_page_added(self, page: Page) -> None:
        from flograph.core.page_nav import CANVAS_KIND
        self._refresh_page_links()
        if page.kind == CANVAS_KIND:
            # a view of the model canvas, not a widget of its own (G12)
            self.page_bar.add_page_tab(page)
            return
        if page.kind == "report":
            self._add_report_page(page)
            return
        widget = DashboardPage(self.graph, self.engine, self.page_stack,
                               page.id, visuals_visible=self.visuals_visible,
                               format_visible=self.format_visible)
        widget.visuals_visibility_changed.connect(self._set_visuals_visible)
        widget.format_visibility_changed.connect(self._set_format_visible)
        widget.scene.button_fired.connect(self._on_button_fired)
        widget.scene.page_link_clicked.connect(self._follow_page_link)
        widget.scene.slicer_changed.connect(self._on_slicer_changed)
        widget.scene.control_changed.connect(self._on_control_changed)
        widget.scene.panel_setup_requested.connect(self._set_up_panel)
        widget.scene.view_changed.connect(self._on_view_changed)
        widget.scene.view_error.connect(self._on_view_error)
        widget.scene.sheet_edited.connect(self._on_dashboard_sheet_edited)
        widget.scene.registry = self.registry
        widget.view.tile_dropped.connect(
            lambda node_id, pos, page_id=page.id:
            self._on_tile_dropped(page_id, node_id, pos))
        self._dashboard_pages[page.id] = widget
        widget.view.zoom_changed.connect(self._on_canvas_zoom_changed)
        widget.scene.snap_enabled = self.snap_enabled
        widget.scene.grid_step = self.grid_step
        widget.scene.grid_visible = self.grid_visible
        widget.view.set_scrollbars_enabled(self.scrollbars_enabled)
        widget.view.set_rubber_band_mode(self.rubber_band_mode)
        widget.view.set_rubber_band_invert_key(self.rubber_band_invert_key)
        widget.view.set_left_drag_mode(self.left_drag_mode)
        widget.view.set_wheel_action(self.wheel_action)
        self._set_canvas_viewport(widget.view, self.action_gpu_viewport.isChecked())
        self._canvas_stack.addWidget(widget)
        self.page_bar.add_page_tab(page)

    def _add_report_page(self, page: Page) -> None:
        from .report import ReportPage
        widget = ReportPage(self.graph, self.engine, self.page_stack, page.id)
        widget.export_requested.connect(self._export_report_pdf)
        widget.page_setup_requested.connect(self._edit_page_setup)
        widget.export_html_requested.connect(self._export_report_html)
        widget.export_tables_requested.connect(self._save_tables)
        widget.schedule_requested.connect(
            lambda page_id: self.schedules.show(page=page_id))
        widget.set_schedule_shown(self.schedules.on)
        widget.page_link_clicked.connect(self._follow_page_link)
        widget.button_clicked.connect(self._on_button_fired)
        widget.zoom_shown.connect(self._on_report_zoom_shown)
        # kept in the same dict as dashboards: everything the window does
        # with a page — switching, removing, disposing — is the same for
        # both, and only the two places that need the difference ask
        self._dashboard_pages[page.id] = widget
        self._canvas_stack.addWidget(widget)
        self.page_bar.add_page_tab(page)

    # ------------------------------------------------- a report card's own
    #
    # A report card is a report that never became a page: same markdown,
    # same embeds, same renderer — but it lives on the canvas, so it has no
    # toolbar to carry Export PDF or Open in Browser. These put both on the
    # one surface it does have, its right-click menu.

    def _render_report_card(self, node_id: str, for_print: bool,
                            paper: bool = False):
        """A report card rendered at page width rather than card width.

        Card width is a canvas layout choice — how much room the node takes
        up next to its neighbours — and has nothing to do with the paper it
        is being printed onto. Rendering at the page's own body width is
        what stops a narrow card exporting a narrow column of text down the
        middle of an A4 sheet.
        """
        from flograph.core.page_setup import PageSetup
        from .report import render_card
        node = self.graph.nodes.get(node_id)
        if node is None:
            return None
        body = str(node.params.get("text", "") or "")
        return render_card(body, self.graph, self.engine.cache, node_id,
                           width=PageSetup().body_width_points(),
                           image_scale=2.0 if for_print else 1.0, paper=paper)

    def _say_exported(self, did: str, path: str, rendered) -> None:
        """A report was written ("Exported" or "Saved"). Written whatever it
        holds — one with a hole in it, or last week's figure, is still worth
        having — but nobody should find that out from the file."""
        wrong = [*rendered.out_of_date, *rendered.problems]
        if not wrong:
            self.show_status(f"{did} {path}", 6000)
            return
        what = " and ".join(
            words for words, said in (
                ("some figures are out of date", rendered.out_of_date),
                ("not everything came out right", rendered.problems)) if said)
        QMessageBox.warning(
            self, f"{did} with problems",
            f"{did} to {path}, but {what}:\n\n• "
            + "\n• ".join(dict.fromkeys(wrong)))

    @perf.timed('export: report card pdf')
    def _export_report_card_pdf(self, node_id: str) -> None:
        node = self.graph.nodes.get(node_id)
        if node is None:
            return
        # asked first, rendered after: the render is the slow part, and a
        # save dialog should not wait behind it
        path = self._save_path_for(node.label, ".pdf", "Export report as PDF",
                                   "PDF documents (*.pdf)")
        if path is None:
            return
        from .report import export_pdf
        failure = None
        with busy(self, f"Exporting {Path(path).name}…"):
            rendered = self._render_report_card(node_id, for_print=True,
                                                paper=True)
            if rendered is None:
                return
            try:
                export_pdf(rendered.document, path, title=node.label,
                           problems=rendered.problems)
            except OSError as exc:
                failure = exc
        if failure is not None:
            from flograph.engine.errors import file_words
            QMessageBox.warning(self, "Export failed", file_words(failure))
            return
        self._say_exported("Exported", path, rendered)

    @perf.timed('export: report card html')
    def _export_report_card_html(self, node_id: str) -> None:
        node = self.graph.nodes.get(node_id)
        if node is None:
            return
        path = self._save_path_for(node.label, ".html",
                                   "Save report as HTML",
                                   "HTML documents (*.html)")
        if path is None:
            return
        with busy(self, f"Exporting {Path(path).name}…"):
            rendered = self._render_report_card(node_id, for_print=True)
        if rendered is None:
            return
        from flograph.core.page_setup import PageSetup
        self._write_html(rendered, path, node.label, setup=PageSetup())

    def _open_report_card_in_browser(self, node_id: str) -> None:
        """The card as one self-contained HTML file, handed to the desktop.

        Deliberately the same session temp directory and the same stable
        per-node path as a webview node's Open in Browser, so a tab left
        open on a report card behaves like every other tab this app opens.
        """
        from .browser import open_html, remember, status_message
        node = self.graph.nodes.get(node_id)
        rendered = self._render_report_card(node_id, for_print=False)
        if node is None or rendered is None:
            return
        path = open_html(self._card_html(rendered, node), node.label,
                         token=node.id[:8])
        # Registered, so editing the card afterwards rewrites this file and
        # the open tab shows the new version on a refresh — without it the
        # page was written once and quietly went stale.
        remember(node_id, path)
        self.show_status(status_message(node, path), 8000)

    @perf.timed('report browser pages')
    def _refresh_open_report_cards(self, only: "Optional[set]" = None) -> None:
        """Keep an open browser tab level with the report cards on canvas.

        A report card is not like a webview node: it re-renders when its
        *text* changes, not only when it runs, so hooking this to
        node_succeeded alone would miss every edit made to the prose. It
        rides along with the canvas re-render instead, which already fires
        for both.
        """
        from .browser import is_open, rewrite
        for node_id, node in self.graph.nodes.items():
            if not is_open(node_id) or card_kind(node) != "report":
                continue
            if only is not None and node_id not in only:
                continue
            rendered = self._render_report_card(node_id, for_print=False)
            if rendered is not None:
                rewrite(node_id, self._card_html(rendered, node))

    def _card_html(self, rendered, node) -> str:
        """The HTML behind a card's browser tab.

        Auto-refreshing, unlike the copy Save HTML writes: this one lives in
        a temp dir for as long as the app does, and the whole reason to have
        it open is to watch the report change. A file someone asked to keep
        must not reload itself in their face.
        """
        from flograph.core.page_setup import PageSetup
        from .report import report_html
        return report_html(rendered, node.label, setup=PageSetup(),
                           auto_refresh=True)

    def _edit_page_setup(self, page_id: str) -> None:
        """Page Setup… for a report page — from its toolbar, or from the tab
        menu when the page is locked and has no toolbar left."""
        page = self.graph.pages.get(page_id)
        if page is None or page.kind != "report":
            return
        from PySide6.QtWidgets import QDialog

        from .commands import SetPageSetupCommand
        from .report import PageSetupDialog
        dialog = PageSetupDialog(page.setup, page.title, self)

        # Live preview: the page behind shows the paper being described
        # while the dialog is open, and goes back to its own on any exit.
        # Waiting for OK to find out what a margin did is the slow way to
        # set a margin.
        widget = self._dashboard_pages.get(page_id)
        preview = getattr(widget, "preview_setup", None)
        if callable(preview):
            dialog.setup_changed.connect(preview)
        try:
            accepted = dialog.exec() == QDialog.Accepted
        finally:
            if callable(preview):
                dialog.setup_changed.disconnect(preview)
                preview(None)
        if not accepted:
            return
        setup = dialog.result_setup()
        if setup == page.setup:
            return   # nothing to record, and an undo step that did nothing
        self.undo_stack.push(SetPageSetupCommand(self.graph, page_id, setup))

    def _save_path_for(self, name: str, suffix: str, caption: str,
                       filter_text: str) -> Optional[str]:
        """Ask where to write an export of `name`.

        Next to the project and named after the thing being exported — the
        two things anyone exporting has just been looking at.
        """
        folder = (Path(self._project_path).parent if self._project_path
                  else Path.home())
        safe = "".join(c for c in name
                       if c.isalnum() or c in " -_").strip() or "report"
        path, _ = QFileDialog.getSaveFileName(
            self, caption, str(folder / f"{safe}{suffix}"), filter_text)
        if not path:
            return None
        return path if path.lower().endswith(suffix) else path + suffix

    def _write_html(self, rendered, path: str, title: str,
                    setup=None, custom_css: str = "", web=None) -> None:
        """Shared by the page's Save HTML and the card's."""
        from flograph.engine.errors import file_words
        from flograph.engine.report_export import put_in_place
        from .report import report_html
        from .report.export import WINDOW_PATIENCE_S
        html = report_html(rendered, title, setup=setup,
                           custom_css=custom_css, web=web)
        try:
            put_in_place(path, html.encode("utf-8"), WINDOW_PATIENCE_S)
        except OSError as exc:
            QMessageBox.warning(self, "Save failed", file_words(exc))
            return
        self._say_exported("Saved", path, rendered)

    @perf.timed('export: report html')
    def _export_report_html(self, page_id: str) -> None:
        """The report as one self-contained HTML file.

        Not the same thing as Open in Browser, which writes to a session
        temp directory that is deleted on exit — this is the copy you keep,
        mail, or put somewhere a colleague can open it.
        """
        page = self.graph.pages.get(page_id)
        widget = self._dashboard_pages.get(page_id)
        if page is None or widget is None:
            return
        path = self._save_path_for(page.title, ".html", "Save report as HTML",
                                   "HTML documents (*.html)")
        if path is None:
            return
        with busy(self, f"Exporting {Path(path).name}…"):
            rendered = widget.rendered(for_print=True, live=True)
        self._write_html(rendered, path, page.title,
                         setup=page.setup, custom_css=page.custom_css,
                         web=page.web)

    def _save_tables(self, page_id: str) -> None:
        page_export.save_tables(self, page_id)

    @perf.timed('export: report pdf')
    def _export_report_pdf(self, page_id: str) -> None:
        page = self.graph.pages.get(page_id)
        widget = self._dashboard_pages.get(page_id)
        if page is None or widget is None:
            return
        path = self._save_path_for(page.title, ".pdf", "Export report as PDF",
                                   "PDF documents (*.pdf)")
        if path is None:
            return
        from .report import export_pdf
        failure = None
        with busy(self, f"Exporting {Path(path).name}…"):
            rendered = widget.rendered(for_print=True)
            try:
                export_pdf(rendered.document, path, title=page.title,
                           setup=page.setup, problems=rendered.problems)
            except OSError as exc:
                failure = exc
        if failure is not None:
            from flograph.engine.errors import file_words
            QMessageBox.warning(self, "Export failed", file_words(failure))
            return
        self._say_exported("Exported", path, rendered)

    def _on_page_removed(self, page_id: str) -> None:
        widget = self._dashboard_pages.pop(page_id, None)
        if widget is not None:
            widget.dispose()  # before deletion: core events hold strong refs
            self._canvas_stack.removeWidget(widget)
            widget.deleteLater()
        self._canvas_view_states.pop(page_id, None)
        self.page_bar.remove_page_tab(page_id)
        self._refresh_page_links()

    def _on_page_changed(self, page: Page) -> None:
        self._refresh_page_links()
        self.page_bar.set_page_title(page.id, page.title)
        self.page_bar.set_page_color(page.id, page.color)
        self.page_bar.set_page_group(page.id, page.group)
        self.page_bar.set_page_view_mode(page.id, page.view_mode)
        self.page_bar.set_page_fit_to_window(page.id, page.fit_to_window)
        # the model is the source of truth for the mode, so undo/redo and a
        # project load drive the widget through here rather than separately
        widget = self._dashboard_pages.get(page.id)
        locked, fits = self.app_view.locks(page), self.app_view.fits(page)
        if widget is not None and hasattr(widget, "set_view_mode") \
                and widget.view_mode() != locked:
            widget.set_view_mode(locked)
            # locking a page locks its zoom, and the indicator is the one
            # place that says so
            self._refresh_zoom_indicator()
        if widget is not None and hasattr(widget, "set_fit_to_window") \
                and widget.fit_to_window() != fits:
            widget.set_fit_to_window(fits)
            self._refresh_zoom_indicator()   # scaling holds the zoom too

    def _set_page_view_mode(self, page_id: str, view_mode: bool) -> None:
        page = self.graph.pages.get(page_id)
        if page is None or page.view_mode == bool(view_mode):
            return
        from .commands import SetPageViewModeCommand
        self.undo_stack.push(
            SetPageViewModeCommand(self.graph, page_id, bool(view_mode)))

    def _set_page_fit_to_window(self, page_id: str, fit: bool) -> None:
        page = self.graph.pages.get(page_id)
        if page is None or page.fit_to_window == bool(fit):
            return
        from .commands import SetPageFitToWindowCommand
        self.undo_stack.push(
            SetPageFitToWindowCommand(self.graph, page_id, bool(fit)))

    def _set_visuals_visible(self, visible: bool) -> None:
        """Remember the toggle as the start state for pages made later. Pages
        already open keep theirs -- the panel is per page, this is the default
        it starts from."""
        self.visuals_visible = visible
        self.settings.setValue("dashboard/visuals_visible", visible)

    def _set_format_visible(self, visible: bool) -> None:
        """The Format pane's toggle, remembered the same way as the visuals
        panel's: the start state for pages made later."""
        self.format_visible = visible
        self.settings.setValue("dashboard/format_visible", visible)

    def _on_pages_reordered(self, order: list[str]) -> None:
        self.page_bar.set_page_order(order)
        self._refresh_page_links()

    def _on_current_page_changed(self, page_id) -> None:
        if not self.app_view.may_show(page_id):
            return
        # read before the stack moves: choosing a page is also a way off the
        # start screen, and the docks need to know where they are coming from
        was_away = self._docks_away()
        if self._on_canvas_tab:
            self._canvas_view_states[self._current_page_id] = \
                self.view.view_state()
        widget = self._dashboard_pages.get(page_id) if page_id else None
        self._canvas_stack.setCurrentWidget(
            widget if widget is not None else self.view)
        self._current_page_id = page_id
        canvas_page = self._canvas_page(page_id)
        self._on_canvas_tab = page_id is None or canvas_page is not None
        if self._on_canvas_tab:
            self._show_canvas_tab(page_id, canvas_page)
        self._place_model_docks(was_away)
        self._sync_start_screen_chrome()
        self._refresh_zoom_indicator()
        # where whoever works on the flow left off, so not where one reads
        if self._project_path and not self._restoring_pages \
                and not self.app_view.on:
            self.settings.setValue(f"active_page/{self._project_path}",
                                   page_id or "")
        self.page_notice.look_soon()

    def _docks_away(self) -> bool:
        """Whether the model-only docks are put away for what is showing: a
        dashboard or report page has no node selection to configure, and the
        start screen has no canvas at all, so both free up the screen. A
        canvas tab, whole or one frame, is the canvas, so it keeps them."""
        return not self._on_canvas_tab or self.front_page_visible

    # ----------------------------------------------------- canvas tabs (G12)
    #
    # More tabs onto the model canvas: the whole of it (+ ▸ Model canvas),
    # or one frame (a frame's Open in New Tab). All of them are this one
    # view, fenced or not, at a zoom and place kept per tab.

    def _canvas_page(self, page_id):
        """The canvas tab `page_id` names, or None for any other page."""
        from flograph.core.page_nav import CANVAS_KIND
        page = self.graph.pages.get(page_id) if page_id else None
        return page if page is not None and page.kind == CANVAS_KIND else None

    def _frame_tab_of(self, frame_id: str):
        """The id of the tab showing `frame_id`, or None if it has none."""
        from flograph.core.page_nav import CANVAS_KIND
        return next((page.id for page in self.graph.pages.values()
                     if page.kind == CANVAS_KIND and page.frame == frame_id),
                    None)

    def _open_frame_tab(self, frame_id: str) -> None:
        """Right-click a frame ▸ Open in New Tab. One tab per frame: asking
        again goes to the tab it already has."""
        from flograph.core.page_nav import CANVAS_KIND
        frame = self.graph.frames.get(frame_id)
        if frame is None:
            return
        page_id = self._frame_tab_of(frame_id)
        if page_id is None:
            page = Page(id=uuid.uuid4().hex, title=frame.title or "Frame",
                        kind=CANVAS_KIND, frame=frame_id, color=frame.color)
            self.undo_stack.push(AddPageCommand(self.graph, page))
            page_id = page.id
        self.page_bar.select_page(page_id)

    def _canvas_tab_is_view(self, page_id: str) -> bool:
        """True for a canvas tab that only looks at something else's canvas
        — a frame's fenced view, or a box's (G13) — so closing it loses
        nothing. False for a canvas of its own, whose removal is a delete."""
        page = self.graph.pages.get(page_id)
        if page is None:
            return False
        return bool(page.frame) or any(
            f.own_canvas == page_id for f in self.graph.frames.values())

    def _close_canvas_tab(self, page) -> None:
        """Close a canvas tab. One that only *looks at* a frame closes and
        leaves the canvas alone. A canvas of its own takes what is on it —
        once the tab is gone there is no other way to those nodes — after
        saying how many. One undo step brings back the lot."""
        if page.frame:
            self.undo_stack.push(RemovePageCommand(self.graph, page.id))
            return
        owner = next((f for f in self.graph.frames.values()
                      if f.own_canvas == page.id), None)
        if owner is not None:
            # A canvas a box stands for (G13) belongs to the box, not to the
            # tab: closing the tab puts the view away and leaves everything
            # where it is. Double-clicking the box opens it again, on the
            # same canvas id, so nothing inside notices.
            self.undo_stack.push(RemovePageCommand(self.graph, page.id))
            self.show_status(
                f"Closed the view of “{owner.title}”. Double-click the box "
                f"to open it again.", 5000)
            return
        node_ids = [n.id for n in self.graph.nodes.values()
                    if n.canvas == page.id]
        frame_ids = [f.id for f in self.graph.frames.values()
                     if f.canvas == page.id]
        shape_ids = [s.id for s in self.graph.shapes.values()
                     if s.canvas == page.id]
        if node_ids or frame_ids or shape_ids:
            count = len(node_ids) + len(
                boxes.contents(self.graph, frame_ids)[0])
            answer = QMessageBox.question(
                self, "Delete canvas",
                f"Delete “{page.title}” and the {count} node(s) "
                f"on it?\n\nUndo brings the canvas and everything on it "
                f"back.")
            if answer != QMessageBox.Yes:
                return
        self.undo_stack.beginMacro("delete canvas")
        if node_ids or frame_ids or shape_ids:
            self.scene.delete_items(node_ids, [], frame_ids, shape_ids,
                                    confirm=False)
        self.undo_stack.push(RemovePageCommand(self.graph, page.id))
        self.undo_stack.endMacro()

    def _canvas_payload(self, canvas_id: str) -> Optional[dict]:
        """Everything on one canvas, in the shape a copy makes — so
        duplicating a canvas tab (G12) goes through the paste path, which
        already builds fresh ids and re-points the wires among them."""
        nodes, frames, shapes = (
            [item.id for item in items.values() if item.canvas == canvas_id]
            for items in (self.graph.nodes, self.graph.frames,
                          self.graph.shapes))
        return self._payload_of(nodes, frames, shapes, roots=set(frames))

    # ------------------------------- a frame as a model canvas (G13)
    #
    # A frame turned into a model canvas keeps being one frame in the graph.
    # What changes is where its contents live — a canvas of their own — and
    # how it draws: a node-like box with declared ports. The wires are the
    # same wires; only the end that is drawn moves to the box.

    def _canvas_pages_first(self) -> list:
        """Page order with the canvas tabs at the front, in the order they
        are already in. They sit under the Model tab that heads them
        (G12/G13), so they belong next to it on the bar — the same
        contiguity a group's pages keep (see core.page_nav).

        A canvas tab that has been put in a group is not one of them: that
        group is its header now, and its section is where it belongs. Two
        headers claiming one tab is what kept pulling it back out.
        """
        from flograph.core.page_nav import CANVAS_KIND
        ids = list(self.graph.pages)
        canvases = [page_id for page_id in ids
                    if self.graph.pages[page_id].kind == CANVAS_KIND
                    and not self.graph.pages[page_id].group]
        held = set(canvases)
        return canvases + [page_id for page_id in ids if page_id not in held]

    def _push_canvas_pages_first(self) -> None:
        """Bring the canvas tabs back together, if a page has just landed
        between them. Inside whatever macro the caller has open, so one
        undo takes the page and its placing together."""
        order = self._canvas_pages_first()
        if order != list(self.graph.pages):
            self.undo_stack.push(ReorderPagesCommand(self.graph, order))

    def _open_frame_canvas(self, frame_id: str) -> None:
        """Show what a box holds: the canvas its contents moved to.

        The tab is only a view of it. Closing the tab leaves the canvas and
        everything on it exactly where it was, so opening the box again
        simply puts the tab back — on the same canvas id, which is what the
        contents carry and what the box points at.
        """
        from flograph.core.page_nav import CANVAS_KIND
        frame = self.graph.frames.get(frame_id)
        if frame is None or not frame.own_canvas:
            return
        if frame.own_canvas not in self.graph.pages:
            self.undo_stack.beginMacro("open canvas")
            self.undo_stack.push(AddPageCommand(self.graph, Page(
                id=frame.own_canvas, title=frame.title or "Canvas",
                kind=CANVAS_KIND, color=frame.color)))
            self._push_canvas_pages_first()
            self.undo_stack.endMacro()
        self.page_bar.select_page(frame.own_canvas)

    def _crossing_ports(self, inside: set) -> tuple:
        """A declared port for every wire crossing into `inside`, named
        after the inner port and kept unique — the interface the block
        already has, before anybody renames it."""
        from flograph.core import FramePort
        ports: list = []
        seen: set = set()
        for conn in self.graph.connections.values():
            src_in = conn.src_node in inside
            dst_in = conn.dst_node in inside
            if src_in == dst_in:
                continue        # wholly inside, or wholly outside
            node_id, port, side = ((conn.dst_node, conn.dst_port, "input")
                                   if dst_in else
                                   (conn.src_node, conn.src_port, "output"))
            if (node_id, port) in seen:
                continue        # one port, however many wires reach it
            seen.add((node_id, port))
            name = port
            if any(p.name == name for p in ports):
                node = self.graph.nodes.get(node_id)
                name = f"{node.label if node else node_id} {port}"
            ports.append(FramePort(name=name, node_id=node_id, port=port,
                                   side=side))
        return tuple(ports)

    def _frame_to_canvas(self, frame_id: str) -> None:
        """Right-click a frame ▸ Turn into a Model Canvas."""
        from flograph.core.page_nav import CANVAS_KIND
        from .canvas.node_item import COMPACT_MIN_H, COMPACT_W
        frame = self.graph.frames.get(frame_id)
        item = self.scene.frame_items.get(frame_id)
        if frame is None or item is None or frame.own_canvas:
            return
        # A folded one is opened first (flograph issue #151): it would go on
        # hiding its steps on the canvas they move to. What it holds is what
        # it wrote down, not what it happens to be parked over.
        node_ids, frame_ids = self.scene.frame_contents(item)
        region = item.expanded_rect()
        shape_ids = [
            shape_id for shape_id, shape_item in self.scene.shape_items.items()
            if self.scene.on_canvas(self.graph.shapes.get(shape_id))
            and region.contains(shape_item.sceneBoundingRect().center())]
        page = Page(id=uuid.uuid4().hex, title=frame.title or "Canvas",
                    kind=CANVAS_KIND, color=frame.color)
        ports = self._crossing_ports(set(node_ids))
        self.undo_stack.beginMacro("turn into a model canvas")
        try:
            if frame.collapsed:
                self.undo_stack.push(SetFrameCollapsedCommand(
                    self.graph, frame_id, False))
            self.undo_stack.push(AddPageCommand(self.graph, page))
            with self.scene.one_sweep():
                for kind, ids in (("node", node_ids), ("frame", frame_ids),
                                  ("shape", shape_ids)):
                    for item_id in ids:
                        self.undo_stack.push(SetItemCanvasCommand(
                            self.graph, kind, item_id, page.id))
            self.undo_stack.push(SetFrameCanvasCommand(
                self.graph, frame_id, page.id, ports=ports,
                box_size=(COMPACT_W, COMPACT_MIN_H)))
            self._push_canvas_pages_first()
        finally:
            # one left open would take in all that is done from here on, and
            # nothing could be undone any more
            self.undo_stack.endMacro()
        self.show_status(
            f"“{frame.title}” is a model canvas now — double-click the box "
            f"to open it, or right-click ▸ Inputs and Outputs… to name its "
            f"edges.", 7000)

    #: Where a block lands when its box becomes a frame again: in from the
    #: box's own corner, with room above for the title bar it grows back.
    HOMECOMING_INSET = (40.0, 70.0)

    def _contents_bounds(self, nodes, frames, shapes) -> QRectF:
        """What a canvas's contents cover. The drawn bounds where the canvas
        has an item for something (a card is far bigger than its position
        suggests), the model's own rect otherwise."""
        bounds = QRectF()
        for node in nodes:
            item = self.scene.node_items.get(node.id)
            bounds = bounds.united(
                item.sceneBoundingRect() if item is not None
                else QRectF(node.pos[0], node.pos[1], 60.0, 60.0))
        for frame in frames:
            bounds = bounds.united(QRectF(*frame.rect))
        for shape in shapes:
            bounds = bounds.united(QRectF(*shape.rect))
        return bounds

    def _canvas_to_frame(self, frame_id: str) -> None:
        """Right-click a box ▸ Turn back into a Frame.

        The contents come back to the canvas the box sits on, laid out from
        the box's own corner — down and to the right — so the block
        reappears where the box was standing rather than back at whatever
        coordinates it happened to have before. The region grows to fit
        them, and the tab goes with it.
        """
        from .commands import (MoveNodesCommand, UpdateFrameCommand,
                               UpdateShapeCommand)
        frame = self.graph.frames.get(frame_id)
        if frame is None or not frame.own_canvas:
            return
        canvas_id = frame.own_canvas
        home = frame.canvas
        nodes = [n for n in self.graph.nodes.values() if n.canvas == canvas_id]
        frames = [f for f in self.graph.frames.values()
                  if f.canvas == canvas_id]
        shapes = [s for s in self.graph.shapes.values()
                  if s.canvas == canvas_id]
        bounds = self._contents_bounds(nodes, frames, shapes)
        inset_x, inset_y = self.HOMECOMING_INSET
        box_x, box_y = frame.rect[0], frame.rect[1]
        dx = (box_x + inset_x) - bounds.left() if not bounds.isNull() else 0.0
        dy = (box_y + inset_y) - bounds.top() if not bounds.isNull() else 0.0
        region = (box_x, box_y,
                  max(bounds.width() + 2 * inset_x, 240.0),
                  max(bounds.height() + inset_y + inset_x, 160.0))

        self.undo_stack.beginMacro("turn back into a frame")
        with self.scene.one_sweep():
            if nodes and (dx or dy):
                self.undo_stack.push(MoveNodesCommand(self.graph, {
                    node.id: (node.pos, (node.pos[0] + dx, node.pos[1] + dy))
                    for node in nodes}))
            for inner in frames:
                x, y, width, height = inner.rect
                self.undo_stack.push(UpdateFrameCommand(
                    self.graph, inner.id,
                    rect=(x + dx, y + dy, width, height)))
            for shape in shapes:
                x, y, width, height = shape.rect
                self.undo_stack.push(UpdateShapeCommand(
                    self.graph, shape.id, label="move shape",
                    rect=(x + dx, y + dy, width, height)))
            for kind, items in (("node", nodes), ("frame", frames),
                                ("shape", shapes)):
                for item in items:
                    self.undo_stack.push(SetItemCanvasCommand(
                        self.graph, kind, item.id, home))
        self.undo_stack.push(SetFrameCanvasCommand(self.graph, frame_id, ""))
        # after the conversion put the remembered region back: the block is
        # laid out from here now, so the frame is sized to what it holds
        self.undo_stack.push(UpdateFrameCommand(self.graph, frame_id,
                                                rect=region))
        if canvas_id in self.graph.pages:
            self.undo_stack.push(RemovePageCommand(self.graph, canvas_id))
        self.undo_stack.endMacro()

    def _frame_port_candidates(self, frame) -> list:
        """Every port of every node on the box's canvas — what the Inputs
        and Outputs dialog offers. Inputs first, then outputs, each in node
        order, so the list reads down the box's left edge and then its
        right."""
        rows = []
        for node in self.graph.nodes.values():
            if node.canvas != frame.own_canvas:
                continue
            for spec in node.spec.inputs:
                rows.append((node.id, node.label, spec.name, "input"))
            for spec in node.spec.outputs:
                rows.append((node.id, node.label, spec.name, "output"))
        rows.sort(key=lambda row: (row[3] != "input", row[1], row[2]))
        return rows

    def _edit_frame_ports(self, frame_id: str) -> None:
        """Right-click a box ▸ Inputs and Outputs…"""
        from PySide6.QtWidgets import QDialog
        from .canvas.frame_ports_dialog import FramePortsDialog
        frame = self.graph.frames.get(frame_id)
        if frame is None or not frame.own_canvas:
            return
        candidates = self._frame_port_candidates(frame)
        if not candidates:
            self.show_status(
                "Nothing on this canvas has ports to show yet.", 5000)
            return
        dialog = FramePortsDialog(frame.title, candidates, frame.ports, self)
        if dialog.exec() != QDialog.Accepted:
            return
        self.undo_stack.push(SetFrameCanvasCommand(
            self.graph, frame_id, frame.own_canvas, ports=dialog.ports(),
            box_size=(frame.rect[2], frame.rect[3])))

    def _show_canvas_tab(self, page_id, canvas_page) -> None:
        """Put the shared canvas view the way this tab left it: fenced to the
        tab's frame or not, at the zoom and place it had. A frame's tab seen
        for the first time opens on its frame; a whole-canvas tab opens
        wherever the canvas was, which is the view it was made from."""
        fence = (canvas_page.frame or None) if canvas_page else None
        if canvas_page is None:
            canvas_id = ""                       # the model canvas
        elif fence is not None:
            # a frame's tab fences whichever canvas the frame itself is on
            frame = self.graph.frames.get(fence)
            canvas_id = getattr(frame, "canvas", "") if frame else ""
        else:
            canvas_id = canvas_page.id           # a canvas of its own
        self.scene.set_canvas(canvas_id)
        self.view.set_fence(fence)
        self.view.minimap.setVisible(self.minimap_enabled and fence is None)
        if page_id == self._view_shows_tab:
            return      # back from a dashboard: the view never moved
        self._view_shows_tab = page_id
        state = self._canvas_view_states.get(page_id)
        if state is not None:
            self.view.restore_view_state(state)
        elif fence is not None:
            self.view.scene().clearSelection()
            self.view.frame_content()
        elif canvas_page is not None and self._all_out_of_view():
            # what is on a box's canvas can be far from where the box is
            self.scene.flush_rect_fit()
            self.view.frame_content()

    def _all_out_of_view(self) -> bool:
        """Whether there is something on this canvas and none of it shows."""
        shown = self.view.mapToScene(
            self.view.viewport().rect()).boundingRect()
        there = [item.sceneBoundingRect()
                 for items in (self.scene.node_items, self.scene.frame_items)
                 for item in items.values() if item.isVisible()]
        return bool(there) and not any(map(shown.intersects, there))

    # --------------------------------------- how the bar was left (#3, #4)

    def _capture_view_state(self) -> None:
        """Copy the tab bar's folds and each canvas tab's place into the
        graph, so a save carries them.

        Done here rather than as the user folds or pans, and deliberately
        not through a command: neither is a change to the *project*, and
        marking it modified because a section was tidied away would ask you
        to save for having looked at something. The price is that a fold
        you never save is a fold you keep only for the session, which is
        the same bargain as any other unsaved change.
        """
        if self._on_canvas_tab:
            # the tab being looked at has not written its place down yet —
            # that happens on the way out of it
            self._canvas_view_states[self._current_page_id] = \
                self.view.view_state()
        self.graph.folded_page_groups = self.page_bar.folded_groups()
        self.graph.canvases_folded = self.page_bar.model_folded()
        self.graph.canvas_views = {
            page_id or "": (float(zoom), float(centre.x()), float(centre.y()))
            for page_id, (zoom, centre) in self._canvas_view_states.items()}
        # Not how the bar was left, but the same kind of thing: what only the
        # canvas can say, and `flograph run` needs from the file.
        self.graph.frame_holds = self.scene.flagged_frame_members()

    def _restore_view_state(self) -> None:
        """Put back what `_capture_view_state` wrote, for a project just
        opened. The folds go on last: `select_page` brings a page out of a
        folded section to show it, so folding first and selecting after is
        the order that leaves the bar agreeing with itself."""
        self._canvas_view_states = {
            (page_id or None): (zoom, QPointF(x, y))
            for page_id, (zoom, x, y) in self.graph.canvas_views.items()}
        # the tab showing now has to be put there by hand: it was selected
        # before these arrived, so `_show_canvas_tab` had nothing to read
        if self._on_canvas_tab:
            state = self._canvas_view_states.get(self._current_page_id)
            if state is not None:
                # the span has to cover where we are going before the view
                # can be sent there — a fitted scene rect clamps a centre
                # it does not yet reach (see ContentFittedSceneRect)
                self.scene.flush_rect_fit()
                self.view.restore_view_state(state)
        self.page_bar.set_model_folded(self.graph.canvases_folded)
        self.page_bar.set_folded_groups(self.graph.folded_page_groups)

    def _onto_the_canvas(self) -> None:
        """Step aside to the model canvas from a dashboard or report page,
        for something only the canvas can do. A frame's tab already is the
        canvas, so it stays; a jump to something outside the frame takes
        itself out (NodeGraphView._escape_fence_for)."""
        if not self._on_canvas_tab:
            self.page_bar.select_page(None)

    def _onto_canvas_of(self, obj) -> None:
        """Step onto the canvas `obj` (a node, frame or shape) is drawn on.

        With more than one canvas, a jump to something on another one would
        otherwise centre on a place this canvas has nothing at — the view
        moves and nothing is there. Already on its canvas, a frame's tab
        stays put, as _onto_the_canvas leaves it."""
        canvas_id = getattr(obj, "canvas", "") or ""
        if self._on_canvas_tab and self.scene.canvas_id == canvas_id:
            return
        self._select_canvas(canvas_id)

    def _select_canvas(self, canvas_id: str) -> None:
        """Select the whole-canvas tab for `canvas_id`: the Model tab for "",
        else the canvas tab of that id — put back first if it was a box's
        (G13) whose tab has been closed, since the box still holds it."""
        if not canvas_id:
            self.page_bar.select_page(None)
            return
        if self._canvas_page(canvas_id) is None:
            box = next((f for f in self.graph.frames.values()
                        if f.own_canvas == canvas_id), None)
            if box is None:
                return
            self._open_frame_canvas(box.id)
            return
        self.page_bar.select_page(canvas_id)

    def _place_model_docks(self, was_away: bool) -> None:
        """Hide the model docks, or bring them back, to match what is showing
        now. `was_away` is whether they were already put away before it."""
        away = self._docks_away()
        if away:
            # snapshot only when actually leaving the model canvas: between
            # two dashboard pages everything is already hidden, and "all
            # hidden" is also what Hide All Panels leaves behind, so dock
            # visibility can't tell the two apart on its own
            if not was_away:
                self._docks_open_on_model_page = [
                    dock for dock in self._model_docks if not dock.isHidden()]
            for dock in self._model_docks:
                dock.setVisible(False)
        elif was_away:
            # only what was open before, so a round trip through a dashboard
            # page doesn't reopen a dock someone deliberately closed
            for dock in self._model_docks:
                dock.setVisible(dock in self._docks_open_on_model_page)
        for strip in self._edge_strips.values():
            strip.set_enabled(not away)

    def _add_page(self, kind: str = "dashboard") -> None:
        from .report import STARTER_BODY
        page = Page(id=uuid.uuid4().hex, title=self._next_page_title(kind),
                    kind=kind,
                    # a blank report page is a blank text box with no clue
                    # that ![[...]] is a thing, so it starts with the syntax
                    body=STARTER_BODY if kind == "report" else "",
                    # a new report opens on the Web preview: most are read
                    # on a screen before anyone prints one (Page.preview_mode)
                    preview_mode="web" if kind == "report" else "pages")
        self.undo_stack.beginMacro(f"add {kind} page")
        self.undo_stack.push(AddPageCommand(self.graph, page))
        # canvas tabs live next to the Model tab that heads them (G12/G13)
        self._push_canvas_pages_first()
        self.undo_stack.endMacro()
        self.page_bar.select_page(page.id)

    def _next_page_title(self, kind: str = "dashboard") -> str:
        stem = {"report": "Report", "canvas": "Model"}.get(kind, "Page")
        titles = {p.title for p in self.graph.pages.values()}
        n = len(self.graph.pages) + 1
        if kind == "canvas":
            n = max(n, 2)       # the Model tab itself is the first
        while f"{stem} {n}" in titles:
            n += 1
        return f"{stem} {n}"

    def _rename_page(self, page_id: str, title: str) -> None:
        page = self.graph.pages.get(page_id)
        if page is not None and title != page.title:
            self.undo_stack.push(RenamePageCommand(self.graph, page_id, title))

    def _recolor_page(self, page_id: str, color) -> None:
        page = self.graph.pages.get(page_id)
        if page is not None and page.color != color:
            self.undo_stack.push(SetPageColorCommand(self.graph, page_id, color))

    def _reorder_pages(self, order: list[str]) -> None:
        from flograph.core.page_nav import gather_groups
        current = list(self.graph.pages)
        if sorted(order) != sorted(current):
            self.page_bar.set_page_order(current)  # bar drifted; re-sync from graph
            return
        # an order that splits a group's run is gathered back into one
        # section (AB4); a drag that changes a tab's group comes through
        # _move_page instead, with the group it landed in
        order = gather_groups(order, self._page_groups())
        if order != current:
            self.undo_stack.push(ReorderPagesCommand(self.graph, order))
        else:
            self.page_bar.set_page_order(current)   # the drag came to nothing

    def _move_page(self, order: list[str], page_id: str, group: str) -> None:
        """A page tab dropped where it lands in another group, or out of its
        own: the group and the place in one undo step. The order is still
        gathered, so the group it left stays one section.

        A canvas tab moves like any other page. It used to be refused: the
        Model tab headed every canvas tab, so a group taking one left two
        headers arguing over it. Now the group has it outright and the
        Model tab heads only what no group has taken (`_canvas_tabs`), so
        a model built for one part of a project can be filed with the
        pages for that part.
        """
        from flograph.core.page_nav import gather_groups
        from .commands import SetPageGroupCommand
        page = self.graph.pages.get(page_id)
        group = str(group or "").strip()
        if page is None or page.group == group:
            self._reorder_pages(order)
            return
        current = list(self.graph.pages)
        if sorted(order) != sorted(current):
            self.page_bar.set_page_order(current)  # bar drifted; re-sync
            return
        new_order = gather_groups(order, {**self._page_groups(),
                                          page_id: group})
        self.undo_stack.beginMacro("group page" if group else "ungroup page")
        self.undo_stack.push(SetPageGroupCommand(self.graph, page_id, group))
        if new_order != current:
            self.undo_stack.push(ReorderPagesCommand(self.graph, new_order))
        self.undo_stack.endMacro()
        # the bar already shows the drop; make sure it matches what was kept
        self.page_bar.set_page_order(list(self.graph.pages))

    def _page_groups(self) -> dict[str, str]:
        return {page_id: page.group for page_id, page in self.graph.pages.items()}

    def _set_page_group(self, page_id: str, group: str,
                        color: Optional[str] = None) -> None:
        """Put a page in a section of the tab bar (AB4) — and, in the same
        undo step, next to the rest of that section, and (from New group…)
        with the colour it was given. No colour leaves the group's alone."""
        from flograph.core.page_nav import order_after_regroup
        from .commands import SetPageGroupColorCommand, SetPageGroupCommand
        page = self.graph.pages.get(page_id)
        group = str(group or "").strip()
        if (page is not None and group and not color
                and group not in self._page_groups().values()
                and not self.graph.page_group_colors.get(group)):
            # A brand-new section settles its **Automatic** colour here,
            # once, and keeps it. Left to be worked out from its members
            # every time the bar was rebuilt, the section re-took the
            # colour of whichever coloured page came first — so dragging a
            # blue page into a red group turned the group blue, and a
            # plain group gained a colour from the first coloured page put
            # in it. Neither is a thing anybody asked for: Automatic is a
            # starting point, not a standing rule.
            #
            # The accent is pinned outright when there is nothing to take
            # a colour from, rather than left unset. Unset *is* "borrow
            # from the members", so leaving it there would keep the second
            # half of the bug — and the accent is the colour the section
            # was being drawn in anyway, so nothing looks different for
            # having said it. **Reset colour** clears it and hands the
            # section back to its pages, which is what that entry means.
            color = page.color or theme.SELECTION_OUTLINE.name()
        recolor = bool(group and color
                       and self.graph.page_group_colors.get(group) != color)
        if page is None or (page.group == group and not recolor):
            return
        order = list(self.graph.pages)
        new_order = order_after_regroup(order, self._page_groups(),
                                        page_id, group)
        self.undo_stack.beginMacro("group page" if group else "ungroup page")
        if page.group != group:
            self.undo_stack.push(SetPageGroupCommand(self.graph, page_id, group))
            if new_order != order:
                self.undo_stack.push(ReorderPagesCommand(self.graph, new_order))
        if recolor:
            self.undo_stack.push(
                SetPageGroupColorCommand(self.graph, group, color))
        self.undo_stack.endMacro()

    def _recolor_page_group(self, group: str, color) -> None:
        from .commands import SetPageGroupColorCommand
        if self.graph.page_group_colors.get(group) != (color or None):
            self.undo_stack.push(
                SetPageGroupColorCommand(self.graph, group, color))

    def _on_page_groups_changed(self) -> None:
        self.page_bar.set_group_colors(self.graph.page_group_colors)

    def _rename_page_group(self, old: str, new: str) -> None:
        """Rename a section — every page carrying the name — or, with "",
        take the section away and leave its pages where they are. Renaming
        onto a name already in use merges the two."""
        from flograph.core.page_nav import gather_groups
        from .commands import SetPageGroupColorCommand, SetPageGroupCommand
        new = str(new or "").strip()
        members = [page_id for page_id, page in self.graph.pages.items()
                   if page.group == old]
        if not members or new == old:
            return
        order = list(self.graph.pages)
        groups = {**self._page_groups(), **{page_id: new for page_id in members}}
        new_order = gather_groups(order, groups)
        color = self.graph.page_group_colors.get(old)
        self.undo_stack.beginMacro("rename group" if new else "ungroup")
        for page_id in members:
            self.undo_stack.push(SetPageGroupCommand(self.graph, page_id, new))
        if new_order != order:
            self.undo_stack.push(ReorderPagesCommand(self.graph, new_order))
        if color:
            # the colour belongs to the section, whatever it is called — and
            # a merge into a group with a colour of its own keeps that one
            if new and not self.graph.page_group_colors.get(new):
                self.undo_stack.push(
                    SetPageGroupColorCommand(self.graph, new, color))
            self.undo_stack.push(
                SetPageGroupColorCommand(self.graph, old, None))
        self.undo_stack.endMacro()

    def _duplicate_page(self, page_id: str) -> None:
        from flograph.core.page_nav import CANVAS_KIND, gather_groups
        page = self.graph.pages.get(page_id)
        # one step: the copy lands last, and a copy of a grouped page then
        # moves in beside the rest of its group rather than starting a
        # second section of the same name at the end of the bar
        self.undo_stack.beginMacro("duplicate page")
        self.undo_stack.push(DuplicatePageCommand(self.graph, page_id))
        dup_id = self._last_duped_id
        if page is not None and page.kind == CANVAS_KIND and not page.frame:
            # a canvas *is* what is on it, so the copy gets copies of it all
            payload = self._canvas_payload(page_id)
            if payload is not None:
                self._insert_payload(payload, offset=(0.0, 0.0),
                                     label="duplicate canvas", canvas=dup_id)
        order = list(self.graph.pages)
        gathered = gather_groups(order, self._page_groups())
        if gathered != order:
            self.undo_stack.push(ReorderPagesCommand(self.graph, gathered))
        self.undo_stack.endMacro()
        self.page_bar.select_page(dup_id)

    @property
    def _last_duped_id(self) -> str:
        return list(self.graph.pages.keys())[-1]

    def _delete_page(self, page_id: str) -> None:
        from flograph.core.page_nav import CANVAS_KIND
        page = self.graph.pages.get(page_id)
        if page is None:
            return
        if page.kind == CANVAS_KIND:
            self._close_canvas_tab(page)
            return
        if page.tiles:
            answer = QMessageBox.question(
                self, "Delete page",
                f"Delete page “{page.title}” and its {len(page.tiles)} "
                f"tile(s)?")
            if answer != QMessageBox.Yes:
                return
        self.undo_stack.push(RemovePageCommand(self.graph, page_id))

    def _on_tile_dropped(self, page_id: str, node_id: str,
                         scene_pos: QPointF) -> None:
        node = self.graph.nodes.get(node_id)
        if node is None or page_id not in self.graph.pages:
            return
        width, height = default_tile_size(node)
        tile = Tile(id=uuid.uuid4().hex, node_id=node_id,
                    port=default_tile_port(node),
                    rect=(scene_pos.x(), scene_pos.y(), width, height))
        self.undo_stack.push(AddTileCommand(self.graph, page_id, tile))

    def _add_tile_to_page(self, page_id: str, node_id: str) -> None:
        """Context-menu path: place the tile near the page's visible center,
        cascading a little so stacked adds don't hide each other."""
        widget = self._dashboard_pages.get(page_id)
        if widget is not None:
            center = widget.view.mapToScene(
                widget.view.viewport().rect().center())
        else:
            center = QPointF(0, 0)
        count = len(self.graph.pages[page_id].tiles)
        offset = 24.0 * (count % 8)
        self._on_tile_dropped(page_id, node_id,
                              QPointF(center.x() - 210 + offset,
                                      center.y() - 160 + offset))
        self.page_bar.select_page(page_id)

    def _add_tiles_to_page(self, page_id: str, node_ids: list) -> None:
        """The same, for a selection — one undo step for the lot. Each tile
        still goes through _add_tile_to_page, so they cascade off each other
        instead of landing in one pile."""
        if not node_ids:
            return
        if len(node_ids) == 1:
            self._add_tile_to_page(page_id, node_ids[0])
            return
        self.undo_stack.beginMacro(f"add {len(node_ids)} tiles")
        for node_id in node_ids:
            self._add_tile_to_page(page_id, node_id)
        self.undo_stack.endMacro()

    def _add_tile_on_new_page(self, node_ids) -> None:
        """A page made for whatever was selected. Takes one id or a list."""
        if isinstance(node_ids, str):
            node_ids = [node_ids]
        if not node_ids:
            return
        self.undo_stack.beginMacro("add to new page")
        page = Page(id=uuid.uuid4().hex, title=self._next_page_title())
        self.undo_stack.push(AddPageCommand(self.graph, page))
        for node_id in node_ids:
            self._add_tile_to_page(page.id, node_id)
        self.undo_stack.endMacro()

    def _on_node_failed(self, node_id: str, error) -> None:
        if node_id in self.graph.nodes:
            error = replace(error, message=(self._why_stopped(node_id)
                                            or error.message))
            self.show_status(
                f"{self.graph.nodes[node_id].label}: {error.message}", 8000)
        self.editor_panel.on_node_failed(node_id, error)
        if node_id in self._node_windows:
            self._node_windows[node_id].editor_panel.on_node_failed(
                node_id, error)
        node = self.graph.nodes.get(node_id)
        if node is not None and card_kind(node) == "grid":
            self._on_grid_node_succeeded(node_id)   # show what it stopped at

    # A step that stopped may know the step that puts it right: what the
    # Inspector's button, the link in the Log and the node's menu offer.

    def _runs_on(self, node_id: str) -> tuple:
        """What a step is given, as far as it shows without a look at the
        values: its script and settings, the flow's date order, and where its
        inputs come from, with whether each is out of date."""
        node = self.graph.nodes[node_id]
        looks = {p.name for p in node.spec.params if p.cosmetic}
        return (node.spec, {name: value for name, value in node.params.items()
                            if name not in looks},
                {(conn.dst_port, conn.src_node, conn.src_port,
                  self.graph.nodes[conn.src_node].dirty)
                 for conn in self.graph.in_connections(node_id)
                 if not is_flow(conn.dst_port)}, self.graph.date_order)

    def _fixes_for(self, node_id: str) -> list[dict]:
        """The fix a failed node's error carries (NodeError.fix), while it can
        go in as the flow stands and the step is as it was when it stopped.
        Two where a column can be read two ways: the other one is its "or".
        With each, what it would add, as "about" and as a tooltip. Asked for
        on every selection, so it looks at this one node."""
        node, error = self.graph.nodes.get(node_id), self._errors.get(node_id)
        if (node is None or error is None or not error.fix
                or node.status is not NodeStatus.ERROR
                or node.status_message != error.message
                or node.locked or self._changed_since(node_id)):
            return []
        ways, other = [error.fix], error.fix.get("or")
        # whole, as engine.errors asks of the first, and to be told from it
        if (isinstance(other, dict) and isinstance(other.get("params"), dict)
                and isinstance(other["params"].get("columns", ""), str)
                and isinstance(other.get("type_id"), str)
                and isinstance(other.get("label"), str)
                and other["label"].strip() not in ("", error.fix["label"])):
            ways.append({**other, "port": error.fix["port"]})
        said = [(fix, self._fix_in_words(fix)) for fix in ways
                if self.scene.can_put_in_front(node_id, fix)]
        return [{**fix, "about": about, "tip":
                 f"In front of this step: {about}. Undo takes it out again."}
                for fix, about in said]

    def _changed_since(self, node_id: str) -> bool:
        """Whether a step has other settings or another input by now than
        when it ran."""
        return self._ran_on.get(node_id) != self._runs_on(node_id)

    def _why_stopped(self, node_id: str) -> str:
        """The reason a failed step gave, for the places that show it. It may
        speak of the buttons, which are there only as long as the offer is:
        without them it says what to do by hand, and what is in the way."""
        node, error = self.graph.nodes.get(node_id), self._errors.get(node_id)
        if node is None:
            return ""                   # deleted while it ran
        if (error is None or not error.fix
                or node.status_message != error.message
                or self._fixes_for(node_id)):
            return node.status_message
        said = error.by_hand or error.message
        if self._changed_since(node_id):
            said += (" This step or its input has changed since then: run "
                     "it again.")
        elif node.locked and self.scene.can_put_in_front(node_id, error.fix):
            said += (" This step is locked: once you unlock it, one click "
                     "does that.")
        return said

    def _fix_in_words(self, fix: dict) -> str:
        """'revenue as float, Thousands mark ","': the settings a fix brings,
        as the Properties panel names them."""
        spec = self.registry.get(fix["type_id"])
        params = {**spec.default_params(), **fix["params"]}
        said = [f"{params['columns']} as {params['to']}"
                if "columns" in params and "to" in params else ""]
        for p in spec.params:
            value = params[p.name]
            if (p.name in ("columns", "to") or value == p.default
                    or not p.visible_for(params)):
                continue
            if isinstance(value, bool):
                said.append(f'"{p.label}" {"ticked" if value else "unticked"}')
            else:
                said.append(f'{p.label} "{value}"')
        return ", ".join(filter(None, said))

    def _put_fix_in_front(self, node_id: str, label: str) -> None:
        """Take a failed node's offer, the one that says `label`: one undo
        step. It never runs by itself, so that what it added can be looked at
        first."""
        self._flush_pending_edits()
        node = self.graph.nodes.get(node_id)
        fix = next((fix for fix in self._fixes_for(node_id)
                    if fix["label"] == label), None)
        if node is None:
            return
        if fix is None:
            self.show_status(
                f"{node.label} has changed since then. Press Run to see where "
                f"it stands", 8000)
            return
        self._onto_canvas_of(node)
        there = set(self.graph.nodes)
        added = self.scene.put_in_front(node_id, fix)
        step = self.graph.nodes[added].label
        run, picked = self._how_to_run(added, node_id)
        self.scene.clearSelection()
        self.scene.select_items([self.scene.node_items[n] for n in picked])
        self.view.ensureVisible(self.scene.node_items[added], 40, 40)
        self.show_status(
            f"{fix['params']['columns']} added to {step}, in front of "
            f"{node.label}. {run}" if added in there else
            f"{step} added in front of {node.label}: {fix['about']}. {run}")

    def _how_to_run(self, added: str, node_id: str) -> tuple[str, list[str]]:
        """What to press for the stopped step to run again, with the step
        `added` in front of it, and what is to be selected then. Run passes
        by what runs only when asked, so it goes by the engine's own plan."""
        from flograph.engine.scheduler import build_plan
        flags, both = self.engine.run_flags(), [added, node_id]

        def runs(*asked: str) -> bool:
            return node_id in build_plan(self.graph, asked or self.graph.nodes,
                                         self.engine.cache, asked, flags)
        if runs():
            return "Press Run", [added]
        if runs(*both):
            held = [self.graph.nodes[n].label for n in both if flags.manual(n)]
            return (f"{' and '.join(held)} run{'s' * (len(held) == 1)} only "
                    f"when asked. Press Run Selected"), both
        return (f"Run leaves {self.graph.nodes[node_id].label} out for now: "
                f"it, or a step before it, is frozen, switched off or runs "
                f"only when asked"), [added]

    def _on_selection_changed(self) -> None:
        items = self.scene.selected_node_items()
        title_bar = getattr(self, "_title_bar", None)
        if title_bar is not None:
            title_bar.on_selection(len(items))
        node_id = items[0].node.id if len(items) == 1 else None
        self.params_panel.set_node(node_id)
        self.editor_panel.set_node(node_id)
        self.resource_monitor.set_node(node_id)
        shapes = self.scene.selected_shape_items()
        shape_id = (shapes[0].shape_model.id
                    if len(shapes) == 1 and not items
                    and not self.scene.selected_frame_items() else None)
        self.shape_panel.set_shape(shape_id)
        self._properties_stack.setCurrentWidget(
            self.shape_panel if shape_id is not None else self.params_panel)
        if node_id is not None:
            self.inspector_panel.show_node(node_id)
            return
        wires = [i for i in self.scene.selectedItems()
                 if isinstance(i, ConnectionItem)]
        if len(wires) == 1:
            self.inspector_panel.show_wire(wires[0].conn)
        else:
            self.inspector_panel.show_node(None)

    def _on_node_double_clicked(self, node_id: str) -> None:
        """Plain double-click on a node's body. What it opens is the user's
        choice (Settings > Canvas), defaulting to Properties — which is what
        you want nine times out of ten, code being the rarer errand."""
        node = self.graph.nodes.get(node_id)
        if node is None:
            return
        action = self.double_click_action
        if action == "rename":
            self._rename_node(node_id)
            return
        # Notes and buttons are edited through their params whatever the
        # setting says: their "code" is boilerplate nobody wants, and their
        # text *is* a param.
        if action == "code" and card_kind(node) not in ("note", "button"):
            self.editor_panel.set_node(node_id)
            self._reveal_dock(self.editor_dock)
            self.editor_panel.editor.setFocus()
            return
        self.params_panel.set_node(node_id)
        self._reveal_dock(self.properties_dock)

    def _review_code(self, node_id: str) -> None:
        """Flo's Review code link: the node, and its code editor open on it."""
        if node_id not in self.graph.nodes:
            return
        self._navigate_to("node", node_id)
        self.editor_panel.set_node(node_id)
        self._reveal_dock(self.editor_dock)

    def open_node_window(self, node_id: str, tab: str = "properties") -> None:
        """Ctrl+double-click: this node's Properties and Code in a window of
        their own, so it can sit beside another node's. One window per node —
        see NodeWindow on why the same node twice is not offered."""
        if node_id not in self.graph.nodes or self.app_view.on:
            return
        window = self._node_windows.get(node_id)
        if window is None:
            from .node_window import NodeWindow
            window = NodeWindow(self.graph, self.undo_stack, self.registry,
                                node_id, cache=self.engine.cache, parent=self)
            window.save_as_user_node_requested.connect(self._save_as_user_node)
            window.editor_panel.failure_of = self.stopped_steps.in_code
            window.editor_panel.show_failure()
            self.engine.node_succeeded.connect(
                window.editor_panel.on_node_succeeded)
            window.closed.connect(self._on_node_window_closed)
            self._node_windows[node_id] = window
        window.show_tab(tab)
        window.show()
        window.raise_()
        window.activateWindow()

    def _on_node_window_closed(self, node_id: str) -> None:
        """Code typed in the window and not applied goes to the Code panel,
        where closing flograph asks about it."""
        window = self._node_windows.pop(node_id, None)
        if window is None or not self.isVisible():
            return      # flograph is closing, and has asked
        code = window.editor_panel.unapplied().get(node_id)
        if code is None:
            return
        name = self.graph.nodes[node_id].label
        there = self.editor_panel.unapplied().get(node_id, code)
        if there != code and QMessageBox.question(
                self, "Code not applied",
                f"The Code panel has other code for ‘{name}’ that isn't "
                f"applied either. Put the code from this window in its place?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) != QMessageBox.Yes:
            return
        self.editor_panel.take_over(node_id, code)
        self.show_status(f"The new code for ‘{name}’ isn't applied. The Code "
                         f"panel has it now.", 8000)

    def _reveal_dock(self, dock: QDockWidget) -> None:
        """Open `dock` and bring it to the front of its tab group. show()
        alone isn't enough for a dock the user closed: it also has to be put
        back in the set a dashboard round trip restores, or the next page
        switch would close it again."""
        if self.app_view.on:
            return              # there are no panels there
        dock.show()
        dock.raise_()
        if dock not in self._docks_open_on_model_page:
            self._docks_open_on_model_page.append(dock)

    def _rename_node(self, node_id: str) -> None:
        node = self.graph.nodes.get(node_id)
        if node is None:
            return
        text, ok = QInputDialog.getText(
            self, "Rename node", "Label:", text=node.label)
        if ok:
            new = text.strip() or None
            if new == node.spec.label:
                # dialog pre-fills with the resolved label (falls back to the
                # spec default when unset) — clicking OK unedited must not
                # turn that default into an explicit override
                new = None
            if new != node.label_override:
                self.undo_stack.push(SetLabelCommand(self.graph, node_id, new))

    def _rename_selected(self) -> None:
        items = self.scene.selected_node_items()
        if len(items) == 1:
            self._rename_node(items[0].node.id)

    def _toggle_bypass_selected(self) -> None:
        """Ctrl+B: bypass the selection, or put it back if all of it already
        is. Nodes that cannot be bypassed are left alone rather than
        refusing the lot."""
        ids = [i.node.id for i in self.scene.selected_node_items()
               if can_bypass(i.node.spec)]
        if not ids:
            return
        wanted = not all(self.graph.nodes[i].bypassed for i in ids)
        self._set_bypass_on(ids, wanted)

    def _set_bypass_on(self, ids: list, wanted: bool) -> None:
        ids = [i for i in ids if can_bypass(self.graph.nodes[i].spec)]
        self._set_flag_on(ids, "bypassed", wanted, SetBypassCommand,
                          "bypass nodes" if wanted
                          else "stop bypassing nodes")

    def _run_all(self) -> None:
        if self._cache_still_writing():
            return
        self._flush_pending_edits()
        self.engine.run_all()

    def _run_selected(self) -> None:
        if self._cache_still_writing():
            return
        self._flush_pending_edits()
        targets = [item.node.id for item in self.scene.selected_node_items()]
        if targets:
            self.engine.run_targets(targets)

    def _reset_caches(self) -> None:
        self._flush_pending_edits()
        for node_id in self.graph.nodes:
            self.graph.mark_behind(node_id)     # each once: that is all of them
            self.graph.set_lost(node_id, ())    # said of the result
        self.engine.cache.clear()
        self.page_stack.renew()
        # Reset is "discard everything", not "pretend nothing happened": the
        # cards were displaying values that just got thrown away, and every
        # one still on show is pinning it — a table's model holds its frame,
        # a webview's renderer keeps the last chart it rendered. Clear the
        # canvas cards, refresh dashboard tiles (they re-read the now-empty
        # cache and fall back to their placeholder) and re-read the
        # inspector, so the memory Reset Caches is meant to free is actually
        # released instead of waiting for the user to scroll away.
        for item in self.scene.node_items.values():
            item.clear_output()
        for page in self._dashboard_pages.values():
            scene = getattr(page, "scene", None)
            if scene is not None:
                for item in scene.tile_items.values():
                    item.refresh_content()
        self.inspector_panel.on_cache_cleared()
        self.show_status("Caches cleared — everything is stale", 4000)

    def _reset_caches_for_selection(self) -> None:
        """The same as Reset Caches, but only the selected nodes — for
        freeing the memory a few heavy steps are holding, or forcing just
        them to recompute, without throwing away the whole run."""
        ids = [item.node.id for item in self.scene.selected_node_items()]
        if not ids:
            return
        self._flush_pending_edits()
        # What is below them keeps its last numbers, marked out of date, until
        # new ones arrive: this is also how a database is asked again, and it
        # may not answer.
        self.engine.refresh(ids)
        for node_id in ids:
            self.engine.cache.evict(node_id)
            self.graph.set_lost(node_id, ())
            item = self.scene.node_items.get(node_id)
            if item is not None:
                item.clear_output()
        wanted = set(ids)
        for page in self._dashboard_pages.values():
            scene = getattr(page, "scene", None)
            if scene is not None:
                for tile in scene.tile_items.values():
                    if tile.tile.node_id in wanted:
                        tile.refresh_content()
        self.inspector_panel.on_cache_cleared()
        self.show_status(
            f"Cleared the cache for {len(ids)} "
            f"node{'s' if len(ids) > 1 else ''}", 3000)

    def _show_packages(self) -> None:
        from .packages_dialog import PackagesDialog
        dialog = getattr(self, "_packages_dialog", None)
        if dialog is None:
            dialog = PackagesDialog(self)
            self._packages_dialog = dialog
        dialog.show()
        dialog.raise_()

    def _show_node_packs(self) -> None:
        from .packs_dialog import NodePacksDialog
        dialog = getattr(self, "_node_packs_dialog", None)
        if dialog is None:
            dialog = NodePacksDialog(self)
            self._node_packs_dialog = dialog
        else:
            dialog.refresh()
        dialog.show()
        dialog.raise_()

    def reload_packs(self) -> None:
        """Re-register every node pack and rebuild the library.

        Instances already on the canvas keep the spec they were made with;
        like a reloaded user node, the new script applies to nodes placed
        (or a flow opened) after this.
        """
        from flograph.paths import user_data_dir
        errors = self.registry.load_installed_packs(user_data_dir())
        self.library_tree.reload()
        self._fill_examples_menu()
        if errors:
            path, reason = errors[0]
            more = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
            self.show_status(
                f"Node pack file {path.name} was skipped{more}: {reason}",
                10000)
        else:
            self.show_status("Node packs reloaded", 3000)

    def open_example(self, path) -> None:
        """Open a flow as an example: unsaved, so Save asks where."""
        self._open_example(Path(path))

    def show_packages_for(self, names: list) -> None:
        """Manage Packages with `names` already in its install box — how
        What This Flow Needs hands over. Installing is still a button the
        user presses."""
        self._show_packages()
        self._packages_dialog.prefill(names)

    def _show_requirements(self) -> None:
        from .requirements_dialog import RequirementsDialog
        dialog = getattr(self, "_requirements_dialog", None)
        if dialog is None:
            dialog = RequirementsDialog(self)
            self._requirements_dialog = dialog
        dialog.refresh()
        dialog.show()
        dialog.raise_()

    def _offer_requirements(self) -> None:
        """Say so when the flow just opened needs something this machine
        is missing (AC2): a corner notice that goes away by itself, never a
        dialog, and only for a flow whose nodes would fail without it.
        Settings ▸ Packages turns it off."""
        from .packages_dialog import SETTINGS_NOTIFY_MISSING
        if not self.settings.value(SETTINGS_NOTIFY_MISSING, True, type=bool):
            return
        from flograph.requirements import missing

        from .requirements_dialog import flow_needs
        try:
            gaps = missing(flow_needs(self.graph, name_installed=False))
        except Exception:
            return                  # a scan is never worth failing an open
        if not gaps:
            return
        from . import update_check
        count = len(gaps)
        update_check.NoticeToast(
            self,
            f"This flow needs {count} thing{'s' if count != 1 else ''} "
            f"that {'isn’t' if count == 1 else 'aren’t'} installed",
            "Click to see what", on_click=self._show_requirements,
            name="requirements_toast").show_in_corner()

    def _view_page(self, node_id: str) -> "str | None":
        """The page a webview node is currently showing, or None."""
        from .browser import html_for
        node = self.graph.nodes.get(node_id)
        entry = self.engine.cache.get(node_id) if node is not None else None
        return html_for(node, entry) if node is not None else None

    def _save_view_html(self, node_id: str) -> None:
        """One self-contained file: the view, with any installed web library
        embedded rather than pointed at.

        The card renders from `file://` references into the library store,
        which is right for a card and useless in a file someone else opens —
        so this is where that tie is cut.
        """
        from flograph import weblibs
        node = self.graph.nodes.get(node_id)
        page = self._view_page(node_id)
        if node is None or page is None:
            self.show_status("Nothing to save — run the node first", 5000)
            return
        path = self._save_path_for(node.label, ".html", "Save view as HTML",
                                   "HTML documents (*.html)")
        if path is None:
            return
        try:
            Path(path).write_text(weblibs.inline_page(page), encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "Save failed", str(exc))
            return
        self.show_status(
            f"Saved {path}{self._if_out_of_date(node_id)}", 6000)

    def _export_view_folder(self, node_id: str) -> None:
        """The view as a folder — index.html plus the libraries beside it,
        linked relatively, for dropping on a share or a static host."""
        from flograph import weblibs
        from PySide6.QtWidgets import QFileDialog
        node = self.graph.nodes.get(node_id)
        page = self._view_page(node_id)
        if node is None or page is None:
            self.show_status("Nothing to export — run the node first", 5000)
            return
        folder = QFileDialog.getExistingDirectory(
            self, "Export view into a folder")
        if not folder:
            return
        from .browser import slug
        target = Path(folder) / slug(node.label)
        try:
            target.mkdir(parents=True, exist_ok=True)
            rewritten, written = weblibs.bundle_page(page, target)
            (target / "index.html").write_text(rewritten, encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "Export failed", str(exc))
            return
        self.show_status(
            f"Exported {target} ({len(written) + 1} files)"
            f"{self._if_out_of_date(node_id)}", 6000)

    def _show_weblibs(self) -> None:
        """Tools ▸ Web Libraries — the browser-side twin of Manage Packages.
        Kept alive between showings like the packages dialog, so an install
        running in the background survives closing the window."""
        from .weblibs_dialog import WebLibrariesDialog
        dialog = getattr(self, "_weblibs_dialog", None)
        if dialog is None:
            dialog = WebLibrariesDialog(self)
            self._weblibs_dialog = dialog
        dialog.refresh()
        dialog.show()
        dialog.raise_()

    def _create_desktop_shortcut(self) -> None:
        from .desktop_shortcut import ShortcutDialog
        ShortcutDialog(self, self._project_path).exec()

    def _show_ai_settings(self) -> None:
        from .ai_settings_dialog import AiSettingsDialog
        AiSettingsDialog(self).exec()
        self.flo_panel.reload_profiles()

    # what each Ask Flo entry sends; "Ask About…" sends nothing yet
    _FLO_ASKS = (
        ("Explain This", "Explain what this does and how it is set up, "
         "in a few short lines."),
        ("Add a Chart From This", "Add a suitable chart fed from this."),
        ("Suggest a Next Step", "What would be a sensible next step after "
         "this? Suggest it, but don't change anything yet."),
    )

    def _add_flo_menu(self, menu: QMenu, ids: list, title: str) -> None:
        """Ask Flo ▸ on a node, a selection or a frame: the chat opens
        already pointed at them — instead of dragging onto the dock, which
        would scroll the canvas under the drag."""
        if not ids or not self.flo_enabled():
            return
        from .window_frame import frame_icon
        sub = menu.addMenu(frame_icon("sparkle", theme.BUTTON_ACCENT), "Ask Flo")
        sub.setToolTipsVisible(True)
        ask = sub.addAction("Ask About This…")
        ask.setToolTip("Open the Flo Assistant with these nodes attached to "
                       "your next message")
        ask.triggered.connect(lambda: self.ask_flo(ids, title))
        failed = [i for i in ids if i in self.graph.nodes and getattr(
            self.graph.nodes[i].status, "value", "") == "error"]
        if failed:
            why = sub.addAction("Why Did It Fail?")
            why.setToolTip("Quoted values in the error are withheld; "
                           "column names follow what Flo may see")
            why.triggered.connect(lambda: self.ask_flo(
                failed, title, "This failed. What went wrong, and how do I "
                "fix it?"))
        sub.addSeparator()
        for label, prompt in self._FLO_ASKS:
            action = sub.addAction(label)
            action.triggered.connect(
                lambda _=False, p=prompt: self.ask_flo(ids, title, p))

    def flo_enabled(self) -> bool:
        """Settings ▸ General ▸ Flo Assistant. Off by default: Flo is an
        optional extra, not part of what flograph is without it."""
        return self.settings.value("flo/enabled", False, type=bool)

    def set_flo_enabled(self, enabled: bool) -> None:
        """Turn the Flo Assistant's ways in on or off together: the title
        bar's Flo button, Tools ▸ Flo Assistant and its shortcut, the
        View menu's entry for its panel, and Ask Flo on the canvas menus.
        Turning it off closes the panel and stops a reply in progress."""
        enabled = bool(enabled)
        self.settings.setValue("flo/enabled", enabled)
        for action in (self.action_flo, self.flo_dock.toggleViewAction()):
            action.setVisible(enabled)
            action.setEnabled(enabled)
        title_bar = getattr(self, "_title_bar", None)
        if title_bar is not None:
            title_bar.set_flo_shown(enabled)
        if not enabled:
            if self.flo_panel._busy:
                self.flo_panel.stop()
            self.flo_dock.hide()
            opened = getattr(self, "_docks_open_on_model_page", None)
            if opened is not None and self.flo_dock in opened:
                opened.remove(self.flo_dock)
        dialog = getattr(self, "_settings_dialog", None)
        if dialog is not None and dialog.isVisible():
            QTimer.singleShot(0, lambda: dialog.refresh_from(self))

    def ask_flo(self, ids: list, title: str, prompt: str = "") -> None:
        if not self.flo_enabled():
            return
        dock = self.flo_dock
        dock.show()
        dock.raise_()
        self.flo_panel.ask_about(list(ids), title, prompt or None)

    def toggle_flo(self) -> None:
        """Open the Flo Assistant with the cursor in its box, or put it
        away when it is already the panel in front."""
        if not self.flo_enabled():
            return
        dock = self.flo_dock
        if dock.isVisible() and not dock.visibleRegion().isEmpty():
            dock.hide()
            return
        dock.show()
        dock.raise_()
        self.flo_panel.focus_input()

    def _show_theme_editor(self) -> None:
        editor = getattr(self, "_theme_editor", None)
        if editor is None or not editor.isVisible():
            # a fresh one each time it is closed, so it starts from the
            # theme in force now rather than the one it was built with
            from .theme_editor import ThemeCustomiser
            self._theme_editor = ThemeCustomiser(self)
        self._theme_editor.show()
        self._theme_editor.raise_()
        self._theme_editor.activateWindow()

    def _show_secrets(self) -> None:
        from .env_dialog import EnvDialog
        EnvDialog(self.graph, self._project_path, self.undo_stack, self).exec()

    def _show_stats(self) -> None:
        if self._stats_window is None:
            self._stats_window = StatsWindow(self, self)
            self._stats_window.reveal_requested.connect(self._go_to_node)
        self._stats_window.show()
        self._stats_window.raise_()
        self._stats_window.activateWindow()

    def _show_settings(self) -> None:
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(self, self)
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def show_update_details(self) -> None:
        """Open Settings ▸ About, where the version and the update
        instructions live. The update-check toast calls this when clicked."""
        self._show_settings()
        self._settings_dialog.show_page("About")

    def _show_docs(self) -> None:
        """The handbook window — one instance, raised again on repeat opens."""
        if self._docs_window is None:
            self._docs_window = DocsWindow(self)
        self._docs_window.show()
        self._docs_window.raise_()
        self._docs_window.activateWindow()

    def _open_github(self) -> None:
        QDesktopServices.openUrl(QUrl("https://github.com/redthista/flograph"))

    # ------------------------------------------------------- action button

    def _on_button_fired(self, node_id: str) -> None:
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) != "button":
            return
        action = node.params.get("action", "Run nodes")
        if action == "Go to page":
            self._go_to_page(node)
            return
        if action in ("Apply inputs", "Reset inputs"):
            self._apply_inputs(node, reset=action == "Reset inputs")
            return
        if action != "Show message" and self._cache_still_writing():
            return
        self._flush_pending_edits()
        if action == "Show message":
            self._show_button_message(node)
            return
        # "the whole flow" is Run All under another name, so a manual node
        # sits it out; a button that names a frame or a list of nodes is
        # somebody aiming, and fires them. In the app view too it runs what
        # writes and sends: whoever put the button there meant that, and
        # pressing it is no pick.
        asked = None
        if action == "Run whole flow":
            targets = list(self.graph.nodes)
            asked = ()
        elif action == "Run frame":
            targets = self._frame_node_ids(node.params.get("frame_title", ""))
        else:
            targets = self._named_node_ids(node.params.get("targets", ""))
        if not targets:
            self.show_status(f"{node.label}: nothing to run", 5000)
            return
        again = list(targets) if node.params.get("clear_cache", True) else []
        if asked is None and node.params.get("downstream", False):
            # what follows comes along, but only the named nodes count as
            # aimed at: a manual node below them still waits to be asked
            asked = list(targets)
            for target_id in asked:
                targets.extend(n for n in self.graph.downstream(target_id)
                               if n not in targets)
        if self.app_view.on:
            self.app_view.fresh.run(app_refresh.Press(
                node.label, targets, targets if asked is None else asked,
                again))
            return
        self.engine.refresh(again)
        self.engine.run_targets(targets, asked)

    def _app_state(self):
        """What a report's `flograph.` facts know about this window: the
        file it has open and the engine's last run (core.app_facts)."""
        from flograph.core.app_facts import of_engine
        return replace(of_engine(self.engine, self._project_path or ""),
                       model_tab=not self.app_view.on)

    def _button_input_ids(self, node) -> list[str]:
        """The input controls an Apply/Reset inputs button reaches."""
        controls = [i for i, n in self.graph.nodes.items()
                    if card_kind(n) == "control"]
        scope = node.params.get("inputs_scope", "on this page")
        if scope == "named inputs":
            named = set(self._named_node_ids(node.params.get("input_names", "")))
            return [i for i in controls if i in named]
        if scope == "every input":
            return controls
        # the form this button sits in: every page it has a tile on
        pages = [p for p in self.graph.pages.values()
                 if any(t.node_id == node.id for t in p.tiles.values())]
        if not pages:
            return controls
        on_pages = {t.node_id for p in pages for t in p.tiles.values()}
        return [i for i in controls if i in on_pages]

    def _apply_inputs(self, node, reset: bool = False) -> None:
        """An Action Button set to Apply inputs / Reset inputs: every held
        change in its scope goes on in one undo step, and one run covers
        all of them — the point of a form's Apply button."""
        from . import control_binding as cb

        ids = self._button_input_ids(node)
        changed = (cb.reset_many if reset else cb.apply_many)(
            self.graph, self.page_stack, ids)
        if not reset and not changed:
            self.show_status(f"{node.label}: no changes waiting", 4000)
        self._rerun_controls(changed)

    def _set_up_panel(self, node_id: str) -> None:
        """An Input Panel's setup wizard — from its card, its tile or the
        node menu. The fields it writes change what the panel filters, so
        the panel and what it feeds re-run straight after."""
        from .panel_wizard import open_panel_wizard
        self._flush_pending_edits()
        if open_panel_wizard(self, self.graph, self.page_stack,
                             self.engine.cache, node_id):
            self._rerun_controls([node_id])

    def _rerun_controls(self, ids) -> None:
        """One run over these controls and everything they feed."""
        targets: list[str] = []
        for node_id in ids:
            for target in (node_id, *self.graph.downstream(node_id)):
                if target not in targets:
                    targets.append(target)
        if targets := self.app_view.running_only(targets):
            self.engine.request_run(targets)

    def _go_to_page(self, node) -> None:
        """An Action Button set to Go to page (AB2): the way round a
        dashboard for someone who never looks at the tabs. The page is held
        by id, so a rename follows it; a page that has gone says so rather
        than the click doing nothing."""
        page_id = str(node.params.get("page", "") or "")
        if page_id not in self.graph.pages:
            why = "its page was deleted" if page_id else "no page chosen"
            self.show_status(f"{node.label}: {why}", 5000)
            return
        self._show_page(page_id)

    def _on_slicer_changed(self, node_id: str) -> None:
        """A Slicer's ticks changed: re-run it and the visuals that follow.
        The SetParamCommand already dirtied the subgraph; request_run
        coalesces a burst of ticks into one run and holds the request until
        any run already in flight is done."""
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) != "slicer":
            return
        self._run_after(node_id)

    def _run_after(self, *node_ids: str) -> None:
        """Steps were changed from a page, or their card: run them again, and
        what follows from them."""
        self.engine.request_run(self.app_view.running_only(dict.fromkeys(
            each for node_id in node_ids
            for each in (node_id, *self.graph.downstream(node_id)))))

    def _on_control_changed(self, node_id: str) -> None:
        """A slider moved, a date was picked, a box was typed into: re-run
        that control and everything it feeds, so the charts answer straight
        away. Same contract as a Slicer tick — the SetParamCommand already
        dirtied the subgraph, and request_run turns a drag's worth of values
        into one run of the final one."""
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) not in ("control", "form"):
            return
        self._run_after(node_id)

    def _on_view_changed(self, node_id: str) -> None:
        """An interactive web view wrote one of its own params — a bar was
        clicked, a range was brushed — or a Show Table's pick changed. Re-run
        it and the visuals it feeds, so clicking inside a chart or a table
        filters the board the way a Slicer tick does. The SetParamCommand
        already dirtied the subgraph; request_run coalesces a burst (a drag
        across a chart) into one run."""
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) not in ("webview", "table_viewer"):
            return
        self._run_after(node_id)

    def _on_view_error(self, node_id: str, message: str) -> None:
        """A page asked for something its node does not allow — an undeclared
        param, a value of the wrong type. Reported rather than swallowed:
        JavaScript inside a card has nowhere else to complain, and silence
        here is the difference between a five-minute fix and an evening."""
        node = self.graph.nodes.get(node_id)
        self.show_status(
            f"{node.label if node is not None else 'View'}: {message}", 8000)

    def _on_dashboard_sheet_edited(self, node_id: str) -> None:
        """A cell changed in a Table tile, or a Table's held edits were
        submitted (from its card, tile or editor): re-run it and everything
        it feeds, so the charts and KPIs follow the number that was just
        typed. Same deal as a Slicer — the SetParamCommand already dirtied
        the subgraph, and request_run means typing across a row is one run
        of the finished row rather than a queue of obsolete ones."""
        node = self.graph.nodes.get(node_id)
        if node is None or card_kind(node) != "grid":
            return
        self._run_after(node_id)

    def _named_node_ids(self, text: str) -> list[str]:
        wanted = {line.strip().lower() for line in text.splitlines()
                  if line.strip()}
        if not wanted:
            return []
        return [nid for nid, n in self.graph.nodes.items()
                if n.label.lower() in wanted or nid in wanted]

    def _nodes_in_rect(self, rect: QRectF) -> list[str]:
        return [nid for nid, item in self.scene.node_items.items()
                if rect.contains(item.sceneBoundingRect().center())]

    def _frame_node_ids(self, title: str) -> list[str]:
        title = title.strip().lower()
        if not title:
            return []
        frame = next((f for f in self.graph.frames.values()
                      if f.title.strip().lower() == title), None)
        if frame is None:
            return []
        return self._nodes_of(frame)

    def _frame_node_ids_by_id(self, frame_id: str) -> list[str]:
        frame = self.graph.frames.get(frame_id)
        if frame is None:
            return []
        return self._nodes_of(frame)

    def _nodes_of(self, frame) -> list[str]:
        """The nodes a frame holds — the one answer everything asks for.

        The canvas's own containment rule, so "Run frame" reaches exactly what
        dragging the frame would carry and what folding it would take in,
        except that a model canvas answers for what is on its own canvas. Two
        things a plain sweep of the rectangle gets wrong, both of which showed
        up as running the wrong set:

        A folded frame inside this one is a 60px box, and the nodes it stands
        for are still recorded wherever they were before it folded — which can
        be outside this frame entirely. Sweeping the rectangle misses them, so
        running a frame quietly skipped part of what was in it.

        And the sweep has to be blind to visibility, or it would miss those
        nodes altogether — but blind means it also picks up nodes belonging to
        some *other* folded frame that happens to have left them lying under
        this rectangle. Running a frame would then run somebody else's nodes.
        """
        item = self.scene.frame_items.get(frame.id)
        if item is None:        # mirrored before the canvas caught up
            return [nid for nid in frame.members if nid in self.graph.nodes]
        return [nid for nid in self.scene.frame_reach(item)
                if nid in self.graph.nodes]

    def _on_frame_run_requested(self, frame_id: str) -> None:
        if self._cache_still_writing():
            return
        self._flush_pending_edits()
        targets = self._frame_node_ids_by_id(frame_id)
        if not targets:
            self.show_status("Frame is empty — nothing to run", 4000)
            return
        frame = self.graph.frames.get(frame_id)
        if frame is not None and not frame.active:
            # the plan would come back empty and the click would look
            # broken; a disabled frame is a deliberate state, so say so
            self.show_status(
                "Frame is disabled — right-click ▸ Enable frame to run it",
                5000)
            return
        self.engine.run_targets(targets)

    def _show_button_message(self, node) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(node.label)
        box.setTextFormat(Qt.MarkdownText)
        box.setText(node.params.get("message", "") or "*(no message set)*")
        box.exec()

    # ------------------------------------------------------------- add node

    def _add_node_at(self, type_id: str, scene_pos: QPointF) -> None:
        node = self.scene.place_here(self.registry.instantiate(
            type_id, pos=(scene_pos.x(), scene_pos.y())))
        self.undo_stack.push(AddNodeCommand(self.graph, node))

    def _add_node_at_view_center(self, type_id: str) -> None:
        center = self.view.mapToScene(self.view.viewport().rect().center())
        self._add_node_at(type_id, center)

    def add_save_report_step(self, page_id: str) -> None:
        """Put a Save Report step on the canvas, right of all there is, that
        saves this report page beside the project. In full, because a name
        alone would mean another folder when the flow runs in the window."""
        page, here = self.graph.pages[page_id], self.scene.canvas_id
        bounds = self._contents_bounds(*(
            [one for one in kind.values() if one.canvas == here] for kind in (
                self.graph.nodes, self.graph.frames, self.graph.shapes)))
        node = self.registry.instantiate(
            "flograph.io.save_report", pos=(bounds.right() + 60, bounds.top()))
        beside = Path(self._project_path or "untitled").with_name("{page}")
        node.params.update(page=page_id, path=str(beside))
        self.undo_stack.push(
            AddNodeCommand(self.graph, self.scene.place_here(node)))
        self.show_status(f"Added {node.label} for the report page "
                         f"{page.title} to the canvas", 6000)

    def _add_reader_nodes_for_files(
            self, paths: list[str], scene_pos: QPointF,
            undo_text: str = "drop") -> int:
        """A node per usable path — dropped or pasted, the same thing.
        Returns how many characters of picture were embedded.

        A picture's own bytes go into its Image node as a `data:` URI rather
        than a link to the file, so it saves with the project like a pasted
        screenshot does. Byte-for-byte, so transparency and animation
        survive. Data files (CSV, Excel, …) stay links: their contents are
        the input, not part of the flow."""
        from flograph.core.images import embed_source
        targets = [(p, resolve_dropped_path(p)) for p in paths]
        targets = [(p, t) for p, t in targets if t is not None]
        if not targets:
            return 0
        self.undo_stack.beginMacro(
            f"{undo_text} file" if len(targets) == 1
            else f"{undo_text} files")
        new_ids = []
        embedded = 0
        for i, (path, (type_id, param_name)) in enumerate(targets):
            node = self.scene.place_here(self.registry.instantiate(
                type_id,
                pos=(scene_pos.x() + i * PASTE_OFFSET,
                     scene_pos.y() + i * PASTE_OFFSET)))
            value = path
            if type_id == IMAGE_TYPE:
                value = embed_source(path)
                if value is not path:
                    embedded += len(value)
            self.undo_stack.push(AddNodeCommand(self.graph, node))
            self.undo_stack.push(SetParamCommand(
                self.graph, node.id, param_name, value))
            new_ids.append(node.id)
        self.undo_stack.endMacro()
        self.scene.clearSelection()
        self.scene.select_items(self.scene.node_items.get(node_id)
                                for node_id in new_ids)
        what = ({"paste": "Pasted"}.get(undo_text, "Dropped") + " "
                + ("the file" if len(targets) == 1
                   else f"{len(targets)} files"))
        if embedded > 12_000_000:
            self.show_status(f"{what} — the picture is stored in the flow, "
                             "which makes the project file large", 6000)
        elif embedded:
            self.show_status(f"{what} — the picture is stored in the flow",
                             4000)
        elif undo_text == "paste":
            self.show_status(what, 4000)
        return embedded

    # ---------------------------------------------------------- user nodes

    def _reload_user_nodes(self) -> None:
        errors = self.registry.reload_user_nodes(user_nodes_dir())
        self.library_tree.reload()
        if errors:
            # naming the file without saying why left the only clue in a
            # message that had already timed out
            path, reason = errors[0]
            more = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
            self.show_status(
                f"User node {path.name} was skipped{more}: {reason}", 10000)

    def _save_as_user_node(self, node_id: str) -> None:
        if node_id not in self.graph.nodes:
            return
        node = self.graph.node(node_id)
        nodes_dir = user_nodes_dir()
        dialog = SaveUserNodeDialog(
            node.label, user_nodes.list_groups(nodes_dir), self)
        if dialog.exec() != SaveUserNodeDialog.Accepted:
            return
        name, group = dialog.values()
        try:
            type_id = user_nodes.write_user_node(
                nodes_dir, group, name, node.source)
        except user_nodes.UserNodeExistsError:
            if QMessageBox.question(
                    self, "Overwrite user node?",
                    f"A user node named {name!r} already exists in this "
                    f"group. Overwrite it?") != QMessageBox.Yes:
                return
            try:
                type_id = user_nodes.write_user_node(
                    nodes_dir, group, name, node.source, overwrite=True)
            except user_nodes.UserNodeError as exc:
                QMessageBox.warning(self, "Save failed", str(exc))
                return
        except user_nodes.UserNodeError as exc:
            # said out loud rather than written to disk: a node that can't be
            # loaded back would save happily and never reach the library
            QMessageBox.warning(self, "Save failed", str(exc))
            return
        self._reload_user_nodes()
        self.show_status(f"Saved user node {type_id}", 4000)

    def _new_user_group(self) -> None:
        name, ok = QInputDialog.getText(self, "New group", "Group name:")
        if ok and name.strip():
            user_nodes.create_group(user_nodes_dir(), name.strip())
            self._reload_user_nodes()

    def _rename_user_node(self, type_id: str) -> None:
        spec = self.registry.maybe_get(type_id)
        current = spec.label if spec else ""
        name, ok = QInputDialog.getText(
            self, "Rename user node", "Name:", QLineEdit.Normal, current)
        if not (ok and name.strip()):
            return
        try:
            user_nodes.rename_user_node(user_nodes_dir(), type_id, name.strip())
        except user_nodes.UserNodeError as exc:
            QMessageBox.warning(self, "Rename failed", str(exc))
            return
        self._reload_user_nodes()

    def _move_user_node(self, type_id: str) -> None:
        nodes_dir = user_nodes_dir()
        groups = user_nodes.list_groups(nodes_dir)
        choices = ["(no group)", *groups, "New group…"]
        choice, ok = QInputDialog.getItem(
            self, "Move to group", "Group:", choices, 0, False)
        if not ok:
            return
        if choice == "New group…":
            new_name, ok = QInputDialog.getText(self, "New group", "Group name:")
            if not (ok and new_name.strip()):
                return
            target: Optional[str] = user_nodes.slugify(new_name.strip())
        elif choice == "(no group)":
            target = None
        else:
            target = choice
        try:
            user_nodes.move_user_node(nodes_dir, type_id, target)
        except user_nodes.UserNodeError as exc:
            QMessageBox.warning(self, "Move failed", str(exc))
            return
        self._reload_user_nodes()

    def _delete_user_node(self, type_id: str) -> None:
        spec = self.registry.maybe_get(type_id)
        label = spec.label if spec else type_id
        if QMessageBox.question(
                self, "Delete user node?",
                f"Delete user node {label!r}? Nodes already placed on the "
                f"canvas keep working; new placements won't be available."
                ) != QMessageBox.Yes:
            return
        try:
            user_nodes.delete_user_node(user_nodes_dir(), type_id)
        except user_nodes.UserNodeError as exc:
            QMessageBox.warning(self, "Delete failed", str(exc))
            return
        self._reload_user_nodes()

    def _show_palette(self, scene_pos: QPointF, global_pos: QPoint) -> None:
        self._palette_scene_pos = scene_pos
        self._pending_wire = None
        self._palette_popup.popup_at(global_pos)

    def _add_node_from_palette(self, type_id: str) -> None:
        pending = getattr(self, "_pending_wire", None)
        if pending is None:
            self._add_node_at(type_id, self._palette_scene_pos)
            return
        # wire-drop flow: add the node and connect it to the dragged wire
        self._pending_wire = None
        src_node_id, port_spec, from_type_id = pending
        port_name = port_spec.name
        from_output = port_spec.direction.value == "output"
        node = self.scene.place_here(self.registry.instantiate(
            type_id, pos=(self._palette_scene_pos.x(),
                          self._palette_scene_pos.y())))
        from flograph.core.wire_fit import best_port
        # the port that asked for it, then by name, then by type — so a
        # Plotly Style picked off a chart's style input wires its style
        # output rather than the any-typed figure output listed first
        match = best_port(node.spec, port_spec, from_type_id)
        self.undo_stack.beginMacro("add connected node")
        self.undo_stack.push(AddNodeCommand(self.graph, node))
        if match is not None:
            if from_output:
                self.undo_stack.push(ConnectCommand(
                    self.graph, src_node_id, port_name, node.id, match.name))
            else:
                self.undo_stack.push(ConnectCommand(
                    self.graph, node.id, match.name, src_node_id, port_name))
        self.undo_stack.endMacro()

    def _on_wire_dropped(self, port_item, scene_pos: QPointF) -> None:
        """Blueprint behavior: dropping a fresh wire on empty canvas opens the
        palette filtered to nodes that can accept it, ranked by how well
        (core.wire_fit): the node the port suggests, then an exact type
        match, then the ones that only fit through `any` or `object`."""
        from flograph.core import PortType
        from flograph.core.wire_fit import wire_fit
        if port_item.spec.type == PortType.FLOW:
            # An order edge is drawn between two nodes that already exist —
            # "run after" needs something to run after. The palette would
            # offer the whole library, since every node has a flow port, and
            # every entry would mean the same thing. Say so rather than
            # letting the drag end in nothing at all.
            self.show_status(
                "Drop an order edge on another node's flow pin — it orders "
                "two nodes that already exist. Right-click one for what "
                "they do.", 6000)
            return
        port_spec = port_item.spec
        source = self.graph.nodes.get(port_item.node_id)
        from_type_id = source.type_id if source is not None else ""
        self._palette_scene_pos = scene_pos
        self._pending_wire = (port_item.node_id, port_spec, from_type_id)
        self._palette_popup.popup_at(
            self.view.mapToGlobal(self.view.mapFromScene(scene_pos)),
            rank=lambda spec: wire_fit(spec, port_spec, from_type_id))

    def _show_add_node_menu(self, scene_pos: QPointF,
                            global_pos: QPoint) -> None:
        """Right-clicking empty canvas: the same searchable popup a dropped
        wire opens, rather than a menu of nested category submenus.

        The submenus held every node in the library behind a category you had
        to guess first, and they were the one place in the app where finding
        a node meant reading rather than typing. This is the popup people
        already like — with the two things on that menu that are not nodes
        kept as rows of their own, so nothing is lost by the swap.
        """
        extras = [("Frame", "frame")]
        if self._clipboard_payload() is not None:
            extras.append(("Paste", "paste"))
        elif files := self._clipboard_files():
            extras.append(("Paste File" if len(files) == 1
                           else "Paste Files", "paste"))
        elif self._clipboard_has_image():
            extras.append(("Paste Image", "picture"))
        self._palette_scene_pos = scene_pos
        self._pending_wire = None
        self._palette_popup.popup_at(global_pos, extras=tuple(extras))

    def _palette_extra_chosen(self, key: str) -> None:
        """A palette row that is not a node. Both land where the popup was
        opened, like the node rows beside them."""
        if key == "frame":
            self._add_frame_at(self._palette_scene_pos)
        elif key == "paste":
            self._paste(self._palette_scene_pos)
        elif key == "picture":
            self._paste_clipboard_image(self._palette_scene_pos)

    def _show_order_edge_menu(self, conn_id: str, global_pos: QPoint) -> None:
        """Right-clicking an order edge: what it does to the two nodes it
        joins, a way to remove it, and an explanation of the whole idea.

        The explanation is the reason this menu exists. An order edge shows
        nothing and carries nothing — there is no output to open and no
        value to hover — so somebody meeting one on a flow they did not
        build has no way to find out what it is by poking at it.
        """
        conn = self.graph.connections.get(conn_id)
        if conn is None:
            return
        src = self.graph.nodes.get(conn.src_node)
        dst = self.graph.nodes.get(conn.dst_node)
        menu = QMenu(self)
        if src is not None and dst is not None:
            heading = menu.addAction(f"“{dst.label}” runs after “{src.label}”")
            heading.setEnabled(False)
            menu.addSeparator()
        delete_action = menu.addAction("Delete")
        menu.addSeparator()
        help_action = menu.addAction("What is this?")
        chosen = menu.exec(global_pos)
        if chosen is delete_action:
            self.scene.delete_items([], [conn_id], [])
        elif chosen is help_action:
            self._show_order_edge_help()

    def _show_order_edge_help(self) -> None:
        """One dialog, reused: it is non-modal, so opening a fresh one from
        the next wire would stack them up behind each other."""
        from .canvas.order_help import OrderEdgeHelpDialog, reveal_key_name
        dialog = getattr(self, "_order_help", None)
        if dialog is None:
            dialog = OrderEdgeHelpDialog(self)
            self._order_help = dialog
        # Re-read every time: the reveal key the text names is rebindable,
        # and this is the one place that says which key it is.
        dialog.set_reveal_key(reveal_key_name(self.reveal_ports_key))
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _show_frame_menu(self, frame_id: str, global_pos: QPoint) -> None:
        if frame_id not in self.graph.frames:
            return
        item = self.scene.frame_items.get(frame_id)
        if item is not None and not item.isSelected():
            self.scene.clearSelection()
            item.setSelected(True)
        collapsed = self.graph.frames[frame_id].collapsed
        menu = QMenu(self)
        menu.setToolTipsVisible(True)       # why an entry is grey
        fold_action = menu.addAction("Expand frame" if collapsed
                                     else "Collapse frame")
        # Always offered, folded or not. The run glyph in the title bar is a
        # shortcut, not a substitute: it is gone while the frame is folded,
        # and on an expanded frame holding folded ones it is easy to miss, so
        # hiding the menu entry left people with no way in they could find.
        run_action = menu.addAction("Run frame")
        targets = self._frame_node_ids_by_id(frame_id)
        run_action.setEnabled(bool(targets))
        if not targets:
            run_action.setToolTip("This frame holds no nodes to run.")
        # G12: just this frame, on a tab of its own
        tab_action = menu.addAction(
            "Go to Its Tab" if self._frame_tab_of(frame_id)
            else "Open in New Tab")
        frame_title = self.graph.frames[frame_id].title or "untitled"
        self._add_flo_menu(menu, targets, f'the frame "{frame_title}"')
        menu.addSeparator()
        # The same two run flags the node menu offers, carried by the frame
        # itself rather than stamped onto the nodes that happen to be inside
        # it: whatever is in the rectangle when a run is built is what the
        # flag reaches, so dragging a node in or out is all it takes.
        frame = self.graph.frames[frame_id]
        all_off = not frame.active
        disable_action = menu.addAction("Enable frame" if all_off
                                        else "Disable frame")
        disable_action.setToolTip(
            "Stop everything in this frame running, along with whatever "
            "they feed. For the corner of a big flow you are not working on."
            if not all_off else
            "Put everything in this frame back into the runs it was in.")
        frame_manual_action = menu.addAction("Run frame only when asked")
        frame_manual_action.setCheckable(True)
        frame_manual_action.setChecked(frame.manual)
        frame_manual_action.setToolTip(
            "Keep this frame out of Run All. Its nodes still run when you "
            "run the frame, and everything below them goes on using "
            "whatever they last produced.")
        # G13: a frame can become a model canvas — a node-like box here, its
        # contents on a canvas of their own — and be turned back again.
        menu.addSeparator()
        if frame.own_canvas:
            canvas_action = menu.addAction("Open Its Canvas")
            ports_action = menu.addAction("Inputs and Outputs…")
            unconvert_action = menu.addAction("Turn back into a Frame")
            convert_action = None
        else:
            convert_action = menu.addAction("Turn into a Model Canvas")
            canvas_action = ports_action = unconvert_action = None
        menu.addSeparator()
        state = self._component_state(frame_id)
        update_action = None
        if state is not None and state["stale"]:
            update_action = menu.addAction("Update from component")
            # a modified instance has local work in it that an update would
            # throw away, so it is shown greyed rather than hidden — the
            # point is to say why it isn't on offer
            update_action.setEnabled(not state["why_not"])
            update_action.setToolTip(state["why_not"])
        save_component = menu.addAction("Save as component…")
        copy_action = menu.addAction("Copy")
        change_color = menu.addAction("Change colour…")
        layer_actions = add_layer_menu(menu)
        align_actions = self._add_align_menu(menu)
        menu.addSeparator()
        delete_action = menu.addAction("Delete")
        chosen = menu.exec(global_pos)
        if chosen in layer_actions:
            self.scene.restack_selection(layer_actions[chosen])
        elif chosen in align_actions:
            self._align(align_actions[chosen])
        elif chosen is fold_action:
            item = self.scene.frame_items.get(frame_id)
            if item is not None:
                item.toggle_collapsed()
        elif chosen is run_action:
            self._on_frame_run_requested(frame_id)
        elif chosen is tab_action:
            self._open_frame_tab(frame_id)
        elif convert_action is not None and chosen is convert_action:
            self._frame_to_canvas(frame_id)
        elif canvas_action is not None and chosen is canvas_action:
            self._open_frame_canvas(frame_id)
        elif ports_action is not None and chosen is ports_action:
            self._edit_frame_ports(frame_id)
        elif unconvert_action is not None and chosen is unconvert_action:
            self._canvas_to_frame(frame_id)
        elif chosen is disable_action:
            self.undo_stack.push(SetFrameFlagCommand(
                self.graph, frame_id, "active", all_off,
                "enable frame" if all_off else "disable frame"))
        elif chosen is frame_manual_action:
            self.undo_stack.push(SetFrameFlagCommand(
                self.graph, frame_id, "manual", not frame.manual,
                "run frame with the rest" if frame.manual
                else "run frame only when asked"))
        elif update_action is not None and chosen is update_action:
            self._update_component_instance(frame_id)
        elif chosen is save_component:
            self._save_frame_as_component(frame_id)
        elif chosen is copy_action:
            self._copy_selection()
        elif chosen is change_color:
            self._pick_frame_color(frame_id)
        elif chosen is delete_action:
            # through the scene, so a collapsed frame takes its hidden
            # contents with it and asks first — same as the Delete key
            self.scene.delete_items([], [], [frame_id])

    # ------------------------------------------------------- components

    def _save_frame_as_component(self, frame_id: str) -> None:
        """Write a frame and everything inside it to the user library."""
        from flograph.core import user_frames
        from flograph.paths import user_frames_dir
        frame = self.graph.frames.get(frame_id)
        if frame is None:
            return
        item = self.scene.frame_items.get(frame_id)
        if item is not None and not item.isSelected():
            self.scene.clearSelection()
            item.setSelected(True)
        # What the frame holds, and the drawings selected with it. Not a step
        # selected beside it: the copies do not hold it, so they would count
        # as changed from the start, and could never be updated.
        payload = self._frame_payload(frame_id, [
            i.shape_model.id for i in self.scene.selected_shape_items()])
        beside = {i.node.id for i in self.scene.selected_node_items()}
        beside |= {i.frame.id for i in self.scene.selected_frame_items()}
        beside -= {entry["id"] for entry in
                   (*payload["nodes"], *payload["frames"])}
        name, ok = QInputDialog.getText(
            self, "Save as component", "Name:", QLineEdit.Normal, frame.title)
        if not (ok and name.strip()):
            return
        frames_dir = user_frames_dir()
        try:
            component_id = user_frames.write_user_frame(
                frames_dir, None, name.strip(), payload)
        except user_frames.UserFrameError:
            if QMessageBox.question(
                    self, "Replace component?",
                    f"A component named “{name.strip()}” already exists. "
                    "Replace it?") != QMessageBox.Yes:
                return
            component_id = user_frames.write_user_frame(
                frames_dir, None, name.strip(), payload, overwrite=True)
        # stamp the frame we saved *from* as an instance of what it became,
        # so it reads as pristine rather than as an unrelated copy
        self._stamp_copy(frame_id, component_id, user_frames.read(
            user_frames.path_for(frames_dir, component_id)), payload)
        self.library_tree.reload()
        self.show_status(
            f"Saved component “{name.strip()}”."
            + (" What was selected beside its frame is not in it."
               if beside else ""), 6000 if beside else 4000)

    def _insert_component_at_view_center(self, component_id: str) -> None:
        center = self.view.mapToScene(self.view.viewport().rect().center())
        self._insert_component_at(component_id, center)

    def _insert_component_at(self, component_id: str, scene_pos) -> None:
        """Drop a copy of a saved component onto the canvas.

        A copy, not a link: every id is regenerated, and editing it never
        writes back to the library file. The provenance stamp is what lets a
        copy nobody has touched still be recognised later.
        """
        from flograph.core import user_frames
        from flograph.paths import user_frames_dir
        path = user_frames.path_for(user_frames_dir(), component_id)
        try:
            data = user_frames.read(path)
        except user_frames.UserFrameError as exc:
            QMessageBox.warning(self, "Insert failed", str(exc))
            return
        payload = data.get("payload", {})
        # land it under the cursor: shift by its own top-left corner
        origin_x, origin_y = self._payload_corner(payload) or (0.0, 0.0)
        self.undo_stack.beginMacro("insert component")
        try:
            built = self._insert_payload(
                payload,
                offset=(scene_pos.x() - origin_x, scene_pos.y() - origin_y),
                label="insert component") or {"frames": []}
            for entry, new_id in zip(payload.get("frames", []),
                                     built["frames"]):
                # not those inside it: they are part of this copy, and copies
                # of nothing themselves
                if entry.get("root", True):
                    self._stamp_copy(new_id, component_id, data,
                                     self._payload_built(payload, built))
        finally:
            self.undo_stack.endMacro()

    def _payload_built(self, payload: dict, built: dict) -> dict:
        """What `_insert_payload` made of a component. Not read off the canvas
        by where things stand: a step of the user's that the new frame came to
        lie over is not part of it."""
        nodes = [built["nodes"].get(n["id"]) for n in payload.get("nodes", [])
                 if not n.get("canvas")]
        frames = [new_id for f, new_id in zip(payload.get("frames", []),
                                              built["frames"])
                  if not f.get("canvas")]
        return self._payload_of(nodes, frames, [], set()) or {}

    def _stamp_copy(self, frame_id: str, component_id: str, data: dict,
                    current: dict) -> None:
        """Record on a copy which component it came from, and how it is now."""
        from flograph.core import user_frames
        self.undo_stack.push(SetFrameSourceCommand(
            self.graph, frame_id, component_id,
            user_frames.content_hash(data["payload"]),
            user_frames.file_id(data, component_id),
            user_frames.copy_mark(current, frame_id,
                                  self._usual_params(current))))

    def _usual_params(self, payload: dict) -> dict:
        """How the settings of these steps come, by type and code."""
        return {(n["type"], n["code"] or ""):
                self.graph.nodes[n["id"]].spec.default_params()
                for n in payload.get("nodes", [])}

    def _component_state(self, frame_id: str) -> Optional[dict]:
        """Where a frame stands relative to the component it came from.

        Returns None when it came from nowhere, or that component is no
        longer in the library. Otherwise `pristine` says whether everything
        in it is as it was put in, and `stale` whether the library file has
        moved on. A modified copy has local work in it that an update would
        silently throw away: `why_not` says in words what stands in the way
        of an update, and is empty when nothing does.

        A copy that was only given a name or a colour of its own counts as
        pristine, and `look` is what an update has to leave as it is. In a
        copy from before `Frame.source_mark`, that can only be told while the
        library's own are still the ones the copy was made with.
        """
        from flograph.core import user_frames
        from flograph.paths import user_frames_dir
        frame = self.graph.frames.get(frame_id)
        if frame is None or not frame.source:
            return None
        component_id, data = user_frames.find(
            user_frames_dir(), frame.source, frame.source_id) or ("", {})
        payload = data.get("payload", {})
        for index, entry in enumerate(payload.get("frames", [])):
            entry.setdefault("id", f"frame{index}")     # an old file's
        root = user_frames.outer_frame(payload)
        if not root or not frame.source_mark and any(
                other.source == frame.source and other is not frame
                and other.source_fingerprint == frame.source_fingerprint
                and frame_id in [f["id"] for f in
                                 self._frame_payload(other.id)["frames"]]
                for other in self.graph.frames.values()):
            # an earlier flograph stamped the frames inside a copy as well
            return None
        current = self._frame_payload(frame_id)
        stamped = frame.source_fingerprint
        own_look = stamped not in user_frames.stamps(current)
        if own_look and not frame.source_mark:
            for entry in current["frames"]:
                if entry["id"] == frame_id:
                    entry.update(title=root.get("title"),
                                 color=root.get("color"))
        changed = self._changed_in_copy(frame, current, payload)
        stale = stamped not in user_frames.stamps(payload)
        if not stale and frame.source_mark:
            # What that hash does not cover, such as a step switched off, a
            # description, or which of two like steps a wire goes to.
            usual = self._usual_params(current)
            for entry in payload.get("nodes", []):
                kind = entry["type"], entry.get("code") or ""
                if kind not in usual:
                    spec = self._spec_here(entry)
                    usual[kind] = spec.default_params() if spec else {}
            stale = (user_frames.copy_mark(payload, root["id"], usual)
                     != frame.source_mark and not self._missing_here(payload))
        return {
            "component_id": component_id,
            "data": data,
            "current": current,
            "pristine": not changed,
            "why_not": changed or (self._missing_here(payload) if stale
                                   else ""),
            "look": ({"title": frame.title, "color": frame.color}
                     if own_look else {}),
            "stale": stale,
        }

    def _changed_in_copy(self, frame, current: dict, library: dict) -> str:
        """What an update would undo in this copy, in words, or ""."""
        from flograph.core import user_frames
        undone = "An update would undo that."
        nodes = [self.graph.nodes[n["id"]] for n in current["nodes"]]
        # neither is ever in a component, so it was done here
        for held in ("frozen", "locked"):
            for node in nodes:
                if getattr(node, held):
                    return f"“{node.label}” in this copy is {held}. {undone}"
        changed = (
            "Something in this copy was changed: a setting, a wire, a "
            f"description, a drawing or what is switched off. {undone}")
        if frame.source_mark:
            mark = user_frames.copy_mark(current, frame.id,
                                         self._usual_params(current))
            return "" if mark == frame.source_mark else changed
        if frame.source_fingerprint not in user_frames.stamps(current):
            ids = {node.id for node in nodes}
            if any(isinstance(value, str) and value in ids
                   for node in nodes for value in node.params.values()):
                return ("An earlier flograph put this copy in, and did not "
                        "note whether one with a Goto and a From in it was "
                        "changed. For the new version, put in a new copy.")
            return changed
        for own in user_frames.own_settings(current, frame.id, library):
            named = self.graph.nodes.get(own)
            name = (f"“{named.label}”" if named is not None
                    else f"“{self.graph.frames[own].title}”"
                    if own in self.graph.frames else "A drawing")
            return (f"{name} in this copy is not as the component has it, "
                    "such as switched off, with a description or in a "
                    f"colour of its own. {undone}")
        return ""

    def _missing_here(self, library: dict) -> str:
        """Which step of a component an update would have to leave out,
        because nothing here can make it."""
        for entry in library.get("nodes", []):
            if self._spec_here(entry) is None:
                name = entry.get("label") or entry["type"]
                return (f"The component now has the step “{name}”, which "
                        "does not load here. An update would leave it out.")
        return ""

    def _spec_here(self, entry: dict):
        """What a component's step is on this PC, or None where it does not
        load, as `_insert_payload` has it."""
        try:
            return (self.registry.maybe_get(entry["type"])
                    if entry.get("code") is None
                    else parse_spec(entry["code"], entry["type"]))
        except Exception:
            return None

    def _frame_payload(self, frame_id: str, shapes=()) -> dict:
        """This frame as it stands now, as the clipboard would carry it —
        the same shape, and so the same hash, the library file was written
        from. `shapes` are drawings to take along that lie on the canvas."""
        nodes, frames = self.scene.frame_contents(
            self.scene.frame_items[frame_id])
        return self._payload_of(nodes, [frame_id, *frames], shapes,
                                {frame_id})

    def _update_component_instance(self, frame_id: str) -> None:
        """Replace a frame's contents with the library's current version.

        The copy's steps are thrown away and rebuilt from the file. The new
        ones take the ids of those they stand in for
        (`user_frames.carry_over`), so a dashboard tile, a From, a tab or a
        name on an outer box goes on leading to them, and the wires from
        outside are made again between the same ids. What leads to a step the
        new version does not have, or one that could be either of two, is
        counted and said. So are the names of steps that only their places
        told apart.
        """
        from flograph.core import user_frames
        from flograph.engine.introspect import orphaned_table_sheets
        from .canvas.frame_item import COMPACT_MIN_H, COMPACT_W
        from .commands import (RemoveFrameCommand, RemoveSelectionCommand,
                               RemoveShapeCommand, SetTilePortCommand)
        graph = self.graph
        state = self._component_state(frame_id)
        if state is None:
            return
        if state["why_not"]:
            self.show_status(state["why_not"], 6000)
            return
        frame, current = graph.frames[frame_id], state["current"]
        payload = copy.deepcopy(state["data"]["payload"])
        root = user_frames.outer_frame(payload)
        corner = root.get("rect", (0.0, 0.0))[:2]
        # folded or open as the copy is, whichever way it was saved, and with
        # the switches of the copy: like its name, they are the user's own
        closed = frame.collapsed or bool(frame.own_canvas)
        root.update(state["look"], active=frame.active, manual=frame.manual)
        if closed and not (root.get("collapsed") or root.get("own_canvas")):
            # Folded from the start. Put in open and folded then, it took
            # along whatever of the user's stood in the room it had freed.
            size = root.get("rect", (0.0, 0.0, 300.0, 200.0))[2:]
            root.update(
                collapsed=True, expanded_size=size,
                rect=(*corner, COMPACT_W, COMPACT_MIN_H),
                members=[n["id"] for n in payload.get("nodes", [])
                         if not n.get("canvas")],
                member_frames=[f["id"] for f in payload["frames"]
                               if f is not root and not f.get("canvas")])
        # drawings in an ordinary frame are not part of it, and were not
        # taken away either
        payload["shapes"] = [s for s in payload.get("shapes", [])
                             if s.get("canvas")]

        members = {n["id"]: n["type"] for n in current["nodes"]}
        old_frames = [f["id"] for f in current["frames"]]
        crossings = [conn for conn in graph.connections.values()
                     if (conn.src_node in members) != (conn.dst_node in members)]
        # what a Table outside shows by such a wire, for one that is lost
        sheets = {conn.id: orphaned_table_sheets(
            graph, self.scene.output_cache, conn_ids=[conn.id])
            for conn in crossings if self.scene.output_cache is not None}
        canvases = {graph.frames[f].own_canvas for f in old_frames}
        ids = user_frames.carry_over(current, frame_id, payload,
                                     self._usual_params(current))

        self.undo_stack.beginMacro("update component")
        try:
            # in the order of NodeGraphScene.delete_items, and for its reason
            for old_id in old_frames:
                self.undo_stack.push(RemoveFrameCommand(graph, old_id))
            for shape in current["shapes"]:
                self.undo_stack.push(RemoveShapeCommand(graph, shape["id"]))
            self.undo_stack.push(RemoveSelectionCommand(
                graph, [n for n in graph.nodes if n in members]))
            built = self._insert_payload(
                payload, offset=(frame.rect[0] - corner[0],
                                 frame.rect[1] - corner[1]),
                label="insert component", canvas=frame.canvas, ids=ids)
            self._stamp_copy(frame_id, state["component_id"], state["data"],
                             self._payload_built(payload, built))
            item = self.scene.frame_items[frame_id]
            if item.collapsed and not closed:
                item.toggle_collapsed()
            canvases -= {f.own_canvas for f in graph.frames.values()}
            for page_id in canvases & set(graph.pages):
                self.undo_stack.push(RemovePageCommand(graph, page_id))
            tiles = [(page.id, tile, graph.nodes[tile.node_id])
                     for page in graph.pages.values()
                     for tile in page.tiles.values()
                     if tile.node_id in members and tile.node_id in graph.nodes]
            for page_id, tile, node in tiles:
                # another kind of step now: the tile shows what this one gives
                if is_tile_able(node) and (
                        node.type_id != members[node.id]
                        or tile.port and not node.spec.output(tile.port)):
                    self.undo_stack.push(SetTilePortCommand(
                        graph, page_id, tile.id, default_tile_port(node)))
            lost, kept = [], []
            for conn in crossings:
                ends = (conn.src_node, conn.src_port,
                        conn.dst_node, conn.dst_port)
                # one that the new version has inside is not pushed out
                if self._wire_fits(*ends) and not graph.input_connection(
                        *ends[2:], include_links=False):
                    self.undo_stack.push(ConnectCommand(graph, *ends))
                else:
                    lost.append(conn)
            # a Table that lost its own wire and one that fed it a list: the
            # sheet that goes with the first is the one to keep
            for conn in sorted(lost, key=lambda conn: conn.dst_port == "table"):
                for table_id, sheet in sheets.get(conn.id, ()):
                    self.undo_stack.push(SetParamCommand(
                        graph, table_id, "data", sheet, merge=False))
                    kept.append(table_id)
        finally:
            self.undo_stack.endMacro()
        led_to = {end for conn in crossings if conn not in lost
                  for end in (conn.src_node, conn.dst_node)}
        led_to |= {tile.node_id for _page_id, tile, _node in tiles}
        unsure = dict.fromkeys(f"“{graph.nodes[i].label}”"
                               for i in ids["by_place"] if i in led_to)
        name = state["data"].get("name") or state["component_id"]
        self.show_status(
            f"Updated from “{name}”"
            + (", keeping its own name and colour." if state["look"]
               else ".")
            + (f" {len(lost)} connection{'s' if len(lost) != 1 else ''} "
               "could not be remade." if lost else "")
            + self._left_leading_nowhere(members, old_frames)
            + (f" Check the wires and tiles of {' and '.join(unsure)}: "
               "several steps are alike, and only their places told them "
               "apart." if unsure else "")
            + "".join(f" “{graph.nodes[t].label}” kept what it showed."
                      for t in dict.fromkeys(kept)), 6000)

    def _left_leading_nowhere(self, nodes, frames) -> str:
        """How much still names one of these steps ({id: type}) or frames that
        is gone, for the end of a message. So does a tile whose step is now of
        a type without anything that a tile can show."""
        from .dashboard.tile_item import has_nothing_to_show
        graph = self.graph
        gone = {i for i in nodes if i not in graph.nodes}
        gone |= {i for i in frames if i not in graph.frames}
        counts = {
            "dashboard tile": sum(
                tile.node_id in gone or tile.node_id in nodes
                and graph.nodes[tile.node_id].type_id != nodes[tile.node_id]
                and has_nothing_to_show(tile, graph.nodes[tile.node_id])
                for page in graph.pages.values()
                for tile in page.tiles.values()),
            "From step": sum(
                node.params.get(param.name) in gone
                for node in graph.nodes.values() for param in node.spec.params
                if param.type == "node_ref"),
            "named box port": sum(
                port.node_id in gone for frame in graph.frames.values()
                for port in frame.ports),
            "tab": sum(page.frame in gone for page in graph.pages.values()),
        }
        said = [f"{count} {what}{'s' if count != 1 else ''}"
                for what, count in counts.items() if count]
        return f" Now leading nowhere: {', '.join(said)}." if said else ""

    def _rename_user_frame(self, component_id: str) -> None:
        from flograph.core import user_frames
        from flograph.paths import user_frames_dir
        name, ok = QInputDialog.getText(
            self, "Rename component", "Name:", QLineEdit.Normal, "")
        if not (ok and name.strip()):
            return
        try:
            user_frames.rename_user_frame(user_frames_dir(), component_id,
                                          name.strip())
        except user_frames.UserFrameError as exc:
            QMessageBox.warning(self, "Rename failed", str(exc))
            return
        self.library_tree.reload()

    def _move_user_frame(self, component_id: str) -> None:
        from flograph.core import user_frames
        from flograph.paths import user_frames_dir
        group, ok = QInputDialog.getText(
            self, "Move component", "Group (blank for top level):",
            QLineEdit.Normal, "")
        if not ok:
            return
        try:
            user_frames.move_user_frame(
                user_frames_dir(), component_id,
                user_frames.slugify(group) if group.strip() else None)
        except user_frames.UserFrameError as exc:
            QMessageBox.warning(self, "Move failed", str(exc))
            return
        self.library_tree.reload()

    def _delete_user_frame(self, component_id: str) -> None:
        from flograph.core import user_frames
        from flograph.paths import user_frames_dir
        frames_dir = user_frames_dir()
        name = component_id
        try:
            data = user_frames.read(user_frames.path_for(frames_dir, component_id))
            name = data.get("name") or user_frames.split_frame_id(component_id)[1]
        except user_frames.UserFrameError:
            pass
        if QMessageBox.question(
                self, "Delete component",
                f"Delete the saved component “{name}”? "
                "Flows already using it are not affected."
        ) != QMessageBox.Yes:
            return
        try:
            user_frames.delete_user_frame(frames_dir, component_id)
        except user_frames.UserFrameError as exc:
            QMessageBox.warning(self, "Delete failed", str(exc))
            return
        self.library_tree.reload()

    def _confirm_collapsed_delete(self, titles: list, count: int) -> bool:
        """Deleting a folded frame deletes what is inside it, which the
        canvas cannot show — so say how much before doing it."""
        return self._confirm_frame_delete(
            titles, count,
            "The frame is collapsed, so its contents go with it. "
            "Expand it first to delete the frame on its own.")

    def _confirm_box_delete(self, frames: list, count: int) -> bool:
        """The same for a frame with a canvas of its own (G13), and for
        folded ones deleted together with it."""
        if not all(frame.own_canvas for frame in frames):
            why = ("They are folded away or on a box's own canvas. To keep "
                   "them, expand the frame and turn the box back into a "
                   "frame first.")
        elif len(frames) > 1:
            why = ("They are on the boxes' own canvases. To keep them, turn "
                   "the boxes back into frames first.")
        else:
            why = ("They are on the box's own canvas. To keep them, turn it "
                   "back into a frame first.")
        return self._confirm_frame_delete(
            [frame.title for frame in frames], count, why)

    def _confirm_frame_delete(self, titles: list, count: int,
                              why: str) -> bool:
        names = ", ".join(f"“{t}”" for t in titles) or "this frame"
        inside = (f"the {count} node{'s' if count != 1 else ''} inside"
                  if count else "what is inside")
        box = QMessageBox(self)
        box.setWindowTitle("Delete frame")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"Delete {names} and {inside}?")
        box.setInformativeText(why)
        box.setStandardButtons(QMessageBox.Cancel | QMessageBox.Yes)
        box.setDefaultButton(QMessageBox.Cancel)
        return box.exec() == QMessageBox.Yes

    def _pick_frame_color(self, frame_id: str) -> None:
        if frame_id not in self.graph.frames:
            return
        current = QColor(self.graph.frames[frame_id].color)
        color = QColorDialog.getColor(current, self, "Frame colour")
        if color.isValid():
            self.scene.push_frame_color(frame_id, color.name())

    def _edit_node_appearance(self, node_ids) -> None:
        """Everything about how these nodes look, in one place. Applies live,
        so there is nothing to confirm — see AppearanceDialog. Takes one id
        or a whole selection; the first is the one the dialog opens
        showing."""
        if isinstance(node_ids, str):
            node_ids = [node_ids]
        node_ids = [i for i in node_ids if i in self.graph.nodes]
        if not node_ids:
            return
        from .canvas.appearance_dialog import AppearanceDialog
        AppearanceDialog(self.scene, node_ids, self).exec()

    def _refresh_stale_pins(self) -> set:
        """Recompute which frozen nodes the graph has moved on from, and
        amber them on the canvas. Returns the set of node ids."""
        try:
            stale = set(cache_persistence.stale_frozen(self.graph))
        except Exception:
            stale = set()
        # a file that was read again above one leaves it behind as well,
        # with no setting changed for its fingerprint to show
        stale.update(node_id for node_id, node in self.graph.nodes.items()
                     if node.frozen and node.dirty
                     and self.engine.cache.has(node_id))
        self.scene.refresh_stale_pins(stale)
        return stale

    def _apply_to_nodes(self, text: str, ids: list, factory) -> None:
        """Make the same change to every node in a selection, as one step on
        the undo stack.

        `factory` builds the command for one node, or returns None where the
        node is already the way it is being asked to be — a selection is
        usually half-and-half, and an undo step made of no-ops would still
        have to be pressed through on the way back.

        A single command is pushed on its own rather than wrapped: a macro of
        one reads as "3 nodes" in the undo list when it was never more than
        one, and it would also stop the mergeable commands merging.
        """
        commands = [c for c in (factory(i) for i in ids) if c is not None]
        if not commands:
            return
        if len(commands) == 1:
            self.undo_stack.push(commands[0])
            return
        self.undo_stack.beginMacro(f"{text} ({len(commands)})")
        for command in commands:
            self.undo_stack.push(command)
        self.undo_stack.endMacro()

    def _set_flag_on(self, ids: list, attr: str, wanted: bool,
                     command, text: str) -> None:
        """One of the run flags, set to `wanted` across a selection.

        Set, not toggled: the menu entry read "Freeze" because the node under
        the cursor was thawed, and the selection ending up half frozen and
        half not is the one outcome nobody clicking it meant.
        """
        self._apply_to_nodes(
            text, ids,
            lambda target: (
                None if getattr(self.graph.nodes[target], attr) == wanted
                else command(self.graph, target, wanted)))

    def _show_node_menu(self, node_id: str, global_pos: QPoint) -> None:
        if node_id not in self.graph.nodes:
            return
        item = self.scene.node_items.get(node_id)
        if item is not None and not item.isSelected():
            self.scene.clearSelection()
            item.setSelected(True)
        node = self.graph.nodes[node_id]
        # Right-clicking inside a selection means the selection. Everything
        # on this menu that *can* be said of several nodes is said of all of
        # them — the run, the flags, the appearance — and everything that can
        # only mean one (its code, its name, its own cached output) leaves the
        # menu rather than quietly acting on whichever one was clicked.
        ids = [i.node.id for i in self.scene.selected_node_items()]
        # the clicked node first: its state is what every toggle below reads
        # its label from, and the rest of the selection is then set to the
        # value that label promises rather than each being flipped separately
        ids = [node_id] + [i for i in ids if i != node_id]
        many = len(ids) > 1
        menu = QMenu(self)
        # off by default in QMenu, which silently hid every explanation the
        # run switches below carry
        menu.setToolTipsVisible(True)
        if many:
            menu.addSection(f"{len(ids)} nodes selected")
        run_to = menu.addAction("Run These Nodes" if many
                                else "Run To This Node")
        self._add_flo_menu(menu, ids, f"these {len(ids)} nodes" if many
                           else f'the node "{node.label}"')
        menu.addSeparator()
        edit_code = open_window = rename = properties = None
        if not many:
            # double-click opens it too, by default — but nothing on screen
            # says so, and the menu is where people look (AA4)
            properties = menu.addAction("Properties")
            edit_code = menu.addAction("Edit Code")
            open_window = menu.addAction("Open in Window")
            rename = menu.addAction("Rename")
        # One entry for colour, mark, shape, port names, port collapsing and
        # the canvas preview. They were six, half of them conditional, so the
        # menu changed shape depending on what you right-clicked.
        appearance = menu.addAction("Appearance…")
        rerun = menu.addAction("Mark Dirty")
        align_actions = self._add_align_menu(menu)
        menu.addSeparator()
        active_action = menu.addAction(
            "Deactivate" if node.active else "Activate")
        freeze_action = menu.addAction("Unfreeze" if node.frozen else "Freeze")
        bypass_action = menu.addAction("Bypass")
        bypass_action.setCheckable(True)
        bypass_action.setChecked(node.bypassed)
        bypass_action.setShortcut(self.action_bypass.shortcut())
        bypass_action.setEnabled(
            any(can_bypass(self.graph.nodes[i].spec) for i in ids))
        bypass_action.setToolTip(
            "Skip this node but keep its wires: each output is handed the "
            "input it matches, by name and then by type, so everything below "
            "runs as if the node were not there. An output no input matches "
            "comes out empty, and a node that needs it will fail.")
        fix_actions = {}
        for fix in [] if many else self._fixes_for(node_id):
            action = menu.addAction(fix["label"])
            action.setToolTip(fix["tip"])
            fix_actions[action] = fix["label"]
        drop_action = menu.addAction("Drop Output")
        drop_action.setCheckable(True)
        drop_action.setChecked(node.drop_output)
        droppable = [i for i in ids
                     if can_drop_output(self.graph, self.graph.nodes[i])]
        drop_action.setEnabled(node.drop_output or bool(droppable))
        drop_action.setToolTip(
            "Tick for a step that only prepares data for the next one: it "
            "runs as usual, and once the nodes reading it have finished its "
            "result is dropped from memory and not saved in the file. Its "
            "light stays green and a crossed-out cylinder shows its output "
            "was dropped; it runs again by itself when a node that reads "
            "it has to."
            if drop_action.isEnabled() else
            "This node's output is shown on its card, a dashboard or a "
            "report, so it always keeps it.")
        manual_action = menu.addAction("Run only when asked")
        manual_action.setCheckable(True)
        manual_action.setChecked(node.manual)
        manual_action.setToolTip(
            "Keep this node out of Run All and out of the re-runs a slider "
            "or a typed cell sets off. It runs when you run it — from this "
            "menu, from Run Selected, or from an Action Button that names "
            "it — and everything below it goes on using whatever it last "
            "produced.")
        lock_action = menu.addAction("Unlock" if node.locked else "Lock")
        exclusive_action = menu.addAction("Run on its own")
        exclusive_action.setCheckable(True)
        exclusive_action.setChecked(is_exclusive(node))
        exclusive_action.setToolTip(
            "Give this node the whole process while it runs, instead of "
            "letting it share with other branches. For code that is not safe "
            "beside anything else.")
        menu.addSeparator()
        import_action = None
        editor_action = None
        if not many and card_kind(node) == "grid":
            editor_action = menu.addAction("Open Full Editor…")
            editor_action.setToolTip(
                "Open this table in a window of its own, with the full "
                "ribbon and room to work.")
        if (not many and card_kind(node) == "grid"
                and self._table_import_source(node_id) is not None):
            import_action = menu.addAction("Import input into table")
        control_apply_action = control_discard_action = None
        control_reset_action = panel_setup_action = None
        if not many and node.spec.control == "panel":
            panel_setup_action = menu.addAction("Set Up Fields…")
            panel_setup_action.setToolTip(
                "Choose the panel's fields from its table's columns — or let "
                "it suggest them — instead of writing the lines by hand.")
        if not many and card_kind(node) == "control":
            from flograph.core import control_apply as ca
            if ca.has_draft(node):
                control_apply_action = menu.addAction("Apply Change")
                control_apply_action.setToolTip(
                    "Send the value shown on the control on to the flow.")
                control_discard_action = menu.addAction("Discard Change")
                control_discard_action.setToolTip(
                    "Put the control back to the value the flow has.")
            control_reset_action = menu.addAction("Reset to Default")
            control_reset_action.setEnabled(ca.differs_from_default(node))
        copy_table_action = None
        if not many and self.scene.node_items[node_id].offers_copy_table():
            from .table_copy import COPY_TABLE_TIP
            copy_table_action = menu.addAction("Copy Table")
            copy_table_action.setToolTip(COPY_TABLE_TIP)
        if not many:
            table_save.add_for_card(menu, self, self.scene.node_items[node_id])
        copy_image_action = copy_base64_action = None
        if not many and self._node_picture(node_id) is not None:
            copy_image_action = menu.addAction("Copy Image")
            copy_image_action.setToolTip(
                "Put the picture on the clipboard, to paste into another "
                "app. An animated GIF stays animated where the app can "
                "show one.")
            copy_base64_action = menu.addAction("Copy as Base64")
            copy_base64_action.setToolTip(
                "Put the picture on the clipboard as text — a "
                "data:image/…;base64,… string, for HTML, CSS, a Plotly "
                "layout or another Image node. The base64 itself is "
                "everything after the comma.")
        embed_image_action = None
        if not many and self._image_node_links_a_file(node_id):
            embed_image_action = menu.addAction("Embed Image in the File")
            embed_image_action.setToolTip(
                "Store the picture itself inside the project so the flow "
                "carries it when you share the file. The link to the original "
                "file is replaced by the image data.")
        browser_action = None
        save_view_action = export_folder_action = None
        if not many and self._can_open_in_browser(node_id):
            browser_action = menu.addAction("Open in Browser")
            # The two ways a view leaves flograph for good. Open in Browser
            # hands over a page in a temp directory that still points at the
            # library store; these two cut that tie, which is what makes the
            # file worth mailing or putting on a share.
            save_view_action = menu.addAction("Save View as HTML…")
            save_view_action.setToolTip(
                "One self-contained file: any installed web library is "
                "embedded, so it opens on a machine with no flograph.")
            export_folder_action = menu.addAction("Export View as Web Folder…")
            export_folder_action.setToolTip(
                "The page plus an assets folder beside it, with relative "
                "links — for a SharePoint or any static host.")
        # A report *card* has no page, so it has no toolbar, so until these
        # two it had no way of reaching anyone not looking at the canvas.
        # Same two things a report page offers, from the one surface a card
        # has. Offered whether or not the node has run: unlike a webview
        # node, a report card's text is worth exporting on its own, and an
        # unresolved embed says so in the document rather than failing.
        report_export_action = report_browser_action = None
        report_html_action = None
        if not many and card_kind(node) == "report":
            report_export_action = menu.addAction("Export PDF…")
            report_html_action = menu.addAction("Save HTML…")
            report_browser_action = menu.addAction("Open in Browser")
        connected_actions: list = []
        from flograph.core.links import (is_from, is_goto, is_link_node,
                                         link_label, linked_from_nodes,
                                         linked_goto_node)
        if many:
            # a jump lands on one node, so it is not a thing a selection asks
            # for
            targets = []
            target_text = lambda t: t.label
        elif is_goto(node):
            # every From here shares one link name (the Goto's), so it's
            # useless for telling them apart — the node's own label is the
            # only thing that can distinguish them
            targets = linked_from_nodes(self.graph, node_id)
            target_text = lambda t: t.label
        elif is_from(node):
            # the reverse case has the opposite problem: a Goto's own label
            # is generic ("Goto") unless renamed, while its link name is
            # what's shown everywhere else this Goto appears (its card, the
            # From's picker) — so use that instead for a familiar name
            goto = linked_goto_node(self.graph, node_id)
            targets = [goto] if goto is not None else []
            target_text = link_label
        else:
            targets = []
            target_text = lambda t: t.label
        if len(targets) == 1:
            connected_actions.append(
                (menu.addAction(f"Go to {target_text(targets[0])}"),
                 targets[0].id))
        elif targets:
            # a Goto's glow highlights every From at once, which stops
            # helping once they're scattered across a big graph — this is
            # the "jump to one of them" the glow can't offer
            submenu = menu.addMenu("Go to Connected Node")
            for target in targets:
                connected_actions.append(
                    (submenu.addAction(target_text(target)), target.id))
        # Draw this link after all. A Goto speaks for every From reading it,
        # a From only for its own line — so the wording is singular on one
        # end and plural on the other, and the label says what clicking will
        # do rather than what is currently true.
        lines_action = None
        showing_lines = False
        if not many and is_link_node(node):
            from .canvas.link_line import SHOW_LINES_PARAM
            showing_lines = bool(node.params.get(SHOW_LINES_PARAM, False))
            noun = "Link Lines" if is_goto(node) else "Link Line"
            lines_action = menu.addAction(
                f"{'Hide' if showing_lines else 'Show'} {noun}")
        layer_actions = add_layer_menu(menu)
        # a cached output belongs to one node, so these name a port and stay
        # off a selection's menu
        view_actions = [] if many else self._add_view_actions(menu, node_id)
        page_actions: list = []
        new_page_action = None
        tile_ids = [i for i in ids if is_tile_able(self.graph.nodes[i])]
        if tile_ids:
            submenu = menu.addMenu("Add to Page")
            for page in self.graph.pages.values():
                if page.kind != "dashboard":
                    continue   # a report embeds by name, it holds no tiles
                page_actions.append((submenu.addAction(page.title), page.id))
            if page_actions:
                submenu.addSeparator()
            new_page_action = submenu.addAction("New Page…")
        # The reverse of Add to Page. A page names the node it shows and
        # nothing keeps the answer the other way round, so this asks it —
        # including "nowhere", which on a board that has grown is the
        # answer people are really after. A selection has no one answer.
        where_actions: list = []
        if not many:
            from flograph.core.usage import NOWHERE, describe, uses_of
            where = menu.addMenu("Where Is This Used?")
            uses = uses_of(self.graph, node_id)
            for use in uses:
                where_actions.append((where.addAction(describe(use)), use))
            if not uses:
                where.addAction(NOWHERE).setEnabled(False)
        menu.addSeparator()
        copy_action = menu.addAction("Copy")
        delete = menu.addAction("Delete")
        from .settings_dialog import TOOLTIP_WRAP, wrapped_tooltip
        for action in menu.actions():
            tip = action.toolTip()
            # Qt fills an unset tooltip with the action's own text; only a
            # real explanation needs wrapping
            if len(tip) > TOOLTIP_WRAP and not tip.startswith("<"):
                action.setToolTip(wrapped_tooltip(tip))
        chosen = menu.exec(global_pos)
        if chosen is None:
            # Dismissed. Worth its own line rather than falling through the
            # chain below: the entries a selection does not get are None
            # too, and `chosen is edit_code` is true when both of them are.
            return
        if chosen in layer_actions:
            self.scene.restack_selection(layer_actions[chosen])
        elif chosen in align_actions:
            self._align(align_actions[chosen])
        elif chosen is run_to:
            self._flush_pending_edits()
            if many:
                # the selection, not a path to it: several nodes have no
                # single "up to here"
                self.engine.run_targets(ids)
            else:
                self.engine.run_to(node_id)
        elif chosen is edit_code:
            self.editor_panel.set_node(node_id)
            self._reveal_dock(self.editor_dock)
            self.editor_panel.editor.setFocus()
        elif chosen is properties:
            self.params_panel.set_node(node_id)
            self._reveal_dock(self.properties_dock)
        elif chosen is open_window:
            self.open_node_window(node_id)
        elif chosen is rename:
            self._rename_node(node_id)
        elif chosen is appearance:
            self._edit_node_appearance(ids)
        elif chosen is rerun:
            for target in ids:
                self.graph.mark_dirty(target)
        elif chosen is active_action:
            self._set_flag_on(
                ids, "active", not node.active, SetActiveCommand,
                "deactivate nodes" if node.active else "activate nodes")
        elif chosen is freeze_action:
            self._set_flag_on(
                ids, "frozen", not node.frozen, SetFrozenCommand,
                "unfreeze nodes" if node.frozen else "freeze nodes")
        elif chosen is drop_action:
            wanted = not node.drop_output
            targets = droppable if wanted else ids
            self._set_flag_on(
                targets, "drop_output", wanted, SetDropOutputCommand,
                "drop node outputs" if wanted else "keep node outputs")
        elif chosen in fix_actions:
            self._put_fix_in_front(node_id, fix_actions[chosen])
        elif chosen is bypass_action:
            self._set_bypass_on(ids, not node.bypassed)
        elif chosen is manual_action:
            self._set_flag_on(
                ids, "manual", not node.manual, SetManualCommand,
                "run nodes with the rest" if node.manual
                else "run nodes only when asked")
        elif chosen is lock_action:
            self._set_flag_on(
                ids, "locked", not node.locked, SetLockedCommand,
                "unlock nodes" if node.locked else "lock nodes")
        elif chosen is exclusive_action:
            wanted = not is_exclusive(node)
            # Back to None rather than to an explicit copy of the script's own
            # answer: a node pinned to what its code already says would keep
            # saying it after the code was edited to say the other thing.
            # Which means the *value* differs per node even though the
            # decision is one — hence a factory rather than _set_flag_on.
            def exclusive_for(target: str):
                target_node = self.graph.nodes[target]
                value = None if wanted == target_node.spec.exclusive else wanted
                if value == target_node.exclusive_override:
                    return None
                return SetExclusiveCommand(self.graph, target, value)
            self._apply_to_nodes(
                "run nodes on their own" if wanted
                else "let nodes run beside others", ids, exclusive_for)
        elif editor_action is not None and chosen is editor_action:
            item = self.scene.node_items.get(node_id)
            if item is not None and item.table:
                item._open_table_editor()
        elif import_action is not None and chosen is import_action:
            self._import_input_into_table(node_id)
        elif panel_setup_action is not None and chosen is panel_setup_action:
            self._set_up_panel(node_id)
        elif chosen is not None and chosen in (
                control_apply_action, control_discard_action,
                control_reset_action):
            from . import control_binding as cb
            op = {control_apply_action: cb.apply,
                  control_discard_action: cb.discard,
                  control_reset_action: cb.reset}[chosen]
            if op(self.graph, self.undo_stack, node_id):
                self._rerun_controls([node_id])
        elif copy_table_action is not None and chosen is copy_table_action:
            self.scene.node_items[node_id].copy_table()
        elif copy_image_action is not None and chosen is copy_image_action:
            self._copy_node_picture(node_id)
        elif copy_base64_action is not None and chosen is copy_base64_action:
            self._copy_node_picture(node_id, as_base64=True)
        elif embed_image_action is not None and chosen is embed_image_action:
            self._embed_node_image(node_id)
        elif browser_action is not None and chosen is browser_action:
            self._open_in_browser(node_id)
        elif save_view_action is not None and chosen is save_view_action:
            self._save_view_html(node_id)
        elif (export_folder_action is not None
                and chosen is export_folder_action):
            self._export_view_folder(node_id)
        elif (report_export_action is not None
                and chosen is report_export_action):
            self._export_report_card_pdf(node_id)
        elif report_html_action is not None and chosen is report_html_action:
            self._export_report_card_html(node_id)
        elif (report_browser_action is not None
                and chosen is report_browser_action):
            self._open_report_card_in_browser(node_id)
        elif lines_action is not None and chosen is lines_action:
            from .canvas.link_line import SHOW_LINES_PARAM
            # merge=False: one Ctrl+Z puts the line back, rather than the
            # toggle folding into whatever param edit came before it
            self.undo_stack.push(SetParamCommand(
                self.graph, node_id, SHOW_LINES_PARAM, not showing_lines,
                merge=False))
        elif chosen is copy_action:
            self._copy_selection()
        elif chosen is delete:
            self.scene.delete_selection()
        elif new_page_action is not None and chosen is new_page_action:
            self._add_tile_on_new_page(tile_ids)
        else:
            page_id = next((p for a, p in page_actions if a is chosen), None)
            if page_id is not None:
                self._add_tiles_to_page(page_id, tile_ids)
                return
            use = next((u for a, u in where_actions if a is chosen), None)
            if use is not None:
                self._go_to_use(use)
                return
            port_name = next((p for a, p in view_actions if a is chosen), None)
            if port_name is not None:
                from .inspector.popup_view import PopupView
                PopupView(self.graph, self.engine, node_id, port_name,
                          parent=self).show()
                return
            target_id = next((t for a, t in connected_actions if a is chosen),
                             None)
            if target_id is not None:
                self._go_to_node(target_id)

    def _select_all_nodes(self) -> None:
        """Edit > Select All, and Ctrl+A on the canvas — select every node,
        frame and shape on the model canvas.

        Selecting is a model-canvas act, so a dashboard or report page steps
        aside for it, on the same reasoning as _find_node. A frame's tab
        selects what it shows, never what it has painted over."""
        self._onto_the_canvas()
        holds = self.view.fence_holds
        self.scene.select_items([
            *(i for i in self.scene.node_items.values() if holds(i)),
            *(i for i in self.scene.frame_items.values() if holds(i)),
            *(i for i in self.scene.shape_items.values()
              if i.isVisible() and holds(i))])

    def _find_node(self) -> None:
        """Edit > Find Node…, and Ctrl+F on the canvas.

        Searching is a model-canvas act, so a dashboard or report page steps
        aside for it: opening the bar over a hidden canvas would look like
        the menu item doing nothing. Esc in the bar goes back to it.
        """
        page_id = None if self._on_canvas_tab else self._current_page_id
        self._onto_the_canvas()
        self.view.open_search(page_id)

    def _go_to_node(self, node_id: str) -> None:
        """Select a node and bring the model canvas to it — the Goto/From
        'Go to Connected Node' menu jumps here without the user having to
        hunt for it by eye across a big graph, and so does a clicked name in
        the statistics window.

        Jumping is a model-canvas act, so a dashboard or report page steps
        aside for it, on the same reasoning as _find_node: the menu item
        would otherwise appear to do nothing over a hidden canvas. The node
        may be on another canvas tab — a From reads a Goto wherever it is —
        so the jump goes to that tab first."""
        self._navigate_to("node", node_id, keyboard=True)

    def _edit_from_find(self, what: str) -> bool:
        """Ctrl+C, Ctrl+X, Ctrl+V or Delete after a click on a row of the Find
        Node bar. Text on the clipboard is something to look for."""
        if what == "paste" and self._clipboard_payload() is None:
            return False
        {"copy": self._copy_selection, "cut": self._cut_selection,
         "paste": self._paste, "delete": self.scene.delete_selection}[what]()
        return True

    def _go_to_hit(self, hit, chosen: bool) -> None:
        """A row of the Find Node bar, stepped onto or `chosen`."""
        from .find_jump import go_to
        go_to(self, hit, chosen)

    def _back_to_page(self, page_id) -> None:
        """Go back to a tab the Find Node bar left, when Esc undoes its
        excursion — the tab puts its own place back on the way in."""
        if self.page_bar.current_page_id() != page_id:
            self.page_bar.select_page(page_id)

    def _go_to_use(self, use) -> None:
        """Take the user to one answer from Where Is This Used?

        A dashboard tile: its page, with the tile selected and in view. A
        report page: its source, with the first embed naming the node
        selected — the page may name a dozen things, and leaving the right
        one to be found by eye is the hunt this exists to save. A report
        card is a node on the model canvas, so it goes there the way every
        other jump does.
        """
        from PySide6.QtCore import QTimer
        from flograph.core.usage import CARD, DASHBOARD
        if use.kind == CARD:
            if use.host_id in self.graph.nodes:
                self._go_to_node(use.host_id)
            return
        widget = self._dashboard_pages.get(use.page_id)
        if widget is None:
            return
        self.page_bar.select_page(use.page_id)
        if use.kind == DASHBOARD:
            item = widget.scene.tile_items.get(use.tile_id)
            if item is None:
                return
            widget.scene.clearSelection()
            item.setSelected(True)
            # after the switch has laid the page out: a view that has not
            # been given its size yet centres on the wrong middle
            QTimer.singleShot(
                0, lambda: item.scene() is not None
                and widget.view.center_on_scene(item))
            return
        if use.at >= 0:
            end = widget.editor.toPlainText().find("]]", use.at)
            self._show_in_report(use.page_id, use.at,
                                 end + 2 - use.at if end >= 0 else 0)

    def _show_in_report(self, page_id: str, at: int, length: int,
                        select: bool = True) -> None:
        """Show `length` letters of a report's source from `at` on, on the
        page already selected: selected and ready to be edited, or else only
        marked."""
        from PySide6.QtGui import QTextCursor
        widget = self._dashboard_pages[page_id]
        if widget.view_mode():
            # a locked report hides its source, and a selection in hidden
            # text shows nobody anything — the open page is the answer
            return
        editor = widget.editor
        text = editor.toPlainText()

        def position(at: int) -> int:
            # Qt counts an emoji as two letters
            return len(text[:at].encode("utf-16-le", "surrogatepass")) // 2

        cursor = editor.textCursor()
        cursor.setPosition(position(at))
        cursor.setPosition(position(at + length), QTextCursor.KeepAnchor)
        if not select:
            widget.mark_place(cursor)
            return
        editor.setTextCursor(cursor)
        editor.centerCursor()
        editor.setFocus()

    def _navigate_to(self, kind: str, ident: str,
                     keyboard: bool = False) -> None:
        """A row clicked in the Navigator: bring the model canvas to it. A node
        folded inside a collapsed frame lands on the frame — go_to_node sorts
        that out — and a frame row lands on the frame.

        `keyboard` is for a link, a menu or F8: what comes next is for the
        step, so the canvas gets the keyboard. A list that is gone through
        with the arrow keys keeps it."""
        store = {"frame": self.graph.frames,
                 "shape": self.graph.shapes}.get(kind, self.graph.nodes)
        target = store.get(ident)
        if target is None:
            return
        if self.app_view.on:
            self.app_view.show_step(ident)
            return
        self._onto_canvas_of(target)
        if keyboard:
            # Before the step is selected: the link or the box that has the
            # keyboard may go away with that, and Qt would then give it to
            # the next in line, such as a text input on a card.
            self.view.setFocus()
            self.activateWindow()       # a panel may be a window by itself
        if kind == "frame":
            self.view.go_to_frame(ident)
        elif kind == "shape":
            self.view.go_to_shape(ident)
        else:
            self.view.go_to_node(ident)

    def _add_view_actions(self, menu: QMenu, node_id: str) -> list:
        """Ways to pop a cached output into its own live window.

        A card node renders one thing, so it gets a single, plainly-named
        **Open Preview** — the way to look at a Show Plot / Show Table /
        Show Plotly that has been folded to an icon without unfolding it.
        Any other node gets 'View Table (port)' / 'View Visual (port)' per
        cached output that a window can show. Omitted (not greyed) when
        nothing is cached yet."""
        import sys

        from .inspector.view_for import is_htmlish
        entry = self.engine.cache.get(node_id)
        if entry is None:
            return []
        node = self.graph.nodes.get(node_id)
        if node is None:
            return []
        pd = sys.modules.get("pandas")
        figure_cls = getattr(sys.modules.get("matplotlib.figure"), "Figure", None)

        def showable(value) -> bool:
            return ((pd is not None
                     and isinstance(value, (pd.DataFrame, pd.Series)))
                    or (figure_cls is not None and isinstance(value, figure_cls))
                    or is_htmlish(value))

        if card_kind(node) in ("figure", "webview", "table_viewer", "grid") \
                and node.spec.outputs:
            port = node.spec.outputs[0].name
            if showable(entry.outputs.get(port)):
                return [(menu.addAction("Open Preview"), port)]
            return []

        actions = []
        for port in node.spec.outputs:
            value = entry.outputs.get(port.name)
            if pd is not None and isinstance(value, (pd.DataFrame, pd.Series)):
                actions.append((menu.addAction(f"View Table ({port.name})"),
                                port.name))
            elif (figure_cls is not None and isinstance(value, figure_cls)) \
                    or is_htmlish(value):
                actions.append((menu.addAction(f"View Visual ({port.name})"),
                                port.name))
        return actions

    # ------------------------------------------------------ frames & align

    def _add_frame(self) -> None:
        from flograph.core import Frame
        from .commands import AddFrameCommand
        # frames count as much as nodes here. A collapsed frame is a box in
        # the flow like any other, and grouping a row of them is the obvious
        # thing to want; reading only the nodes meant a selection of nothing
        # but frames looked empty, and Ctrl+G silently dropped a default
        # frame in the middle of the viewport instead of around them.
        selected = (self.scene.selected_node_items()
                    + self.scene.selected_frame_items())
        if selected:
            rect = None
            for item in selected:
                # what the item actually draws, so a collapsed frame
                # contributes its little square and not the region it would
                # grow back into
                bounds = item.sceneBoundingRect()
                rect = bounds if rect is None else rect.united(bounds)
            rect.adjust(-30, -50, 30, 30)
            frame = Frame(id=uuid.uuid4().hex,
                          rect=(rect.x(), rect.y(), rect.width(), rect.height()))
        else:
            center = self.view.mapToScene(self.view.viewport().rect().center())
            frame = Frame(id=uuid.uuid4().hex,
                          rect=(center.x() - 200, center.y() - 130, 400, 260))
        self._push_new_frame(frame)

    def _add_frame_at(self, scene_pos: QPointF) -> None:
        from flograph.core import Frame
        frame = Frame(id=uuid.uuid4().hex,
                      rect=(scene_pos.x(), scene_pos.y(), 400, 260))
        self._push_new_frame(frame)

    def _push_new_frame(self, frame) -> None:
        """Add a frame, and drop it behind anything it has been drawn around.

        A new frame arrives on top of the others, which is right for one you
        have drawn on empty canvas and wrong for one you have drawn *around*
        existing frames: it covers them, and since a frame takes the click
        anywhere in its body, they can no longer be selected at all without
        sending the new one to the back by hand.

        Not simply "frames go to the back on arrival" — that breaks the
        mirror case just as badly. A small frame drawn *inside* a big one
        would arrive behind it and be the unreachable one instead. What
        settles it is containment, not arrival order: a frame that encloses
        another belongs behind it, so this drops the new frame just behind
        the backmost frame it encloses, and leaves it on top when it encloses
        nothing.
        """
        from .commands import AddFrameCommand, RestackCommand
        self.scene.place_here(frame)     # the canvas it was drawn on (G12)
        rect = QRectF(*frame.rect)
        order = self.graph.stacking_order("frame")
        inside = [fid for fid in order
                  if rect.contains(QRectF(*self.graph.frames[fid].rect))]
        if not inside:
            self.undo_stack.push(AddFrameCommand(self.graph, frame))
            return
        new_order = order + [frame.id]
        new_order.remove(frame.id)
        new_order.insert(min(order.index(fid) for fid in inside), frame.id)
        self.undo_stack.beginMacro("add frame")
        self.undo_stack.push(AddFrameCommand(self.graph, frame))
        self.undo_stack.push(RestackCommand(
            self.graph, "frame", new_order, text="add frame"))
        self.undo_stack.endMacro()

    # ----------------------------------------------------------- shapes

    def _build_shape_menu(self, edit_menu) -> None:
        from .canvas.shape_item import KIND_LABELS
        order = ("rect", "rounded", "ellipse", "diamond", "triangle",
                 "line", "arrow", "text")
        shape_menu = self._shape_menu = edit_menu.addMenu("Insert Shape")
        for kind in order:
            action = shape_menu.addAction(KIND_LABELS[kind])
            action.triggered.connect(
                lambda _=False, k=kind: self._add_shape_at(
                    self.view.mapToScene(
                        self.view.viewport().rect().center()), k))

    def _add_shape_at(self, scene_pos: QPointF, kind: str) -> None:
        if kind in ("line", "arrow"):
            w, h = 190.0, 90.0
        elif kind == "text":
            w, h = 150.0, 46.0
        else:
            w, h = 170.0, 110.0
        self._push_new_shape(kind, QRectF(
            scene_pos.x() - w / 2, scene_pos.y() - h / 2, w, h))

    def _push_new_shape(self, kind: str, rect: QRectF) -> None:
        from flograph.core import Shape
        from .commands import AddShapeCommand
        shape = self.scene.place_here(Shape(
            id=uuid.uuid4().hex, kind=kind,
            rect=(rect.x(), rect.y(),
                  max(8.0, rect.width()), max(1.0, rect.height()))))
        self.undo_stack.push(AddShapeCommand(self.graph, shape))
        item = self.scene.shape_items.get(shape.id)
        if item is not None:
            self.scene.clearSelection()
            item.setSelected(True)

    def _show_shape_menu(self, shape_id: str, global_pos: QPoint) -> None:
        """A shape's right-click is only stacking order and delete — every
        style setting lives in the Properties panel instead."""
        shape = self.graph.shapes.get(shape_id)
        if shape is None:
            return
        item = self.scene.shape_items.get(shape_id)
        if item is not None and not item.isSelected():
            self.scene.clearSelection()
            item.setSelected(True)
        menu = QMenu(self)
        edit_text = None if shape.kind in ("line", "arrow") \
            else menu.addAction("Edit text…")
        layer_actions = add_layer_menu(menu)
        menu.addSeparator()
        delete_action = menu.addAction("Delete")
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is edit_text:
            new, ok = QInputDialog.getMultiLineText(
                self, "Shape text", "Label:", shape.text)
            if ok and new != shape.text:
                self.scene.push_shape_text(shape_id, new)
        elif chosen in layer_actions:
            self.scene.restack_selection(layer_actions[chosen])
        elif chosen is delete_action:
            self.scene.delete_items([], [], [], [shape_id])

    def _add_align_menu(self, menu: QMenu) -> dict:
        """Edit ▸ Align's four entries as a submenu of a right-click menu,
        when there are two or more nodes and frames selected to line up.

        Returns {QAction: mode} for the caller to match against. The menu's
        own actions rather than the window's: those fire through their own
        triggered signal as well as through the caller's chain, which would
        align twice and leave two undo steps."""
        selected = (len(self.scene.selected_node_items())
                    + len(self.scene.selected_frame_items()))
        if selected < 2:
            return {}
        submenu = menu.addMenu("Align")
        return {submenu.addAction(text): mode for text, mode in (
            ("Align Left", "left"), ("Align Top", "top"),
            ("Distribute Horizontally", "dist_h"),
            ("Distribute Vertically", "dist_v"))}

    def _align(self, mode: str) -> None:
        # frames line up alongside nodes: a collapsed one is a box in the
        # flow like any other, and leaving it behind while the nodes either
        # side of it shuffled into line was the same blind spot that put a
        # Ctrl+G frame in the wrong place (see _add_frame)
        items = (self.scene.selected_node_items()
                 + self.scene.selected_frame_items())
        if len(items) < 2:
            return
        placements: dict = {}
        if mode in ("left", "top"):
            anchor = min(i.pos().x() if mode == "left" else i.pos().y()
                         for i in items)
            for item in items:
                old = (item.pos().x(), item.pos().y())
                placements[item] = ((anchor, old[1]) if mode == "left"
                                    else (old[0], anchor))
        else:
            horizontal = mode == "dist_h"
            key = (lambda i: i.pos().x()) if horizontal else (lambda i: i.pos().y())
            ordered = sorted(items, key=key)
            first, last = key(ordered[0]), key(ordered[-1])
            step = (last - first) / (len(ordered) - 1)
            for index, item in enumerate(ordered):
                old = (item.pos().x(), item.pos().y())
                coord = first + step * index
                placements[item] = ((coord, old[1]) if horizontal
                                    else (old[0], coord))
        moves, frame_rects = self.scene.placement_plan(placements)
        if not moves and not frame_rects:
            return
        self.undo_stack.beginMacro(f"align {mode}")
        self.scene.apply_placement(moves, frame_rects)
        self.undo_stack.endMacro()

    # -------------------------------------------------------- window state

    def _restore_window_state(self) -> None:
        geometry = self.settings.value("window_geometry")
        state = self.settings.value("dock_state")
        if geometry is not None:
            self.restoreGeometry(geometry)
        if state is not None:
            self._dock_host.restoreState(state)

    def _save_window_state(self) -> None:
        self.settings.setValue("window_geometry", self.saveGeometry())
        if not self._docks_away():
            self.settings.setValue("dock_state", self._dock_host.saveState())
            return
        # saveState() carries dock visibility, and a dashboard page or the
        # start screen has every model dock hidden -- saved like that, the
        # next launch opens with the panels gone. Save the ones that belong
        # on the canvas instead, put back for the moment it takes to read
        # them, with painting held so nothing flashes on the way out.
        self.setUpdatesEnabled(False)
        try:
            for dock in self._model_docks:
                dock.setVisible(dock in self._docks_open_on_model_page)
            self.settings.setValue("dock_state", self._dock_host.saveState())
            for dock in self._model_docks:
                dock.setVisible(False)
        finally:
            self.setUpdatesEnabled(True)

    def _live_edge_strips(self) -> list:
        """Strips with something on their edge. One whose docks have all been
        dragged elsewhere has nothing to collapse and would otherwise make
        'are they all hidden?' unanswerable."""
        return [strip for strip in self._edge_strips.values() if strip.docks()]

    def all_panels_hidden(self) -> bool:
        strips = self._live_edge_strips()
        return bool(strips) and all(strip.is_collapsed() for strip in strips)

    def toggle_all_panels(self) -> None:
        """Ctrl+Shift+H: clear every panel off the canvas at once, and put
        them back the same way. Each edge remembers its own pre-collapse
        set, so a panel closed by its own X before this stays closed."""
        # a dashboard page or the start screen has already hidden the model
        # docks on purpose; expanding here would drag them onto a screen they
        # don't belong to. _current_page_id, not the page bar: this asks
        # which page the docks are currently arranged for, which is what that
        # field tracks.
        if self._docks_away():
            return
        strips = self._live_edge_strips()
        if not strips:
            return
        hiding = not self.all_panels_hidden()
        for strip in strips:
            strip.collapse() if hiding else strip.expand()
        self._sync_toggle_panels_action()
        self.show_status(
            "Panels hidden — Ctrl+Shift+H to bring them back." if hiding
            else "Panels restored.", 4000)

    def _sync_toggle_panels_action(self) -> None:
        self.action_toggle_panels.setText(
            "Show All Panels" if self.all_panels_hidden()
            else "Hide All Panels")

    def reset_window_layout(self) -> None:
        """Put the docks back where a fresh install has them. Geometry is
        left alone deliberately — someone whose panels have gone missing
        wants them back, not their window resized out from under them."""
        self.settings.remove("dock_state")
        self._dock_host.restoreState(self._default_dock_state)
        # restoreState() carries the default (all-open) visibility, but say it
        # outright: this is the "my panels have gone missing" button, so every
        # dock comes back whatever state it was left in
        for dock in self._model_docks:
            dock.show()
        for dock in self._docks_closed_by_default:
            dock.hide()
        self._docks_open_on_model_page = [
            dock for dock in self._model_docks
            if dock not in self._docks_closed_by_default]
        self.properties_dock.raise_()
        self.show_status("Window layout reset.", 4000)

    def reset_settings(self) -> None:
        """Wipe every stored preference and re-apply the defaults live, so
        the app looks like a fresh install without needing a restart. Recent
        files and per-project state go too — this is the "start over" button,
        not a per-page reset."""
        self.settings.clear()
        # clear() drops the stored rebinds but leaves them applied to the
        # live actions, so the keys would keep working until a restart
        self.shortcuts.reset_all()
        self.set_theme_pref("dark")
        self.set_page_bar_position("top")
        self.set_stats_bar_enabled(True)
        self.set_stats_sampling_enabled(True)
        self.set_stats_history_limit(HISTORY_LIMIT)
        self.set_engine_max_workers(0)
        self.set_lod_enabled(True)
        self.set_lod_threshold(DEFAULT_LOD_THRESHOLD)
        self.set_snap_enabled(True)
        self.set_grid_step(grid.DEFAULT_STEP)
        self.set_grid_visible(False)
        self.set_scrollbars_enabled(True)
        self.set_minimap_enabled(True)
        self.set_minimap_collapsed(False)
        self.set_shape_rail_enabled(False)
        self.set_port_labels_enabled(False)
        self.set_flow_pins_enabled(False)
        self.set_reveal_ports_key(canvas_view.DEFAULT_REVEAL_PORTS_KEY)
        self.set_rubber_band_mode(base_view.DEFAULT_RUBBER_BAND_MODE)
        self.set_rubber_band_invert_key(base_view.DEFAULT_RUBBER_BAND_INVERT_KEY)
        self.set_left_drag_mode(base_view.DEFAULT_LEFT_DRAG_MODE)
        self.set_wheel_action(base_view.DEFAULT_WHEEL_ACTION)
        self.set_double_click_action("properties")
        self.set_compact_nodes(True)
        self.set_flo_enabled(False)
        self._show_schedules_or_not()
        self.set_tints(theme.DEFAULT_TINT_SOFT, theme.DEFAULT_TINT_STRONG)
        self.action_gpu_viewport.setChecked(False)
        from .data_table import set_table_text_size
        from .spreadsheet import set_autosize_default, set_date_formats_setting
        set_table_text_size(0.0)             # back to each table's own size
        set_autosize_default(True)
        set_date_formats_setting("")
        from .properties.params_panel import set_wheel_changes_choices
        set_wheel_changes_choices(False)
        self.reset_window_layout()
        self._rebuild_recent_menu()
        if self._settings_dialog is not None:
            # deferred: this usually runs from a button inside that dialog,
            # and rewriting its widgets mid-click is asking for trouble
            QTimer.singleShot(
                0, lambda: self._settings_dialog.refresh_from(self))
        self.show_status("Settings reset to defaults.", 4000)

    # ----------------------------------------------------------- copy/paste

    @staticmethod
    def _node_clip_entry(n: NodeInstance) -> dict:
        """One node as the clipboard carries it — enough for the copy to be
        the same node, not just the same script."""
        return {
            "id": n.id, "type": n.type_id, "pos": list(n.pos),
            "params": dict(n.params), "code": n.code_override,
            "label": n.label_override, "color": n.color,
            "description": n.description,
            # ports grown past the script (a wire dropped on a spare). Left
            # out, the copy had only the script's own ports, and the wire to
            # `in3` named a port that wasn't there
            "extra_inputs": [{"name": p.name, "type": p.type.value}
                             for p in n.extra_inputs],
            "exclusive": n.exclusive_override,
            "preview": n.canvas_preview_enabled,
            "port_labels": n.port_labels, "flow_pins": n.flow_pins,
            "ports_collapsed": n.ports_collapsed,
            "compact_view": n.compact_view,
            "mark": n.mark, "mark_text": n.mark_text,
            "mark_image": n.mark_image,
            # Only where it is not the usual. Without them a step held back on
            # purpose came out of a paste running. Frozen is left out: the
            # copy has no result to stand still on. So is locked, as copying
            # a locked step is how to get one that can be changed.
            **({} if n.active else {"active": False}),
            **{name: True for name in ("manual", "bypassed", "drop_output")
               if getattr(n, name)},
        }

    def _selection_payload(self) -> Optional[dict]:
        node_ids = {item.node.id for item in self.scene.selected_node_items()}
        # dicts as ordered sets: the frames come out in a stable order, and a
        # frame reachable two ways is only written once
        frame_ids: dict = {}
        roots = {item.frame.id for item in self.scene.selected_frame_items()}
        for item in self.scene.selected_frame_items():
            frame_ids[item.frame.id] = None
            # a frame carries what is inside it, same as a drag — and that
            # includes any frame inside it, and whatever *those* hold. Copying
            # only the frames you had selected quietly flattened the nesting:
            # you got the nodes and the outer frame, and the inner frame was
            # simply not in the clipboard at all.
            nodes_in, frames_in = self.scene.frame_contents(item)
            node_ids.update(nodes_in)
            for nested_id in frames_in:
                frame_ids[nested_id] = None
        shape_ids = [i.shape_model.id
                     for i in self.scene.selected_shape_items()]
        return self._payload_of(node_ids, frame_ids, shape_ids, roots)

    def _payload_of(self, node_ids, frame_ids, shape_ids,
                    roots) -> Optional[dict]:
        """These nodes, frames and shapes as the clipboard carries them, with
        what is on the canvas of each box among the frames (G13). Those
        entries say which canvas they are on; the rest are on the one being
        copied from, and land on whichever they are pasted to."""
        nodes, frames, shapes = (
            [table[i] for i in ids if i in table] + behind
            for ids, table, behind in zip(
                (node_ids, frame_ids, shape_ids),
                (self.graph.nodes, self.graph.frames, self.graph.shapes),
                boxes.contents(self.graph, frame_ids)))
        if not nodes and not frames and not shapes:
            return None
        # From the back to the front: a copy is put in one by one, each on
        # top of the one before.
        nodes, frames, shapes = (
            sorted(items, key=lambda item: item.z or 0)
            for items in (nodes, frames, shapes))
        ids = {n.id for n in nodes}
        frame_ids = {f.id for f in frames}
        canvases = {f.own_canvas for f in frames if f.own_canvas}

        def where(item) -> dict:
            return {"canvas": item.canvas} if item.canvas in canvases else {}

        return {
            _CLIPBOARD_KEY: 1,
            "nodes": [{**self._node_clip_entry(n), **where(n)}
                      for n in nodes],
            "connections": [{
                "src": [c.src_node, c.src_port], "dst": [c.dst_node, c.dst_port],
            } for c in self.graph.connections.values()
                if c.src_node in ids and c.dst_node in ids],
            "frames": [{
                # the id is what lets the membership below be re-pointed at
                # the copies on paste; without it a folded frame arrives
                # standing in for nothing
                "id": f.id,
                # the one you actually selected, as against a frame that came
                # along because it was inside it. A component update stamps
                # the instance's folded state onto the root and leaves the
                # nesting to keep its own.
                "root": f.id in roots,
                "title": f.title, "rect": list(f.rect), "color": f.color,
                "collapsed": f.collapsed,
                # without this a pasted folded frame can never open back to
                # the right size — it only knows the 60px box
                "expanded_size": (list(f.expanded_size)
                                  if f.expanded_size else None),
                "members": [m for m in f.members if m in ids],
                "member_frames": [m for m in f.member_frames
                                  if m in frame_ids],
                **({} if f.active else {"active": False}),
                **({"manual": True} if f.manual else {}),
                **where(f),
                **({"own_canvas": f.own_canvas,
                    "ports": [{"name": p.name, "node": p.node_id,
                               "port": p.port, "side": p.side}
                              for p in f.ports if p.node_id in ids]}
                   if f.own_canvas else {}),
            } for f in frames],
            "shapes": [{
                "id": s.id, "kind": s.kind, "rect": list(s.rect),
                "hidden": s.hidden, "stroke": s.stroke, "fill": s.fill,
                "stroke_width": s.stroke_width, "dashed": s.dashed,
                "text": s.text, "text_color": s.text_color,
                "font_size": s.font_size, "flip": s.flip,
                **where(s),
            } for s in shapes],
        }

    def _copy_selection(self) -> None:
        payload = self._selection_payload()
        if payload is not None:
            QApplication.clipboard().setText(json.dumps(allowed.mark(payload)))

    def _cut_selection(self) -> None:
        payload = self._selection_payload()
        if payload is None:
            return
        QApplication.clipboard().setText(json.dumps(allowed.mark(payload)))
        # What was put there and nothing else: an open frame is copied with
        # its steps, and they stayed behind to run beside their copies. What
        # is folded away or behind a box goes with that, which asks.
        folded = {m for f in payload["frames"] if f["collapsed"]
                  for m in f["member_frames"]}
        nodes, frames, shapes = (
            [entry["id"] for entry in payload[kind] if "canvas" not in entry]
            for kind in ("nodes", "frames", "shapes"))
        self.scene.delete_items(
            nodes, [], [f for f in frames if f not in folded], shapes)

    def _clipboard_payload(self) -> Optional[dict]:
        return copied.read(QApplication.clipboard().text())

    def _clipboard_has_image(self) -> bool:
        # mimeData() is documented as possibly null and on some platforms
        # really is — a session with no clipboard owner, a headless run. The
        # canvas asks this on every right-click now, so a null here would be
        # a crash where a menu should be. image_paste guards the same way.
        mime = QApplication.clipboard().mimeData()
        return mime is not None and mime.hasImage()

    def _paste_clipboard_image(self, scene_pos: Optional[QPointF] = None
                               ) -> bool:
        """Clipboard picture -> an Image node on the canvas.

        This is also the whole of "screen grab": every OS screenshot key
        already puts its result on the clipboard, so there is nothing for
        flograph to capture itself.

        The picture goes into the node as a base64 `data:` URI, so the flow
        carries it — a pasted image is portable the moment it lands.
        """
        from .image_paste import clipboard_image_source
        source = clipboard_image_source(QApplication.clipboard().mimeData())
        if source is None:
            return False
        if scene_pos is None:
            scene_pos = self.view.mapToScene(
                self.view.viewport().rect().center())
        node = self.scene.place_here(self.registry.instantiate(
            IMAGE_TYPE, pos=(scene_pos.x(), scene_pos.y())))
        self.undo_stack.beginMacro("paste image")
        self.undo_stack.push(AddNodeCommand(self.graph, node))
        self.undo_stack.push(
            SetParamCommand(self.graph, node.id, "path", source))
        self.undo_stack.endMacro()
        self.scene.clearSelection()
        item = self.scene.node_items.get(node.id)
        if item is not None:
            item.setSelected(True)
        big = len(source) > 12_000_000
        self.show_status(
            "Pasted image — it is stored in the flow, which makes the "
            "project file large" if big
            else "Pasted image from the clipboard", 6000 if big else 4000)
        return True

    def _clipboard_files(self) -> list[str]:
        """Files copied in a file manager that a drop would turn into nodes.

        Dolphin's or Explorer's Copy puts only the file's address on the
        clipboard — no picture data at all — so without this a copied PNG
        pasted nothing, or whatever stale picture the clipboard held beside
        it. Read as a list of paths it is exactly a drop, and the file keeps
        everything a re-encode could lose: transparency, animation.
        """
        from .canvas.file_drop import resolve_dropped_path
        mime = QApplication.clipboard().mimeData()
        if mime is None or not mime.hasUrls():
            return []
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
        return [p for p in paths if resolve_dropped_path(p)]

    def _cursor_scene_pos(self) -> Optional[QPointF]:
        """Where the mouse is on the canvas, or None when it is elsewhere —
        over a dock, a menu, another window — and a paste should fall back
        to landing beside what was copied."""
        viewport = self.view.viewport()
        if not self.view.isVisible():
            return None
        local = viewport.mapFromGlobal(QCursor.pos())
        if not viewport.rect().contains(local):
            return None
        return self.view.mapToScene(local)

    @staticmethod
    def _payload_corner(payload: dict) -> Optional[tuple[float, float]]:
        """Top-left of everything a clipboard payload puts on the canvas it
        is pasted to, so not of what is behind a box in it."""
        corners = [tuple(e.get(key, (0.0, 0.0))[:2])
                   for kind, key in (("nodes", "pos"), ("frames", "rect"),
                                     ("shapes", "rect"))
                   for e in payload.get(kind, []) if not e.get("canvas")]
        if not corners:
            return None
        return (min(c[0] for c in corners), min(c[1] for c in corners))

    def _paste(self, scene_pos: Optional[QPointF] = None) -> None:
        payload = self._clipboard_payload()
        if payload is not None:
            if not ask_first.may_paste(self, payload):
                return
            # given a place (the mouse, or where the palette was opened) the
            # copy's top-left corner lands there; without one it is nudged
            # clear of what it was copied from
            corner = self._payload_corner(payload) or (0.0, 0.0)
            if scene_pos is None:
                base = (PASTE_OFFSET, PASTE_OFFSET)
                anchor = None
            else:
                base = (scene_pos.x() - corner[0], scene_pos.y() - corner[1])
                anchor = (round(scene_pos.x() / 4), round(scene_pos.y() / 4))
            # pasting the same thing to the same spot again steps each copy
            # down and right, so a run of pastes fans out instead of stacking
            key = (QApplication.clipboard().text(), anchor)
            last = getattr(self, "_last_paste", None)
            repeat = last[1] + 1 if last is not None and last[0] == key else 0
            self._last_paste = (key, repeat)
            step = repeat * PASTE_OFFSET
            self._insert_payload(payload,
                                 offset=(base[0] + step, base[1] + step))
            return
        # Only once nothing of ours is on the clipboard, so copying nodes and
        # then pasting never turns into an unexpected picture.
        files = self._clipboard_files()
        if files:
            # before the picture: a file manager can offer a thumbnail beside
            # the file, and the thumbnail is the worse copy of the same thing
            if scene_pos is None:
                scene_pos = self.view.mapToScene(
                    self.view.viewport().rect().center())
            self._add_reader_nodes_for_files(
                files, scene_pos, undo_text="paste")
            return
        from .table_copy import holds_cells
        if holds_cells(QApplication.clipboard().mimeData()):
            # a spreadsheet puts a picture of them beside them, which is not
            # what anybody copies cells for
            self.show_status(
                "To paste cells, add a Table and paste into it.", 6000)
            return
        self._paste_clipboard_image(scene_pos)

    def _add_dropped_steps(self, payload: dict, scene_pos: QPointF) -> None:
        """Copied steps that were dragged here as text, where they were let
        go. They are asked about like those that are pasted."""
        if ask_first.may_paste(self, payload):
            left, top = self._payload_corner(payload) or (0.0, 0.0)
            self._insert_payload(
                payload, (scene_pos.x() - left, scene_pos.y() - top), "drop")

    def _duplicate(self) -> None:
        payload = self._selection_payload()
        if payload is not None:
            self._insert_payload(payload)

    @staticmethod
    def _remap_node_refs(params: dict, spec, id_map: dict[str, str]) -> dict:
        """Point pasted node references at the pasted copies.

        A reference to a node that wasn't part of the payload is left alone —
        copying a lone From keeps it reading the same Goto, while copying the
        pair rewires the copies to each other.
        """
        for param in spec.params:
            if param.type != "node_ref":
                continue
            target = params.get(param.name)
            if isinstance(target, str) and target in id_map:
                params[param.name] = id_map[target]
        return params

    def _wire_fits(self, src_node: str, src_port: str,
                   dst_node: str, dst_port: str) -> bool:
        """Would Graph.connect accept this wire, without raising?"""
        src = self.graph.nodes.get(src_node)
        dst = self.graph.nodes.get(dst_node)
        if src is None or dst is None:
            return False
        out_spec = src.spec.output(src_port)
        in_spec = dst.spec.input(dst_port)
        if in_spec is None and re.fullmatch(r"in\d+", dst_port):
            # connect() regrows a missing in<N> on a node with a spare, as
            # the spare's type — a clipboard written before grown ports were
            # carried still names them
            in_spec = next((p for p in dst.spec.inputs if p.spare), None)
        if out_spec is None or in_spec is None:
            return False
        if not can_connect(out_spec.type, in_spec.type):
            return False
        if self.graph.would_cycle(src_node, dst_node):
            return False
        return not (is_flow(dst_port) and any(
            c.src_node == src_node and c.dst_node == dst_node
            and is_flow(c.dst_port) for c in self.graph.connections.values()))

    def _insert_payload(self, payload: dict,
                        offset: Optional[tuple] = None,
                        label: str = "paste",
                        canvas: Optional[str] = None,
                        ids: Optional[dict] = None) -> Optional[dict]:
        """Stamp a clipboard-shaped fragment into the graph with fresh ids.

        `offset` shifts everything it contains; the default nudge is what
        makes a paste land clear of what it was copied from. A component
        dropped from the library passes its own, so it arrives under the
        cursor instead. What is behind a box (G13) stays where it stood, on
        a canvas the copy has to itself.

        `ids` names the ones that are not to be fresh, as
        `user_frames.carry_over` gives them: an update puts its steps in the
        place of others.
        """
        from flograph.core import Frame, FramePort
        from .commands import AddFrameCommand
        dx, dy = offset if offset is not None else (PASTE_OFFSET, PASTE_OFFSET)
        # ids are assigned up front, before any node is built: a param that
        # references another node (a From's Goto) may name an entry that comes
        # later in the payload
        ids = ids or {"nodes": {}, "frames": {}, "canvases": {}}
        id_map: dict[str, str] = {
            entry["id"]: ids["nodes"].get(entry["id"]) or uuid.uuid4().hex
            for entry in payload.get("nodes", [])}
        # onto the canvas being shown, or the one named — a canvas tab
        # duplicated stamps its copies onto the copy (G12)
        landing = self.scene.canvas_id if canvas is None else canvas
        canvases = {entry["own_canvas"]:
                    ids["canvases"].get(entry["own_canvas"])
                    or uuid.uuid4().hex
                    for entry in payload.get("frames", [])
                    if entry.get("own_canvas")}

        def place(entry: dict, at) -> tuple:
            """(canvas, x, y) for the copy of something that was at `at`."""
            inner = canvases.get(entry.get("canvas"))
            if inner:
                return inner, at[0], at[1]
            return landing, at[0] + dx, at[1] + dy

        new_nodes: list[NodeInstance] = []
        for entry in payload.get("nodes", []):
            code = entry.get("code")
            if code is not None:
                try:
                    spec = parse_spec(code, entry["type"])
                except Exception:
                    id_map.pop(entry["id"], None)
                    continue
            else:
                spec = self.registry.maybe_get(entry["type"])
                if spec is None:
                    id_map.pop(entry["id"], None)
                    continue
            new_id = id_map[entry["id"]]
            on, x, y = place(entry, entry["pos"])
            new_nodes.append(NodeInstance(
                id=new_id, spec=spec, code_override=code,
                params=self._remap_node_refs(
                    {**spec.default_params(), **entry.get("params", {})},
                    spec, id_map),
                pos=(x, y), canvas=on,
                label_override=entry.get("label"),
                color=entry.get("color"),
                description=entry.get("description", ""),
                active=bool(entry.get("active", True)),
                manual=bool(entry.get("manual", False)),
                bypassed=bool(entry.get("bypassed", False)),
                drop_output=bool(entry.get("drop_output", False)),
                exclusive_override=entry.get("exclusive"),
                canvas_preview_enabled=entry.get("preview", True),
                port_labels=entry.get("port_labels"),
                flow_pins=entry.get("flow_pins"),
                ports_collapsed=entry.get("ports_collapsed", False),
                compact_view=entry.get("compact_view"),
                mark=entry.get("mark", "") or "",
                mark_text=entry.get("mark_text", "") or "",
                mark_image=entry.get("mark_image", "") or "",
            ))
            extras = []
            for port in entry.get("extra_inputs") or []:
                try:
                    extras.append(PortSpec(
                        port["name"], PortType(port["type"]),
                        PortDirection.INPUT, optional=True))
                except (KeyError, ValueError, TypeError):
                    continue
            if extras:
                new_nodes[-1].adopt_extra_inputs(extras)
        # frames get an id map of their own, for the same reason the nodes do:
        # a folded frame names the nodes and frames it stands in for, and
        # those names have to be re-pointed at the copies. Assigned up front
        # so a frame can name a nested one written after it.
        frame_entries = payload.get("frames", [])
        frame_map: dict = {}
        for index, entry in enumerate(frame_entries):
            # older clipboard fragments carry no frame id, and there is
            # nothing to re-point in them — key by position so they still paste
            frame_map[entry.get("id") or f"\0frame{index}"] = (
                ids["frames"].get(entry.get("id")) or uuid.uuid4().hex)
        new_frames: list[Frame] = []
        for index, entry in enumerate(frame_entries):
            rect = entry.get("rect", [0.0, 0.0, 300.0, 200.0])
            size = entry.get("expanded_size")
            on, x, y = place(entry, rect)
            new_frames.append(Frame(
                id=frame_map[entry.get("id") or f"\0frame{index}"],
                title=entry.get("title", "Frame"),
                rect=(x, y, rect[2], rect[3]), canvas=on,
                color=entry.get("color") or "#33415c",
                active=bool(entry.get("active", True)),
                manual=bool(entry.get("manual", False)),
                collapsed=bool(entry.get("collapsed", False)),
                expanded_size=tuple(size) if size else None,
                # anything the fragment did not bring with it is dropped
                # rather than carried as a dangling name
                members=tuple(id_map[m] for m in entry.get("members", ())
                              if m in id_map),
                member_frames=tuple(frame_map[m]
                                    for m in entry.get("member_frames", ())
                                    if m in frame_map),
                own_canvas=canvases.get(entry.get("own_canvas"), ""),
                ports=tuple(FramePort(p["name"], id_map[p["node"]],
                                      p["port"], p["side"])
                            for p in entry.get("ports", ())
                            if p["node"] in id_map),
            ))
        from flograph.core import Shape
        from .commands import AddShapeCommand
        new_shapes: list[Shape] = []
        for entry in payload.get("shapes", []):
            rect = entry.get("rect", [0.0, 0.0, 160.0, 110.0])
            on, x, y = place(entry, rect)
            new_shapes.append(Shape(
                id=uuid.uuid4().hex,
                kind=entry.get("kind", "rect"),
                rect=(x, y, rect[2], rect[3]), canvas=on,
                hidden=bool(entry.get("hidden", False)),
                stroke=entry.get("stroke", ""), fill=entry.get("fill", ""),
                stroke_width=float(entry.get("stroke_width", 2.0)),
                dashed=bool(entry.get("dashed", False)),
                text=entry.get("text", ""),
                text_color=entry.get("text_color", ""),
                font_size=float(entry.get("font_size", 0.0)),
                flip=bool(entry.get("flip", False))))
        if not new_nodes and not new_frames and not new_shapes:
            return None
        self.undo_stack.beginMacro(label)
        with self.scene.one_sweep():
            for node in new_nodes:
                self.undo_stack.push(AddNodeCommand(self.graph, node))
            for frame in new_frames:
                self.undo_stack.push(AddFrameCommand(self.graph, frame))
            for shape in new_shapes:
                self.undo_stack.push(AddShapeCommand(self.graph, shape))
            for conn in payload.get("connections", []):
                src_node, src_port = conn["src"]
                dst_node, dst_port = conn["dst"]
                # checked first rather than caught: a ConnectCommand that
                # raises escapes the paste halfway, taking every later wire
                # and the reselect below with it, and leaves the macro open
                if (src_node in id_map and dst_node in id_map
                        and self._wire_fits(id_map[src_node], src_port,
                                            id_map[dst_node], dst_port)):
                    self.undo_stack.push(ConnectCommand(
                        self.graph, id_map[src_node], src_port,
                        id_map[dst_node], dst_port))
        self.undo_stack.endMacro()
        self.scene.clearSelection()
        self.scene.select_items([
            *(self.scene.node_items.get(n.id) for n in new_nodes),
            *(self.scene.frame_items.get(f.id) for f in new_frames),
            *(self.scene.shape_items.get(s.id) for s in new_shapes)])
        # what it built, so a component update can re-attach the wires that
        # used to reach the nodes this just replaced
        return {"nodes": id_map, "frames": [f.id for f in new_frames]}

    # ------------------------------------------------------ project files

    def _on_clean_changed(self, clean: bool) -> None:
        self._update_title()

    def _on_edited(self, _index: int) -> None:
        """Anything done, undone or redone, letters that join the step before
        them included. The index alone doesn't tell: it stays the same then,
        and after an undo followed by something else."""
        self._edited_since_snapshot = True
        self.edits += 1

    def _mark_saved(self, written: Optional[Stamp] = None) -> None:
        """A save is done. The flow counts as saved if it is still what the
        save wrote, and as changed if not, even where an undo has brought back
        what the file held before. `written` is what the file is known by."""
        if self._edited_since_snapshot:
            self.undo_stack.resetClean()
        else:
            self.undo_stack.setClean()
        self.keeping.saved(written)
        if self.recovery_keeper is not None:
            self.recovery_keeper.saved()
        ask_first.saved(self, written)
        self.app_view.saved()
        self.schedules.follow(saved=True)

    def _update_title(self) -> None:
        name = Path(self._project_path).name if self._project_path else "untitled"
        self.setWindowTitle(f"{name}[*] — flograph")
        self.setWindowModified(not self.undo_stack.isClean())
        title_bar = getattr(self, "_title_bar", None)
        if title_bar is not None:
            title_bar.refresh_title()
        self.schedules.follow()

    def _confirm_discard(self) -> bool:
        # flograph issue #92: starting a save is not permission to replace
        # its graph. Keep the outgoing project until the write succeeds.
        if self._confirming_discard:
            return False
        self._confirming_discard = True
        try:
            # first, or a value still being typed would not count as unsaved
            self._take_in_edits()
            if not self._wait_for_cache_save():
                return False
            if not self._may_lose_typing():
                return False
            if self.app_view.on:
                return self.keeping.ask()
            if self.undo_stack.isClean():
                return True
            answer = QMessageBox.question(
                self, "Unsaved changes",
                "The project has unsaved changes. Save them first?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Save)
            if answer == QMessageBox.Save:
                return (self._save() and self._wait_for_cache_save()
                        and not self._save_failed and self.undo_stack.isClean())
            return answer == QMessageBox.Discard
        finally:
            self._confirming_discard = False

    def _unapplied_code(self) -> list[str]:
        """The steps with code typed and not applied, in the Code panel or in
        a window of their own."""
        panels = [self.editor_panel, *(window.editor_panel for window
                                       in self._node_windows.values())]
        return list(dict.fromkeys(
            node_id for panel in panels for node_id in panel.unapplied()))

    def _cards_and_tiles(self) -> list:
        """`(step, its card or a tile of it)`, all there are."""
        return [*self.scene.node_items.items(),
                *((tile.tile.node_id, tile) for page in self._canvas_pages()
                  for tile in page.scene.tile_items.values())]

    def forms_not_submitted(self) -> dict:
        """`{step: its form}` of those that somebody has filled in."""
        from .controls import FormControl
        return {node_id: card._control_widget
                for node_id, card in self._cards_and_tiles()
                if isinstance(card._control_widget, FormControl)
                and card._control_widget.unsubmitted()}

    def _may_lose_typing(self) -> bool:
        """Ask about what is typed and in no file, not even after a save:
        code that isn't applied, forms that aren't submitted, and wiki pages
        still being edited. In the app view forms are part of the question
        that `keeping` asks."""
        lost = []
        if steps := self._unapplied_code():
            lost.append(f"The new code for {self._node_names(steps)} isn't "
                        f"applied, and saving the flow doesn't keep it. To "
                        f"keep it, choose Cancel and press Apply below the "
                        f"code.")
        if not self.app_view.on and (forms := self.forms_not_submitted()):
            lost.append(f"The entries in {self._node_names([*forms])} aren't "
                        f"submitted, and saving the flow doesn't keep them. "
                        f"To keep them, choose Cancel and press Submit on "
                        f"the form.")
        lost += [f"The wiki page “{title}” is still being edited. To keep the "
                 f"changes, choose Cancel and press Save on the page."
                 for _id, card in self._cards_and_tiles()
                 if card._wiki_view is not None
                 and (title := card._wiki_view.unsaved_page())]
        return not lost or QMessageBox.question(
            self, "Not saved yet", "\n\n".join([*lost, "Go on without it?"]),
            QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Cancel) == QMessageBox.Discard

    def closeEvent(self, event) -> None:
        if not self.confirm_close or self._confirm_discard():
            self._wait_for_cache_load()
            # "Save them first?" may just have started a background cache
            # write; see it out or the side-car it was writing is lost.
            if not self._wait_for_cache_save():
                event.ignore()
                return
            # a table on its way into an Excel file
            if self.confirm_close and not table_save.may_close(self):
                event.ignore()
                return
            self._save_window_state()
            self.what_changed.forget(wait=True)
            # A Watch Folder may be noting down, on a thread of its own, which
            # files the last run used. Lost, they would be handed over again.
            sources.settle(timeout=self._NOTES_CLOSE_TIMEOUT_S)
            self._report_exporter.close()
            if self.recovery_keeper is not None:
                self.recovery_keeper.finish()
            event.accept()
        else:
            event.ignore()

    _NOTES_CLOSE_TIMEOUT_S = 2      # a drive that has gone is not waited for
    _CACHE_LOAD_CLOSE_TIMEOUT_S = 120  # generous: matches large-blob load times

    def _wait_for_cache_load(self) -> None:
        """Pump events (not a hard freeze — other events still process)
        until a pending cache-restore runnable's `finished` is delivered.
        Without this, closing mid-load can tear down the signals QObject
        while the pool thread is still emitting into it. Polling
        `_cache_load_signals` rather than connecting a fresh `loop.quit` to
        `finished` avoids missing an emit that was already queued (and thus
        has no listener yet) before this method runs.

        Bounded: the runnable shares QThreadPool.globalInstance() with node
        execution, so in principle it could sit queued behind a long-running
        script indefinitely. Give up after the timeout rather than hanging
        the close forever — the risk that accepting the close race hits the
        one-in-a-blue-moon in-flight emit is far better than never closing."""
        if self._cache_load_signals is None:
            return
        deadline = time.monotonic() + self._CACHE_LOAD_CLOSE_TIMEOUT_S
        while self._cache_load_signals is not None and time.monotonic() < deadline:
            QApplication.processEvents(QEventLoop.WaitForMoreEvents, 500)
        # timed out: the runnable is still out there and will still emit
        # into `signals` eventually — disconnect so that lands as a no-op
        # instead of touching this (possibly torn-down) window later
        signals, self._cache_load_signals = self._cache_load_signals, None
        if signals is not None:
            signals.entry_loaded.disconnect()
            signals.finished.disconnect()

    def _cache_still_loading(self) -> bool:
        if self._cache_load_signals is None:
            return False
        self.show_status(
            "Still restoring cached results from the previous project — try again in a moment",
            4000)
        return True

    def _new_project(self) -> None:
        if self._cache_still_loading():
            return
        if not self._confirm_discard():
            return
        graph = Graph()
        # An unsaved project has no folder to hold a .env, so it reads the
        # per-user one. `serialization.load` does the same for a project that
        # does have a folder, relative to it.
        dotenv.bind(graph, dotenv.default_path())
        self._replace_graph(graph)
        self._project_path = None
        self.keeping.opened(None)
        self.app_view.opened("")
        self.engine.history.clear()      # a new project starts unmeasured
        self.resource_monitor.set_disk_watch_path(None)
        self._update_title()

    def _open_dialog(self) -> None:
        if self._cache_still_loading():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Open project", "",
            "flograph projects (*.flograph *.flowf);;"
            "flograph workflow (*.flowf);;All files (*)")
        if path:
            self.open_path(path)        # which asks what there is to ask

    def _build_examples_menu(self, file_menu: QMenu) -> None:
        # the start screen lists the same examples; one list feeds both
        self._examples_menu = file_menu.addMenu("Open &Example")
        self._fill_examples_menu()

    def _fill_examples_menu(self) -> None:
        """(Re)list the examples — again after node packs change, since a
        pack brings examples of its own."""
        from .start_screen import example_entries

        self._examples_menu.clear()
        items = example_entries()
        self._examples_menu.setEnabled(bool(items))
        for title, path in items:
            action = self._examples_menu.addAction(title)
            action.triggered.connect(
                lambda checked=False, p=path: self._open_example(p))

    # ---------------------------------------------------------- start screen

    @property
    def start_screen_on_launch(self) -> bool:
        """Whether a launch with no project named opens on the start screen
        (Settings ▸ General). On unless turned off."""
        return self.settings.value("start/show_on_launch", True, type=bool)

    def set_start_screen_on_launch(self, on: bool) -> None:
        self.settings.setValue("start/show_on_launch", bool(on))

    @property
    def start_screen_visible(self) -> bool:
        return (self._start_screen is not None
                and self._canvas_stack.currentWidget() is self._start_screen)

    @property
    def front_page_visible(self) -> bool:
        """Whether something stands in front of the flow, so that nobody sees
        it: the start screen, or the question about a file. Nothing acts on
        the flow meanwhile."""
        return self.start_screen_visible or ask_first.is_up(self)

    def show_start_screen(self) -> None:
        """Put the start screen in front of the canvas (O1).

        A page of the canvas stack, not a window: the canvas behind it is
        live the whole time, and whatever the screen is used for — New,
        Open, an example, a recent file — goes through `_replace_graph`,
        which is what brings the canvas back. Built on first use, so a
        session that never shows it never builds it. The docks are put away
        while it shows, the way a dashboard page puts them away, and come
        back as they were when it goes.
        """
        was_away = self._docks_away()
        if self._start_screen is None:
            from .start_screen import StartScreen
            self._start_screen = StartScreen(self)
            self._canvas_stack.addWidget(self._start_screen)
        self._start_screen.refresh()
        self._canvas_stack.setCurrentWidget(self._start_screen)
        self._place_model_docks(was_away)
        self._sync_start_screen_chrome()

    def leave_start_screen(self) -> None:
        """Back to whichever page the tab bar is on — the model canvas, or
        a dashboard page if the screen was opened from one. The question about
        a file goes the same way."""
        if not self.front_page_visible:
            return
        widget = (self._dashboard_pages.get(self._current_page_id)
                  if self._current_page_id else None)
        self._canvas_stack.setCurrentWidget(
            widget if widget is not None else self.view)
        self._place_model_docks(was_away=True)
        self._sync_start_screen_chrome()

    def _sync_start_screen_chrome(self) -> None:
        """The page tabs, the run buttons, Edit and the dates' order belong
        to a flow, and the start screen has none on show: off while it is up,
        back when it goes. The keys go with them, see AppView.sync."""
        showing = self.front_page_visible
        # the app view has a bar of its own for the pages
        reading = self.app_view.on
        self.app_view.bar.setVisible(reading and not showing)
        editing = not showing and not reading
        # the host, so a second row goes with the bar it belongs to
        self.page_bar_host.setVisible(editing)
        title_bar = getattr(self, "_title_bar", None)
        if title_bar is not None:
            title_bar.set_run_buttons_shown(editing)
            title_bar.set_reading(reading, not showing)
        else:
            self._menu_root.setVisible(not reading)
        for name in ("_zoom_indicator", "resource_monitor"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.setVisible(not reading)
        toolbar = getattr(self, "_run_toolbar", None)
        if toolbar is not None:
            toolbar.setVisible(editing)
        self.app_view.sync()

    def _open_example(self, path: Path) -> None:
        if self._cache_still_loading():
            return
        if not self._confirm_discard():
            return
        try:
            with busy(self, f"Opening example '{path.stem}'…"):
                loaded = serialization.load(path, self.registry)
        except (GraphError, OSError, KeyError) as exc:
            QMessageBox.critical(self, "Open failed", str(exc))
            return
        loaded.place = None     # it has no file of its own yet
        with busy(self):
            self._replace_graph(loaded)
        self._project_path = None
        self.keeping.opened(None)
        self.app_view.opened("")
        self.engine.history.clear()      # examples open unmeasured
        self.resource_monitor.set_disk_watch_path(None)
        self._update_title()
        self.show_status(
            f"Loaded example '{path.stem}' — use Save As to keep it", 4000)

    def open_path(self, path: str, confirm: bool = True, *,
                  view: str = "") -> bool:
        """Open the project at `path`. False if it isn't open at the end, as
        when there is a question about the file, which goes on from here once
        it is answered. `confirm`: ask about unsaved work first. `view` is
        "app" or "edit" for whoever says so, see AppView.opened."""
        if self._cache_still_loading():
            return False
        # The file first and unsaved work after it: saving what is open is no
        # use to somebody who then decides against the other.
        return ask_first.may_open(
            self, path, lambda: self._open_allowed(path, confirm, view))

    @perf.timed('open project')
    def _open_allowed(self, path: str, confirm: bool, view: str) -> bool:
        """The rest of `open_path`: this file may be opened."""
        if self._cache_still_loading():
            return False
        if confirm and not self._confirm_discard():
            return False
        try:
            with busy(self, f"Opening {Path(path).name}…"):
                file = opening.read(path)
        except (GraphError, OSError, MemoryError) as exc:
            return self._say_not_opened(path, exc)
        # Nothing of the flow has run yet: to load it is to run the code of
        # its own steps, if only to learn what they are.
        return ask_first.let_in(self, file, view,
                                lambda: self._open_file(file, view))

    def _say_not_opened(self, path: str, problem: Exception) -> bool:
        self.show_status("")
        QMessageBox.critical(self, "Open failed",
                             opening.why_not(path, problem))
        return False

    def _open_file(self, file: ProjectFile, view: str = "") -> bool:
        """Show the project in `file`, which is not read again for it."""
        path = str(file)
        try:
            with busy(self):
                loaded = serialization.load(file, self.registry)
        except serialization.DamagedProject as exc:
            return self._offer_salvage(file, exc)
        except (GraphError, OSError, KeyError, MemoryError) as exc:
            return self._say_not_opened(path, exc)
        self._stand_at(loaded, path)
        with busy(self):
            self._replace_graph(loaded)
        self._project_path = path
        self.keeping.opened(stamp(file))
        self.resource_monitor.set_disk_watch_path(path)
        self._push_recent(path)
        self._update_title()
        # the page first: it comes out of its folded group to be shown
        self.app_view.opened(path, view)
        self._restore_view_state()
        broken = sum(1 for n in loaded.nodes.values() if n.spec.broken)
        dropped = loaded.dropped_connections
        recovered = self._recovered_note(loaded)
        if broken or dropped or recovered:
            told = [recovered] if recovered else []
            if broken:
                told.append(f"{broken} node(s) couldn't be resolved and were "
                            f"loaded as broken placeholders")
            if dropped:
                told.append(
                    f"{len(dropped)} wire(s) no longer fit their nodes and "
                    f"were left off: " + "; ".join(dropped[:2])
                    + (" …" if len(dropped) > 2 else ""))
            self.show_status(f"Opened {path} — " + " · ".join(told), 12000)
        elif is_workflow_name(path):
            self.show_status(
                f"Opened workflow {path} — Save writes a .flograph project; "
                f"Export updates this file", 6000)
        else:
            self.show_status(f"Opened {path}", 4000)
        quiet = bool(broken or dropped or recovered)
        self._restore_cache(file, quiet=quiet)
        self.what_changed.opened(path, quiet=quiet)
        # The statistics window opens on this project's saved runs rather
        # than whatever the previous session had in memory.
        self.engine.history.clear()
        for record in cache_persistence.load_run_history(file):
            self.engine.history.add(record)
        self.page_notice.opened(path)
        self._offer_requirements()
        return True

    @staticmethod
    def _recovered_note(loaded: Graph) -> str:
        """What to say of the canvases a file had no way to (core.boxes)."""
        tabs = [f"“{loaded.pages[page_id].title}”"
                for page_id in loaded.recovered_canvases]
        if not tabs:
            return ""
        return ("part of this flow was on a canvas without a tab, out of "
                f"reach; it is on the tab {' and '.join(tabs)} now")

    def _offer_salvage(self, file: ProjectFile, problem: Exception) -> bool:
        """A project file that is damaged rather than wrong — cut short by a
        copy or a sync that never finished, usually. The graph is written
        first, so it often outlives the end of the file. True if the user
        took what was left; the damaged file itself is never written to.

        Until they have, its steps are only counted. To load them is to run
        code of theirs."""
        name, flow = Path(file).name, flow_in(flow_to_open(file) or b"")
        lost = serialization.what_is_lost(file)
        if flow is not None and lost is not None:
            count = len(flow["nodes"])
            answer = QMessageBox.question(
                self, "Damaged project",
                f"{name} is damaged, but the flow inside it can still be read "
                f"({count} node{'' if count == 1 else 's'})."
                f"{ask_first.lost_files(lost)}\n\n"
                f"Open it as a new copy? Its saved results are lost, so the "
                f"nodes will need to run again. The damaged file is left as "
                f"it is.",
                QMessageBox.Open | QMessageBox.Cancel, QMessageBox.Open)
            if answer != QMessageBox.Open:
                self.show_status("")
                return False
            with busy(self, f"Reading what is left of {name}…"):
                loaded = serialization.salvage(file, self.registry)
            if loaded is not None:
                self.show_unsaved_graph(
                    loaded, None, f"{Path(file).stem} (recovered).flograph",
                    f"Recovered the flow from {name} — use Save As to keep it")
                return True
        self.show_status("")
        QMessageBox.critical(
            self, "Open failed",
            f"{name} is damaged, and the flow inside it couldn't be "
            f"read.\n\n{problem}")
        return False

    @perf.timed('open: restore cache')
    def _restore_cache(self, path: "str | ProjectFile", quiet: bool = False,
                       unsaved: bool = False) -> None:
        """Register the just-opened project's cached results without reading
        any of them.

        This used to unpickle every valid blob up front, on a pool thread
        behind a progress dialog. That is a lot of work to do before the user
        has asked for anything, and on a project whose side-car holds a few
        large frames it is gigabytes: a 14-node project with 2M-row tables
        cost about 4 GB of resident memory just to open, and duplicating such
        a flow was enough to exhaust the machine before Run was ever pressed.

        Now opening reads one manifest. Each node is recorded as cached but
        not loaded, which is all it takes for it to count as clean, and its
        value is fetched when something actually wants it — the engine warms
        a run's inputs on a pool thread (ExecutionEngine._warm_plan), the
        inspector loads a single node's value when asked to show it, and
        everything a *card* displays is queued here, so the flow opens
        looking the way it was left rather than as placeholders waiting for
        a re-run. Only card-visible values load — not the bulk intermediates,
        which is what keeps this from being the 4 GB open it used to be.

        Results an update has left behind come back too, to be looked at and
        no more: marked out of date, and run again like any other step that is
        (OutputCache.before). Not when what is shown is an `unsaved` version
        of the file: a result may then be missing because its step was
        edited, and the update would get the blame.
        """
        self._finish_warm_watch()       # drop any watch from a prior open
        before = self.engine.cache.before
        registered = cache_persistence.register_cache(
            self.graph, self.engine.cache, path, before_update=not unsaved)
        report = cache_persistence.restore_report(
            self.graph, path, [n for n in registered if n not in before])
        if not registered:
            if (report.cached or report.unreadable) and not quiet:
                self.show_status(
                    self._restore_summary(path, registered, report), 8000)
            return
        behind = self.engine.cache.behind.union(
            before, cache_persistence.stale_frozen(self.graph))
        for node_id in registered:
            # One that was out of date when it was saved still is, and so is
            # a frozen one on an older result, and one from before an update.
            # Done all the same: its light says it has something to show, and
            # that it is not today's.
            if node_id not in behind:
                self.graph.mark_clean(node_id)
            self.graph.set_status(node_id, NodeStatus.DONE)
            self.engine.node_succeeded.emit(node_id)
        self._refresh_stale_pins()
        # Drop Output on: nothing of theirs was saved, but their restored
        # readers vouch for them, so they come back as run-and-released
        # rather than as a Run All's worth of work for nothing
        for node_id in settled_on_open(
                self.graph, [n for n in registered if n not in behind],
                behind):
            self.graph.mark_clean(node_id)
            self.graph.set_status(node_id, NodeStatus.DONE)
            self.graph.set_released(node_id, True)
        # The emit storm above ran every card handler against an empty
        # (spilled) entry — that is what placeholders are. Queue what those
        # cards actually display: their own values, plus whatever upstream
        # feeds a slicer's or control's options.
        warm_ids = self._display_warm_ids(registered)
        done = ("" if quiet else
                self._restore_summary(path, registered, report))
        if warm_ids and self.engine.warm_entries(warm_ids):
            self._begin_warm_watch(warm_ids, done)
        elif done:
            self.show_status(done, 4000)

    def _restore_summary(self, path: str, restored: list[str],
                         report: "cache_persistence.RestoreReport") -> str:
        """The 'Opened…' line, and what the cache could not give back.

        What is out of date comes first, and the name of the file without its
        folders: the line is cut off at its end when the window is narrow.

        Out-of-date results are named by where they start — the topmost of
        them is where the flow, or the script behind a node, changed. Silent
        was how a flow losing most of its cache to an upgrade came to look
        like a cache bug (issue 8)."""
        cache = self.engine.cache
        said = []
        if report.unreadable:
            said.append("the saved results couldn't be read (damaged, or "
                        "saved by a newer flograph)")
        if cache.before:
            here = version_number(serialization.FLOGRAPH_VERSION)
            newer = any(
                version_number(cache.get(n).made.get("flograph")) > here
                for n in cache.before)
            said.append(f"{len(cache.before)} "
                        f"{'result is' if len(cache.before) == 1 else 'results are'}"
                        f" from {'a newer flograph' if newer else 'before the update'}"
                        + (f", {CHECKING}"
                           if self.what_changed.wanted(path) else ""))
        back = [n for n in restored if n not in cache.before]
        behind = sum(self.graph.nodes[n].dirty
                     and not self.graph.nodes[n].frozen for n in back)
        if behind:
            said.append(f"{behind} already out of date")
        stale = [n for n in report.stale if n not in cache.before]
        if stale:
            starts = [n for n in report.starts if n in stale]
            said.append(f"{len(stale)} out of date and will re-run"
                        + (f", starting at {self._node_names(starts)}"
                           if starts else ""))
        if back or not cache.before:
            said.append(f"{len(back)} node(s) restored from cache")
        return f"Opened {Path(path).stem}: {' · '.join(said)}"

    def adopt_checked(self, ids) -> list[str]:
        """The check of what an update changed found these results the same:
        they are current again, and nothing has to run for them. Returns the
        ones that are; the rest stay marked out of date.

        Nothing, while a run is going, or when what is on the canvas is not
        what the file has: the check read the file. And none that the file
        has another result for by now, because it was saved in another window.
        They are told apart by when they were worked out, which a save from
        here leaves as it is.

        `ids` may be Report.same(): the notes and the date order the check
        came upon are then taken over with them.
        """
        if self.undo_stack.cleanIndex() < 0:
            return []
        try:
            in_file = cache_persistence.stored_stamps(self._project_path)
        except OSError:
            return []
        cache = self.engine.cache
        same = [n for n in ids if n in in_file and n in cache.before
                and in_file[n][1] == cache.get(n).timestamp]
        adopted = self.engine.adopt(
            {n: ids[n] for n in same} if isinstance(ids, dict) else same)
        if adopted:
            self._refresh_stale_pins()
        return adopted

    def _node_names(self, node_ids: list[str], limit: int = 3) -> str:
        """'Slicer, Action Button and 3 more' — node labels for one line."""
        labels = [self.graph.nodes[n].label for n in node_ids
                  if n in self.graph.nodes]
        if len(labels) <= limit:
            return ", ".join(labels)
        return f"{', '.join(labels[:limit])} and {len(labels) - limit} more"

    def _begin_warm_watch(self, warm_ids: list[str], done_message: str) -> None:
        """Put a 'Restoring cached results…' busy-bar on the status line
        until the card warm a just-opened project kicked off has landed.

        Opening is instant — one manifest, nothing inflated — but a card
        fed by a large cached frame (a 5M-row table behind a Slicer) can't
        draw until that frame is decompressed and unpickled on the pool
        thread, seconds of work with nothing to show for it. Left silent it
        reads as a hang.

        The watch holds the *blob owners* the warm actually reads off disk
        — a passthrough card aliases its source's blob, so watching the
        card id would never clear."""
        cache = self.engine.cache
        roots: set[str] = set()
        for nid in warm_ids:
            entry = cache.get(nid)
            if entry is None or entry.resident:
                continue
            root = cache.blob_source(nid) or nid
            root_entry = cache.get(root)
            if root_entry is not None and not root_entry.resident:
                roots.add(root)
        if not roots:
            if done_message:
                self.show_status(done_message, 4000)
            return
        self._warm_watch = roots
        self._warm_watch_active = True
        self._warm_done_message = done_message
        self._warm_failed = []
        self._restore_bar.show()
        self.show_status("Restoring cached results…")
        self._warm_watch_timer.start(90_000)

    def _on_cache_load_failed(self, node_id: str) -> None:
        """A cached result would not read back; the engine has dropped it and
        the node re-runs. Counted while an open's warm is being watched, so
        the 'Opened…' line can say so."""
        if self._warm_watch_active:
            self._warm_failed.append(node_id)
        self._tick_warm_watch()
        if self.page_stack.is_to_run(node_id):
            self.engine.request_run(
                self.app_view.fresh.running_only([node_id]))

    def _tick_warm_watch(self) -> None:
        """Drop blobs that have arrived (or failed to); finish when the
        last one is in. Cheap — a set rebuild — and driven by the same
        became-resident / load-failed events the cards already listen on."""
        if not self._warm_watch_active:
            return
        cache = self.engine.cache
        self._warm_watch = {
            r for r in self._warm_watch
            if (e := cache.get(r)) is not None and not e.resident}
        if not self._warm_watch:
            self._finish_warm_watch(completed=True)

    def _finish_warm_watch(self, completed: bool = False) -> None:
        """Take the busy-bar down. `completed` — the watch drained on its
        own (or timed out), so the deferred 'Opened…' line is due; a forced
        reset (a new project is loading) just clears it."""
        self._warm_watch_timer.stop()
        was_active = self._warm_watch_active
        self._warm_watch_active = False
        self._warm_watch = set()
        self._restore_bar.hide()
        message, self._warm_done_message = self._warm_done_message, ""
        failed, self._warm_failed = self._warm_failed, []
        if not (completed and was_active) or self.engine.active:
            return          # a run owns the status line; don't talk over it
        if message and failed:
            message += (f" · {len(failed)} couldn't be read back and will "
                        f"re-run")
        if message:
            self.show_status(message, 4000)
        elif self.status_message() == "Restoring cached results…":
            self.show_status("")

    #: The canvas kinds whose cards render cached data rather than params.
    #: Every kind here needs a branch in `_refresh_node_card`, or its card
    #: reopens as a placeholder and stays one until the node is re-run —
    #: which is exactly the bug that adding grid/report/image/pdf fixed.
    _CARD_DATA_KINDS = ("figure", "webview", "table_viewer", "kpi",
                        "slicer", "control", "form", "grid", "report",
                        "wiki", "image", "pdf")

    #: Of those, the kinds that display what their *inputs* hold rather than
    #: their own output: a slicer's options and a control's bounds come from
    #: upstream, a linked Table merges the frame feeding it, a report
    #: renders the nodes its `![[...]]` embeds name, and a wiki's folder may be
    #: wired in. Their sources have to be warmed too, and their cards have to
    #: be refreshed when one lands.
    _CARD_READS_INPUTS = ("slicer", "control", "form", "grid", "report",
                          "wiki")

    def _display_warm_ids(self, registered: list[str]) -> list[str]:
        """Which spilled entries the visible cards are waiting on.

        A figure/webview/table/kpi/image card shows its own output; a slicer,
        control, linked Table or report shows what its wired inputs' entries
        say, so those nodes' sources come along too. Everything else — bulk
        intermediates nobody is looking at — stays on disk until asked."""
        if self.app_view.on:
            return self.app_view.to_read(registered)
        ids: list[str] = []
        sources: set[str] = set()
        for node_id in registered:
            node = self.graph.nodes.get(node_id)
            if node is None:
                continue
            kind = card_kind(node)
            if kind not in self._CARD_DATA_KINDS:
                continue
            ids.append(node_id)
            if kind in self._CARD_READS_INPUTS:
                for port in node.spec.inputs:
                    conn = self.graph.input_connection(node_id, port.name)
                    if conn is not None:
                        sources.add(conn.src_node)
                sources.update(self.graph.var_sources(node_id))
        return ids + sorted(sources.difference(ids))

    @perf.timed('open: build canvas and pages')
    def _replace_graph(self, loaded: Graph) -> None:
        # A wire/node/frame drag or a middle-drag pan in progress when Open
        # fires never gets its mouse release — the items go away underneath
        # it. Left alone that pins the edge-scroll on and sticks the grab
        # cursor, so the next plain pan of the new flow scrolls at the border
        # and won't let go of the hand. Clear both before the graph churns.
        self.scene.cancel_active_drags()
        self.view.cancel_pan()
        self.app_view.leave(quietly=True)
        self.page_stack.forget()
        self.page_notice.clear()
        if not self.view.search_bar.isHidden():
            self.view.search_bar.cancel()   # it lists what is in this one
        # A run, or one still waiting to hear about its files, was for the
        # flow that is going. Left alone it would start in this one.
        running = self.engine.active or self._stop_left_something
        self.engine.cancel()
        self._left_by_last_flow = self.engine.abandoned_nodes
        self._stop_left_something = False
        if running:
            self.show_status("")    # its last words are not this flow's
        # the chat was about the outgoing flow, and a turn still out must not
        # write into the incoming one; this also closes any open undo step
        # before the stack is cleared below
        self.flo_panel.graph_replaced()
        self.what_changed.forget()
        self.schedules.forget_name()
        # a warm from the outgoing project is about to be irrelevant
        self._finish_warm_watch()
        # pages opened in a browser belong to the project being closed; the
        # incoming one must not inherit them and start rewriting its files
        from .browser import forget_all
        forget_all()
        # The engine cache is keyed by node id and is *not* emptied by
        # removing nodes — a New/Open would otherwise inherit every frame the
        # previous project had resident. Drop it up front; the incoming
        # project's own entries are registered right after (open_path ->
        # _restore_cache).
        self.engine.cache.clear()
        self._errors.clear()
        self._ran_on.clear()
        self._suggested_name = None
        self._restoring_pages = True
        self.scene.hold_sweeps(True)
        for page_id in list(self.graph.pages):
            self.graph.remove_page(page_id)
        # where the old project's canvas tabs stood means nothing to this one
        self._canvas_view_states.clear()
        self._view_shows_tab = None
        self.scene.set_canvas("")
        for frame_id in list(self.graph.frames):
            self.graph.remove_frame(frame_id)
        for node_id in list(self.graph.nodes):
            self.graph.remove_node(node_id)
        for shape_id in list(self.graph.shapes):
            self.graph.remove_shape(shape_id)
        self.editor_panel.forget_unapplied()
        self.graph.place = loaded.place     # their cards look for files
        for node in loaded.nodes.values():
            self.graph.add_node(node)
        for conn in loaded.connections.values():
            self.graph.connect(conn.src_node, conn.src_port,
                               conn.dst_node, conn.dst_port, conn_id=conn.id)
        for frame in loaded.frames.values():
            self.graph.add_frame(frame)
        for shape in loaded.shapes.values():
            self.graph.add_shape(shape)
        # before the pages, so each group's header arrives in its colour
        self.graph.set_page_group_colors(loaded.page_group_colors)
        # The rest of what the file says about the project as a whole. The
        # loop above moves items across one by one, so anything the loaded
        # graph holds outside them is lost unless it is copied here — it
        # was, for every canvas tab's zoom and place and the bar's folds,
        # which `_restore_view_state` then read back from an empty graph.
        # assigned, not set: nothing has run yet for a secret to dirty
        self.graph.env_path = loaded.env_path
        self.graph.env = dict(loaded.env)
        self.graph.env_keys = list(loaded.env_keys)
        # A file from before flows had an order takes this PC's. That is not
        # an edit: the file is not marked changed by opening it.
        self.graph.set_date_order(loaded.date_order
                                  or date_order.for_this_pc())
        self.graph.folded_page_groups = set(loaded.folded_page_groups)
        self.graph.canvases_folded = loaded.canvases_folded
        self.graph.canvas_views = dict(loaded.canvas_views)
        self.graph.ai_privacy = dict(loaded.ai_privacy)
        for name in ("open_page", "opens_as_app", "saved_in", "starts_from",
                     "place", "made_with", "unknown"):
            setattr(self.graph, name, getattr(loaded, name))
        for page in loaded.pages.values():
            self.graph.add_page(page)
        self._restoring_pages = False
        self.scene.hold_sweeps(False)
        self.inspector_panel.forget_run()
        self.undo_stack.clear()
        self.undo_stack.setClean()
        # New, Open and an example all land here, and each is an answer to
        # the start screen's question — so this is where it steps aside
        self.leave_start_screen()
        if loaded.nodes:
            self.view.frame_content()

    def _save(self, *, carry_from: "Optional[str]" = None) -> bool:
        """False if the flow isn't in its file and not on its way there, and
        then somebody has been told. So also after an error nobody expected:
        a window that is being closed would go, and the work with it."""
        try:
            return self._save_there(carry_from)
        except Exception as exc:
            return self._not_saved(exc)

    def _not_saved(self, problem: Exception) -> bool:
        self._save_failed = True
        if not isinstance(problem, OSError):    # a fault of flograph's own
            sys.excepthook(type(problem), problem, problem.__traceback__)
        QMessageBox.critical(self, "Save failed", save_failure_text(
            f'"{self._project_path or "untitled"}"', problem))
        return False

    def _save_there(self, carry_from: "Optional[str]") -> bool:
        self._take_in_edits()
        if self._project_path is None:
            return self._save_as()
        # A .flowf that was opened is an imported workflow, not a project
        # file — Save makes a real .flograph for it (Export updates the
        # .flowf). Anything not ending .flograph goes the same way.
        if not is_project_name(self._project_path):
            return self._save_as()
        # not after Save As, where the user has just chosen this place
        if carry_from is None and self.keeping.cannot_stay(self._project_path):
            return self._save_as()
        if self._cache_save_signals is not None:
            self.show_status(
                "Still writing the last save — try again in a moment", 4000)
            return False

        # One atomic .flograph bundle (graph + cached results), written off
        # the GUI thread.
        self._push_recent(self._project_path)
        return self._start_project_save(carry_from or self._project_path)

    def _export_workflow(self) -> bool:
        """Write the graph alone to a `.flowf` file — no cached results,
        plain JSON, made to be committed to version control and shared.

        Not the project file: `_project_path` and the unsaved-changes state
        are untouched, so a Save still writes the `.flograph` bundle. Re-run
        Export to update the `.flowf`."""
        self._take_in_edits()
        stem = (Path(self._project_path).stem if self._project_path
                else "workflow")
        start = str((Path(self._project_path).parent if self._project_path
                     else Path.cwd()) / f"{stem}.flowf")
        path, _ = QFileDialog.getSaveFileName(
            self, "Export workflow", start, "flograph workflow (*.flowf)")
        if not path:
            return False
        if not is_workflow_name(path):
            path += ".flowf"
        self._capture_view_state()
        self.graph.starts_from = places.start_to_note(self.graph)
        try:
            serialization.save(self.page_stack.flow(), path)
            allowed.saved(path, stamp(path))
        except OSError as exc:
            QMessageBox.critical(self, "Export failed", save_failure_text(
                f'"{path}"', exc))
            return False
        self._say_written(f"Exported workflow to {path}")
        return True

    def _start_project_save(self, carry_from: str) -> bool:
        """Write the .flograph bundle off the GUI thread, with progress on
        the line.

        The snapshot — graph dict, blob plan, run history — is taken here,
        cheaply, so the worker touches only the filesystem (see
        cache_persistence.plan_project_save). While it runs, a second Save,
        Save As and starting a run wait for it. A save made during a run
        snapshots the live cache like any other — plan_project_save says why
        it no longer copies the previous file's. `carry_from` is the file
        unchanged blobs are copied from — the same path on a plain Save, the
        old path on Save As."""
        self._save_failed = False
        path = self._project_path
        self.keeping.before_save()
        self._capture_view_state()
        self.graph.saved_in = places.folders_to_note(self.graph, path)
        self.graph.starts_from = places.start_to_note(self.graph)
        plan = cache_persistence.plan_project_save(
            *self.keeping.to_write(), self.engine.history)
        self.keeping.add_to(plan)
        self._edited_since_snapshot = False

        if not plan.blobs and not self.keeping.is_far(path):
            # No blobs to pickle — the archive is just project.json and a
            # short manifest. Write it here and now, so a cache-free save
            # stays instant and starts no background thread.
            try:
                saved = meanwhile.save(
                    path, plan, prev_path=carry_from,
                    compress=self.cache_compression_enabled, patience=0,
                    **self.keeping.may_replace(path))
            except FileInUse:
                pass    # wait for whoever is reading it on a thread, below
            except (LeftAlone, OSError) as exc:
                self._save_failed = True
                going_on = self.keeping.go_on(exc)
                return self._not_saved(exc) if going_on is None else going_on
            else:
                self._mark_saved(saved.stamp)
                self._announce_saved(saved)
                self.keeping.after_save()
                return True

        signals = CacheSaveSignals(parent=self)
        signals.progressed.connect(self._on_cache_save_progress)
        signals.skipped.connect(self._on_cache_save_skipped)
        signals.kept.connect(self._on_cache_save_kept)
        signals.finished.connect(self._on_cache_save_finished)
        self._cache_save_signals = signals
        self._save_bar.setRange(0, max(1, len(plan.blobs)))
        self._save_bar.setValue(0)
        self._save_bar.show()
        self._set_titlebar_saving(True)
        self.show_status(f"Saving {Path(path).name}…")
        QThreadPool.globalInstance().start(
            CacheSaveRunnable(path, plan, signals,
                              compress=self.cache_compression_enabled,
                              prev_path=carry_from,
                              **self.keeping.may_replace(path)))
        return True

    def _set_titlebar_saving(self, saving: bool) -> None:
        title_bar = getattr(self, "_title_bar", None)
        if title_bar is not None:
            title_bar.set_saving(saving)

    def _on_cache_save_progress(self, done: int, total: int) -> None:
        self._save_bar.setRange(0, max(1, total))
        self._save_bar.setValue(done)
        title_bar = getattr(self, "_title_bar", None)
        if title_bar is not None:
            title_bar.set_save_progress(done, total)
        name = Path(self._project_path).name if self._project_path else ""
        self.show_status(f"Saving {name} · {done}/{total}")

    def _on_cache_save_finished(self, error: str) -> None:
        signals, self._cache_save_signals = self._cache_save_signals, None
        self._save_bar.hide()
        self._set_titlebar_saving(False)
        if signals is not None:
            signals.progressed.disconnect()
            signals.skipped.disconnect()
            signals.kept.disconnect()
            signals.finished.disconnect()
        self._save_failed = bool(error)
        if error:
            try:
                if signals is None or (
                        self.keeping.go_on(signals.problem) is None):
                    QMessageBox.critical(self, "Save failed", error)
            except Exception as exc:
                self._not_saved(exc)
            return
        saved = signals.saved if signals is not None else None
        self._mark_saved(saved.stamp if saved is not None else None)
        self.what_changed.adopt()
        if self.engine.checking:
            # what Run is waiting for, which the saving was written over
            self.show_status(CHECKING_SOURCES)
        elif not self.engine.active or self._unapplied_code():
            # do not talk over the run line, unless something was left out
            self._announce_saved(saved)
        self.keeping.after_save()

    def _on_cache_save_kept(self, node_ids: list) -> None:
        """Results that were only in the old file, and may not go into the new
        one, were read into memory. A card may have been waiting for one."""
        for node_id in node_ids:
            if self.engine.cache.is_resident(node_id):
                self.engine.cache.arrived(node_id)

    def _on_cache_save_skipped(self, node_ids: list) -> None:
        """Some results could not go into the file — an output Python cannot
        store, such as an open connection — so those nodes re-run when the
        project is next opened. Said in the corner rather than on the status
        line, which a run may own, and once per node per session."""
        fresh = [n for n in node_ids
                 if n in self.graph.nodes and n not in self._unsaved_told]
        if not fresh:
            return
        self._unsaved_told.update(fresh)
        from . import update_check
        count = len(fresh)
        update_check.NoticeToast(
            self,
            f"{count} result{'s' if count != 1 else ''} couldn't be saved "
            f"in the file",
            f"{self._node_names(fresh)} will re-run when the project is "
            f"next opened" + (". A result with a password or key in it is "
                              "never saved, frozen or not." if any(
                                  self.graph.nodes[n].frozen for n in fresh)
                              else ""),
            name="unsaved_results_toast").show_in_corner()

    def _announce_saved(self, saved: "Optional[meanwhile.Saved]") -> None:
        msg = f"Saved {self._project_path}"
        if saved is not None and saved.folded:
            msg += (f" · folded {Path(self._project_path).name}.cache "
                    f"into the project file")
        self._say_written(msg, self.schedules.says_after_save())

    def _say_written(self, message: str, schedule: str = "") -> None:
        """Say what was written, and first what is not in it. `schedule`: what
        that means for the runs with nobody there."""
        steps = self._unapplied_code()
        if schedule:
            message = f"{message} · {schedule}"
        if steps:
            message = (f"The new code for {self._node_names(steps)} isn't "
                       f"applied, so it isn't in the file · {message}")
        self.show_status(message, 8000 if steps or schedule else 4000)

    def _cache_still_writing(self) -> bool:
        """True while a background cache write from the last Save is going.
        Starting a run mid-write would dirty and refill the very entries the
        writer is walking; the honest answer is to wait, briefly."""
        if self._cache_save_signals is None:
            return False
        self.show_status(
            "Still saving cached results — starting a run waits for it",
            4000)
        return True

    def _wait_for_cache_save(self) -> bool:
        """Finish the outgoing save before Open, New, an example or Close.

        The modal progress window keeps Qt responsive without allowing edits
        or a second project switch during the wait. Cancel stays in the
        current project; the writer and its completion handlers stay alive.
        """
        if self._cache_save_signals is None:
            return True
        from PySide6.QtWidgets import QProgressDialog

        dialog = QProgressDialog(
            "Finishing the current project's save…", "Stay in project",
            0, 0, self)
        dialog.setWindowTitle("Saving project")
        dialog.setWindowModality(Qt.ApplicationModal)
        dialog.setMinimumDuration(0)
        dialog.show()
        try:
            while self._cache_save_signals is not None:
                QApplication.processEvents(QEventLoop.WaitForMoreEvents, 100)
                if dialog.wasCanceled():
                    return False
            return not self._save_failed
        finally:
            dialog.close()
            dialog.deleteLater()

    def _save_as(self) -> bool:
        self._take_in_edits()
        # Before the dialog and before _project_path moves: refusing after
        # the switch would leave the project aimed at a file never written.
        if self._cache_save_signals is not None:
            self.show_status(
                "Still writing the last save — try again in a moment", 4000)
            return False
        old_path = self._project_path
        if old_path:
            suggested = str(Path(old_path).with_suffix(".flograph"))
        else:
            suggested = self._suggested_name or "untitled.flograph"
        if folder := self.keeping.folder_for(old_path):
            suggested = str(Path(folder) / Path(suggested).name)
        path, _ = QFileDialog.getSaveFileName(
            self, self.keeping.title_for(old_path) or "Save project",
            self.keeping.name_for(suggested),
            "flograph projects (*.flograph)")
        if not path:
            return False
        if is_workflow_name(path):
            path = path[:-len(".flowf")] + ".flograph"
        elif not is_project_name(path):
            path += ".flograph"
        self._project_path = path
        self.keeping.now_at(path)
        # before it stands there: the folder it leaves is one to note
        self.graph.saved_in = places.folders_to_note(self.graph, path)
        place = self.graph.place
        self._stand_at(self.graph, path, before=place.base_now if place
                       else str(Path.cwd()))
        self.found_files.moved()
        self.schedules.saved_as(old_path)
        self.app_view.saved_as(old_path)
        self.resource_monitor.set_disk_watch_path(path)
        # flograph issue #110: the title bar's name only refreshed on a
        # clean-state change, so a save that started (or stayed) clean —
        # or one still writing in the background — kept "untitled" showing.
        self._update_title()
        # carry the cached results across from the old file rather than
        # re-pickling them (or dropping the ones not in memory)
        return self._save(carry_from=old_path or path)

    @staticmethod
    def _stand_at(graph: Graph, path: "str | None",
                  before: "str | None" = None) -> None:
        """A flow has another file. Where its names start from takes a look at
        the disk, and is mostly known at once."""
        graph.place = place = places.place_of(graph, path, before=before)
        if place is not None:
            in_time.ask(path, getattr, place, "base")

    # --------------------------------------------------------------- recent

    def _recent_files(self) -> list[str]:
        value = self.settings.value("recent_files", [])
        if isinstance(value, str):
            value = [value]
        return [p for p in (value or []) if p]

    def _push_recent(self, path: str) -> None:
        recent = self._recent_files()
        if path in recent:
            recent.remove(path)
        recent.insert(0, path)
        self.settings.setValue("recent_files", recent[:MAX_RECENT])
        self.recent_files.is_there(path)
        self._rebuild_recent_menu()

    def _rebuild_recent_menu(self) -> None:
        self._recent_menu.clear()
        for path in self._recent_files_existing():
            action = self._recent_menu.addAction("")
            action.setData(path)
            action.setToolTip(path)
            action.triggered.connect(
                lambda checked=False, p=path: self.open_path(p))
        self._note_recent_menu()

    def _note_recent_menu(self) -> None:
        """Grey what isn't there. The menu may be open meanwhile."""
        actions = self._recent_menu.actions()
        for action in actions:
            found = self.recent_files.found(action.data())
            why_not = found.why_not if found else ""
            action.setEnabled(not why_not)
            action.setText(Path(action.data()).name.replace("&", "&&")
                           + (f"  ({why_not})" if why_not else ""))
        self._recent_menu.setEnabled(any(a.isEnabled() for a in actions))

    # ------------------------------------------------------------- favourites

    def _favorite_workflows(self) -> list[str]:
        value = self.settings.value("favorite_workflows", [])
        if isinstance(value, str):
            value = [value]
        return [p for p in (value or []) if p]

    def _favorite_workflows_existing(self) -> list[str]:
        """Starred workflow paths, without those known to be gone — for the
        start screen and the title bar's project switcher. A path that no
        longer resolves is skipped, not pruned: an offline move shouldn't drop
        the star for good."""
        return self.recent_files.listed(self._favorite_workflows())

    def is_favorite_workflow(self, path: str) -> bool:
        return path in self._favorite_workflows()

    def toggle_favorite_workflow(self, path: str) -> bool:
        """Star/unstar a workflow file. Returns True when it is now starred."""
        favs = self._favorite_workflows()
        if path in favs:
            favs.remove(path)
            added = False
        else:
            favs.insert(0, path)
            added = True
        self.settings.setValue("favorite_workflows", favs)
        return added
