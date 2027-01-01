"""M6: save/open through the main window, copy/paste/duplicate, dirty title."""
import json
import time

import pytest
from PySide6.QtWidgets import QApplication, QMenu

from flograph.core import NodeRegistry
from flograph.core.serialization import graph_to_dict
from flograph.ui import mainwindow as mw
from flograph.ui.mainwindow import MainWindow


def _pick_menu_action(monkeypatch, text):
    """Context menus are built as `QMenu(...)` then driven with a blocking
    `.exec()` -- under the offscreen QPA platform that popup never gets a
    click and hangs forever. Patching QMenu.exec directly doesn't help:
    PySide dispatches the compiled method regardless of what's assigned on
    the class. Swapping in a real subclass (a genuine Python override) does
    take effect, so patch the `QMenu` name mainwindow.py resolves at call
    time to one that skips the popup and returns the named action."""
    class _Picker(QMenu):
        def exec(self, *args):
            return next((a for a in self.actions() if a.text() == text), None)
    monkeypatch.setattr(mw, "QMenu", _Picker)


def _edit_saved_param(path, node_id, name, value):
    """Change one param inside the test's own bundle, leaving its cache as
    it was — a file whose results no longer match its flow."""
    import zipfile
    from flograph.core import container
    with zipfile.ZipFile(path) as zin:
        members = [(info, zin.read(info.filename)) for info in zin.infolist()]
    with zipfile.ZipFile(path, "w") as zout:
        for info, data in members:
            if info.filename == container.PROJECT_MEMBER:
                project = json.loads(data)
                for node in project["graph"]["nodes"]:
                    if node["id"] == node_id:
                        node["params"][name] = value
                data = json.dumps(project).encode()
            zout.writestr(info, data)


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def window(qtbot, registry):
    win = MainWindow(registry)
    win.confirm_close = False  # no unsaved-changes modal at teardown close()
    qtbot.addWidget(win)
    return win


def build_small_project(win):
    reg = win.registry
    const = reg.instantiate("flograph.util.constant", pos=(0, 0))
    script = reg.instantiate("flograph.scripting.python_script", pos=(200, 0))
    win.graph.add_node(const)
    win.graph.add_node(script)
    win.graph.connect(const.id, "value", script.id, "in1")
    return const, script


