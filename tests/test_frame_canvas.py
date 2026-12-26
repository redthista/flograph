"""G13: a frame turned into a model canvas, and back.

The frame stays one frame in the graph. What changes is where its contents
live — a canvas of their own — and how it draws: a node-like box with
declared ports. The wires are the same wires throughout.

Settings kept off the real store — see test_ab_dashboard_nav.py."""
import json

import pytest
from PySide6.QtCore import QPoint, QPointF, QRectF, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from flograph.core import Frame, FramePort, Page, Shape, user_frames
from flograph.core.page_nav import CANVAS_KIND
from flograph.core.serialization import graph_from_dict, graph_to_dict
from flograph.engine.headless import frame_members
from flograph.ui import mainwindow as mw
from flograph.ui.commands import (AddPageCommand, RemoveSelectionCommand,
                                  SetFrameCanvasCommand, SetParamCommand)
from flograph.ui.mainwindow import MainWindow

TABLE = "flograph.io.table"
FILTER = "flograph.transform.filter_rows"
JOIN = "flograph.transform.join"


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path, monkeypatch):
    ini_path = str(tmp_path / "test_settings.ini")
    monkeypatch.setattr(
        mw, "QSettings",
        lambda *a, **k: QSettings(ini_path, QSettings.IniFormat))


@pytest.fixture
def window(qtbot, registry):
    win = MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    return win


@pytest.fixture
def flow(window, registry):
    """A frame holding two nodes, fed from outside on the left and feeding
    a node outside on the right — two wires crossing its edge."""
    graph = window.graph
    source = registry.instantiate(TABLE, pos=(-500, 150))
    inside_a = registry.instantiate(FILTER, pos=(150, 120))
    inside_b = registry.instantiate(FILTER, pos=(350, 250))
    after = registry.instantiate(JOIN, pos=(1200, 150))
    for node in (source, inside_a, inside_b, after):
        graph.add_node(node)
    graph.add_frame(Frame(id="f1", title="Cleaning", rect=(0, 0, 600, 400)))
    graph.connect(source.id, "table", inside_a.id, "table")
    graph.connect(inside_a.id, "filtered", inside_b.id, "table")
    graph.connect(inside_b.id, "filtered", after.id, "left")
    return source, inside_a, inside_b, after


def _canvas_of(window) -> str:
    return window.graph.frames["f1"].own_canvas


def _on(graph, canvas) -> set:
    return {n.id for n in graph.nodes.values() if n.canvas == canvas}


def _seen(window) -> set:
    return {node_id for node_id, item in window.scene.node_items.items()
            if item.isVisible()}


def _select(window, *frame_ids) -> None:
    window.scene.clearSelection()
    for frame_id in frame_ids:
        window.scene.frame_items[frame_id].setSelected(True)


def _wires(graph) -> list:
    """Every wire by what it joins, so that two copies can be compared."""
    return sorted((graph.nodes[c.src_node].label, c.src_port,
                   graph.nodes[c.dst_node].label, c.dst_port)
                  for c in graph.connections.values())


def _state(graph) -> dict:
    """The flow as a file has it, in an order undo does not promise."""
    data = graph_to_dict(graph)["graph"]
    for kind in ("nodes", "connections", "frames", "shapes"):
        data[kind] = sorted(data[kind], key=lambda entry: entry["id"])
    return data


@pytest.fixture
def nested(window, registry, flow):
    """A box in a box: `f1` holds two steps, a drawing, a frame round one of
    the steps, and the box `deep` with one step of its own."""
    graph = window.graph
    source, inside_a, inside_b, after = flow
    deeper = graph.add_node(registry.instantiate(FILTER, pos=(170, 520)))
    for node, name in ((inside_a, "First"), (inside_b, "Second"),
                       (deeper, "Third")):
        graph.set_label(node.id, name)
    graph.connect(inside_a.id, "rejected", deeper.id, "table")
    graph.add_shape(Shape(id="note", text="read me", rect=(40, 40, 100, 60)))
    graph.add_frame(Frame(id="round", title="Round",
                          rect=(300, 200, 280, 180)))
    graph.add_frame(Frame(id="deep", title="Deeper", rect=(100, 480, 300, 200)))
    graph.update_frame("f1", rect=(0, 0, 600, 800))
    window._frame_to_canvas("deep")
    window._frame_to_canvas("f1")
    assert graph.frames["deep"].canvas == _canvas_of(window)
    return {"inner": {inside_a.id, inside_b.id}, "deeper": {deeper.id}}


