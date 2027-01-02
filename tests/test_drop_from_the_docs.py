"""A node dragged from its page on flograph.org lands like one out of the
library, and other steps that are dragged here as text like pasted ones: after
the question (test_ask_first.py)."""
import json

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from flograph import copied
from flograph.core import NodeRegistry
from flograph.ui import mainwindow as mod

GROUP = "flograph.transform.group_by"


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def window(qtbot, registry, monkeypatch):
    monkeypatch.delenv("FLOGRAPH_ASK", raising=False)
    win = mod.MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    yield win
    win.undo_stack.clear()


@pytest.fixture
def boxes(monkeypatch):
    asked, on = [], ["Paste"]

    def answer(box):
        asked.append(box.text())
        next(b for b in box.buttons()
             if b.text().replace("&", "") == on[0]).click()
    monkeypatch.setattr(QMessageBox, "exec", answer)
    return asked, on


def steps(*nodes, **more):
    return {copied.KEY: 1, "connections": [], "nodes": [
        {"id": str(i), "type": GROUP, "pos": [0, 0], **node}
        for i, node in enumerate(nodes)], **more}


def drag(view, text, at=QPoint(300, 200), drop=True):
    """What a browser does, and whether the canvas would take it."""
    mime, keys = QMimeData(), (Qt.LeftButton, Qt.NoModifier)
    mime.setText(text if isinstance(text, str) else json.dumps(text))
    took = []
    for kind, where in ((QDragEnterEvent, at), (QDragMoveEvent, at),
                        (QDropEvent, QPointF(at)))[:3 if drop else 2]:
        event = kind(where, Qt.CopyAction, mime, *keys)
        event.ignore()
        {QDragEnterEvent: view.dragEnterEvent, QDragMoveEvent:
         view.dragMoveEvent, QDropEvent: view.dropEvent}[kind](event)
        took.append(event.isAccepted())
    return took


def test_a_node_from_its_page_lands_where_it_is_let_go(window, boxes):
    assert drag(window.view, steps({})) == [True] * 3
    node, = window.graph.nodes.values()
    at = window.view.mapToScene(QPoint(300, 200))
    assert node.type_id == GROUP and tuple(node.pos) == (at.x(), at.y())
    assert boxes[0] == []
    window.undo_stack.undo()
    assert not window.graph.nodes


def test_it_goes_into_a_wire_like_one_from_the_library(window, registry):
    from flograph.ui.commands import AddNodeCommand
    a = registry.instantiate("flograph.io.read_csv", pos=(0, 0))
    b = registry.instantiate("flograph.viz.show_table", pos=(600, 0))
    for node in (a, b):
        window.undo_stack.push(AddNodeCommand(window.graph, node))
    wire, _ = window.graph.connect(a.id, "table", b.id, "table")
    middle = window.view.mapFromScene(
        window.scene.connection_items[wire.id].path().pointAtPercent(.5))
    drag(window.view, steps({}), middle, drop=False)
    assert window.scene.connection_items[wire.id]._drop_hint
    drag(window.view, steps({}), middle)
    new = next(n for n in window.graph.nodes.values() if n.type_id == GROUP)
    assert {(c.src_node, c.dst_node) for c in
            window.graph.connections.values()} == {(a.id, new.id),
                                                   (new.id, b.id)}


def test_steps_that_are_more_than_that_are_asked_about_first(
        window, boxes, qtbot):
    asked, on = boxes
    two = steps({"params": {"by": "region"}}, {"pos": [160, 0]})
    on[0] = "Cancel"
    assert drag(window.view, two) == [True] * 3
    assert not asked            # the browser waits until the drop is over
    qtbot.waitUntil(lambda: len(asked) == 1)
    assert not window.graph.nodes
    on[0] = "Paste"
    drag(window.view, two)
    qtbot.waitUntil(lambda: len(window.graph.nodes) == 2)
    assert len(asked) == 2
    at = window.view.mapToScene(QPoint(300, 200))
    assert sorted(tuple(n.pos) for n in window.graph.nodes.values()) == [
        (at.x(), at.y()), (at.x() + 160, at.y())]
    window.undo_stack.undo()
    assert not window.graph.nodes


@pytest.mark.parametrize("text", [
    "flograph", "flograph_clipboard", '["flograph_clipboard"]',
    "https://flograph.org/docs/nodes/group-by.html", '{"nodes": []}'])
def test_any_other_text_is_left_alone(window, qtbot, text):
    drag(window.view, text)
    qtbot.wait(20)
    assert not window.graph.nodes


def test_a_plain_node_is_pasted_without_a_question(window, boxes):
    QApplication.clipboard().setText(json.dumps(steps({})))
    window._paste()
    assert len(window.graph.nodes) == 1 and boxes[0] == []


@pytest.mark.parametrize("more", [
    steps({"code": "NODE = {}"}), steps({"params": {}}),
    steps({"label": "Sales"}), steps({"type": "user.mine"}),
    steps({"type": "flograph.no.such"}), steps({"type": None}),
    steps({"type": [GROUP]}), steps({"pos": [0]}), steps({"pos": "00"}),
    steps({"pos": [float("nan"), 0]}), steps({"pos": [True, 0]}),
    steps({"id": 1}), steps({}, {}), steps(), {copied.KEY: 1},
    {copied.KEY: 1, "nodes": GROUP}, {copied.KEY: 1, "nodes": [GROUP]},
    steps({}, connections=[{}]), steps({}, frames=[{"id": "f"}]),
    steps({}, shapes=[1]), steps({}, later="x")])
def test_what_is_no_plain_node(registry, more):
    assert copied.plain_step(steps({}), registry) == GROUP
    assert copied.plain_step(more, registry) is None
    mine = NodeRegistry()           # one's own of that name is not built in
    from flograph.core import parse_spec
    mine.register(parse_spec(registry.get(GROUP).source, GROUP))
    assert copied.plain_step(steps({}), mine) is None