class TestSaveOpen:
    def test_save_and_reopen_reproduces_graph(self, window, tmp_path):
        build_small_project(window)
        path = str(tmp_path / "proj.flograph")
        window._project_path = path
        assert window._save()
        assert window.undo_stack.isClean()
        # snapshotted after the save, not before it: saving is also when
        # the window writes down where each canvas tab was looking and
        # which sections were folded (0.1.15 #3, #4), so the graph a save
        # produces is the thing a reopen has to reproduce
        before = graph_to_dict(window.graph)

        window._replace_graph(__import__("flograph.core", fromlist=["Graph"]).Graph())
        assert not window.graph.nodes

        assert window.open_path(path, confirm=False)
        assert graph_to_dict(window.graph) == before
        assert all(n.dirty for n in window.graph.nodes.values())
        # scene mirrored the load
        assert set(window.scene.node_items) == set(window.graph.nodes)
        assert set(window.scene.connection_items) == set(window.graph.connections)

    def test_save_reopen_restores_run_nodes_from_cache(self, qtbot, window, tmp_path):
        const, script = build_small_project(window)
        with qtbot.waitSignal(window.engine.run_finished, timeout=20000):
            window.engine.run_targets([const.id, script.id])
        assert not const.dirty and not script.dirty

        path = str(tmp_path / "cached.flograph")
        window._project_path = path
        assert window._save()
        # the bundle is written in the background; wait for it to land
        qtbot.waitUntil(
            lambda: window._cache_save_signals is None, timeout=5000)
        from flograph.core import container
        assert container.is_bundle(path)

        from flograph.core import Graph
        window._replace_graph(Graph())
        assert window.open_path(path, confirm=False)

        # cache blobs are unpickled on a pool thread; wait for it to land
        qtbot.waitUntil(lambda: window._cache_load_signals is None, timeout=5000)

        reloaded_const = window.graph.nodes[const.id]
        reloaded_script = window.graph.nodes[script.id]
        assert not reloaded_const.dirty
        assert not reloaded_script.dirty
        assert window.engine.cache.get(const.id) is not None
        assert window.engine.cache.get(script.id) is not None

    def test_reopen_shows_a_restore_indicator_until_cards_warm(
            self, qtbot, window, tmp_path, monkeypatch):
        # a Show Table card fed by a Table node — opening warms the card's
        # cached frame behind the window, and that wait gets an indicator
        reg = window.registry
        table = reg.instantiate("flograph.io.table", pos=(0, 0))
        viewer = reg.instantiate("flograph.viz.show_table", pos=(240, 0))
        window.graph.add_node(table)
        window.graph.add_node(viewer)
        window.graph.set_param(table.id, "data", json.dumps(
            {"columns": ["region"], "rows": [["north"], ["south"], ["north"]]}))
        window.graph.connect(table.id, "table", viewer.id, "table")
        with qtbot.waitSignal(window.engine.run_finished, timeout=20000):
            window.engine.run_targets([table.id, viewer.id])
        assert not viewer.dirty

        path = str(tmp_path / "cards.flograph")
        window._project_path = path
        assert window._save()
        qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=5000)

        # slow the blob read so the indicator is observably up
        real = mw.cache_persistence.load_outputs
        monkeypatch.setattr(mw.cache_persistence, "load_outputs",
                            lambda *a, **k: (time.sleep(0.4), real(*a, **k))[1])

        from flograph.core import Graph
        window._replace_graph(Graph())
        assert window.open_path(path, confirm=False)

        assert window._restore_bar.isVisibleTo(window)
        assert window.status_message() == "Restoring cached results…"

        qtbot.waitUntil(lambda: not window._restore_bar.isVisibleTo(window),
                        timeout=10000)
        assert "restored from cache" in window.status_message()

    def test_reopen_says_what_the_cache_could_not_give_back(
            self, qtbot, window, tmp_path):
        # Issue 8: an out-of-date result used to be skipped in silence, so
        # a flow losing most of its cache looked like a cache bug.
        reg = window.registry
        const = reg.instantiate("flograph.util.constant", pos=(0, 0))
        window.graph.add_node(const)
        window.engine.cache.set(const.id, {"value": "cached"}, wall_time=0.01)
        path = str(tmp_path / "stale.flograph")
        window._project_path = path
        assert window._save()
        qtbot.waitUntil(lambda: window._cache_save_signals is None,
                        timeout=5000)

        # the flow changes but the file's results don't: open that
        _edit_saved_param(path, const.id, "value", "edited")

        from flograph.core import Graph
        window._replace_graph(Graph())
        assert window.open_path(path, confirm=False)

        message = window.status_message()
        assert "0 node(s) restored from cache" in message
        assert "1 out of date and will re-run" in message
        assert const.spec.label in message

    def test_save_reopen_after_param_edit_only_that_chain_dirty(
            self, qtbot, window, tmp_path):
        const, script = build_small_project(window)
        with qtbot.waitSignal(window.engine.run_finished, timeout=20000):
            window.engine.run_targets([const.id, script.id])

        path = str(tmp_path / "stale.flograph")
        window._project_path = path
        assert window._save()
        qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=5000)

        # edit the upstream node's param *after* saving the cache, then save
        # again — its fingerprint (and its downstream's) must now miss
        window.graph.set_param(const.id, "value", "edited")
        assert window._save()
        qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=5000)

        from flograph.core import Graph
        window._replace_graph(Graph())
        assert window.open_path(path, confirm=False)

        reloaded_const = window.graph.nodes[const.id]
        reloaded_script = window.graph.nodes[script.id]
        assert reloaded_const.dirty
        assert reloaded_script.dirty

    def test_open_bad_file_fails_gracefully(self, window, tmp_path, monkeypatch):
        from PySide6.QtWidgets import QMessageBox
        monkeypatch.setattr(QMessageBox, "critical",
                            staticmethod(lambda *a, **k: None))
        bad = tmp_path / "bad.flograph"
        bad.write_text("{broken")
        assert not window.open_path(str(bad), confirm=False)

    def test_open_file_with_unknown_node_type_loads_as_broken_card(
            self, window, tmp_path):
        const, script = build_small_project(window)
        good_node_ids = {const.id, script.id}

        data = graph_to_dict(window.graph)
        data["graph"]["nodes"].append({
            "id": "gone", "type": "flograph.missing.plugin_node", "pos": [400, 0],
            "params": {}, "code": None, "label": None,
        })
        path = tmp_path / "has_broken.flograph"
        path.write_text(json.dumps(data))

        assert window.open_path(str(path), confirm=False)
        # the rest of the file loaded untouched alongside the broken node
        assert good_node_ids <= set(window.graph.nodes)
        assert window.graph.nodes["gone"].spec.broken
        # scene built a card for it too, without raising
        assert window.scene.node_items["gone"].broken

    def test_open_file_with_a_renamed_port_drops_the_wire_and_says_so(
            self, window, tmp_path):
        # Issues 10: a builtin's port renamed since the file was saved made
        # the whole project unopenable.
        const, script = build_small_project(window)
        window.graph.connect(const.id, "value", script.id, "in1")
        data = graph_to_dict(window.graph)
        for conn in data["graph"]["connections"]:
            conn["src"][1] = "table"
        path = tmp_path / "renamed_port.flograph"
        path.write_text(json.dumps(data))

        assert window.open_path(str(path), confirm=False)
        assert {const.id, script.id} <= set(window.graph.nodes)
        assert window.graph.connections == {}
        message = window.status_message()
        assert "wire(s) no longer fit their nodes" in message
        assert "no output port 'table'" in message

    def test_recent_files_tracked(self, window, tmp_path):
        path = str(tmp_path / "r.flograph")
        window._project_path = path
        window._save()
        assert path in window._recent_files()

    def test_title_reflects_dirty_state(self, window, registry):
        from flograph.ui.commands import AddNodeCommand
        assert not window.isWindowModified()
        node = registry.instantiate("flograph.util.constant")
        window.undo_stack.push(AddNodeCommand(window.graph, node))
        assert window.isWindowModified()