class TestTurningAFrameIntoACanvas:
    def test_its_contents_move_to_a_canvas_of_their_own(self, window, flow):
        source, inside_a, inside_b, after = flow
        window._frame_to_canvas("f1")
        canvas_id = _canvas_of(window)
        assert canvas_id in window.graph.pages
        assert window.graph.pages[canvas_id].kind == CANVAS_KIND
        assert window.graph.pages[canvas_id].title == "Cleaning"
        moved = {n.id for n in window.graph.nodes.values()
                 if n.canvas == canvas_id}
        assert moved == {inside_a.id, inside_b.id}
        assert window.graph.nodes[source.id].canvas == ""
        assert window.graph.nodes[after.id].canvas == ""

    def test_the_wires_are_the_same_wires(self, window, flow):
        before = {(c.src_node, c.src_port, c.dst_node, c.dst_port)
                  for c in window.graph.connections.values()}
        window._frame_to_canvas("f1")
        after = {(c.src_node, c.src_port, c.dst_node, c.dst_port)
                 for c in window.graph.connections.values()}
        assert after == before

    def test_a_port_is_declared_for_every_crossing_wire(self, window, flow):
        source, inside_a, inside_b, _after = flow
        window._frame_to_canvas("f1")
        ports = window.graph.frames["f1"].ports
        assert {(p.node_id, p.port, p.side) for p in ports} == {
            (inside_a.id, "table", "input"),
            (inside_b.id, "filtered", "output")}
        assert all(p.name for p in ports)

    def test_the_box_draws_as_a_node_and_stops_folding(self, window, flow):
        window._frame_to_canvas("f1")
        item = window.scene.frame_items["f1"]
        assert item.is_canvas
        assert not item.collapsed
        width, height = item.display_size()
        assert (width, height) != (600, 400)     # a box, not a region
        item.toggle_collapsed()                  # nothing to fold
        assert not window.graph.frames["f1"].collapsed

    def test_the_box_is_taken_hold_of_anywhere(self, window, flow):
        """As a node is. It went on having the title bar and the edges of a
        frame, unseen: a click below the first 24 pixels missed it, and a
        drag from its edge made it 120 wide."""
        window._frame_to_canvas("f1")
        item = window.scene.frame_items["f1"]
        width, height = item.display_size()
        assert item.chrome_at(QPointF(width / 2, height - 4))
        assert all(item._edge_at(QPointF(x, y)) is None
                   for x in (0, width / 2, width)
                   for y in (height / 2, height))
        assert item._run_button_rect().isEmpty()
        # and what is drawn over and under it is within its bounds
        assert item.boundingRect().top() < -10
        assert item.boundingRect().bottom() > height + 5

    def test_a_crossing_wire_is_pinned_to_the_box(self, window, flow):
        _source, inside_a, inside_b, _after = flow
        window._frame_to_canvas("f1")
        pins = list(window.scene._frame_pins.values())
        assert {pin.node_id for pin in pins} == {inside_a.id, inside_b.id}
        names = {pin.label_text() for pin in pins}
        assert names == {p.name for p in window.graph.frames["f1"].ports}
        for pin in pins:
            assert pin.frame_item.frame.id == "f1"

    def test_its_ports_show_on_the_canvas_they_lead_into(self, window, flow):
        """Inside the box's canvas, a wire that leaves it would otherwise
        stop at a port with nothing beyond and nothing naming it."""
        window._frame_to_canvas("f1")
        canvas_id = _canvas_of(window)
        assert not window.scene._edge_markers      # nothing to say out here
        window.page_bar.select_page(canvas_id)
        declared = {p.name: p for p in window.graph.frames["f1"].ports}
        markers = {key[1]: marker
                   for key, marker in window.scene._edge_markers.items()}
        assert set(markers) == set(declared)
        for name, marker in markers.items():
            assert marker.side == declared[name].side
            assert marker.isVisible()
        window.page_bar.select_page(None)
        assert not window.scene._edge_markers

    def test_double_clicking_the_box_asks_for_its_canvas(self, window, flow,
                                                         qtbot):
        window._frame_to_canvas("f1")
        item = window.scene.frame_items["f1"]
        with qtbot.waitSignal(item.canvas_requested) as caught:
            item.canvas_requested.emit("f1")
        assert caught.args == ["f1"]
        window._open_frame_canvas("f1")
        assert window.page_bar.current_page_id() == _canvas_of(window)

    def test_undo_does_not_bring_a_drawing_over_from_another_tab(
            self, window, nested):
        """Undoing a change to one behind the box drew it on this canvas."""
        window._open_frame_canvas("f1")
        note = window.scene.shape_items["note"]
        window.scene.push_shape_rect("note", QPointF(300, 300), (100, 60))
        assert note.isVisible()
        window.page_bar.select_page(None)
        assert window.scene.canvas_id == "" and not note.isVisible()
        window.undo_stack.undo()
        assert not note.isVisible()
        window.undo_stack.redo()
        assert not note.isVisible()

    def test_closing_its_tab_only_puts_the_view_away(self, window, flow):
        """The canvas belongs to the box, not to the tab: closing the tab
        leaves everything where it is, and opening the box brings it back
        on the same canvas id."""
        _source, inside_a, _inside_b, _after = flow
        window._frame_to_canvas("f1")
        canvas_id = _canvas_of(window)
        bar = window.page_bar
        texts = [a.text() for a in bar._context_menu(
            bar._index_of_page(canvas_id), canvas_id).actions()]
        assert "Close Tab" in texts and "Delete" not in texts
        window._delete_page(canvas_id)
        assert canvas_id not in window.graph.pages
        assert window.graph.frames["f1"].own_canvas == canvas_id
        assert window.graph.nodes[inside_a.id].canvas == canvas_id
        window._open_frame_canvas("f1")
        assert canvas_id in window.graph.pages
        assert window.page_bar.current_page_id() == canvas_id

    def test_a_declared_port_with_no_wire_still_gets_a_pin(self, window, flow):
        """Declaring an interface is how you wire *into* a box before its
        inside is connected, so the pin has to exist before the wire."""
        _source, inside_a, _inside_b, _after = flow
        window._frame_to_canvas("f1")
        frame = window.graph.frames["f1"]
        window.undo_stack.push(SetFrameCanvasCommand(
            window.graph, "f1", frame.own_canvas,
            ports=frame.ports + (FramePort(name="rejects",
                                           node_id=inside_a.id,
                                           port="rejected", side="output"),),
            box_size=(frame.rect[2], frame.rect[3])))
        pins = {pin.label_text(): pin
                for pin in window.scene._frame_pins.values()}
        assert "rejects" in pins
        assert pins["rejects"].node_id == inside_a.id
        assert pins["rejects"].conn_id == ""      # standing on its own
        assert pins["rejects"].side == "src"

    def test_a_folded_frame_is_opened_first(self, window, registry, flow):
        """flograph issue #151: folded, it went on hiding what it holds, also
        on the canvas that had just been made for it."""
        source, inside_a, inside_b, _after = flow
        graph, scene = window.graph, window.scene
        graph.add_shape(Shape(id="note", rect=(40, 40, 100, 60)))
        scene.frame_items["f1"].toggle_collapsed()
        # parked over a step that is not one of its own
        graph.move_node(source.id, (200, 150))
        steps = window.undo_stack.index()
        window._frame_to_canvas("f1")
        frame = graph.frames["f1"]
        assert not frame.collapsed and frame.expanded_size == (600, 400)
        assert _on(graph, frame.own_canvas) == {inside_a.id, inside_b.id}
        assert graph.shapes["note"].canvas == frame.own_canvas
        window._open_frame_canvas("f1")
        assert _seen(window) == {inside_a.id, inside_b.id}

        window.page_bar.select_page(None)
        while window.undo_stack.index() > steps:
            window.undo_stack.undo()
        assert frame.collapsed and not frame.own_canvas
        assert set(frame.members) == {inside_a.id, inside_b.id}
        assert _seen(window) == {source.id, _after.id}

    def test_one_saved_folded_shows_its_steps_again(self, window, registry,
                                                    flow):
        """A project saved while that was so."""
        _source, inside_a, inside_b, _after = flow
        window._frame_to_canvas("f1")
        data = graph_to_dict(window.graph)
        data["graph"]["frames"][0].update(
            collapsed=True, members=[inside_a.id, inside_b.id])
        window._replace_graph(graph_from_dict(data, registry))
        window._open_frame_canvas("f1")
        assert _seen(window) == {inside_a.id, inside_b.id}

    def test_a_folded_frame_that_lost_a_step(self, window, flow):
        """Deleted by something other than the canvas, as Flo does it: the
        folded frame still has it written down."""
        _source, inside_a, inside_b, _after = flow
        graph, stack = window.graph, window.undo_stack
        window.scene.frame_items["f1"].toggle_collapsed()
        stack.push(RemoveSelectionCommand(graph, [inside_a.id]))
        before = _state(graph)
        window._frame_to_canvas("f1")
        assert _on(graph, _canvas_of(window)) == {inside_b.id}
        stack.undo()
        assert _state(graph) == before
        stack.undo()                        # the step is back in the frame
        assert not window.scene.node_items[inside_a.id].isVisible()
        window._frame_to_canvas("f1")
        assert _on(graph, _canvas_of(window)) == {inside_a.id, inside_b.id}

    def test_one_that_fails_halfway_can_be_undone(self, window, flow,
                                                  monkeypatch):
        """And so can what is done after it."""
        def fails(*args, **kwargs):
            raise RuntimeError("made to fail")

        monkeypatch.setattr(mw, "SetFrameCanvasCommand", fails)
        before = _state(window.graph)
        with pytest.raises(RuntimeError, match="made to fail"):
            window._frame_to_canvas("f1")
        assert window.undo_stack.canUndo()
        window.undo_stack.undo()
        assert _state(window.graph) == before


