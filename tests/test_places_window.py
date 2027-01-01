"""What the window says of where a flow's files are, and that it never waits
for a drive to answer. The rules are in test_places.py, runs in
test_places_runs.py."""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QFileDialog, QLabel, QLineEdit, QToolButton

from flograph import places
from flograph.core import Page, Tile
from flograph.core.docpages import WikiFolder
from flograph.places import Found, Place, Start
from flograph.ui import file_start, in_time, mainwindow as mw
from flograph.ui.canvas.image_card import NO_ANSWER, CardImage
from flograph.ui.canvas.pdf_card import CardPdf
from flograph.ui.properties.params_panel import ParamsPanel
from flograph.ui.wiki import WikiView
from tests.test_missing_files import Flow
from tests.test_pdf_nodes import build_pdf

CSV = "flograph.io.read_csv"
DUCK = "flograph.connect.duckdb_query"
IMAGE = "flograph.viz.image"

DAY = 86400.0

#: Far longer than anything here takes, on any machine.
LONG = 30000


def put(path, sold=1, days_old=0.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"region,sold\nN,{sold}\n")
    then = time.time() - days_old * DAY
    os.utime(path, (then, then))
    return str(path)


def picture(path, colour="red"):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = QImage(8, 6, QImage.Format_RGB32)
    image.fill(QColor(colour))
    assert image.save(str(path))
    return str(path)


def handed_on(tmp_path):
    """A flow that was made in one folder and stands in another."""
    return Place(str(tmp_path / "mine" / "f.flograph"),
                 (str(tmp_path / "maker"),))


# -------------------------------------------------- a drive that is asleep

class Asleep:
    """A drive or server that doesn't answer, until it does."""

    def __init__(self, root):
        self.root, self.answers = str(root), threading.Event()
        #: whether the window's own thread ever asked it for something
        self.window_asked = []

    def wait(self, path) -> None:
        if isinstance(path, (str, os.PathLike)) and os.path.abspath(
                path).startswith(self.root) and not self.answers.is_set():
            if threading.current_thread() is threading.main_thread():
                self.window_asked.append(str(path))
                raise OSError("the window would be waiting now")
            self.answers.wait(LONG / 1000)


@pytest.fixture
def asleep(tmp_path, monkeypatch):
    """What is in `tmp_path/far` is on such a drive."""
    far = Asleep(tmp_path / "far")
    drive = in_time._drive
    monkeypatch.setattr(in_time, "_drive", lambda path: (
        "far" if os.path.abspath(path).startswith(far.root) else drive(path)))
    monkeypatch.setattr(in_time, "PATIENCE_S", 0.05)

    def asking(module, name):
        real = getattr(module, name)

        def ask(path=".", *args, **kwargs):
            far.wait(path)
            return real(path, *args, **kwargs)
        monkeypatch.setattr(module, name, ask)
    for name in ("stat", "scandir", "listdir", "access"):
        asking(os, name)
    for name in ("isfile", "isdir", "exists", "samefile"):
        asking(os.path, name)
    yield far
    far.answers.set()
    in_time._silent.clear()


def test_the_window_waits_for_a_drive_once(tmp_path, asleep, qtbot):
    asked = []

    def look(path):
        asked.append(path)
        return os.path.exists(path)
    far = str(tmp_path / "far" / "a.csv")
    assert in_time.ask(far, look, far) == []
    assert in_time.silent(far) and not in_time.silent(str(tmp_path))
    in_time.PATIENCE_S = LONG       # and still it isn't waited for
    began = time.monotonic()
    assert in_time.ask(far, look, far) == []
    assert time.monotonic() - began < LONG / 1000
    assert in_time.ask(str(tmp_path), look, str(tmp_path)) == [True]
    asleep.answers.set()
    qtbot.waitUntil(lambda: not in_time.silent(far), timeout=LONG)
    assert in_time.ask(far, look, far) == [False]
    assert not asleep.window_asked