def _saved(qtbot, window, path) -> None:
    window._project_path = str(path)
    assert window._save()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=5000)


#: What a flow holds that is not handed over from the file to the canvas, and
#: why. Everything else must be: see test_nothing_a_flow_holds_is_forgotten.
WORKED_OUT_AGAIN = {
    "links", "var_links", "report_links", "_edge_index",  # from the steps
    "frame_holds",                      # by the canvas, each time it saves
}
OF_THIS_WINDOW = {
    "events",
    "secrets_seen",                     # only ever grows: keeps keys out
    "dropped_connections", "recovered_canvases",    # told, then done with
    "proposed_new", "proposed_changed",     # go with the steps they are about
    "row_variables",                    # of one run, given to it from outside
}


class TestDrawings:
    """Drawings were left out when one flow took the place of another: a
    flow opened without its own and with the last one's, and the next save
    wrote that down."""

    def _draw(self, window, text, **more):
        from flograph.core import Shape
        shape = Shape(id=f"s-{text}", kind="text", text=text, **more)
        window.graph.add_shape(shape)
        return shape.id

    def _drawn(self, window) -> set:
        assert set(window.scene.shape_items) == set(window.graph.shapes)
        return {s.text for s in window.graph.shapes.values()}

    def test_they_come_back_with_the_flow(self, qtbot, window, tmp_path):
        build_small_project(window)
        self._draw(window, "Read me first")
        path = tmp_path / "a.flograph"
        for _ in range(2):
            _saved(qtbot, window, path)
            window._new_project()
            assert self._drawn(window) == set()
            assert window.open_path(str(path), confirm=False)
            assert self._drawn(window) == {"Read me first"}

    def test_a_new_flow_starts_without_the_last_ones(self, qtbot, window,
                                                     tmp_path):
        build_small_project(window)
        self._draw(window, "Budget of the team")
        _saved(qtbot, window, tmp_path / "a.flograph")
        window._new_project()
        assert self._drawn(window) == set()

        build_small_project(window)
        self._draw(window, "Another")
        _saved(qtbot, window, tmp_path / "b.flograph")
        assert window.open_path(str(tmp_path / "a.flograph"), confirm=False)
        assert self._drawn(window) == {"Budget of the team"}
        assert window.open_path(str(tmp_path / "b.flograph"), confirm=False)
        assert self._drawn(window) == {"Another"}

    def test_one_inside_a_box_does_not_leave_a_tab_behind(
            self, qtbot, window, tmp_path):
        """It stood on the canvas of a box that was gone, which the next
        flow then showed as a tab of its own named Recovered."""
        from flograph.core import Frame
        build_small_project(window)
        window.graph.add_frame(Frame(id="f1", title="Cleaning",
                                     rect=(-50, -50, 600, 400)))
        self._draw(window, "Inside", rect=(20.0, 200.0, 100.0, 60.0))
        window._frame_to_canvas("f1")
        assert window.graph.shapes["s-Inside"].canvas
        _saved(qtbot, window, tmp_path / "a.flograph")
        window._new_project()
        build_small_project(window)
        _saved(qtbot, window, tmp_path / "b.flograph")
        assert window.open_path(str(tmp_path / "b.flograph"), confirm=False)
        assert not window.graph.pages
        assert window.open_path(str(tmp_path / "a.flograph"), confirm=False)
        assert self._drawn(window) == {"Inside"}
        assert not window.graph.recovered_canvases