class TestTurningItBack:
    def test_everything_comes_home_from_the_box_s_corner(self, window, flow):
        """The block lands where the box was standing — down and to the
        right of its corner — rather than back at old coordinates, and the
        region grows to hold it."""
        _source, inside_a, inside_b, _after = flow
        window._frame_to_canvas("f1")
        canvas_id = _canvas_of(window)
        # the box is dragged somewhere else before being turned back
        window.graph.update_frame("f1", rect=(900.0, 500.0, 60.0, 60.0))
        window._canvas_to_frame("f1")

        frame = window.graph.frames["f1"]
        assert frame.own_canvas == "" and frame.ports == ()
        assert canvas_id not in window.graph.pages
        assert (frame.rect[0], frame.rect[1]) == (900.0, 500.0)
        region = QRectF(*frame.rect)
        for node_id in (inside_a.id, inside_b.id):
            node = window.graph.nodes[node_id]
            assert node.canvas == ""
            assert node.pos[0] > 900.0 and node.pos[1] > 500.0
            assert region.contains(QPointF(*node.pos))

    def test_one_undo_reverses_the_whole_conversion(self, window, flow):
        _source, inside_a, _inside_b, _after = flow
        window._frame_to_canvas("f1")
        window.undo_stack.undo()
        frame = window.graph.frames["f1"]
        assert frame.own_canvas == ""
        assert frame.rect == (0.0, 0.0, 600.0, 400.0)
        assert window.graph.nodes[inside_a.id].canvas == ""
        assert not window.graph.pages


class TestSwitchedOffOrHeld:
    """What a box holds back is what is on its canvas, and it is still that
    after a save, for `flograph run` to go by."""

    def _flag(self, window, frame_id="f1"):
        window.graph.set_frame_run_flag(frame_id, "active", False)

    def _held(self, window, frame_id="f1"):
        return set(window.scene.flagged_frame_members()[frame_id])

    def _without_a_canvas(self, window, registry):
        """The answer for the same file from a flograph that did not write
        down what its frames hold."""
        data = graph_to_dict(window.graph)
        for entry in data["graph"]["frames"]:
            entry.pop("holds", None)
        known, unknown = frame_members(graph_from_dict(data, registry))
        return {k: set(v) for k, v in known.items()}, [f.id for f in unknown]

    def test_a_box_keeps_hold_of_what_the_frame_had(self, window, registry,
                                                    flow):
        _source, inside_a, inside_b, _after = flow
        inside = {inside_a.id, inside_b.id}
        self._flag(window)
        assert self._held(window) == inside
        window._frame_to_canvas("f1")
        assert self._held(window) == inside
        assert window.scene.node_items[inside_a.id].held_by_frame() is False
        window._capture_view_state()
        saved = graph_from_dict(graph_to_dict(window.graph), registry)
        assert set(saved.frame_holds["f1"]) == inside
        assert self._without_a_canvas(window, registry) == ({"f1": inside}, [])
        window._canvas_to_frame("f1")
        assert self._held(window) == inside
        window.undo_stack.undo()
        assert self._held(window) == inside

    def test_run_frame_runs_what_is_on_its_canvas(self, window, flow):
        source, inside_a, inside_b, _after = flow
        inside = {inside_a.id, inside_b.id}
        window._frame_to_canvas("f1")
        window.graph.move_node(source.id, tuple(
            window.graph.frames["f1"].rect[:2]))
        assert set(window._frame_node_ids_by_id("f1")) == inside
        assert set(window._frame_node_ids("Cleaning")) == inside

    def test_what_the_box_is_parked_over_is_not_in_it(self, window, registry,
                                                      flow):
        source, inside_a, inside_b, _after = flow
        self._flag(window)
        window._frame_to_canvas("f1")
        window.graph.move_node(source.id, tuple(
            window.graph.frames["f1"].rect[:2]))
        assert self._held(window) == {inside_a.id, inside_b.id}

    def test_dragging_the_box_leaves_its_canvas_alone(self, window, flow):
        source, _inside_a, _inside_b, _after = flow
        graph, scene = window.graph, window.scene
        window._frame_to_canvas("f1")
        box = scene.frame_items["f1"]
        start = box.pos()
        graph.move_node(source.id, (start.x() + 20, start.y() + 20))
        before = {n: node.pos for n, node in graph.nodes.items()}
        assert box.carried_items() == ([], [])
        box.setSelected(True)
        starts = scene.begin_group_drag()
        box.setPos(start + QPointF(200.0, 100.0))
        assert box.pos() != start
        scene.commit_group_move(starts)
        assert tuple(graph.frames["f1"].rect[:2]) == (box.pos().x(),
                                                      box.pos().y())
        assert {n: node.pos for n, node in graph.nodes.items()} == before

    @pytest.mark.parametrize("fold", [False, True])
    def test_a_frame_around_the_box_reaches_into_it(self, window, registry,
                                                    flow, fold):
        source, inside_a, inside_b, after = flow
        graph = window.graph
        deeper = graph.add_node(registry.instantiate(FILTER, pos=(170, 420)))
        graph.add_frame(Frame(id="deep", title="Deeper",
                              rect=(100, 380, 300, 200)))
        graph.update_frame("f1", rect=(0, 0, 600, 700))
        window._frame_to_canvas("deep")     # a box inside the box
        window._frame_to_canvas("f1")
        graph.add_frame(Frame(id="outer", title="Outer",
                              rect=(-700, -100, 1200, 900)))
        self._flag(window, "outer")
        if fold:
            window.scene.frame_items["outer"].toggle_collapsed()
        reach = {source.id, inside_a.id, inside_b.id, deeper.id}
        assert self._held(window, "outer") == reach
        assert after.id not in reach
        known, unknown = self._without_a_canvas(window, registry)
        # an open frame can only be answered for by the canvas
        assert (known, unknown) == (({"outer": reach}, []) if fold
                                    else ({}, ["outer"]))
        if fold:    # and what a drag of it takes is on this canvas only
            carried, _frames = window.scene.frame_items["outer"].carried_items()
            assert [item.node.id for item, _off in carried] == [source.id]


