"""Taking a whole page along: the tables on it as Excel, and a dashboard as a
PDF or a picture.

`fill_export_menu` is the menu for any page, wherever it is offered: on the
page's tab, and in the app view.

A PDF or picture of a dashboard is the page as it is on the screen, whole and
on one sheet of its own shape, with when its data was read below it. What
stands there for the mouse is left out; STALE and STOPPED are not. The PDF
holds the same picture, sharper: Qt draws a page of widgets no other way, and
its text would come out in other sizes than on the screen.
"""
from __future__ import annotations

import math
import time
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import (QBuffer, QMarginsF, QPointF, QRectF, QSizeF, Qt,
                            QTimer)
from PySide6.QtGui import (QColor, QGuiApplication, QImage, QPageSize,
                           QPainter, QPdfWriter)
from PySide6.QtWidgets import QMessageBox

from ..busy import busy
from ..table_save import TABLES_AS_EXCEL, Table, add_save_action, in_result, save

#: Room round the tiles, and the height of the line below them
MARGIN, LINE = 16.0, 26.0
#: How long a web tile may take to draw something, and how often to look
WAIT_S, LOOK_MS = 10.0, 100
#: Pixels for each one of the screen, in a picture and in a PDF
SHARP, SHARPER = 2.0, 3.0
#: Pixels of a picture, in all and on one side, and points of the longest
#: paper that every reader opens
_MOST_PIXELS, _LONGEST, _LONGEST_PAPER = 40_000_000, 32_000, 14_400


# ------------------------------------------------------------ which tables

def report_tables(graph, cache, body: str, card=None) -> list[Table]:
    """The tables a report's text shows, in its order and each once. `card` is
    given when the text is that of a report card."""
    from ..report import render
    if card is None:
        own = (render.by_label(graph, cache), render.source_by_label(graph))
        nested = render.nested_by_label(graph, cache)
    else:
        own = (render.by_wired_input(graph, cache, card.id),
               render.source_by_wired_input(graph, card.id))
        nested = render.nested_by_wired_input(graph, cache, card.id)
    found: dict = {}
    _look_through(body, *own, nested, cache, found)
    return [table for tables in found.values() for table in tables]


def _look_through(body, lookup, source, nested, cache, found: dict) -> None:
    """Every table of this text and of the report cards in it, into `found` by
    the step and the output it is of."""
    from flograph.core.app_facts import fact_name
    from flograph.core.report import app_only_lines, find_embeds
    for embed in find_embeds(app_only_lines(body, in_app=True)):
        node = source(embed.ref, embed.port)
        if node is None or fact_name(embed.ref) is not None \
                or (node.id, embed.port) in found:
            continue
        found[node.id, embed.port] = []         # a card may be in itself
        inside = nested(embed.ref, embed.port)
        if inside is not None:
            _look_through(*inside, nested, cache, found)
            continue
        value, _, problem = lookup(embed.ref, embed.port)
        if not problem:
            found[node.id, embed.port] = in_result(
                value, node.label, node,
                cache.outputs_for(node.id).get("style"))
        elif _gives_a_table(node, embed.port):
            found[node.id, embed.port] = [
                Table(node.label, lambda title: None, node)]


def _gives_a_table(node, name: str) -> bool:
    from flograph.core.ports import PortType
    port = next((port for port in node.spec.outputs
                 if not name or port.name == name), None)
    return port is not None and port.type is PortType.DATAFRAME


def dashboard_tables(scene) -> list[Table]:
    """The tables on a dashboard, from the top down and from left to right."""
    return [table for item in _in_order(scene) for table in item.tables()]


def _in_order(scene) -> list:
    return sorted(scene.tile_items.values(),
                  key=lambda item: (item.tile.rect[1], item.tile.rect[0]))


def _values(scene) -> list[tuple]:
    """The numbers on the cards of a dashboard, as (title, value)."""
    return [(item.fullscreen_title(), item.shown_value())
            for item in _in_order(scene)]


