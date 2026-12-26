"""The light of a running step brightens and dims. One timer moves all of them,
a few times a second, and one that nobody can see costs nothing: an animation
for each made eight steps that go row by row take three times as long."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QUndoStack

from flograph.core import Frame, Graph, NodeRegistry
from flograph.core.node import NodeStatus
from flograph.ui.canvas import NodeGraphScene, running_lights
from flograph.ui.canvas.running_lights import BREATH_S, FRAME_MS
from flograph.ui.canvas.view import NodeGraphView


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def canvas(qtbot, registry):
    """Three steps side by side, and a view that shows them."""
    graph = Graph()
    stack = QUndoStack()
    scene = NodeGraphScene(graph, stack, registry=registry)
    view = NodeGraphView(scene)
    qtbot.addWidget(view)
    view.resize(800, 500)
    nodes = [graph.add_node(registry.instantiate(
        "flograph.util.constant", (200.0 * n, 0.0))) for n in range(3)]
    view.show()
    view.centerOn(200, 0)
    yield SimpleNamespace(graph=graph, scene=scene, view=view, nodes=nodes,
                          stack=stack, lights=scene.running_lights)
    stack.clear()


def moving(canvas):
    return canvas.lights._timer.isActive()


def run(canvas, count=3):
    for node in canvas.nodes[:count]:
        canvas.graph.set_status(node.id, NodeStatus.RUNNING)


def at_rest(qtbot, canvas):
    qtbot.waitUntil(lambda: not moving(canvas), timeout=20000)


def test_nothing_moves_while_nothing_runs(qtbot, canvas):
    qtbot.wait(50)
    assert not moving(canvas)


def test_all_of_them_go_by_one_timer(qtbot, canvas):
    run(canvas)
    items = [canvas.scene.node_items[node.id] for node in canvas.nodes]
    qtbot.waitUntil(lambda: len(canvas.lights._painted) == 3, timeout=20000)
    assert {ref() for ref in canvas.lights._painted} == set(items)
    # only the light is painted anew, not the card or what is embedded in it
    for item, light in zip(items, canvas.lights._painted.values()):
        assert 0 < light.width() < 20 and light.height() < 20
        assert item.boundingRect().contains(light)
    # and it goes on by itself: a picture asks for the next one
    canvas.lights._next_picture()
    assert not canvas.lights._painted
    qtbot.waitUntil(lambda: len(canvas.lights._painted) == 3, timeout=20000)


@pytest.mark.parametrize("ends", ["done", "says how far it is"])
def test_it_ends_with_the_step_or_its_first_report(qtbot, canvas, ends):
    run(canvas, 1)
    qtbot.waitUntil(lambda: moving(canvas), timeout=20000)
    if ends == "done":
        canvas.graph.set_status(canvas.nodes[0].id, NodeStatus.DONE)
    else:
        canvas.graph.set_progress(canvas.nodes[0].id, 0.4)
    at_rest(qtbot, canvas)


def test_out_of_sight_it_rests_until_it_is_seen_again(qtbot, canvas):
    run(canvas)
    qtbot.waitUntil(lambda: moving(canvas), timeout=20000)
    canvas.view.centerOn(50_000, 50_000)
    at_rest(qtbot, canvas)
    canvas.view.centerOn(200, 0)
    qtbot.waitUntil(lambda: moving(canvas), timeout=20000)
    canvas.view.hide()                      # another page is in front, say
    at_rest(qtbot, canvas)
    canvas.view.show()
    qtbot.waitUntil(lambda: moving(canvas), timeout=20000)


def test_a_folded_frame_that_runs(qtbot, canvas):
    """The box shows the lights of what is in it, whose own cards are hidden."""
    canvas.graph.add_frame(Frame(id="f", rect=(-40, -60, 700, 300)))
    canvas.scene.frame_items["f"].toggle_collapsed()
    canvas.view.centerOn(canvas.scene.frame_items["f"])
    run(canvas)
    qtbot.waitUntil(lambda: bool(canvas.lights._painted), timeout=20000)
    assert ([ref() for ref in canvas.lights._painted]
            == [canvas.scene.frame_items["f"]])
    canvas.graph.set_status(canvas.nodes[0].id, NodeStatus.DONE)
    at_rest(qtbot, canvas)                  # a share to draw instead


def test_a_step_deleted_before_the_next_picture(qtbot, canvas):
    run(canvas, 1)
    qtbot.waitUntil(lambda: bool(canvas.lights._painted), timeout=20000)
    canvas.graph.remove_node(canvas.nodes[0].id)
    canvas.lights._next_picture()           # must not raise
    at_rest(qtbot, canvas)


def test_from_dim_to_bright_and_back(canvas, monkeypatch):
    now = SimpleNamespace(at=0.0)
    monkeypatch.setattr(running_lights.time, "monotonic", lambda: now.at)
    item = canvas.scene.node_items[canvas.nodes[0].id]
    seen = []
    for n in range(round(BREATH_S * 1000 / FRAME_MS)):
        now.at = 10 * BREATH_S + n * FRAME_MS / 1000
        seen.append(canvas.lights.breathe(item, QRectF()))
    assert min(seen) == pytest.approx(0) and max(seen) == pytest.approx(1)
    top = seen.index(max(seen))
    assert seen[:top + 1] == sorted(seen[:top + 1])
    assert seen[top:] == sorted(seen[top:], reverse=True)
