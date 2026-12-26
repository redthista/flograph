"""What leaves a canvas leaves nothing behind in Qt's index of it.

Qt looks an item up by the bounds it gives when it goes. Ours follow the
model, so a frame that was just renamed or folded was not found where it had
been noted down, and the entry left there pointed at memory that was gone: the
next paint crashed the window. Here the item is kept alive, so a leftover
shows up as an answer instead.

The index splits the canvas at 0, so everything here stands across that line
and is changed to stand on one side of it.
"""
import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QUndoStack

from flograph.core import Frame, Graph, NodeRegistry, Page, Shape
from flograph.core.graph import Tile
from flograph.core.tile_style import TileStyle
from flograph.ui.canvas.scene import NodeGraphScene

NOTE = "flograph.util.note"
REROUTE = "flograph.util.reroute"
FILTER = "flograph.transform.filter_rows"
AREA = QRectF(-5000, -5000, 10000, 10000)
LONG = "Clean the monthly sales figures of every region"
BOX = (0.0, 3.0, 60.0, 60.0)        # its name stands above the line
OPEN = (0.0, 3.0, 300.0, 200.0)


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def graph():
    return Graph()


@pytest.fixture
def scene(qtbot, registry, graph):
    made = NodeGraphScene(graph, QUndoStack(), registry)
    yield made
    made.deleteLater()


def _folded(graph):
    graph.add_frame(Frame(id="f", title=LONG, rect=BOX, collapsed=True,
                          expanded_size=OPEN[2:]))


def _box(graph):
    graph.add_frame(Frame(id="f", title=LONG, rect=BOX, own_canvas="c",
                          expanded_size=OPEN[2:]))


def _drawing(graph):
    graph.add_shape(Shape(id="s", rect=(30.0, 30.0, 80.0, 60.0),
                          stroke_width=60.0))


def _unfold(graph):
    graph.apply_frame_collapse("f", collapsed=False, rect=OPEN,
                               expanded_size=None, members=(),
                               member_frames=())


def _to_frame(graph):
    graph.apply_frame_canvas("f", own_canvas="", ports=(), rect=OPEN,
                             expanded_size=None)


@pytest.mark.parametrize("noted_again", [True, False])
@pytest.mark.parametrize("make, change, remove", [
    (_folded, _unfold, lambda g: g.remove_frame("f")),
    (_folded, lambda g: g.update_frame("f", title="X", rect=(
        0.0, 18.0, 60.0, 60.0)), lambda g: g.remove_frame("f")),
    (_box, _to_frame, lambda g: g.remove_frame("f")),
    (_drawing, lambda g: g.update_shape("s", stroke_width=1.0),
     lambda g: g.remove_shape("s")),
], ids=["unfolded", "renamed", "box and back", "thin line"])
def test_a_frame_or_drawing_goes_whole(scene, graph, make, change, remove,
                                       noted_again):
    make(graph)
    items = scene.items(AREA)       # which is when Qt notes them down
    assert items
    change(graph)
    if noted_again:
        scene.items(AREA)
    remove(graph)
    assert not scene.items(AREA)


@pytest.mark.parametrize("noted_again", [True, False])
@pytest.mark.parametrize("type_id, before, change", [
    (NOTE, {"height": 600}, lambda g, n: g.set_param(n.id, "height", 60)),
    (REROUTE, {}, lambda g, n: g.set_label(n.id, "x")),
], ids=["a note made shorter", "a dot renamed"])
def test_a_node_goes_whole(scene, graph, registry, type_id, before, change,
                           noted_again):
    node = registry.instantiate(type_id, pos=(20.0, -300.0) if before
                                else (30.0, 30.0))
    node.params.update(before)
    node.label_override = LONG
    graph.add_node(node)
    items = scene.items(AREA)
    assert items
    change(graph, node)
    if noted_again:
        scene.items(AREA)
    graph.remove_node(node.id)
    assert not scene.items(AREA)


def test_the_names_of_the_ports_go_with_them(scene, graph, registry):
    """The pins are items on the node, with bounds of their own."""
    node = registry.instantiate(FILTER, pos=(30.0, 30.0))
    graph.add_node(node)
    scene.set_port_labels_enabled(True)
    items = scene.items(AREA)
    assert items
    scene.set_port_labels_enabled(False)
    scene.items(AREA)
    graph.remove_node(node.id)
    assert not scene.items(AREA)


def test_a_dashboard_tile_goes_whole(qtbot, registry, graph):
    from flograph.engine.scheduler import ExecutionEngine
    from flograph.ui.dashboard.dashboard_scene import DashboardScene
    node = graph.add_node(registry.instantiate("flograph.util.constant"))
    graph.add_page(Page(id="p"))
    graph.add_tile("p", Tile(id="t", node_id=node.id,
                             rect=(5.0, 5.0, 200.0, 150.0),
                             style=TileStyle(shadow=True)))
    scene = DashboardScene(graph, ExecutionEngine(graph), QUndoStack(), "p")
    items = scene.items(AREA)
    assert items
    graph.update_tile("p", "t", style=TileStyle(shadow=False))
    scene.items(AREA)
    graph.remove_tile("p", "t")
    assert not scene.items(AREA)
    scene.dispose()