class TestSaving:
    def test_a_box_and_its_ports_round_trip(self, window, registry, flow):
        window._frame_to_canvas("f1")
        data = graph_to_dict(window.graph)
        back = graph_from_dict(data, registry)
        frame = back.frames["f1"]
        assert frame.own_canvas == _canvas_of(window)
        assert [(p.name, p.node_id, p.port, p.side) for p in frame.ports] == \
            [(p.name, p.node_id, p.port, p.side)
             for p in window.graph.frames["f1"].ports]
        assert all(isinstance(p, FramePort) for p in frame.ports)

    def test_an_ordinary_frame_says_nothing_about_canvases(self, window,
                                                            registry, flow):
        data = graph_to_dict(window.graph)
        entry = data["graph"]["frames"][0]
        assert "own_canvas" not in entry and "ports" not in entry


class TestCopying:
    """A box is copied with what it stands for, on a canvas of its own."""

    def _copy_of(self, window, title="Cleaning", known=("f1",)):
        return next(f for f in window.graph.frames.values()
                    if f.title == title and f.id not in known)

    @pytest.mark.parametrize("how", ["paste", "duplicate"])
    def test_the_copy_holds_what_the_box_holds(self, window, flow, how):
        _source, inside_a, inside_b, _after = flow
        graph = window.graph
        window._frame_to_canvas("f1")
        window._delete_page(_canvas_of(window))     # with its tab closed
        before, steps = _state(graph), window.undo_stack.index()
        _select(window, "f1")
        if how == "paste":
            window._copy_selection()
            window._paste()
        else:
            window._duplicate()

        copy, box = self._copy_of(window), graph.frames["f1"]
        assert copy.own_canvas and copy.own_canvas != box.own_canvas
        assert copy.canvas == "" and copy.rect[2:] == box.rect[2:]
        assert copy.expanded_size == box.expanded_size
        assert _on(graph, box.own_canvas) == {inside_a.id, inside_b.id}
        copies = _on(graph, copy.own_canvas)
        assert len(copies) == 2 and not copies & {inside_a.id, inside_b.id}
        # they stand where the originals do: only the box has moved
        assert sorted(graph.nodes[n].pos for n in copies) == sorted(
            (inside_a.pos, inside_b.pos))
        assert [(p.name, p.port, p.side) for p in copy.ports] == \
            [(p.name, p.port, p.side) for p in box.ports]
        assert {p.node_id for p in copy.ports} == copies
        assert sum(c.src_node in copies and c.dst_node in copies
                   for c in graph.connections.values()) == 1
        # nothing of it lies about on the canvas shown, or is selected there
        assert not _seen(window) & copies
        assert [i.frame.id for i in window.scene.selected_frame_items()] \
            == [copy.id]
        assert not window.scene.selected_node_items()
        assert copy.own_canvas not in graph.pages   # a double-click adds it
        window._open_frame_canvas(copy.id)
        assert _seen(window) == copies

        while window.undo_stack.index() > steps + 1:
            window.undo_stack.undo()
        window.undo_stack.undo()                    # the copy was one step
        assert _state(graph) == before
        window.undo_stack.redo()
        assert _on(graph, copy.own_canvas) == copies

    def test_a_box_in_a_box_comes_along(self, window, nested):
        graph = window.graph
        _select(window, "f1")
        window._duplicate()
        copy = self._copy_of(window)
        deep = self._copy_of(window, "Deeper", known=("deep",))
        assert deep.canvas == copy.own_canvas
        assert deep.own_canvas not in ("", graph.frames["deep"].own_canvas)
        assert deep.rect == graph.frames["deep"].rect
        assert len(_on(graph, copy.own_canvas)) == 2
        third, = _on(graph, deep.own_canvas)
        assert graph.nodes[third].label == "Third"
        assert deep.ports[0].node_id == third
        round_, = (f for f in graph.frames.values()
                   if f.title == "Round" and f.id != "round")
        assert round_.canvas == copy.own_canvas
        note, = (s for s in graph.shapes.values() if s.id != "note")
        assert (note.canvas, note.text) == (copy.own_canvas, "read me")
        # First to Second and First to Third, in the box and in its copy
        assert [w for w in _wires(graph) if w[0] == "First"] == [
            ("First", "filtered", "Second", "table")] * 2 + [
            ("First", "rejected", "Third", "table")] * 2

    @pytest.mark.parametrize("fold", [False, True])
    def test_a_frame_round_a_box_takes_it_along(self, window, flow, fold):
        graph = window.graph
        window._frame_to_canvas("f1")
        graph.add_frame(Frame(id="outer", title="Outer",
                              rect=(-60, -60, 300, 300)))
        if fold:
            window.scene.frame_items["outer"].toggle_collapsed()
        _select(window, "outer")
        window._duplicate()
        copy = self._copy_of(window)
        assert copy.own_canvas != _canvas_of(window)
        assert len(_on(graph, copy.own_canvas)) == 2
        assert (copy.id in self._copy_of(
            window, "Outer", known=("outer",)).member_frames) == fold

    def test_a_step_the_box_is_parked_over_stays_out(self, window, registry,
                                                     flow):
        graph, scene = window.graph, window.scene
        window._frame_to_canvas("f1")
        parked = graph.add_node(registry.instantiate(FILTER, pos=(0, 0)))
        graph.set_compact_view(parked.id, True)
        box = scene.frame_items["f1"]
        assert box.scene_rect().contains(
            scene.node_items[parked.id].sceneBoundingRect().center())
        assert box.carried_items() == ([], [])
        assert scene.canvas_outline()[2]["f1"] == ([], [])
        _select(window, "f1")
        window._duplicate()
        assert len(_on(graph, "")) == 3             # the three there were

    def test_cut_and_paste_moves_it_whole(self, window, nested, monkeypatch):
        graph = window.graph
        monkeypatch.setattr(QMessageBox, "exec", lambda box: QMessageBox.Yes)
        labels = sorted(n.label for n in graph.nodes.values())
        before, wires = _state(graph), _wires(graph)
        steps = window.undo_stack.index()
        _select(window, "f1")
        window._cut_selection()
        assert len(graph.nodes) == 2 and not graph.frames and not graph.pages
        window._paste()
        assert sorted(n.label for n in graph.nodes.values()) == labels
        assert sorted(f.title for f in graph.frames.values()) == [
            "Cleaning", "Deeper", "Round"]
        # the wires from outside are left behind, as for a step cut and pasted
        assert _wires(graph) == [w for w in wires if w[0] in ("First",)]
        assert window.undo_stack.index() == steps + 2
        window.undo_stack.undo()
        window.undo_stack.undo()
        assert _state(graph) == before

    def test_onto_another_canvas(self, window, flow):
        """Copied on the model canvas, pasted on a tab: the box lands there
        and its steps still go to the canvas behind it."""
        graph = window.graph
        window._frame_to_canvas("f1")
        # dragged off, so that its steps stand further up and left than it
        graph.update_frame("f1", rect=(900.0, 700.0, 60.0, 60.0))
        _select(window, "f1")
        window._copy_selection()
        window._add_page(CANVAS_KIND)
        page_id = window.page_bar.current_page_id()
        window._paste(QPointF(3000, 2000))
        copy = self._copy_of(window)
        assert copy.canvas == page_id and copy.rect[:2] == (3000, 2000)
        assert _on(graph, page_id) == set()
        assert len(_on(graph, copy.own_canvas)) == 2

    def test_duplicating_a_canvas_tab_copies_its_boxes(self, window, nested):
        graph = window.graph
        window._duplicate_page(_canvas_of(window))
        page_id = window.page_bar.current_page_id()
        assert page_id != _canvas_of(window)
        assert len(_on(graph, page_id)) == 2
        deep, = (f for f in graph.frames.values()
                 if f.canvas == page_id and f.title == "Deeper")
        assert deep.own_canvas != graph.frames["deep"].own_canvas
        assert len(_on(graph, deep.own_canvas)) == 1

    @pytest.mark.parametrize("how", ["the box", "its tab", "on another"])
    def test_what_lies_on_top_stays_on_top(self, window, nested, how):
        """A coloured panel put behind a label covered it in the copy."""
        graph, inner = window.graph, _canvas_of(window)
        graph.add_shape(Shape(id="panel", text="panel", rect=(30, 30, 300, 90),
                              canvas=inner))
        kinds = (("node", graph.nodes, "label"),
                 ("frame", graph.frames, "title"),
                 ("shape", graph.shapes, "text"))
        for kind, _table, _name in kinds:
            graph.restack(kind, graph.stacking_order(kind)[::-1])

        def lie(canvas) -> list:
            return [[getattr(table[i], name)
                     for i in graph.stacking_order(kind)
                     if table[i].canvas == canvas]
                    for kind, table, name in kinds]
        as_it_was = lie(inner)
        assert as_it_was == [["Second", "First"], ["Deeper", "Round"],
                             ["panel", "read me"]]
        if how == "its tab":
            window._duplicate_page(inner)
            copied = window.page_bar.current_page_id()
        else:
            _select(window, "f1")
            window._copy_selection()
            if how == "on another":
                window._add_page(CANVAS_KIND)
            window._paste()
            copied = self._copy_of(window).own_canvas
        assert copied != inner
        assert lie(copied) == lie(inner) == as_it_was

    def test_a_lone_step_of_the_box_copies_as_ever(self, window, flow):
        """On the box's own canvas a selection is an ordinary one."""
        _source, inside_a, _inside_b, _after = flow
        window._frame_to_canvas("f1")
        window._open_frame_canvas("f1")
        window.scene.node_items[inside_a.id].setSelected(True)
        payload = window._selection_payload()
        assert "canvas" not in payload["nodes"][0]
        window._insert_payload(payload, offset=(10, 20))
        added = [n for n in window.graph.nodes.values()
                 if n.canvas == _canvas_of(window)][-1]
        assert added.pos == (inside_a.pos[0] + 10, inside_a.pos[1] + 20)

    def test_an_ordinary_frame_copies_as_it_always_did(self, window, flow):
        """Word for word: components are told apart by these."""
        _select(window, "f1")
        payload = window._selection_payload()
        assert set(payload["frames"][0]) == {
            "id", "root", "title", "rect", "color", "collapsed",
            "expanded_size", "members", "member_frames"}
        assert all("canvas" not in node for node in payload["nodes"])

    def test_a_canvas_is_opened_where_its_steps_are(self, window, flow):
        """A copy's steps stand where the originals do, which can be far from
        where the view is, and the tab opened on nothing."""
        _source, inside_a, inside_b, _after = flow
        graph, view = window.graph, window.view
        for node in (inside_a, inside_b):
            graph.move_node(node.id, (node.pos[0] + 9000, node.pos[1] + 9000))
        graph.update_frame("f1", rect=(9000, 9000, 600, 400))
        window._frame_to_canvas("f1")
        graph.update_frame("f1", rect=(0, 0, 60, 60))
        view.center_on_scene(QPointF(0, 0))
        window._open_frame_canvas("f1")
        shown = view.mapToScene(view.viewport().rect()).boundingRect()
        for node in (inside_a, inside_b):
            assert shown.intersects(
                window.scene.node_items[node.id].sceneBoundingRect())
        # with nothing on it there is nowhere to go
        view.center_on_scene(QPointF(0, 0))
        where = view.mapToScene(view.viewport().rect()).boundingRect()
        window._add_page(CANVAS_KIND)
        assert view.mapToScene(
            view.viewport().rect()).boundingRect() == where


