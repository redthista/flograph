"""A card bigger than the view pans and drags without leaving seams in it.

Qt shifts the cached picture of such an item instead of redrawing it, and
the shift is not in whole device pixels (see ui/proxy_cache.fit_caches).
"""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QGraphicsItem, QGraphicsScene, QWidget

from flograph.ui.canvas.base_view import ZoomPanGraphicsView
from flograph.ui.proxy_cache import cache_proxy, fit_caches

CACHED = QGraphicsItem.DeviceCoordinateCache
FILL = QColor("#206040")


class Flat(QWidget):
    """One solid colour, so any other pixel inside it is a seam."""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(event.rect(), FILL)
        painter.end()


@pytest.fixture
def make(qtbot):
    def build(width, height, zoom=1.0, cache=True):
        scene = QGraphicsScene(-3000, -3000, 6000, 6000)
        widget = Flat()
        widget.resize(width, height)
        proxy = scene.addWidget(widget)
        proxy.setPos(-width / 2, -height / 2)
        cache_proxy(proxy, cache)
        view = ZoomPanGraphicsView(scene)
        view._keep = scene
        qtbot.addWidget(view)
        view.resize(640, 480)
        view.scale(zoom, zoom)
        view.centerOn(0, 0)
        view.show()
        qtbot.waitExposed(view)
        return view, proxy
    return build


def _seams(view) -> int:
    """Pixels of the middle of the view that are not the card's colour."""
    image = view.viewport().grab().toImage().convertToFormat(
        QImage.Format_RGB32)
    ratio = image.devicePixelRatio()
    margin = int(60 * ratio)
    return sum(
        image.pixelColor(x, y) != FILL
        for y in range(margin, image.height() - margin, 7)
        for x in range(margin, image.width() - margin))


@pytest.mark.parametrize("move", ["pan", "drag"])
def test_no_seams_in_a_card_bigger_than_the_view(qtbot, make, move):
    view, proxy = make(900, 700, zoom=1.82)
    qtbot.waitUntil(lambda: proxy.cacheMode() == QGraphicsItem.NoCache)
    for step in range(24):
        dx, dy = 0.8 * (1 + step % 3), 0.8 * (step % 2)
        if move == "pan":
            view._pan_view(dx, dy)
        else:
            proxy.moveBy(dx / view.zoom, dy / view.zoom)
        assert _seams(view) == 0


def test_a_card_that_fits_keeps_its_picture(qtbot, make):
    view, proxy = make(300, 200)
    fit_caches(view)
    assert proxy.cacheMode() == CACHED


def test_the_picture_comes_back_when_the_card_fits_again(qtbot, make):
    view, proxy = make(500, 370)
    fit_caches(view)
    assert proxy.cacheMode() == CACHED
    view.set_zoom(1.82)
    qtbot.waitUntil(lambda: proxy.cacheMode() == QGraphicsItem.NoCache)
    view.set_zoom(1.0)
    qtbot.waitUntil(lambda: proxy.cacheMode() == CACHED)


def test_a_card_grown_since_is_caught_by_the_press(qtbot, make):
    view, proxy = make(300, 200)
    qtbot.wait(100)
    proxy.widget().resize(900, 700)
    qtbot.mousePress(view.viewport(), Qt.MiddleButton)
    assert proxy.cacheMode() == QGraphicsItem.NoCache
    qtbot.mouseRelease(view.viewport(), Qt.MiddleButton)


def test_one_never_cached_is_not_given_a_picture(qtbot, make):
    view, proxy = make(900, 700, cache=False)
    fit_caches(view)
    view.set_zoom(0.3)
    fit_caches(view)
    assert proxy.cacheMode() == QGraphicsItem.NoCache
