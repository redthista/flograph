"""A deleted step goes altogether, on the main thread, and nothing under way
reaches for it afterwards.

Left to Python's collector, the pins of a step could be freed twice, which
ended the program some time later, and most cards were never freed at all. Nor
may the collector free a widget: it can run on the thread of a running step.
"""
import base64
import gc
import threading

import pytest
import shiboken6
from PySide6.QtCore import (
    QCoreApplication, QEvent, QPointF, QSize, Qt, QTimer,
)
from PySide6.QtGui import QColor, QImageReader, QMovie, QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QColorDialog, QDialog, QGraphicsProxyWidget, QGraphicsView,
    QWidget,
)

from flograph.core import Frame, Graph, NodeRegistry, Page, Tile
from flograph.engine import ExecutionEngine
from flograph.engine.cache import OutputCache
from flograph.ui.canvas.node_item import NodeItem, PortItem
from flograph.ui.canvas.scene import NodeGraphScene
from flograph.ui.commands import RemoveSelectionCommand
from flograph.ui.dashboard.dashboard_scene import DashboardScene

NOTE = "flograph.util.note"
FILTER = "flograph.transform.filter_rows"
TABLE = "flograph.io.table"
SLIDER = "flograph.input.slider"
SLICER = "flograph.viz.slicer"
BUTTON = "flograph.util.action_button"
IMAGE = "flograph.viz.image"
COLOUR = "flograph.input.colour"
REPORT = "flograph.viz.report_card"
# four pixels, first red and then blue, over and over
MOVING = (
    "data:image/gif;base64,"
    "R0lGODlhBAAEAIAAAP8AAAAA/yH/C05FVFNDQVBFMi4wAwEAAAAh+QQAMgAAACwAAAAABAAE"
    "AAACBwQAAAAAACgAIfkEADIAAAAsAAAAAAQABAAAAgdMkiRJkiQpADs=")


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


def _add(graph, registry, type_id, x=0.0, y=0.0, **params):
    node = registry.instantiate(type_id, pos=(x, y))
    node.params.update(params)
    return graph.add_node(node)


def _next_turn():
    """What the window does once the command is over: Qt frees what was
    handed to it."""
    QCoreApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _remove(graph, node):
    graph.remove_node(node.id)
    _next_turn()


def _one_of_each_card(registry):
    kinds = {}
    for spec in registry.all():
        kinds.setdefault((spec.card, str(spec.control)), spec.type_id)
    return sorted(kinds.values())


# ------------------------------------------------------------- what is left


def test_every_kind_of_card_goes_with_all_that_is_on_it(scene, graph,
                                                        registry):
    stays = []
    for type_id in _one_of_each_card(registry):
        node = _add(graph, registry, type_id)
        item = scene.node_items[node.id]
        children = item.childItems()
        widgets = [each for child in children
                   if isinstance(child, QGraphicsProxyWidget)
                   for each in (child.widget(),
                                *child.widget().findChildren(QWidget))]
        _remove(graph, node)
        if any(map(shiboken6.isValid, (item, *children, *widgets))):
            stays.append(type_id)
    assert stays == []


def test_nothing_is_kept_of_flows_that_were_open_before(qtbot, registry,
                                                        tmp_path, monkeypatch):
    """Counted, after Python's collector was asked: the steps on show, and as
    many widgets as after the first time."""
    from PySide6.QtCore import QSettings
    from flograph.ui import mainwindow as mw
    settings = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mw, "QSettings", lambda *a, **k: QSettings(
        settings, QSettings.IniFormat))
    window = mw.MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)

    def flow():
        made = Graph()
        for i, type_id in enumerate((TABLE, SLIDER, SLICER, FILTER, NOTE)):
            _add(made, registry, type_id, 400.0 * i)
        return made

    def alive():
        _next_turn()
        gc.collect()
        _next_turn()
        items = [each for each in gc.get_objects()
                 if isinstance(each, NodeItem)
                 and each.node.id not in others]
        return len(items), len(QApplication.allWidgets())

    others = {each.node.id for each in gc.get_objects()
              if isinstance(each, NodeItem)}
    window._replace_graph(flow())
    first = alive()
    assert first[0] == 5
    for _ in range(3):
        window._replace_graph(flow())
    assert alive() == first


@pytest.mark.parametrize("window_came_round", [False, True])
def test_it_is_freed_on_the_main_thread(scene, graph, registry,
                                        window_came_round):
    """Though Python's collector runs on another, as during a run."""
    node = _add(graph, registry, NOTE)
    where = []
    scene.node_items[node.id].destroyed.connect(
        lambda *_: where.append(threading.current_thread()),
        Qt.DirectConnection)
    graph.remove_node(node.id)
    if window_came_round:
        _next_turn()
    collector = threading.Thread(target=gc.collect)
    collector.start()
    collector.join()
    _next_turn()
    assert where == [threading.main_thread()]