class TestDeleting:
    """A box takes what it stands for along, after saying so."""

    @pytest.fixture
    def asked(self, monkeypatch):
        """Every question put, answered with `asked.answer`."""
        class Asked(list):
            answer = QMessageBox.Yes
        asked = Asked()

        def answer(box):
            asked.append((box.text(), box.informativeText()))
            return asked.answer
        monkeypatch.setattr(QMessageBox, "exec", answer)
        return asked

    @pytest.mark.parametrize("tab", ["open", "closed"])
    def test_its_steps_and_its_tab_go_too(self, window, flow, asked, tab):
        source, _inside_a, _inside_b, after = flow
        graph = window.graph
        window._frame_to_canvas("f1")
        if tab == "closed":
            window._delete_page(_canvas_of(window))
        before, wires = _state(graph), _wires(graph)
        pages = list(graph.pages)
        steps = window.undo_stack.index()
        _select(window, "f1")
        window.scene.delete_selection()
        assert asked == [(
            "Delete “Cleaning” and the 2 nodes inside?",
            "They are on the box's own canvas. To keep them, turn it back "
            "into a frame first.")]
        assert set(graph.nodes) == {source.id, after.id}
        assert not graph.frames and not graph.pages
        assert window.undo_stack.index() == steps + 1
        window.undo_stack.undo()
        assert _state(graph) == before and _wires(graph) == wires
        assert list(graph.pages) == pages
        assert {pin.frame_item.frame.id for pin in
                window.scene._frame_pins.values()} == {"f1"}
        window.undo_stack.redo()
        assert set(graph.nodes) == {source.id, after.id}

    def test_cancel_deletes_nothing(self, window, flow, asked):
        window._frame_to_canvas("f1")
        before = _state(window.graph)
        asked.answer = QMessageBox.Cancel
        _select(window, "f1")
        window.scene.delete_selection()
        assert len(asked) == 1 and _state(window.graph) == before

    def test_a_box_in_a_box_goes_with_it(self, window, nested, asked):
        graph = window.graph
        before, steps = _state(graph), window.undo_stack.index()
        assert len(graph.pages) == 2
        _select(window, "f1")
        window.scene.delete_selection()
        assert asked[0][0] == "Delete “Cleaning” and the 3 nodes inside?"
        assert len(graph.nodes) == 2
        assert not (graph.frames or graph.shapes or graph.pages)
        assert window.undo_stack.index() == steps + 1
        window.undo_stack.undo()
        assert _state(graph) == before

    def test_several_at_once_ask_one_question(self, window, registry, flow,
                                              asked):
        graph, scene = window.graph, window.scene
        window._frame_to_canvas("f1")
        for index, frame_id in enumerate(("f2", "f3")):
            top = 1000 * (index + 1)
            graph.add_node(registry.instantiate(FILTER, pos=(50, top + 50)))
            graph.add_frame(Frame(id=frame_id, title=frame_id.upper(),
                                  rect=(0, top, 600, 400)))
        window._frame_to_canvas("f2")
        _select(window, "f1", "f2")
        asked.answer = QMessageBox.Cancel
        scene.delete_selection()
        assert asked.pop() == (
            "Delete “Cleaning”, “F2” and the 3 nodes inside?",
            "They are on the boxes' own canvases. To keep them, turn the "
            "boxes back into frames first.")
        scene.frame_items["f3"].toggle_collapsed()
        _select(window, "f1", "f3")
        scene.delete_selection()
        assert asked.pop() == (
            "Delete “Cleaning”, “F3” and the 3 nodes inside?",
            "They are folded away or on a box's own canvas. To keep them, "
            "expand the frame and turn the box back into a frame first.")
        assert not asked

    def test_a_folded_frame_round_a_box(self, window, flow, asked):
        """The question is the folded frame's, and counts the box's steps."""
        source, _inside_a, _inside_b, after = flow
        graph = window.graph
        window._frame_to_canvas("f1")
        graph.add_frame(Frame(id="outer", title="Outer",
                              rect=(-60, -60, 300, 300)))
        window.scene.frame_items["outer"].toggle_collapsed()
        window.scene.delete_items([], [], ["outer"])
        assert asked[0][0] == "Delete “Outer” and the 2 nodes inside?"
        assert "collapsed" in asked[0][1]
        assert set(graph.nodes) == {source.id, after.id}
        assert not graph.frames and not graph.pages

    def test_an_open_frame_round_a_box_leaves_it(self, window, flow, asked):
        graph = window.graph
        window._frame_to_canvas("f1")
        graph.add_frame(Frame(id="outer", rect=(-60, -60, 300, 300)))
        window.scene.delete_items([], [], ["outer"])
        assert not asked and len(graph.nodes) == 4 and "f1" in graph.frames

    def test_a_box_with_only_a_drawing_still_asks(self, window, asked):
        graph = window.graph
        graph.add_frame(Frame(id="f1", title="Notes", rect=(0, 0, 600, 400)))
        graph.add_shape(Shape(id="note", rect=(40, 40, 100, 60)))
        window._frame_to_canvas("f1")
        window.scene.delete_items([], [], ["f1"])
        assert asked[0][0] == "Delete “Notes” and what is inside?"
        assert not graph.shapes

    def test_an_empty_box_just_goes(self, window, asked):
        window.graph.add_frame(Frame(id="f1", rect=(0, 0, 600, 400)))
        window._frame_to_canvas("f1")
        window.scene.delete_items([], [], ["f1"])
        assert not asked
        assert not window.graph.frames and not window.graph.pages

    def test_deleting_a_canvas_counts_and_takes_its_boxes(
            self, window, registry, flow, monkeypatch):
        graph = window.graph
        window._add_page(CANVAS_KIND)
        page_id = window.page_bar.current_page_id()
        for pos in ((50, 50), (60, 250)):
            node = registry.instantiate(FILTER, pos=pos)
            node.canvas = page_id
            graph.add_node(node)
        graph.add_frame(Frame(id="here", canvas=page_id,
                              rect=(0, 0, 600, 200)))
        window._frame_to_canvas("here")
        said = []
        monkeypatch.setattr(QMessageBox, "question", staticmethod(
            lambda _parent, _title, text, *_: said.append(text)
            or QMessageBox.Yes))
        window._delete_page(page_id)
        assert "2 node(s)" in said[0]
        assert len(graph.nodes) == 4 and set(graph.frames) == {"f1"}
        assert not graph.pages