def test_nothing_a_flow_holds_is_forgotten(window):
    """Opening moves a flow across piece by piece, so a new kind of thing is
    lost until somebody adds it there. This finds out which are moved, and a
    new one fails here until it is moved or listed above."""
    from flograph.core import Frame, Graph, Page, Shape
    from flograph.places import Place
    loaded = Graph()
    steps = [loaded.add_node(window.registry.instantiate(
        "flograph.util.reroute", pos=(x, 0))) for x in (0, 200)]
    loaded.connect(steps[0].id, "value", steps[1].id, "value")
    loaded.add_frame(Frame(id="f", title="F", rect=(0, 0, 50, 50)))
    loaded.add_shape(Shape(id="s"))
    loaded.add_page(Page(id="p", title="P", group="G"))
    loaded.set_page_group_colors({"G": "#112233"})
    loaded.folded_page_groups = {"G"}
    loaded.canvases_folded = True
    loaded.canvas_views = {"": (0.5, 10.0, 20.0)}
    loaded.env_path, loaded.env, loaded.env_keys = "x.env", {"A": "1"}, ["A"]
    loaded.set_date_order("month" if window.graph.date_order != "month"
                          else "day")
    loaded.ai_privacy = {"level": "names"}
    loaded.open_page, loaded.opens_as_app = "p", True
    loaded.saved_in, loaded.place = ["S:/Sales"], Place("S:/Sales/a.flograph")
    loaded.starts_from = "S:/Start"
    loaded.made_with, loaded.unknown = "99.1", {"guide": {"steps": [1]}}

    empty, moved = vars(Graph()), set(vars(loaded))
    moved -= WORKED_OUT_AGAIN | OF_THIS_WINDOW
    assert not {name for name in moved
                if getattr(loaded, name) == empty[name]}, "give it a value"
    wanted = {name: getattr(loaded, name) for name in moved}
    window._replace_graph(loaded)
    assert {name: getattr(window.graph, name) for name in moved} == wanted

    window._replace_graph(Graph())
    empty = vars(Graph())
    left = {name for name in moved - {"date_order"}
            if getattr(window.graph, name) != empty[name]}
    assert not left