def test_an_answer_that_comes_late_is_handed_over(tmp_path, asleep, qtbot):
    class Card:
        got = None

        def take(self, answer):
            self.got = answer
            assert threading.current_thread() is threading.main_thread()
    card, gone = Card(), Card()
    far = str(tmp_path / "far")
    for each in (gone, card):
        assert in_time.ask(far, os.path.exists, far, later=each.take) == []
    del gone, each
    asleep.answers.set()
    qtbot.waitUntil(lambda: card.got is False, timeout=LONG)


# ------------------------------------------------------ Browse, file_start

@pytest.fixture
def no_last_folder():
    settings = QSettings("flograph", "flograph")
    settings.remove(file_start.LAST_FOLDER_SETTING)
    yield settings
    settings.remove(file_start.LAST_FOLDER_SETTING)


def test_a_dialog_opens_where_the_file_is(tmp_path, no_last_folder):
    place = handed_on(tmp_path)
    here = put(tmp_path / "mine" / "data" / "sales.csv")
    named = str(tmp_path / "maker" / "data" / "sales.csv")
    start = file_start.start_path
    assert start(named, place=place) == here
    assert start("data/sales.csv", place=place) == here
    assert start("data", folder=True, place=place) == os.path.dirname(here)
    # next month's, which isn't there yet
    assert start("data/march.csv", place=place) == os.path.join(
        os.path.dirname(here), "march.csv")
    assert start("out.csv", place=place, to_write=True) == str(
        tmp_path / "mine" / "out.csv")


def test_a_dialog_opens_beside_the_flow_if_a_drive_is_asleep(
        tmp_path, asleep, no_last_folder):
    far = str(tmp_path / "far" / "data" / "sales.csv")
    place = Place(str(tmp_path / "f.flograph"))
    home = os.path.expanduser("~")
    assert file_start.start_path(far, place=place) == str(tmp_path)
    assert file_start.start_path(far) == home
    no_last_folder.setValue(file_start.LAST_FOLDER_SETTING,
                            str(tmp_path / "far"))
    assert file_start.start_path("") == home
    assert file_start.start_path(far, place=Place(
        str(tmp_path / "far" / "f.flograph"))) == home
    file_start.remember(far)
    assert not asleep.window_asked


# ------------------------------------------------------------- Properties

@pytest.fixture
def panel(qtbot, registry, tmp_path):
    from PySide6.QtGui import QUndoStack

    from flograph.core import Graph
    graph, stack = Graph(), QUndoStack()
    graph.place = handed_on(tmp_path)
    panel = ParamsPanel(graph, stack)
    panel.stack = stack
    qtbot.addWidget(panel)
    panel.resize(420, 500)
    panel.show()

    def show(type_id, **params):
        node = graph.add_node(registry.instantiate(type_id))
        node.params.update(params)
        panel.set_node(node.id)
        return node
    panel.show_step = show
    yield panel
    stack.clear()


def said(panel, setting) -> str:
    line = panel.findChild(QLabel, f"param_{setting}_where")
    return "" if line.isHidden() else re.sub(
        "<[^>]*>|\N{ZERO WIDTH SPACE}", "", line.text())


def test_properties_say_where_a_file_is(panel, qtbot, tmp_path):
    here = put(tmp_path / "mine" / "data" / "sales.csv")
    node = panel.show_step(CSV, path=str(
        tmp_path / "maker" / "data" / "sales.csv"))
    row = panel._rows["path"]
    before = row.sizeHint(1).height()
    qtbot.waitUntil(lambda: said(panel, "path").startswith(
        f"Read from {here}. "), timeout=LONG)
    assert row.sizeHint(1).height() > before
    assert panel.stack.count() == 0
    wide = row.sizeHint(1).height()
    panel.resize(230, 500)              # a line of words takes more lines
    qtbot.waitUntil(lambda: row.sizeHint(1).height() > wide, timeout=LONG)
    panel.resize(420, 500)
    qtbot.waitUntil(lambda: row.sizeHint(1).height() == wide, timeout=LONG)
    # typed another, which is where it says
    edit = panel.findChild(QLineEdit, "param_path")
    edit.setText(put(tmp_path / "x.csv"))
    edit.editingFinished.emit()
    qtbot.waitUntil(lambda: not said(panel, "path"), timeout=LONG)
    assert row.sizeHint(1).height() == before
    assert node.params["path"] == str(tmp_path / "x.csv")


