"""A dashboard page as a PDF and as a picture (ui/dashboard/page_export.py)."""
import pandas as pd
import pytest
from PySide6.QtGui import QColor, QImage
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QLabel, QMenu, QWidget

from flograph.core.tile_style import TileStyle
from flograph.ui.commands import RemovePageCommand, SetPageLookCommand
from flograph.ui.dashboard import page_export
from flograph.ui.inspector.plotly_view import PlotlyView
from tests.test_table_save import (  # noqa: F401 (fixtures)
    FRAME, LONG, add, add_page, add_tile, boxes, mod, show_page, window)

GREEN = QColor("#00aa44")


@pytest.fixture
def page(window, qtbot):
    """A dashboard with a table on it, on paper of a colour nothing else has."""
    sales = add(window, "flograph.viz.show_table", "Sales",
                {"table": FRAME})
    add_page(window, background=GREEN.name())
    add_tile(window, sales)
    return show_page(window, qtbot)


@pytest.fixture
def export(window, qtbot, tmp_path, monkeypatch):
    """Chooses one way of the Export menu, and gives the file back once it is
    there."""
    def carry_out(way, page_id="p1"):
        path = tmp_path / f"board.{'pdf' if way == 'PDF…' else 'png'}"
        monkeypatch.setattr(mod.QFileDialog, "getSaveFileName",
                            lambda *_: (str(path), ""))
        menu = QMenu()
        qtbot.addWidget(menu)
        page_export.fill_export_menu(menu, window, page_id)
        [action] = [a for a in menu.actions() if a.text() == way]
        action.trigger()
        qtbot.waitUntil(path.exists, timeout=LONG)
        return path
    return carry_out


def sheet_of(path):
    """(pages, the title, the size and the look of the first one) of a PDF."""
    document = QPdfDocument()
    document.load(str(path))
    size = document.pagePointSize(0)
    got = (document.pageCount(),
           document.metaData(QPdfDocument.MetaDataField.Title), size,
           document.render(0, size.toSize()))
    document.close()
    return got


def colours(picture, rect=None):
    rect = rect or picture.rect()
    return {picture.pixelColor(x, y).name()
            for x in range(rect.left(), rect.right() + 1)
            for y in range(rect.top(), rect.bottom() + 1)}


def test_a_page_as_a_pdf(window, page, export, boxes):
    pages, title, size, look = sheet_of(export("PDF…"))
    assert (pages, title) == (1, "Board")
    picture = QImage(str(export("Picture…")))   # the shape of the page itself
    assert size.width() / size.height() == pytest.approx(
        picture.width() / picture.height(), rel=0.01)
    assert len(colours(look)) > 5
    assert "Saved" in window.status_message() and not boxes


def test_a_page_as_a_picture(window, page, export, boxes):
    picture = QImage(str(export("Picture…")))
    assert picture.width() > 400 and picture.height() > 300     # sharper
    assert picture.pixelColor(0, 0) == GREEN
    assert len(colours(picture)) > 5
    assert not boxes


def test_when_the_data_was_read_stands_below(window, page, export,
                                             monkeypatch):
    before = QImage(str(export("Picture…")))
    monkeypatch.setattr(page_export, "_data_read", lambda *_: "Data read on "
                        "3 April 2026 at 07:02.")
    after = QImage(str(export("Picture…")))
    assert after.height() > before.height()
    assert after.width() == before.width()
    foot = after.rect().adjusted(0, before.height(), 0, 0)
    assert len(colours(after, foot)) > 1


def test_it_is_the_data_behind_the_tiles(window, page):
    window.engine.cache.reads.clear()
    assert page_export._data_read(page.scene) == ""     # typed, not read
    csv = add(window, "flograph.io.read_csv", "File", {"table": FRAME})
    sales = page.scene.tile_items["t1"]._node()
    window.graph.connect(csv.id, "table", sales.id, "table")
    window.engine.cache.set(csv.id, {"table": FRAME}, 0.1)
    window.engine.cache.set(sales.id, {"table": FRAME}, 0.1)
    assert page_export._data_read(page.scene).startswith("Data read on ")


def test_what_is_there_for_the_mouse_is_left_out(window, page, export):
    """The grip, the maximize button and the mark round a chosen tile. The
    tile stays chosen."""
    item = page.scene.tile_items["t1"]
    item.setSelected(True)
    item._set_hovered(True)
    picture = QImage(str(export("Picture…")))
    assert item.isSelected() and item.can_fullscreen()

    page.set_view_mode(True)            # no grip there, and nothing chosen
    window.undo_stack.push(SetPageLookCommand(
        window.graph, "p1", tile_style=TileStyle(maximize=False)))
    assert not item.can_fullscreen()
    assert QImage(str(export("Picture…"))) == picture


def test_out_of_date_is_the_truth_and_stays(window, page, export):
    before = QImage(str(export("Picture…")))
    window.graph.mark_dirty(page.scene.tile_items["t1"].tile.node_id)
    assert QImage(str(export("Picture…"))) != before


def test_a_chart_takes_no_more_room_than_its_tile(window, page, export):
    """What it has folded away lies far outside of it."""
    from matplotlib.figure import Figure

    table = QImage(str(export("Picture…"))).size()
    figure = Figure()
    figure.subplots().plot([1, 2, 4])
    chart = add(window, "flograph.viz.show_plot", "Chart",
                {"figure": figure})
    add_page(window, "p2", "Second")
    tile = add_tile(window, chart, port="figure", page_id="p2")
    assert tile.sceneBoundingRect().size() == \
        page.scene.tile_items["t1"].sceneBoundingRect().size()
    assert QImage(str(export("Picture…", "p2"))).size() == table