def save_tables(window, page_id: str) -> None:
    """Every table on a page, dashboard or report, in one workbook."""
    page, widget = window.graph.pages[page_id], window._dashboard_pages[page_id]
    if page.kind == "report":
        tables, also = report_tables(
            window.graph, window.engine.cache, page.body), []
    else:
        widget.scene.catch_up_all()
        tables, also = dashboard_tables(widget.scene), _values(widget.scene)
    save(window, page.title, tables, page.title, also)


# ------------------------------------------------- the page as it is to see

def save_page(window, page_id: str, ending: str) -> None:
    """A dashboard as one file, ".pdf" or ".png"."""
    page, widget = window.graph.pages[page_id], window._dashboard_pages[page_id]
    if not widget.scene.tile_items:
        window.show_status("Nothing saved: this page has nothing on it yet.",
                           8000)
        return
    path = window._save_path_for(
        page.title, ending, *(("Save page as PDF", "PDF documents (*.pdf)")
                              if ending == ".pdf" else
                              ("Save page as a picture", "Pictures (*.png)")))
    if path is None:
        return
    # a web tile draws only where it can be seen
    window.page_bar.select_page(page_id)
    widget.view.exit_fullscreen()
    widget.scene.catch_up_all()
    window.show_status(f"Saving {Path(path).name}…")
    _when_drawn(widget, lambda blank: _write(window, widget, path, blank))


def _when_drawn(widget, then) -> None:
    """Calls `then` once every web tile has drawn something, or has had its
    time, with the titles of those that haven't. Not at all if the page goes."""
    timer, until, drawn = QTimer(widget), time.monotonic() + WAIT_S, 0

    def look() -> None:
        nonlocal drawn
        web = [item for item in _in_order(widget.scene)
               if item.web_view() is not None]
        blank = [item.fullscreen_title() for item in web
                 if not item.web_view().has_drawn()]
        # seen twice: a chart that has begun to draw needs a moment more
        drawn = 0 if blank else drawn + 1
        if web and drawn < 2 and time.monotonic() < until:
            timer.start(LOOK_MS)
            return
        timer.deleteLater()
        then(blank)
    timer.setSingleShot(True)
    timer.timeout.connect(look)
    look()


def _write(window, widget, path: str, blank: list[str]) -> None:
    from flograph.engine.errors import file_words
    from flograph.engine.report_export import put_in_place

    from ..report.export import WINDOW_PATIENCE_S
    name, title = Path(path).name, _title(widget)
    try:
        with busy(window, f"Saving {name}…"):
            content = _pdf(widget, title) if path.lower().endswith(".pdf") \
                else _picture(widget)
            said = put_in_place(path, content, WINDOW_PATIENCE_S)
    except OSError as exc:
        QMessageBox.warning(window, "Not saved", file_words(exc))
        return
    finally:
        widget.scene.sync_fullscreen()      # a tile that was maximized
    if blank:
        QMessageBox.warning(
            window, "Saved with problems",
            f"Saved to {path}, but still blank: " + ", ".join(
                f"“{title}”" for title in blank)
            + ". Wait until the page shows it, and save again.")
    more = f" The tables have only the rows on screen: “{TABLES_AS_EXCEL}” " \
        "takes them whole." if _has_more(widget.scene) else ""
    window.show_status(f"Saved “{title}” to {name}.{more} {said}".rstrip(),
                       12_000)


def _title(widget) -> str:
    return widget.scene.graph.pages[widget.scene.page_id].title


def _has_more(scene) -> bool:
    return any(view.verticalScrollBar().maximum() > 0
               for item in scene.tile_items.values()
               for view in [item.table_view()] if view is not None)


def _picture(widget) -> bytes:
    buffer = QBuffer()
    buffer.open(QBuffer.WriteOnly)
    _drawn(widget, SHARP).save(buffer, "PNG")
    return bytes(buffer.data())