def test_properties_offer_the_file_beside_a_copied_flow(panel, qtbot,
                                                        tmp_path):
    named = put(tmp_path / "maker" / "sales.csv", 1)
    put(tmp_path / "mine" / "sales.csv", 2)
    node = panel.show_step(CSV, path=named)
    qtbot.waitUntil(lambda: "There is also a sales.csv" in said(panel, "path"),
                    timeout=LONG)
    line = panel.findChild(QLabel, "param_path_where")
    line.linkActivated.emit(re.search('href="(.*?)"', line.text())[1])
    assert node.params["path"] == "sales.csv"
    qtbot.waitUntil(lambda: not said(panel, "path"), timeout=LONG)
    panel.stack.undo()
    assert node.params["path"] == named


def test_properties_of_a_name_that_starts_somewhere_else(panel, qtbot,
                                                         tmp_path):
    """Where names start from is one thing for the whole flow. This step alone
    can be given the whole path of the other file."""
    put(tmp_path / "start" / "sales.csv", 1)
    beside = put(tmp_path / "mine" / "sales.csv", 2)
    panel._graph.place = Place(
        str(tmp_path / "mine" / "f.flograph"),
        start=Start(str(tmp_path / "mine"), str(tmp_path / "start")))
    node = panel.show_step(CSV, path="sales.csv")
    qtbot.waitUntil(lambda: said(panel, "path") == (
        f"Read from {tmp_path / 'start'}. There is also a sales.csv beside "
        "this flow. Use that one"), timeout=LONG)
    line = panel.findChild(QLabel, "param_path_where")
    line.linkActivated.emit(re.search('href="(.*?)"', line.text())[1])
    assert node.params["path"] == beside
    qtbot.waitUntil(lambda: not said(panel, "path"), timeout=LONG)
    panel.stack.undo()
    assert node.params["path"] == "sales.csv"


def test_an_old_flow_goes_on_from_the_folder_it_started_in(
        window, tmp_path, monkeypatch):
    """Its file says nothing of that. What it reads is what it read, whatever
    lies beside it, and the next save writes the folder down."""
    flow, graph = window.flow, window.graph
    named = put(tmp_path / "start" / "sales.csv", 1, days_old=5)
    put(window.here, 2)
    graph.set_param(flow.read, "path", "sales.csv")
    graph.starts_from = None
    monkeypatch.chdir(tmp_path / "start")
    window._stand_at(graph, str(tmp_path / "mine" / "f.flograph"))
    flow.run()
    assert sold(window) == 1
    assert places.start_to_note(graph) == os.path.dirname(named)
    assert "There is also a sales.csv beside this flow" in news(window)
    press(window, "Use Those Beside This Flow")
    assert places.start_to_note(graph) == ""
    flow.run()
    assert sold(window) == 2
    window.undo_stack.undo()
    flow.run()
    assert sold(window) == 1


def test_an_exported_workflow_says_where_its_names_start(
        window, tmp_path, monkeypatch):
    """As a saved flow does. Without it the file would be one from before."""
    named = put(tmp_path / "start" / "sales.csv")
    window.graph.set_param(window.flow.read, "path", "sales.csv")
    window.graph.starts_from = None
    monkeypatch.chdir(tmp_path / "start")
    window._stand_at(window.graph, str(tmp_path / "mine" / "f.flograph"))
    path = tmp_path / "f.flowf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *_args: (str(path), ""))
    assert window._export_workflow()
    assert json.loads(path.read_text("utf-8"))["graph"][
        "starts_from"] == os.path.dirname(named)


