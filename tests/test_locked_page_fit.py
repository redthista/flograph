"""A locked dashboard page shows itself whole: scaled down where the window is
too small for it, and never larger than it was made. Unlocked again, the page
is where whoever arranges it had left it.
"""
import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import QApplication, QGraphicsRectItem

from flograph.core import Graph, NodeRegistry, Page, Tile
from flograph.engine import ExecutionEngine
from flograph.ui.dashboard.dashboard_scene import DashboardScene
from flograph.ui.dashboard.dashboard_view import DashboardView

WIDE = ((0.0, 0.0, 300.0, 200.0), (900.0, 600.0, 300.0, 200.0))


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def shown(qtbot, registry):
    """`shown(tiles, size)`: a page's view, on show at that size."""
    def make(tiles=WIDE, size=(600, 400), visible=True):
        graph = Graph()
        graph.add_page(Page(id="p", title="Board"))
        for i, rect in enumerate(tiles):
            node = registry.instantiate("flograph.viz.card", pos=(0, 0))
            graph.add_node(node)
            graph.add_tile("p", Tile(id=f"t{i}", node_id=node.id,
                                     port="value", rect=rect))
        scene = DashboardScene(graph, ExecutionEngine(graph), QUndoStack(),
                               "p")
        view = DashboardView(scene)
        qtbot.addWidget(view)
        if visible:
            view.show()
        view.resize(*size)
        QApplication.processEvents()
        return graph, view
    return make


def fit_now(view):
    view._fit_timer.stop()
    view._fit_page()


def sees_all(view) -> bool:
    seen = view.mapToScene(view.viewport().rect()).boundingRect()
    return seen.contains(view.scene().tiles_rect())


def test_a_locked_page_is_shown_whole(shown, qtbot):
    _graph, view = shown()
    assert not sees_all(view)
    view.set_view_mode(True)
    qtbot.waitUntil(lambda: not view._fit_timer.isActive())
    assert sees_all(view)


@pytest.mark.parametrize("size", [(1920, 1080), (900, 600), (640, 480)])
def test_whatever_size_the_window_is(shown, size):
    _graph, view = shown()
    view.set_view_mode(True)
    view.resize(*size)
    QApplication.processEvents()
    fit_now(view)
    assert sees_all(view)


def test_it_is_not_made_larger_than_it_is(shown):
    _graph, view = shown(tiles=((0.0, 0.0, 220.0, 120.0),), size=(1600, 1000))
    view.set_view_mode(True)
    fit_now(view)
    assert view.zoom == pytest.approx(1.0)
    assert sees_all(view)


def test_unless_scale_to_fit_says_so(shown):
    _graph, view = shown(tiles=((0.0, 0.0, 220.0, 120.0),), size=(1600, 1000))
    view.set_view_mode(True)
    view.set_fit_to_window(True)
    fit_now(view)
    assert view.zoom > 1.0
    view.set_fit_to_window(False)
    assert view._fit_timer.isActive()
    fit_now(view)
    assert view.zoom == pytest.approx(1.0)


def test_only_the_tiles_count(shown):
    """A chart leaves things in the scene that nobody sees, some of them far
    out."""
    _graph, view = shown(size=(1300, 900))
    view.set_view_mode(True)
    fit_now(view)
    alone = view.zoom
    unseen = QGraphicsRectItem(QRectF(-4000, -4000, 100, 30))
    unseen.setVisible(False)
    view.scene().addItem(unseen)
    fit_now(view)
    assert view.zoom == pytest.approx(alone)


def test_a_tile_that_comes_or_moves_is_fitted_too(shown):
    graph, view = shown()
    view.set_view_mode(True)
    fit_now(view)
    graph.update_tile("p", "t1", rect=(2000.0, 1500.0, 300.0, 200.0))
    assert view._fit_timer.isActive()
    fit_now(view)
    assert sees_all(view)


def test_unlocked_it_is_where_it_was(shown):
    _graph, view = shown()
    view.set_zoom(1.5)
    view.center_on_scene(QRectF(900, 600, 300, 200).center())
    centre = view.viewport_centre()
    view.set_view_mode(True)
    fit_now(view)
    assert view.zoom < 1.0
    view.set_view_mode(False)
    assert view.zoom == pytest.approx(1.5)
    now = view.viewport_centre()
    assert (now - centre).manhattanLength() < 5
    assert not view._fit_timer.isActive()


def test_also_with_a_tile_filling_the_page(shown):
    _graph, view = shown()
    view.set_zoom(1.5)
    view.enter_fullscreen(view.scene().tile_items["t0"])
    view.set_view_mode(True)
    view.exit_fullscreen()
    fit_now(view)
    assert view.zoom < 1.0
    view.set_view_mode(False)
    assert view.zoom == pytest.approx(1.5)

    view.set_view_mode(True)
    fit_now(view)
    view.enter_fullscreen(view.scene().tile_items["t0"])
    view.set_view_mode(False)
    assert view.zoom == pytest.approx(1.0)      # a tile fills it 1 to 1
    view.exit_fullscreen()
    assert view.zoom == pytest.approx(1.5)


def test_a_page_that_was_never_seen_has_nothing_to_go_back_to(shown):
    """It was locked before it was ever laid out: where it stood until then
    was nobody's choice."""
    _graph, view = shown(visible=False)
    view.set_view_mode(True)
    view.show()
    QApplication.processEvents()
    fit_now(view)
    fitted = view.zoom
    view.set_view_mode(False)
    assert view.zoom == pytest.approx(fitted)


def test_scale_to_fit_stays_where_it_is_when_it_is_taken_away(shown):
    _graph, view = shown()
    view.set_fit_to_window(True)
    fit_now(view)
    fitted = view.zoom
    view.set_view_mode(True)
    view.set_view_mode(False)
    view.set_fit_to_window(False)
    view._fit_timer.stop()
    assert view.zoom == pytest.approx(fitted)


def test_an_empty_page_is_left_alone(shown):
    _graph, view = shown(tiles=())
    view.set_view_mode(True)
    fit_now(view)
    assert view.zoom == pytest.approx(1.0)