class TestManyAtOnce:
    """Working out what shows is a walk over the whole flow. It was made for
    every step and every wire that a copy put in, so a box of 600 steps held
    the window for 17 seconds, and its undo for as long again."""

    @pytest.fixture
    def walks(self, window, monkeypatch):
        """Which walks were made since it was last emptied."""
        made, scene = [], window.scene
        for name in ("_layout_frame_pins", "flagged_frame_members"):
            real = getattr(scene, name)
            monkeypatch.setattr(scene, name, lambda name=name, real=real:
                                (made.append(name), real())[1])
        return made

    def _chain(self, window, registry, steps) -> None:
        graph = window.graph
        last = graph.nodes[next(
            c.src_node for c in graph.connections.values()
            if graph.nodes[c.dst_node].spec.type_id == JOIN)]
        for index in range(steps):
            step = graph.add_node(registry.instantiate(
                FILTER, pos=(150, 150 + index)))
            graph.connect(last.id, "filtered", step.id, "table")
            last = step

    def _drawn(self, window) -> tuple:
        scene = window.scene
        return ({key: item.isVisible()
                 for items in (scene.node_items, scene.frame_items,
                               scene.shape_items)
                 for key, item in items.items()},
                {key: (pin.frame_item.frame.id, pin.pos().toTuple())
                 for key, pin in scene._frame_pins.items()},
                {node_id: (item._frame_manual, item._frame_inactive)
                 for node_id, item in scene.node_items.items()})

    def _all_of_it(self, window, how, walks) -> list:
        """Copy, delete and turn over a frame, with undo and redo of each:
        how many walks each took."""
        graph, stack, counts = window.graph, window.undo_stack, []

        def do(change) -> None:
            walks.clear()
            change()
            counts.append((walks.count("_layout_frame_pins"),
                           walks.count("flagged_frame_members")))
            # and what shows is what a walk made now would show
            shown = self._drawn(window)
            window.scene._refresh_collapsed_frames()
            window.scene.refresh_frame_holds()
            assert self._drawn(window) == shown

        def there_and_back(change) -> None:
            for step in (change, stack.undo, stack.redo):
                do(step)

        if how == "box":
            there_and_back(lambda: window._frame_to_canvas("f1"))
        else:
            do(window.scene.frame_items["f1"].toggle_collapsed)
        _select(window, "f1")
        there_and_back(window._duplicate)
        copy, = (f.id for f in graph.frames.values() if f.id != "f1")
        there_and_back(lambda: window.scene.delete_items(
            [], [], [copy], confirm=False))
        if how == "box":
            there_and_back(lambda: window._canvas_to_frame("f1"))
        return counts

    @pytest.mark.parametrize("how", ["box", "folded"])
    def test_take_no_more_walks_than_a_few(self, window, registry, flow,
                                           walks, how):
        window.graph.frames["f1"].manual = True
        few = self._all_of_it(window, how, walks)
        assert max(map(max, few)) <= 4
        while window.undo_stack.canUndo():
            window.undo_stack.undo()
        self._chain(window, registry, 12)
        assert self._all_of_it(window, how, walks) == few

    def test_opening_a_flow_takes_one(self, window, registry, flow, walks):
        self._chain(window, registry, 12)
        window._frame_to_canvas("f1")
        loaded = graph_from_dict(graph_to_dict(window.graph), registry)
        walks.clear()
        window._replace_graph(loaded)
        assert walks.count("flagged_frame_members") <= 2
        assert len(window.scene.node_items) == 16

    def test_one_that_fails_halfway_does_not_stop_them(self, window, flow):
        """Else nothing would be folded, shown or hidden again."""
        window.undo_stack.beginMacro("fails")
        with pytest.raises(ZeroDivisionError):
            with window.scene.one_sweep():
                1 / 0
        window.undo_stack.endMacro()
        window.scene.frame_items["f1"].toggle_collapsed()
        assert _seen(window) == {flow[0].id, flow[3].id}