def test_properties_of_a_step_that_names_its_files_in_a_text(
        panel, qtbot, tmp_path):
    old = str(tmp_path / "gone")
    text = f"a = {old}/a.csv\nb = {old}/b.csv\nc = ${{x}}/c.csv"
    node = panel.show_step(DUCK, files=text)
    qtbot.wait(200)
    assert not said(panel, "files")     # there is nothing to say
    a, b = (put(tmp_path / "mine" / f"{name}.csv") for name in "ab")
    panel.set_node(node.id)
    qtbot.waitUntil(lambda: b in said(panel, "files"), timeout=LONG)
    assert a in said(panel, "files")
    line = panel.findChild(QLabel, "param_files_where")
    line.linkActivated.emit("1")
    assert node.params["files"] == text.replace(f"{old}/b.csv", "b.csv")


def test_properties_of_a_file_on_a_drive_that_is_asleep(
        panel, qtbot, tmp_path, asleep, monkeypatch, no_last_folder):
    far = str(tmp_path / "far" / "sales.csv")
    panel.show_step(CSV, path=far)
    opened = []
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (
        opened.append(args[2]) or (far, "")))
    panel.findChild(QToolButton, "param_path_browse").click()
    assert opened == [str(tmp_path / "mine")]
    assert not asleep.window_asked


# ------------------------------------------------------------------- cards

@pytest.mark.parametrize("kind", ["picture", "pdf"])
def test_a_card_finds_its_file_by_the_flow(tmp_path, kind):
    path = tmp_path / "mine" / "in" / ("a.png" if kind == "picture" else "a.pdf")
    if kind == "picture":
        picture(path)
        card, more = CardImage(lambda: None), ("Fit", True, 1.0)
    else:
        path.parent.mkdir(parents=True)
        path.write_bytes(build_pdf(["one"]))
        card, more = CardPdf(lambda: None), ("Fit", 1.0, 1, "")
    place = handed_on(tmp_path)
    for source in (f"in/{path.name}", str(tmp_path / "maker" / "in"
                                          / path.name)):
        card.set_source(source, *more)
        assert not card.has_content()
        card.set_source(source, *more, place)
        assert card.has_content() and not card.error
    card.set_source("", *more, place)


@pytest.mark.parametrize("kind", ["picture", "pdf"])
def test_a_card_on_a_drive_that_is_asleep(tmp_path, asleep, qtbot, kind):
    path, drawn = tmp_path / "far" / "a.pdf", []
    asleep.answers.set()
    path.parent.mkdir()
    if kind == "picture":
        path = path.with_suffix(".png")
        picture(path)
        card, more = CardImage(lambda: drawn.append(1)), ("Fit", True)
    else:
        path.write_bytes(build_pdf(["one"]))
        card, more = CardPdf(lambda: drawn.append(1)), ("Fit",)
    asleep.answers.clear()
    card.set_source(str(path), *more)
    assert card.error == NO_ANSWER and not card.has_content()
    assert not asleep.window_asked
    asleep.answers.set()
    qtbot.waitUntil(card.has_content, timeout=LONG)
    assert drawn and not card.error
    card.set_source("", *more)


def test_a_wiki_finds_its_folder_by_the_flow(qtbot, tmp_path):
    notes = tmp_path / "mine" / "notes"
    notes.mkdir(parents=True)
    (notes / "Home.md").write_text("# Hello there\n")
    place = handed_on(tmp_path)
    for named in ("notes", str(tmp_path / "maker" / "notes")):
        view = WikiView(ask=lambda: WikiFolder(named, place=place))
        qtbot.addWidget(view)
        assert "Hello there" in view.browser.toPlainText()


def test_a_wiki_on_a_drive_that_is_asleep(qtbot, tmp_path, asleep):
    notes = tmp_path / "far" / "notes"
    asleep.answers.set()
    notes.mkdir(parents=True)
    (notes / "Home.md").write_text("# Hello there\n")
    asleep.answers.clear()
    view = WikiView(folder=str(notes), editable=True)
    qtbot.addWidget(view)
    assert "doesn't answer" in view.browser.toPlainText()
    view.look_again()
    assert not asleep.window_asked
    asleep.answers.set()
    qtbot.waitUntil(lambda: "Hello there" in view.browser.toPlainText(),
                    timeout=LONG)