@pytest.mark.parametrize("where", ["card", "tile"])
@pytest.mark.parametrize("way", ["a click on it", "the window"])
def test_it_stays_whole_while_its_dialog_is_open(
        qtbot, scene, graph, registry, monkeypatch, where, way):
    """Flo may delete it meanwhile. The click that opened the dialog went on
    through a card that was gone, which ended the program."""
    node = _add(graph, registry, COLOUR)
    if where == "tile":
        graph.add_page(Page(id="p"))
        graph.add_tile("p", Tile(id="t", node_id=node.id,
                                 rect=(0.0, 0.0, 300.0, 200.0)))
        scene = DashboardScene(graph, ExecutionEngine(graph), QUndoStack(),
                               "p")
        item = scene.tile_items["t"]
    else:
        item = scene.node_items[node.id]
    view = QGraphicsView(scene)
    qtbot.addWidget(view)
    view.resize(800, 600)
    view.show()
    there = []

    def pick(*_args):
        dialog = QDialog()

        def flo_deletes_it():
            if where == "tile":
                graph.remove_tile("p", "t")
            graph.remove_node(node.id)
            _next_turn()
            there.append(shiboken6.isValid(item))
            dialog.accept()

        QTimer.singleShot(0, flo_deletes_it)
        dialog.exec()
        return QColor("red")

    monkeypatch.setattr(QColorDialog, "getColor", pick)
    if way == "the window":         # from its menu, say, in the app's own loop
        QTimer.singleShot(0, pick)
    else:
        swatch = item._control_widget._swatch
        proxy = swatch.window().graphicsProxyWidget()
        QTest.mouseClick(
            view.viewport(), Qt.LeftButton, Qt.NoModifier,
            view.mapFromScene(proxy.mapToScene(QPointF(swatch.mapTo(
                proxy.widget(), swatch.rect().center())))))
    qtbot.waitUntil(lambda: not shiboken6.isValid(item))
    assert there == [True]


# --------------------------------------------------- what had hold of it


@pytest.mark.skipif(b"gif" not in QImageReader.supportedImageFormats(),
                    reason="this Qt has no GIF reader")
def test_a_moving_picture_on_it_is_stopped(scene, graph, registry):
    """At the next frame it would ask for a step that is no more."""
    image = _add(graph, registry, IMAGE, path=MOVING)
    report = _add(graph, registry, REPORT, 400.0, text="![[a]]")
    graph.connect(image.id, "image", report.id, "a")
    scene.output_cache = OutputCache()
    scene.output_cache.set(image.id, {"image": {
        "mime": "image/gif", "data_uri": MOVING,
        "bytes": base64.b64decode(MOVING.partition(",")[2])}}, 0.01)
    scene.node_items[report.id].refresh_report()
    picture = scene.node_items[image.id]._card_image()
    picture._ensure(QSize(80, 80), 1.0)
    movies = [picture._movie,
              *scene.node_items[report.id]._report_animator._movies]
    for movie in movies:
        movie.start()
    assert len(movies) == 2
    _remove(graph, image)
    _remove(graph, report)
    assert not any(movie.state() == QMovie.Running for movie in movies)


def test_the_wire_being_pulled_from_it_is_let_go(scene, graph, registry):
    a = _add(graph, registry, FILTER)
    b = _add(graph, registry, FILTER, 400.0)
    scene.begin_wire_drag(scene.node_items[a.id].output_ports["filtered"])
    _remove(graph, a)
    assert not scene.wire_drag_active
    target = scene.node_items[b.id].input_ports["table"].scenePos()
    scene.update_wire_drag(target)
    scene.finish_wire_drag(target)
    assert not graph.connections


def test_a_wire_held_over_it_can_be_put_down_elsewhere(scene, graph, registry):
    a = _add(graph, registry, FILTER)
    b = _add(graph, registry, FILTER, 400.0)
    c = _add(graph, registry, FILTER, 400.0, 400.0)
    over, there = (scene.node_items[node.id].input_ports["table"].scenePos()
                   for node in (b, c))
    scene.begin_wire_drag(scene.node_items[a.id].output_ports["filtered"])
    scene.update_wire_drag(over)
    _remove(graph, b)
    scene.update_wire_drag(there)
    scene.finish_wire_drag(there)
    assert [w.dst_node for w in graph.connections.values()] == [c.id]