def test_a_maximized_tile_does_not_stand_for_the_page(window, page, export):
    note = add(window, "flograph.util.constant", "Second", {"value": 5})
    add_tile(window, note, "t2", "value", (420, 0, 200, 300))
    whole = QImage(str(export("Picture…")))
    page.scene.toggle_fullscreen("t1")
    assert page.view.fullscreen_tile is not None
    assert QImage(str(export("Picture…"))) == whole
    assert page.view.fullscreen_tile is page.scene.tile_items["t1"]


def test_a_page_out_of_sight_is_filled_first(window, page, qtbot, export):
    window.page_bar.select_page("p1")
    old = QImage(str(export("Picture…")))
    window.page_bar.select_page(None)
    sales = page.scene.tile_items["t1"]._node()
    window.engine.cache.set(sales.id, {
        "table": pd.DataFrame({"region": ["Overseas"]})}, 0.1)
    page.scene.refresh_node_tiles(sales.id)
    assert page.scene._stale_tiles
    new = QImage(str(export("Picture…")))
    assert new != old
    assert new == QImage(str(export("Picture…")))


def test_a_second_picture_has_the_new_figures(window, page, export):
    """Qt keeps a picture of its own of every tile's widget."""
    old = QImage(str(export("Picture…")))
    sales = page.scene.tile_items["t1"]._node()
    window.engine.cache.set(sales.id, {"table": FRAME.tail(1)}, 0.1)
    page.scene.refresh_node_tiles(sales.id)
    assert QImage(str(export("Picture…"))) != old


def test_a_table_with_more_than_there_is_room_for(window, page, export):
    """The file has what the screen has. It is said, with the way to all."""
    export("PDF…")
    assert "Tables as Excel" not in window.status_message()
    sales = page.scene.tile_items["t1"]._node()
    window.engine.cache.set(sales.id, {
        "table": pd.DataFrame({"n": range(500)})}, 0.1)
    page.scene.refresh_node_tiles(sales.id)
    export("Picture…")
    said = window.status_message()
    assert "rows on screen" in said and "Tables as Excel" in said


@pytest.fixture
def web(page, monkeypatch):
    """A web page on the tile, which has drawn once `draws` is a colour."""
    class Web(QWidget):
        draws = None

        def has_drawn(self):
            return self.draws is not None
    web = Web()
    monkeypatch.setattr(page.scene.tile_items["t1"], "_plotly_widget", web)
    return web


def test_it_waits_for_a_web_tile_to_draw(window, page, qtbot, tmp_path, web,
                                         export):
    from PySide6.QtCore import QTimer
    before = []

    def draw():
        before.extend(tmp_path.glob("board*"))
        web.draws = "red"
    QTimer.singleShot(300, draw)
    export("Picture…")
    assert before == []


def test_a_web_tile_that_stays_blank_is_named(window, page, qtbot, web,
                                              export, boxes, monkeypatch):
    monkeypatch.setattr(page_export, "WAIT_S", 0.2)
    export("PDF…")
    [(title, text)] = boxes
    assert "problems" in title and "“Sales”" in text and "blank" in text


def test_when_a_web_view_has_drawn(qtbot):
    """Loaded is not drawn: until then it is one colour all over."""
    view = PlotlyView()
    qtbot.addWidget(view)
    assert view.has_drawn()             # the words "run the flow"
    view.view = QLabel(view)
    view.view.setStyleSheet("background: white; color: black")
    view.view.resize(200, 100)
    view.view.show()
    view.show()
    assert not view.has_drawn()
    view._on_load_finished(True)
    assert not view.has_drawn()
    view.view.setText("A chart")
    assert view.has_drawn()
    view.view = None


def test_the_page_may_go_while_it_waits(window, page, qtbot, tmp_path, web,
                                        monkeypatch):
    path = tmp_path / "board.pdf"
    monkeypatch.setattr(mod.QFileDialog, "getSaveFileName",
                        lambda *_: (str(path), ""))
    page_export.save_page(window, "p1", ".pdf")
    window.undo_stack.push(RemovePageCommand(window.graph, "p1"))
    qtbot.wait(300)
    assert not path.exists()


def test_a_file_that_cannot_be_written(window, page, tmp_path, monkeypatch,
                                       boxes):
    path = tmp_path / "nowhere" / "board.pdf"
    monkeypatch.setattr(mod.QFileDialog, "getSaveFileName",
                        lambda *_: (str(path), ""))
    page_export.save_page(window, "p1", ".pdf")
    [(title, _)] = boxes
    assert title == "Not saved"


def test_a_model_canvas_is_no_page_to_export(window, qtbot):
    add_page(window, kind="canvas")
    menu = QMenu()
    qtbot.addWidget(menu)
    for page_id in ("p1", "gone"):
        page_export.fill_export_menu(menu, window, page_id)
    assert menu.isEmpty()


def test_an_empty_page_is_no_file(window, qtbot, boxes, monkeypatch):
    add_page(window)
    monkeypatch.setattr(mod.QFileDialog, "getSaveFileName",
                        lambda *_: pytest.fail("asked where to save nothing"))
    page_export.save_page(window, "p1", ".png")
    assert "Nothing saved" in window.status_message()


@pytest.mark.parametrize("width, height", [(400, 300), (30_000, 200),
                                           (20_000, 20_000)])
def test_a_page_of_any_size(width, height):
    """A picture that fits in memory, and paper that a reader opens."""
    for wanted in (page_export.SHARP, page_export.SHARPER):
        scale = page_export._sharpness(width, height, wanted)
        assert 0 < scale <= wanted and max(width, height) * scale <= 32_000
        assert width * height * scale ** 2 <= 41_000_000
        wide, high = width * scale, height * scale
        assert max(wide, high) * page_export._points(wide, high) <= 14_401