# -------------------------------------------------------- the page says so

@pytest.fixture
def window(qtbot, registry, tmp_path):
    """A window with a flow that was made in one folder, with sales.csv beside
    it, and whose page is in front. `window.moves()` hands it on."""
    window = mw.MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    path = tmp_path / "maker" / "sales.csv"
    put(path, 5, days_old=10)
    window.graph.place = Place(str(tmp_path / "maker" / "f.flograph"))
    window.flow = flow = Flow(qtbot, registry, tmp_path, window.graph,
                              window.engine)
    window.graph.set_param(flow.read, "path", str(path))
    window.graph.add_page(Page(id="sales", title="Sales"))
    window.graph.add_tile("sales", Tile(id="t", node_id=flow.table,
                                        port="table", rect=(0, 0, 380, 300)))
    window.page_bar.select_page("sales")
    window.resize(1000, 700)
    window.show()
    flow.run()

    def moves():
        window.graph.place = handed_on(tmp_path)
    window.moves = moves
    window.here = tmp_path / "mine" / "sales.csv"
    return window


def news(window) -> str:
    line = window.page_notice.news
    return html.unescape(line.words.text()) if line.isVisible() else ""


def buttons(window) -> list[str]:
    return [button.text() for button in window.page_notice.news.buttons]


def press(window, text) -> None:
    [button] = [each for each in window.page_notice.news.buttons
                if each.text() == text]
    button.click()


def sold(window) -> int:
    return sold_by(window, window.flow.read)


def sold_by(window, node_id) -> int:
    table = window.engine.cache.outputs_for(node_id).get("table")
    return 0 if table is None else int(table["sold"].sum())


def test_the_page_says_the_first_time_where_a_file_is(qtbot, window):
    assert not news(window)
    os.renames(window.graph.nodes[window.flow.read].params["path"],
               window.here)
    window.moves()
    assert window.flow.run() == []
    assert news(window).startswith(f"Sales is read from {window.here}. ")
    assert buttons(window) == ["Show Files...", "OK"]
    press(window, "OK")
    put(window.here, 8)
    assert window.flow.read in window.flow.run()
    assert not news(window)


def test_the_page_says_in_one_go_that_all_files_are_elsewhere(
        qtbot, window, tmp_path):
    old = window.graph.nodes[window.flow.read].params["path"]
    os.renames(old, window.here)
    window.moves()
    for name in ("costs", "staff", "stock"):
        put(tmp_path / "mine" / f"{name}.csv")
        window.flow.add(CSV, name, path=old.replace("sales", name))
    window.flow.run()
    assert news(window).startswith(
        "4 files are not where this flow names them, and are read from "
        "beside it: ")
    assert news(window).endswith(" and 1 more.")
    press(window, "Show Files...")
    dialog = window._files_read_dialog
    qtbot.addWidget(dialog)
    assert dialog.isVisible() and len(dialog.files) == 4


def test_the_page_asks_which_of_two_files_is_meant(qtbot, window):
    """A folder copied from last year."""
    old = window.graph.nodes[window.flow.read].params["path"]
    put(window.here, 9)
    window.moves()
    assert window.flow.run() == [] and sold(window) == 5
    assert "There is also a sales.csv beside this flow" in news(window)
    assert buttons(window) == [
        "Use Those Beside This Flow", "Choose File...", "Go On"]
    window.flow.run()
    press(window, "Use Those Beside This Flow")
    qtbot.waitUntil(lambda: sold(window) == 9, timeout=LONG)
    assert window.graph.nodes[window.flow.read].params["path"] == "sales.csv"
    window.undo_stack.undo()
    assert window.graph.nodes[window.flow.read].params["path"] == old


