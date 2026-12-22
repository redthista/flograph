"""Paint caching for widgets embedded in a scene (cards and tiles).

A QGraphicsProxyWidget repaints its whole widget — every ribbon button,
header section and cell — each time the view paints the area it covers, and
a pan paints all of it every frame. A NodeItem's own DeviceCoordinateCache
does not help: Qt caches an item's paint(), not its children's. Measured on
a canvas of Table cards (0.1.25): ~220-400 ribbon-button paints per pan
frame, and a dashboard tile drag repainted every tile on the page.

DeviceCoordinateCache on the proxy turns that into one blit per frame while
nothing inside changes. Anything that does change — a typed cell, a hover, a
caret — asks the proxy to update, which invalidates just that part of the
picture, so the widget stays live. A zoom re-renders it once at the new
scale, which keeps text sharp.

Web views (Plotly, web cards) are left uncached: Chromium draws into them
on its own schedule, and until that is shown to invalidate the picture
reliably a stale chart is worse than a slow one.

An item drawn bigger than the view is left uncached too, for as long as it is
(see `fit_caches`): Qt keeps only the part of it on screen, and shifts that
picture along on every pan instead of drawing it again.
"""
from __future__ import annotations

from PySide6.QtGui import QGuiApplication, QPixmapCache
from PySide6.QtWidgets import QGraphicsItem, QGraphicsProxyWidget

#: tile content kinds that are, or may hold, a web view
UNCACHED_KINDS = frozenset({"plotly", "generic"})


def cache_proxy(proxy: QGraphicsProxyWidget, on: bool = True) -> None:
    proxy.setData(_SUSPENDED, None)     # asked for afresh: nothing to restore
    proxy.setCacheMode(QGraphicsItem.DeviceCoordinateCache if on
                       else QGraphicsItem.NoCache)


#: QGraphicsItem.data key marking an item whose cache `fit_caches` took away,
#: so it gives back only what it took
_SUSPENDED = 0x666C6F


def fit_caches(view, on_screen: bool = False) -> None:
    """Take the picture cache off items bigger than `view` shows, and give it
    back to those that fit again.

    Qt holds a whole picture of an item that fits the viewport. Of a bigger
    one it holds the visible part, and when the item moves it shifts that
    picture and draws only the strip that came in. The shift is not in whole
    device pixels once the view is zoomed or the screen is scaled (125%,
    150%), so each one leaves see-through seams: white lines that pile up
    across the card as it is panned or dragged, until something repaints it.
    There is no asking Qt for a whole picture, so such an item is drawn
    directly. Few can be on screen at once: each is wider or taller than it.

    `on_screen` looks only at what the view shows, for a caller that cannot
    wait on a walk of the whole flow.
    """
    scene = view.scene()
    if scene is None:
        return
    size = view.viewport().size()
    zoom = view.transform().m11()
    if zoom <= 0 or size.isEmpty():
        return
    # Qt pads the picture by a couple of pixels, so just fitting is too big
    width, height = (size.width() - 4) / zoom, (size.height() - 4) / zoom
    items = view.items(view.viewport().rect()) if on_screen else scene.items()
    for item in items:
        cached = item.cacheMode() == QGraphicsItem.DeviceCoordinateCache
        if not cached and not item.data(_SUSPENDED):
            continue
        rect = item.sceneBoundingRect()
        big = rect.width() > width or rect.height() > height
        if big and cached:
            item.setData(_SUSPENDED, True)
            item.setCacheMode(QGraphicsItem.NoCache)
        elif not big and not cached:
            item.setData(_SUSPENDED, None)
            item.setCacheMode(QGraphicsItem.DeviceCoordinateCache)


#: bounds on the shared picture cache, in KB
PIXMAP_CACHE_MIN_KB = 64 * 1024
PIXMAP_CACHE_MAX_KB = 256 * 1024
#: screens' worth of 32-bit pixels the cache should hold
PIXMAP_CACHE_SCREENS = 3


def size_pixmap_cache() -> int:
    """Give every item cache in the app room to work; returns the limit (KB).

    Every DeviceCoordinateCache picture — each node, card and tile — lives
    in the one QPixmapCache, whose default is 10 MB. A busy canvas or
    dashboard is past that at once, and then the cache thrashes: each frame
    evicts the pictures the next frame needs, and every item repaints from
    scratch as if nothing were cached. Measured on a 24-tile dashboard
    (0.1.26): 488 ribbon-button paints per pan frame at 10 MB, 2 at 64 MB.

    Sized to the screens rather than to the machine: what is cached is what
    is on screen, so a few screens' worth of pixels is what the cache can
    ever usefully hold — 64 MB on a laptop, more on a 4K desk. Only ever
    raised: a limit already set higher is kept.
    """
    pixels = 0
    app = QGuiApplication.instance()
    for screen in (app.screens() if app is not None else ()):
        size = screen.size()
        ratio = screen.devicePixelRatio()
        pixels += int(size.width() * ratio) * int(size.height() * ratio)
    wanted = PIXMAP_CACHE_SCREENS * pixels * 4 // 1024
    wanted = max(PIXMAP_CACHE_MIN_KB, min(PIXMAP_CACHE_MAX_KB, wanted))
    if QPixmapCache.cacheLimit() < wanted:
        QPixmapCache.setCacheLimit(wanted)
    return QPixmapCache.cacheLimit()