class TestCacheLoadInProgress:
    """Opening a project restores its cache on a background thread (see
    flograph.engine.cache_worker) so unpickling large blobs doesn't freeze
    the window. These guard the two hazards that introduces: a second
    open/new-project racing the in-flight one, and closing the window
    while a load is still pending."""

    def test_open_refused_while_cache_still_loading(self, window, tmp_path):
        from flograph.engine import CacheLoadSignals
        window._cache_load_signals = CacheLoadSignals()
        try:
            other = str(tmp_path / "other.flograph")
            assert window.open_path(other, confirm=False) is False
        finally:
            # nothing will ever emit `finished` on this stand-in signals
            # object — clear it so qtbot's teardown close() doesn't sit in
            # _wait_for_cache_load until its (generous) timeout
            window._cache_load_signals = None

    def test_new_project_refused_while_cache_still_loading(self, window):
        from flograph.engine import CacheLoadSignals
        build_small_project(window)
        node_ids_before = set(window.graph.nodes)
        window._cache_load_signals = CacheLoadSignals()
        try:
            window._new_project()
            assert set(window.graph.nodes) == node_ids_before
        finally:
            window._cache_load_signals = None

    def test_close_does_not_hang_on_a_finished_signal_queued_before_the_wait(
            self, window):
        """Regression: `finished` is a cross-thread signal, so Qt posts it
        to the event queue against whatever's connected *at emit time*.
        _wait_for_cache_load must not rely on connecting its own listener
        after that post (it would never see an emit that already happened).
        Reproduce the queued-before-connect ordering directly, with no real
        background thread, and confirm close() returns rather than
        blocking forever."""
        from PySide6.QtCore import Qt
        from flograph.engine import CacheLoadSignals

        signals = CacheLoadSignals()
        window._cache_load_signals = signals

        def on_finished():
            window._cache_load_signals = None

        signals.finished.connect(on_finished, Qt.QueuedConnection)
        signals.finished.emit()  # posted now; on_finished hasn't run yet
        assert window._cache_load_signals is signals

        window.close()  # would hang forever pre-fix; must return here
        assert window._cache_load_signals is None