class TestAsAComponent:
    @pytest.fixture
    def library(self, tmp_path, monkeypatch):
        monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path))
        monkeypatch.setattr(QInputDialog, "getText",
                            staticmethod(lambda *a, **k: ("Clean up", True)))
        monkeypatch.setattr(QMessageBox, "question",
                            staticmethod(lambda *a, **k: QMessageBox.Yes))
        return tmp_path / "frames" / "clean_up.floframe"

    def _insert(self, window, x, y):
        known = set(window.graph.frames)
        window._insert_component_at("frame.clean_up", QPointF(x, y))
        return next(f for f in window.graph.frames.values()
                    if f.id not in known and f.title == "Cleaning")

    def test_saved_with_what_it_stands_for(self, window, nested, library):
        graph = window.graph
        graph.update_frame("f1", rect=(900.0, 1700.0, 60.0, 60.0))
        window._save_frame_as_component("f1")
        saved = user_frames.read(library)["payload"]
        assert (len(saved["nodes"]), len(saved["frames"]),
                len(saved["shapes"])) == (3, 3, 1)
        copy = self._insert(window, 5000, 4000)
        assert copy.rect[:2] == (5000, 4000)        # under the pointer
        assert len(_on(graph, copy.own_canvas)) == 2
        assert window._component_state(copy.id)["pristine"]
        assert window._component_state("f1")["pristine"]

    def test_a_new_name_on_an_input_is_a_change(self, window, flow, library):
        graph = window.graph
        window._frame_to_canvas("f1")
        window._save_frame_as_component("f1")
        copy = self._insert(window, 0, 2000)
        ports = (FramePort("sales", *(getattr(copy.ports[0], name) for name in
                                      ("node_id", "port", "side"))),
                 *copy.ports[1:])
        window.undo_stack.push(SetFrameCanvasCommand(
            graph, copy.id, copy.own_canvas, ports=ports,
            box_size=copy.rect[2:]))
        assert not window._component_state(copy.id)["pristine"]

    def test_an_update_replaces_what_is_behind_the_box(
            self, window, registry, flow, library):
        source, inside_a, _inside_b, after = flow
        graph = window.graph
        for node, name in ((inside_a, "First"), (_inside_b, "Second")):
            graph.set_label(node.id, name)
        window._frame_to_canvas("f1")
        window._save_frame_as_component("f1")
        copy = self._insert(window, 0, 2000)
        first, = (n for n in _on(graph, copy.own_canvas)
                  if graph.nodes[n].label == "First")
        graph.connect(source.id, "table", first, "table")
        parked = graph.add_node(registry.instantiate(FILTER, pos=(0, 2000)))
        graph.set_compact_view(parked.id, True)
        window.undo_stack.push(
            SetParamCommand(graph, inside_a.id, "query", "amount > 5"))
        window._save_frame_as_component("f1")
        before, steps = _state(graph), window.undo_stack.index()

        state = window._component_state(copy.id)
        assert state["stale"] and state["pristine"]
        window._update_component_instance(copy.id)
        new, = (f for f in graph.frames.values() if f.id != "f1")
        assert new is not copy and new.id == copy.id
        assert new.rect == copy.rect and new.own_canvas == copy.own_canvas
        assert parked.id in graph.nodes         # it only stood there
        nodes = [graph.nodes[n] for n in _on(graph, new.own_canvas)]
        first, = (n for n in nodes if n.label == "First")
        assert len(nodes) == 2 and first.params["query"] == "amount > 5"
        assert graph.input_connection(first.id, "table").src_node == source.id
        assert window.undo_stack.index() == steps + 1
        window.undo_stack.undo()
        assert _state(graph) == before