def test_the_page_offers_a_file_that_only_has_the_name(qtbot, window,
                                                       tmp_path):
    os.remove(window.graph.nodes[window.flow.read].params["path"])
    window.graph.place = Place(str(tmp_path / "mine" / "f.flograph"))
    put(window.here, 9)
    assert window.flow.run() == [] and sold(window) == 5
    assert "It is not read unless you choose it" in news(window)
    press(window, "Use That One")
    qtbot.waitUntil(lambda: sold(window) == 9, timeout=LONG)


def test_an_older_file_here_is_no_file(qtbot, window, monkeypatch):
    told = []
    monkeypatch.setattr(window, "show_status",
                        lambda text, *_: told.append(text))
    os.remove(window.graph.nodes[window.flow.read].params["path"])
    put(window.here, 123456, days_old=40)
    window.moves()
    assert window.flow.run() == [] and sold(window) == 5
    line = window.page_notice.trouble
    qtbot.waitUntil(line.isVisible, timeout=LONG)
    assert "sales.csv isn" in line.words.text()
    assert "The one beside this flow is older (saved on " in news(window)
    assert buttons(window) == ["Use the Older File", "Choose File...",
                               "Not Now"]
    assert "its last result was kept" in told[-1]
    press(window, "Use the Older File")
    qtbot.waitUntil(lambda: sold(window) == 123456, timeout=LONG)
    qtbot.waitUntil(lambda: not window.engine.active, timeout=LONG)
    assert window.graph.nodes[window.flow.read].params["path"] == "sales.csv"
    assert not window.page_notice.says("older")
    qtbot.waitUntil(lambda: not line.isVisible(), timeout=LONG)


def test_the_page_stops_saying_so_once_a_newer_one_is_there(qtbot, window):
    os.remove(window.graph.nodes[window.flow.read].params["path"])
    put(window.here, 123456, days_old=40)
    window.moves()
    window.flow.run()
    assert window.page_notice.says("older")
    put(window.here, 7)
    assert window.flow.read in window.flow.run()
    assert sold(window) == 7 and not window.page_notice.says("older")


def test_a_flow_with_all_its_files_on_a_drive_that_is_asleep(
        qtbot, registry, window, tmp_path, asleep):
    """Opened, looked at and run: the window never asks for one of them."""
    far, flow, graph = str(tmp_path / "far"), window.flow, window.graph
    graph.set_param(flow.read, "path", f"{far}/sales.csv")
    for i, (type_id, setting, name) in enumerate((
            (IMAGE, "path", "logo.png"),
            ("flograph.viz.pdf_viewer", "path", "a.pdf"),
            ("flograph.viz.markdown_wiki", "folder", "notes"),
            ("flograph.input.file_pick", "value", "pick.csv"))):
        node = flow.add(type_id, name, **{setting: f"{far}/{name}"})
        graph.add_tile("sales", Tile(
            id=name, node_id=node, port=graph.nodes[node].spec.outputs[0].name
            if graph.nodes[node].spec.outputs else "",
            rect=(400 * i, 320, 380, 300)))
    window.grab()
    for node_id in list(graph.nodes):
        window.params_panel.set_node(node_id)
        window._image_node_links_a_file(node_id)
    window.engine.run_all()
    window.page_bar.select_page(None)
    window.grab()
    qtbot.wait(300)                 # what waits for an answer goes on asking
    window.engine.cancel()
    assert not asleep.window_asked
    asleep.answers.set()
    qtbot.waitUntil(lambda: not window.engine.active
                    and not window.engine.abandoned_nodes, timeout=LONG)