class TestCopyPaste:
    def test_copy_paste_creates_fresh_ids(self, window):
        const, script = build_small_project(window)
        for item in window.scene.node_items.values():
            item.setSelected(True)
        window._copy_selection()
        payload = json.loads(QApplication.clipboard().text())
        assert len(payload["nodes"]) == 2
        assert len(payload["connections"]) == 1

        window._paste()
        assert len(window.graph.nodes) == 4
        assert len(window.graph.connections) == 2
        # pasted nodes are selected and offset
        selected = window.scene.selected_node_items()
        assert len(selected) == 2
        assert all(item.node.id not in (const.id, script.id)
                   for item in selected)
        pasted_positions = {item.node.pos for item in selected}
        assert (30.0, 30.0) in pasted_positions

    def test_paste_is_single_undo_step(self, window):
        build_small_project(window)
        for item in window.scene.node_items.values():
            item.setSelected(True)
        window._copy_selection()
        index = window.undo_stack.index()
        window._paste()
        assert window.undo_stack.index() == index + 1
        window.undo_stack.undo()
        assert len(window.graph.nodes) == 2

    def test_duplicate_without_clipboard(self, window):
        const, _ = build_small_project(window)
        window.scene.node_items[const.id].setSelected(True)
        window._duplicate()
        assert len(window.graph.nodes) == 3

    def test_paste_garbage_clipboard_noop(self, window):
        build_small_project(window)
        QApplication.clipboard().setText("just some text")
        window._paste()
        assert len(window.graph.nodes) == 2

    def test_copy_paste_frame_alone(self, window):
        from flograph.core import Frame
        from flograph.ui.commands import AddFrameCommand
        frame = Frame(id="f1", rect=(500.0, 500.0, 300.0, 200.0),
                      title="Notes", color="#ff0000")
        window.undo_stack.push(AddFrameCommand(window.graph, frame))
        window.scene.frame_items["f1"].setSelected(True)

        window._copy_selection()
        payload = json.loads(QApplication.clipboard().text())
        assert payload["frames"] == [{
            "id": "f1", "root": True,
            "title": "Notes", "rect": [500.0, 500.0, 300.0, 200.0],
            "color": "#ff0000", "collapsed": False,
            # carried so a copy of a folded frame arrives folded, standing in
            # for the copies of its contents rather than for the originals
            "expanded_size": None, "members": [], "member_frames": [],
        }]
        assert payload["nodes"] == []

        window._paste()
        assert len(window.graph.frames) == 2
        new_frame = next(f for f in window.graph.frames.values()
                         if f.id != "f1")
        assert new_frame.title == "Notes"
        assert new_frame.color == "#ff0000"
        assert new_frame.rect == (530.0, 530.0, 300.0, 200.0)
        assert new_frame.collapsed is False

    def test_copy_paste_keeps_a_frame_collapsed(self, window):
        """A folded frame pastes folded — duplicating the box means
        duplicating the box, not quietly unpacking it."""
        from flograph.core import Frame
        from flograph.ui.commands import AddFrameCommand
        frame = Frame(id="f1", rect=(500.0, 500.0, 300.0, 200.0),
                      title="Prep", collapsed=True)
        window.undo_stack.push(AddFrameCommand(window.graph, frame))
        window.scene.frame_items["f1"].setSelected(True)

        window._copy_selection()
        assert json.loads(
            QApplication.clipboard().text())["frames"][0]["collapsed"] is True

        window._paste()
        new_frame = next(f for f in window.graph.frames.values()
                         if f.id != "f1")
        assert new_frame.collapsed is True
        selected = window.scene.selected_frame_items()
        assert len(selected) == 1
        assert selected[0].frame.id == new_frame.id

    def test_copy_paste_frame_carries_contained_nodes(self, window):
        from flograph.core import Frame
        from flograph.ui.commands import AddFrameCommand
        const, script = build_small_project(window)
        center = window.scene.node_items[const.id].sceneBoundingRect().center()
        frame = Frame(id="f1", rect=(center.x() - 100, center.y() - 100,
                                     200.0, 200.0))
        window.undo_stack.push(AddFrameCommand(window.graph, frame))
        # only the frame is selected -- the const node it contains rides
        # along, same as a frame drag
        window.scene.frame_items["f1"].setSelected(True)

        window._copy_selection()
        payload = json.loads(QApplication.clipboard().text())
        assert len(payload["frames"]) == 1
        assert [n["id"] for n in payload["nodes"]] == [const.id]

        window._paste()
        assert len(window.graph.frames) == 2
        assert len(window.graph.nodes) == 3

    def test_frame_context_menu_copy(self, window, monkeypatch):
        from PySide6.QtCore import QPoint
        from flograph.core import Frame
        from flograph.ui.commands import AddFrameCommand
        frame = Frame(id="f1", rect=(0.0, 0.0, 300.0, 200.0), title="Notes")
        window.undo_stack.push(AddFrameCommand(window.graph, frame))
        _pick_menu_action(monkeypatch, "Copy")

        window._show_frame_menu("f1", QPoint(0, 0))

        payload = json.loads(QApplication.clipboard().text())
        assert len(payload["frames"]) == 1
        assert payload["frames"][0]["title"] == "Notes"

    def test_node_context_menu_copy(self, window, monkeypatch):
        from PySide6.QtCore import QPoint
        const, _script = build_small_project(window)
        _pick_menu_action(monkeypatch, "Copy")

        window._show_node_menu(const.id, QPoint(0, 0))

        payload = json.loads(QApplication.clipboard().text())
        assert [n["id"] for n in payload["nodes"]] == [const.id]

    def test_canvas_menu_offers_no_paste_without_clipboard(self, window):
        """Right-clicking the canvas opens the palette now, so Paste is a row
        in it rather than an entry on a menu — offered on the same terms."""
        from PySide6.QtCore import QPoint, QPointF
        QApplication.clipboard().setText("")

        window._show_add_node_menu(QPointF(0, 0), QPoint(0, 0))

        assert "paste" not in [key for _label, key
                               in window._palette_popup._extras]
        window._palette_popup.hide()

    def test_canvas_menu_pastes_where_it_was_opened(self, window):
        from PySide6.QtCore import QPoint, QPointF
        const, _script = build_small_project(window)
        window.scene.node_items[const.id].setSelected(True)
        window._copy_selection()

        window._show_add_node_menu(QPointF(400, 300), QPoint(0, 0))
        assert "paste" in [key for _label, key
                           in window._palette_popup._extras]
        window._palette_popup.hide()
        window._palette_extra_chosen("paste")

        assert len(window.graph.nodes) == 3
        pasted = next(n for n in window.graph.nodes.values()
                      if n.id not in (const.id, _script.id))
        assert pasted.pos == (400.0, 300.0)

    def test_ctrl_v_pastes_at_the_mouse(self, window, monkeypatch):
        """The copy's top-left corner lands under the cursor, keeping the
        group's own layout."""
        from PySide6.QtCore import QPointF
        const, script = build_small_project(window)
        for item in window.scene.node_items.values():
            item.setSelected(True)
        window._copy_selection()
        corner = (min(const.pos[0], script.pos[0]),
                  min(const.pos[1], script.pos[1]))
        monkeypatch.setattr(window, "_cursor_scene_pos",
                            lambda: QPointF(1000, 800))

        window.action_paste.trigger()

        pasted = [n for n in window.graph.nodes.values()
                  if n.id not in (const.id, script.id)]
        assert sorted(n.pos for n in pasted) == sorted(
            (p[0] - corner[0] + 1000, p[1] - corner[1] + 800)
            for p in (const.pos, script.pos))

    @pytest.mark.parametrize("cursor", [None, (1000.0, 800.0)])
    def test_repeated_pastes_fan_out(self, window, monkeypatch, cursor):
        """Ctrl+V three times without moving: each copy steps down and right
        of the one before rather than stacking on it."""
        from PySide6.QtCore import QPointF
        const, script = build_small_project(window)
        window.scene.node_items[const.id].setSelected(True)
        window._copy_selection()
        monkeypatch.setattr(window, "_cursor_scene_pos",
                            lambda: cursor and QPointF(*cursor))
        before = set(window.graph.nodes)
        positions = []
        for _ in range(3):
            window.action_paste.trigger()
            (new,) = set(window.graph.nodes) - before
            before.add(new)
            positions.append(window.graph.nodes[new].pos)
        x0, y0 = cursor or (const.pos[0] + 30, const.pos[1] + 30)
        assert positions == [(x0, y0), (x0 + 30, y0 + 30),
                             (x0 + 60, y0 + 60)]

    def test_moving_the_mouse_starts_a_fresh_run(self, window, monkeypatch):
        from PySide6.QtCore import QPointF
        const, script = build_small_project(window)
        window.scene.node_items[const.id].setSelected(True)
        window._copy_selection()
        spot = [QPointF(1000, 800)]
        monkeypatch.setattr(window, "_cursor_scene_pos", lambda: spot[0])
        window.action_paste.trigger()
        spot[0] = QPointF(200, 100)
        before = set(window.graph.nodes)
        window.action_paste.trigger()
        (new,) = set(window.graph.nodes) - before
        assert window.graph.nodes[new].pos == (200.0, 100.0)

    def test_ctrl_v_off_the_canvas_nudges(self, window, monkeypatch):
        const, script = build_small_project(window)
        window.scene.node_items[const.id].setSelected(True)
        window._copy_selection()
        monkeypatch.setattr(window, "_cursor_scene_pos", lambda: None)

        window.action_paste.trigger()

        pasted = next(n for n in window.graph.nodes.values()
                      if n.id not in (const.id, script.id))
        assert pasted.pos == (const.pos[0] + 30, const.pos[1] + 30)