def _pdf(widget, title: str) -> bytes:
    picture = _drawn(widget, SHARPER)
    buffer = QBuffer()
    buffer.open(QBuffer.WriteOnly)
    writer = QPdfWriter(buffer)
    writer.setTitle(title)
    writer.setPageSize(QPageSize(
        QSizeF(picture.size()) * _points(picture.width(), picture.height()),
        QPageSize.Point, "", QPageSize.ExactMatch))
    writer.setPageMargins(QMarginsF())
    with _painting(writer) as painter:
        painter.setRenderHint(QPainter.LosslessImageRendering)
        painter.drawImage(QRectF(0, 0, writer.width(), writer.height()),
                          picture)
    return bytes(buffer.data())


def _sharpness(width: float, height: float, wanted: float) -> float:
    """`wanted`, or as much as makes a picture somebody can open."""
    return min(wanted, _LONGEST / max(width, height),
               math.sqrt(_MOST_PIXELS / (width * height)))


def _points(width: int, height: int) -> float:
    """Points of paper for a pixel of a picture: 72 for 96 of the screen."""
    return min(0.75 / SHARPER, _LONGEST_PAPER / max(width, height))


def _drawn(widget, wanted: float) -> QImage:
    """The page and the line below it, up to `wanted` times as large."""
    tiles, ground = widget.scene.tiles_rect().adjusted(
        -MARGIN, -MARGIN, MARGIN, MARGIN), widget.view.background_colour()
    below = _data_read(widget.scene)
    size = tiles.size() + QSizeF(0.0, LINE if below else 0.0)
    scale = _sharpness(size.width(), size.height(), wanted)
    image = QImage((size * scale).toSize(), QImage.Format_RGB32)
    image.fill(ground)
    with _painting(image) as painter:
        painter.setRenderHints(QPainter.Antialiasing
                               | QPainter.TextAntialiasing
                               | QPainter.SmoothPixmapTransform)
        widget.scene.draw_into(
            painter, QRectF(QPointF(), tiles.size() * scale), tiles)
        font = QGuiApplication.font()
        font.setPixelSize(max(1, round(12 * scale)))
        painter.setFont(font)
        painter.setPen(QColor("#5f6368" if ground.lightnessF() > 0.5
                              else "#b4b8bf"))
        painter.drawText(QRectF(
            MARGIN * scale, (tiles.height() - MARGIN / 2) * scale,
            (tiles.width() - 2 * MARGIN) * scale, LINE * scale),
            Qt.AlignLeft | Qt.AlignVCenter, below)
    return image


@contextmanager
def _painting(device):
    """A painter that is let go of, also when it fails."""
    painter = QPainter()
    if not painter.begin(device):
        raise OSError("The file could not be made.")
    try:
        yield painter
    finally:
        painter.end()


def _data_read(scene) -> str:
    from flograph.engine.data_read import behind
    return behind(scene.graph, scene.engine.cache, {
        item.tile.node_id for item in scene.tile_items.values()}).sentence()


# ---------------------------------------------------------------- the menu

def fill_export_menu(menu, window, page_id: str) -> None:
    """The ways to take this page along, into a menu that is about to open.
    None for the model canvas, which is no page for a reader."""
    page = window.graph.pages.get(page_id)
    if page is None or page.kind == "canvas":
        return
    add_save_action(menu, lambda: save_tables(window, page_id),
                    TABLES_AS_EXCEL)
    if page.kind == "report":
        ways = [("PDF…", window._export_report_pdf),
                ("HTML…", window._export_report_html)]
    else:
        ways = [("PDF…", lambda page: save_page(window, page, ".pdf")),
                ("Picture…", lambda page: save_page(window, page, ".png"))]
    for name, does in ways:
        menu.addAction(name).triggered.connect(
            lambda _=False, does=does: does(page_id))