def test_a_locked_step_stays_in_its_frame(window, flow, tmp_path):
    """Drawn elsewhere it was not in the frame, and so not held back by it."""
    _source, inside_a, inside_b, _after = flow
    graph, held = window.graph, {inside_a.id, inside_b.id}
    graph.set_locked(inside_a.id, True)
    graph.set_frame_run_flag("f1", "active", False)

    def stands() -> bool:
        item = window.scene.node_items[inside_a.id]
        return ((item.x(), item.y()) == window.graph.nodes[inside_a.id].pos
                and set(window.engine.frame_membership()["f1"]) == held)

    def there_and_back() -> bool:
        window.undo_stack.undo()
        before = stands()
        window.undo_stack.redo()
        return before
    window._frame_to_canvas("f1")
    x, y, *size = graph.frames["f1"].rect
    graph.update_frame("f1", rect=(x + 2000, y + 900, *size))
    window._canvas_to_frame("f1")
    assert stands() and there_and_back() and stands()
    _select(window, "f1")
    window._cut_selection()
    window.undo_stack.undo()
    assert stands()
    path = tmp_path / "flow.flowf"
    path.write_text(json.dumps(graph_to_dict(graph)), encoding="utf-8")
    assert window.open_path(str(path), confirm=False)
    assert stands()


@pytest.mark.parametrize("dragged", [
    "alone", "folded away in another", "in an open one", "with a step beside"])
def test_a_locked_step_goes_where_its_folded_frame_goes(
        window, qtbot, flow, dragged):
    """Left behind it was outside its frame once that was unfolded, and ran
    although the frame was switched off."""
    _source, inside_a, inside_b, after = flow
    graph, frames, view = window.graph, window.scene.frame_items, window.view
    graph.set_locked(inside_a.id, True)
    graph.set_frame_run_flag("f1", "active", False)
    window.resize(1400, 900)
    window.show()
    qtbot.waitExposed(window)
    window.activateWindow()

    def spots() -> list:
        return [graph.frames["f1"].rect[:2],
                *(graph.nodes[n.id].pos for n in (inside_a, inside_b))]

    def moved_by(before) -> set:
        assert set(window.engine.frame_membership()["f1"]) == {
            inside_a.id, inside_b.id}
        return {(x - was_x, y - was_y) for (was_x, was_y), (x, y)
                in zip(before, spots())}

    def press(key, times):
        for _ in range(times):
            QTest.keyClick(window.windowHandle(), key, Qt.ControlModifier)
            QApplication.processEvents()
    item, grab = frames["f1"], QPointF(20, 40)
    if dragged in ("folded away in another", "in an open one"):
        graph.add_frame(Frame(id="outer", title="Outer",
                              rect=(-60, -100, 800, 600)))
        item, grab = frames["outer"], QPointF(300, 6)
    before = spots()
    frames["f1"].toggle_collapsed()
    if dragged == "folded away in another":
        item.toggle_collapsed()
        grab = QPointF(20, 40)
    elif dragged == "with a step beside":
        _select(window, "f1")
        window.scene.node_items[after.id].setSelected(True)
    view.centerOn(item.mapToScene(grab))
    at, ground = view.mapFromScene(item.mapToScene(grab)), view.viewport()
    QTest.mousePress(ground, Qt.LeftButton, pos=at)
    for way in (0.5, 1):
        QTest.mouseMove(ground, at + QPoint(150, 100) * way)
    QTest.mouseRelease(ground, Qt.LeftButton, pos=at + QPoint(150, 100))
    if dragged == "folded away in another":
        item.toggle_collapsed()
    frames["f1"].toggle_collapsed()
    gone, = moved_by(before)
    assert gone[0] > 100 and gone[1] > 50
    steps = window.undo_stack.index()
    press(Qt.Key_Z, steps)
    assert moved_by(before) == {(0, 0)}
    press(Qt.Key_Y, steps)
    assert moved_by(before) == {gone}


class TestStepsNothingLeadsTo:
    """A box deleted while its tab was closed used to leave its steps in the
    flow, running, with nothing leading to them."""

    def _left_behind(self, window, *frame_ids) -> dict:
        """The file it left: no tabs onto these, and no box `f1`."""
        for frame_id in frame_ids:
            window.graph.remove_page(window.graph.frames[frame_id].own_canvas)
        window.graph.remove_frame("f1")
        return graph_to_dict(window.graph)

    def test_get_a_tab_again(self, window, registry, flow, tmp_path):
        _source, inside_a, inside_b, _after = flow
        window._frame_to_canvas("f1")
        canvas_id = _canvas_of(window)
        window.undo_stack.push(AddPageCommand(
            window.graph, Page(id="board", title="Recovered")))
        data = self._left_behind(window, "f1")
        loaded = graph_from_dict(data, registry)
        assert loaded.recovered_canvases == [canvas_id]
        assert list(loaded.pages) == [canvas_id, "board"]
        assert loaded.pages[canvas_id].kind == CANVAS_KIND
        assert loaded.pages[canvas_id].title == "Recovered 2"

        path = tmp_path / "flow.flowf"
        path.write_text(json.dumps(data), encoding="utf-8")
        assert window.open_path(str(path), confirm=False)
        assert "on the tab “Recovered 2”" in window.status_message()
        window.page_bar.select_page(canvas_id)
        assert _seen(window) == {inside_a.id, inside_b.id}

    def test_a_box_among_them_needs_none(self, window, registry, nested):
        canvas_id = _canvas_of(window)
        loaded = graph_from_dict(
            self._left_behind(window, "f1", "deep"), registry)
        assert loaded.recovered_canvases == [canvas_id]
        assert list(loaded.pages) == [canvas_id]    # and `deep` leads on

    def test_a_box_with_its_tab_closed_is_not_lost(self, window, registry,
                                                   flow):
        window._frame_to_canvas("f1")
        window.graph.remove_page(_canvas_of(window))
        loaded = graph_from_dict(graph_to_dict(window.graph), registry)
        assert not loaded.recovered_canvases and not loaded.pages