def test_the_sign_that_it_would_be_replaced_goes_with_it(scene, graph,
                                                         registry):
    node = _add(graph, registry, FILTER)
    scene.set_drop_hint(("node", scene.node_items[node.id]))
    _remove(graph, node)
    scene.clear_drop_hint()


class _Mouse:
    """Enough of a mouse event for an item's handlers."""

    def __init__(self, pos):
        self._pos = pos

    def button(self):
        return Qt.LeftButton

    buttons = button

    def modifiers(self):
        return Qt.NoModifier

    def pos(self):
        return self._pos

    scenePos = pos

    def accept(self):
        pass


def test_a_frame_being_dragged_moves_on_without_it(scene, graph, registry):
    gone = _add(graph, registry, FILTER, 60.0, 60.0)
    stays = _add(graph, registry, FILTER, 60.0, 200.0)
    graph.add_frame(Frame(id="f", title="F", rect=(0.0, 0.0, 400.0, 400.0)))
    frame = scene.frame_items["f"]
    frame._press_pos, frame._press_size = frame.pos(), frame._size
    frame._grabbed, frame._grabbed_frames = frame.carried_items()
    scene.begin_edge_scroll()               # as the press on its title does
    _remove(graph, gone)
    frame.setPos(100.0, 50.0)
    for item, offset in frame._grabbed:
        item.setPos(frame.pos() + offset)
    frame.commit_carried_move(scene)
    assert graph.nodes[stays.id].pos == (160.0, 250.0)
    assert graph.frames["f"].rect[:2] == (100.0, 50.0)


def test_a_selection_being_dragged_moves_on_without_it(scene, graph, registry):
    """A button is not dragged itself: its frame takes it along."""
    button = _add(graph, registry, BUTTON, 60.0, 60.0)
    other = _add(graph, registry, FILTER, 800.0, 60.0)
    graph.add_frame(Frame(id="f", title="F", rect=(0.0, 0.0, 400.0, 400.0)))
    frame = scene.frame_items["f"]
    frame.setSelected(True)
    scene.node_items[other.id].setSelected(True)
    starts = scene.begin_group_drag()
    assert scene._group_riders
    _remove(graph, button)
    frame._dragging = False                 # no snapping to the grid
    frame.setPos(100.0, 50.0)
    scene.commit_group_move(starts)
    assert graph.frames["f"].rect[:2] == (100.0, 50.0)


def test_a_link_clicked_just_before_opens_nothing(qtbot, scene, graph,
                                                  registry, monkeypatch):
    """A click on a note's link waits to see if it was a double-click."""
    node = _add(graph, registry, NOTE, text="[costs](page:Costs)")
    item = scene.node_items[node.id]
    link = next(QPointF(x, y) for y in range(4, 60, 2) for x in range(4, 90, 2)
                if item.note_link_at(QPointF(x, y)))
    monkeypatch.setattr(QApplication, "doubleClickInterval",
                        staticmethod(lambda: 10))
    asked = []
    scene.page_link_clicked.connect(asked.append)
    item.mousePressEvent(_Mouse(link))
    item.mouseReleaseEvent(_Mouse(link))
    qtbot.waitUntil(lambda: asked == ["page:Costs"])
    item.mousePressEvent(_Mouse(link))
    item.mouseReleaseEvent(_Mouse(link))
    _remove(graph, node)
    with qtbot.captureExceptions() as errors:
        qtbot.wait(50)
    assert not errors and len(asked) == 1


def test_undo_brings_it_back_with_its_wires_and_pins(scene, graph, registry):
    a = _add(graph, registry, FILTER)
    b = _add(graph, registry, TABLE, 400.0)
    c = _add(graph, registry, FILTER, 0.0, 400.0)
    graph.connect(a.id, "filtered", b.id, "table")
    graph.connect(a.id, "flow", c.id, "flow")
    before = scene.node_items[a.id]
    for _ in range(2):
        scene.undo_stack.push(RemoveSelectionCommand(graph, [a.id, b.id]))
        _next_turn()
        assert not shiboken6.isValid(before) and not scene.connection_items
        scene.undo_stack.undo()
        _next_turn()
        before = scene.node_items[a.id]
        assert before.flow_ports["output"].isVisible()
        assert scene.node_items[b.id]._table_widget is not None
        ends = [end for wire in scene.connection_items.values()
                for end in (wire.src_port, wire.dst_port)]
        assert len(ends) == 4
        assert all(isinstance(end, PortItem) and end.scene() is scene
                   and end.node_item is scene.node_items[end.node_id]
                   for end in ends)