def test_results_that_were_saved_are_still_good_elsewhere(
        qtbot, registry, tmp_path, monkeypatch):
    """Saved with its results, moved with its files, and opened: nothing has
    to run, and the file named before is still what the setting says."""
    monkeypatch.setenv("FLOGRAPH_ASK", "off")       # about a file from outside
    maker, mine = tmp_path / "maker", tmp_path / "mine"
    named = put(maker / "data" / "sales.csv", 5, days_old=10)
    window = mw.MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    flow = Flow(qtbot, registry, tmp_path, window.graph, window.engine)
    window.graph.set_param(flow.read, "path", named)
    window._project_path = str(maker / "f.flograph")
    window.graph.place = Place(window._project_path)
    flow.run()

    def save():
        window._save()
        qtbot.waitUntil(lambda: window._cache_save_signals is None,
                        timeout=LONG)
    save()
    maker.rename(mine)
    before = (mine / "f.flograph").read_bytes()
    assert window.open_path(str(mine / "f.flograph"), confirm=False)
    qtbot.waitUntil(lambda: not window._cache_still_loading(), timeout=LONG)
    assert window.graph.saved_in == [str(maker)]
    assert flow.run() == [] and sold_by(window, flow.read) == 5
    assert window.graph.nodes[flow.read].params["path"] == named
    assert window.undo_stack.isClean()
    assert (mine / "f.flograph").read_bytes() == before
    save()          # and it can go on to the next, who gets it from here
    mine.rename(tmp_path / "next")
    assert window.open_path(str(tmp_path / "next" / "f.flograph"),
                            confirm=False)
    qtbot.waitUntil(lambda: not window._cache_still_loading(), timeout=LONG)
    assert flow.run() == []


def test_an_old_flow_saved_as_a_copy_for_somebody_else(
        qtbot, registry, tmp_path, monkeypatch):
    """Its file says nothing of the folder it is from. The copy does: its
    paths begin with that folder."""
    named = put(tmp_path / "maker" / "sales.csv", 5, days_old=10)
    window = mw.MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    flow = Flow(qtbot, registry, tmp_path, window.graph, window.engine)
    window.graph.set_param(flow.read, "path", named)
    window._project_path = str(tmp_path / "maker" / "f.flograph")
    window.graph.place = Place(window._project_path)
    copy = tmp_path / "mine" / "f.flograph"
    put(copy.with_name("sales.csv"), 9)
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *_args, **_more: (str(copy), ""))
    window._save_as()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=LONG)
    assert window.graph.saved_in == [str(tmp_path / "maker")]
    assert (window.graph.place.flow, window.graph.place.was) == (
        str(copy), (str(tmp_path / "maker"),))
    os.remove(named)
    flow.run()
    assert sold_by(window, flow.read) == 9


def test_a_card_shows_the_picture_that_its_step_read(window, tmp_path,
                                                     monkeypatch):
    """There is one of that name beside the flow too."""
    working = picture(tmp_path / "start" / "logo.png", "red")
    monkeypatch.chdir(tmp_path / "start")
    node_id = window.flow.add(IMAGE, "Logo", path="logo.png")
    window.graph.place = Place(
        str(window.here.with_name("f.flograph")),
        start=Start(str(window.here.parent), str(tmp_path / "start")))
    window.graph.add_tile("sales", Tile(id="logo", node_id=node_id,
                                        port="", rect=(400, 0, 200, 200)))
    window.flow.run()
    picture(tmp_path / "mine" / "logo.png", "blue")
    window.flow.run()
    item = window.scene.node_items[node_id]
    tile = window._dashboard_pages["sales"].scene.tile_items["logo"]
    for card in (item._place(), tile._place()):
        assert places.here("logo.png", card) == Found(
            "logo.png", other=str(tmp_path / "mine" / "logo.png"))
    assert os.path.abspath(window._image_file(item.node)) == working


def test_a_picture_is_copied_and_embedded_from_where_it_is(window, tmp_path):
    here = picture(tmp_path / "mine" / "logo.png")
    window.moves()
    node_id = window.flow.add(IMAGE, "Logo", path=str(
        tmp_path / "maker" / "logo.png"))
    window.page_bar.select_page(None)
    window.view.centerOn(window.scene.node_items[node_id])
    window.grab()                       # somebody right-clicks its card
    assert window._image_node_links_a_file(node_id)
    assert window._node_picture(node_id) == ("source", here)
    window._embed_node_image(node_id)
    assert window.graph.nodes[node_id].params["path"].startswith("data:image")
    assert not window._image_node_links_a_file(node_id)
