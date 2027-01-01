"""The line over a page: what is wrong with it, in one sentence, and what helps.
It is there only while something on that page is behind."""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFileDialog

from flograph import places
from flograph.core import NodeStatus, Page, Tile
from flograph.engine.errors import NodeError
from flograph.ui import files_read, mainwindow as mw, page_notice
from flograph.ui.page_notice import _Words
from flograph.ui.stopped import KINDS, Trouble
from tests.test_missing_files import TABLE, Flow

THERE = "/there/on/the/drive/Shared/Sales"
FEBRUARY, MARCH = (repr(datetime(2020, month, day, 12).timestamp())
                   for month, day in ((2, 3), (3, 4)))


@pytest.fixture
def window(qtbot, registry, tmp_path):
    """A page with sales.csv on one tile and a typed table on the other, and
    a page with only the second."""
    win = mw.MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    win.flow = flow = Flow(qtbot, registry, tmp_path, win.graph, win.engine)
    typed = flow.add("flograph.io.table", "Typed")
    flow.other = flow.add(TABLE, "Other")
    win.graph.connect(typed, "table", flow.other, "table")
    for page_id, steps in (("sales", (flow.table, flow.other)),
                           ("other", (flow.other,))):
        win.graph.add_page(Page(id=page_id, title=page_id.title()))
        for i, step in enumerate(steps):
            win.graph.add_tile(page_id, Tile(
                id=f"{page_id}{i}", node_id=step, port="table",
                rect=(i * 400, 0, 380, 300)))
    win.page_bar.select_page("sales")
    win.resize(1000, 700)
    win.show()
    qtbot.waitExposed(win)
    flow.run()
    return win


@pytest.fixture
def notice(window):
    return window.page_notice


def _line(notice):
    """What stands over the page, "" for nothing."""
    from PySide6.QtGui import QTextDocumentFragment
    notice.look()
    if not notice.trouble.isVisible():
        return ""
    return QTextDocumentFragment.fromHtml(
        notice.trouble.words.text()).toPlainText()


def _news(notice):
    return notice.news.words.text() if notice.news.isVisible() else ""


def _says(line):
    return [button.text() for button in line.buttons]


def _press(line, text):
    [button] = [b for b in line.buttons if b.text() == text]
    button.click()


def _stop(window, node_id, message="no", tb="", **about):
    for step in (node_id, *window.graph.downstream(node_id)):
        window.graph.nodes[step].dirty = True
    window.graph.set_status(node_id, NodeStatus.ERROR, message, NodeError(
        node_id=node_id, message=message, exc_type="E", formatted_tb=tb,
        about=about))


# --------------------------------------------------------- there, and gone

def test_nothing_while_all_is_well(window, notice):
    assert _line(notice) == "" and not notice.isVisible()


def test_a_file_that_is_gone_until_it_is_back(qtbot, window, notice):
    back = window.flow.lose()
    window.flow.run()
    qtbot.waitUntil(notice.isVisible, timeout=20_000)       # by itself
    said = _line(notice)
    assert said.startswith("Not refreshed: sales.csv isn't in ")
    assert " 1 of 2 tiles is still from " in said
    assert notice.trouble.words.toolTip().count("sales.csv") == 1
    assert _says(notice.trouble) == ["Choose File...", "Copy Details..."]
    back()
    window.flow.run()
    qtbot.waitUntil(lambda: not notice.isVisible(), timeout=20_000)


def test_only_on_the_page_that_shows_it(qtbot, window, notice):
    window.flow.lose()
    window.flow.run()
    qtbot.waitUntil(notice.isVisible, timeout=20_000)
    for page_id, there in (("other", False), ("sales", True), (None, False)):
        window.page_bar.select_page(page_id)
        qtbot.waitUntil(lambda: notice.isVisible() == there, timeout=20_000)


def test_a_failure_that_no_tile_of_the_page_shows(window, notice):
    alone = window.flow.add("flograph.io.read_csv", "Alone", path="x.csv")
    _stop(window, alone, kind="held", name="x.csv")
    assert _line(notice) == ""


def test_not_over_the_start_screen(qtbot, window, notice):
    _stop(window, window.flow.sort)
    assert _line(notice)
    window.show_start_screen()
    qtbot.waitUntil(lambda: not notice.isVisible(), timeout=20_000)
    window.leave_start_screen()
    qtbot.waitUntil(notice.isVisible, timeout=20_000)


def test_it_stands_still_during_a_run(window, notice, monkeypatch):
    """A step that stopped waits for its turn then, and is not red. That it
    works again is known when the run is over."""
    _stop(window, window.flow.sort)
    said = _line(notice)
    assert said
    running = [True]
    monkeypatch.setattr(type(window.engine), "active",
                        property(lambda _: running[0]))
    window.graph.set_status(window.flow.sort, NodeStatus.QUEUED)
    assert _line(notice) == said
    running[0] = False
    window.app_view.fresh.running = True        # and another run is to come
    assert _line(notice) == said
    window.app_view.fresh.running = False
    assert _line(notice) == ""


# ------------------------------------------------------------ what it says

def _trouble(window, kind, step=None, **about):
    return Trouble(kind, {"kind": kind, **about},
                   (step or window.flow.sort,), frozenset({0}))


def _what(window, trouble, page="sales"):
    return _Words(window, window.graph.pages[page], [trouble]).what(trouble)


@pytest.mark.parametrize("kind, about, said", [
    ("file", {"name": "in/sales.csv", "path": f"{THERE}/sales.csv"},
     "sales.csv isn't in …/Shared/Sales"),
    ("file", {"name": "sales.csv", "path": "/data/sales.csv"},
     "sales.csv isn't in /data"),
    ("file", {"name": r"C:\a\b\c\sales.csv", "path": r"C:\a\b\c\sales.csv"},
     r"sales.csv isn't in …\b\c"),
    ("file", {"name": "sales.csv", "path": "sales.csv"},
     "sales.csv isn't there"),
    ("file", {}, "the file for “Sorted” isn't there"),
    ("file", {"name": "m", "path": f"{THERE}/m", "why": "empty"},
     "there are no files to read in …/Sales/m"),
    ("file", {"name": "m/*.csv", "path": "/data/m/*.csv", "why": "empty"},
     "there are no files to read in /data/m"),
    ("folder", {"name": f"{THERE}/out/a.csv", "path": f"{THERE}/out"},
     "“Sorted” writes a.csv into …/Sales/out, and that folder isn't there"),
    ("folder", {"path": "/out"},
     "“Sorted” writes a file into /out, and that folder isn't there"),
    ("held", {"name": "a.xlsx", "path": "/x/a.xlsx"},
     "a.xlsx can't be opened. If it is open in another program, such as "
     "Excel, close it there and run the flow again"),
    ("unreadable", {"name": "a.xlsx", "path": "/x/a.xlsx"},
     "a.xlsx can't be read. It is empty, or not the kind of file it is taken "
     "for"),
    ("secret", {"name": "DATABASE_URL"},
     "this page needs a password or setting that this PC doesn't have: "
     "DATABASE_URL"),
    ("package", {"name": "sklearn"},
     "“Sorted” needs the package scikit-learn, which isn't installed on this "
     "PC"),
    ("column", {"name": "sold"},
     "“Sorted” needs a column called “sold”, and the data from sales.csv has "
     "none"),
    ("numbers", {"name": "sold"},
     "“Sorted” needs numbers, and “sold” in the data from sales.csv is text"),
    ("numbers", {},
     "“Sorted” needs numbers, and the data from sales.csv has text"),
    ("server", {"why": "silent", "name": "db.example"},
     "the server db.example didn't answer"),
    ("server", {"why": "login", "name": "db.example"},
     "the server db.example refused the sign-in"),
    ("server", {"why": "unreachable"},
     "the server for “Sorted” can't be reached"),
    ("memory", {}, "there wasn't enough memory. Close other programs and run "
                   "the flow again"),
    ("", {}, "“Sorted” has stopped. The Model tab shows why"),
])
def test_a_sentence_for_each(window, kind, about, said):
    assert _what(window, _trouble(window, kind, **about)) == said


def test_a_typed_column_is_not_put_down_to_the_file(window):
    """Another file would be of no help there."""
    flow = window.flow
    table = flow.add("flograph.io.table", "Targets")
    sheet = {"version": 2, "wired": ["item", "sold"], "columns": [
        {"name": name} for name in ("item", "sold", "Target")],
        "rows": [["a", "1", "45 thousand"]]}
    window.graph.set_param(table, "data", json.dumps(sheet))
    window.graph.connect(flow.table, "table", table, "table")
    last = flow.add("flograph.transform.sort", "Difference")
    window.graph.connect(table, "table", last, "table")
    trouble = _trouble(window, "numbers", last, name="Target")
    assert _what(window, trouble) == (
        "“Difference” needs numbers, and “Target” in the table “Targets” has "
        "text in it")
    words = _Words(window, window.graph.pages["sales"], [trouble])
    assert words.file(trouble) == ""
    assert window.page_notice._helps(words, trouble)[0][0] == "Copy Details..."
    from_file = _trouble(window, "numbers", last, name="sold")
    assert words.file(from_file).endswith("sales.csv")


def test_there_is_one_for_every_kind(window):
    asked = {case.values[0] if hasattr(case, "values") else case[0]
             for mark in test_a_sentence_for_each.pytestmark
             for case in mark.args[1]}
    assert asked == set(KINDS)


def test_whoever_only_reads_has_no_model_tab(window):
    window.app_view.on = True
    try:
        assert _what(window, _trouble(window, "held", name="a.xlsx")) \
            .endswith("close it there and press Refresh")
        assert _what(window, _trouble(window, "")) == (
            "“Sorted” has stopped. Whoever made this file can put that right")
    finally:
        window.app_view.on = False


def test_the_file_is_named_only_where_it_is_the_only_one(window, tmp_path):
    more = tmp_path / "more.csv"
    more.write_text("a\n1\n")
    flow = window.flow
    second = flow.add("flograph.io.read_csv", "More", path=str(more))
    join = flow.add("flograph.transform.join", "Both")
    window.graph.connect(flow.read, "table", join, "left")
    window.graph.connect(second, "table", join, "right")
    flow.run()
    assert _what(window, _trouble(window, "column", join, name="sold")) == (
        "“Both” needs a column called “sold”, and the data has none")


def test_a_tile_names_the_model_tab_only_where_there_is_one(qtbot, window):
    """What is on the pages is told anew when the app view goes on or off."""
    flow = window.flow
    window.engine.cache.evict(flow.table)
    _stop(window, flow.sort)
    window.stopped_steps.look()
    [tile] = window._dashboard_pages["sales"].scene._tiles_for(flow.table)
    tile.refresh_content()
    said = "“Sorted” stopped, so there is nothing to show here."
    assert tile._waits.text() == f"{said} The Model tab shows why."
    window.app_view.enter()
    qtbot.waitUntil(lambda: tile._waits.text() == said, timeout=20_000)
    window.app_view.leave()
    qtbot.waitUntil(lambda: tile._waits.text() != said, timeout=20_000)


def _count(window, page_id, behind):
    page = window.graph.pages[page_id]
    trouble = Trouble("", {}, (window.flow.sort,), frozenset(behind))
    words = _Words(window, page, [trouble])
    return words.line().rsplit("shows why. ")[-1].split(" still from ")[0]


def test_how_much_of_the_page(window):
    flow, graph = window.flow, window.graph
    assert _count(window, "sales", {0}) == "1 of 2 tiles is"
    assert _count(window, "sales", {0, 1}) == "The page is"
    graph.add_page(Page(id="r", kind="report", title="R",
                        body="![[Shown]] ![[Sorted]] ![[Other]]"))
    assert _count(window, "r", {0, 1}) == "2 of 3 parts of this page are"
    window.engine.cache.evict(flow.table)
    assert _count(window, "sales", {0}) == (
        "1 of 2 tiles has nothing to show.")
    line = _Words(window, graph.pages["sales"], [_trouble(window, "")]).line()
    assert line.startswith("Stopped: ")         # nothing there to be refreshed
    window.engine.cache.evict(flow.other)
    assert _count(window, "sales", {0, 1}) == "There is nothing to show yet."
    trouble = Trouble("", {}, (flow.sort,), frozenset({0, 1}))
    said = _Words(window, graph.pages["r"], [trouble]).line()
    assert said.endswith(", and 1 has nothing to show.")


def test_a_slider_or_a_picture_is_no_tile_to_be_behind(window):
    """The bar of the app view counts them no other way."""
    graph = window.graph
    for i, type_id in enumerate(("flograph.input.slider",
                                 "flograph.viz.image")):
        graph.add_tile("sales", Tile(
            id=f"more{i}", node_id=window.flow.add(type_id, f"More {i}"),
            rect=(0, 400, 200, 100)))
    assert _count(window, "sales", {0}) == "1 of 2 tiles is"
    assert _count(window, "sales", {0, 1}) == "The page is"
    window.app_view.enter()
    assert window.app_view.fresh._tiles().keys() == {
        ("sales", 0), ("sales", 1), ("other", 0)}


def test_several_are_the_first_and_how_many_more(window, notice):
    _stop(window, window.flow.sort)
    _stop(window, window.flow.other, kind="held", name="a.xlsx")
    said = _line(notice)
    assert "a.xlsx can't be opened" in said
    assert said.endswith(" There is 1 more problem on this page.")


def test_a_name_is_not_taken_for_html(window, notice):
    window.graph.set_label(window.flow.sort, "<b>&amp;")
    _stop(window, window.flow.sort)
    assert "“<b>&amp;” has stopped" in _line(notice)


# --------------------------------------------------------- secrets, the disk

def _with_password(window):
    web = window.flow.add("flograph.connect.http_request", "Web",
                          url="https://ann:Zq8-Tr4vel-91@files.example/a")
    window.graph.set_label(window.flow.sort, "Zq8-Tr4vel-91")
    return web


def test_no_password_on_the_line_nor_in_the_details(window, notice):
    _with_password(window)
    _stop(window, window.flow.sort, "no answer from ann:Zq8-Tr4vel-91@files",
          "File x\n  get('Zq8-Tr4vel-91')\nE: no")
    line = _line(notice)
    assert "has stopped" in line and "Zq8" not in line
    notice.show_details()
    text = notice._details.text.toPlainText()
    assert "no answer from" in text and "Zq8" not in text


def test_the_window_waits_for_no_disk(window, notice, monkeypatch):
    window.flow.lose()
    window.flow.run()
    asked = []
    for module, name in ((os, "stat"), (os, "scandir"), (os, "listdir"),
                         (os.path, "exists"), (os.path, "isdir"),
                         (os.path, "isfile")):
        real = getattr(module, name)

        def look(path=".", *args, _real=real, **kwargs):
            if threading.current_thread() is threading.main_thread():
                asked.append(path)
            return _real(path, *args, **kwargs)
        monkeypatch.setattr(module, name, look)
    notice._told = ()
    assert _line(notice)
    assert asked == []


# ------------------------------------------------------------- the details

def test_the_details_are_shown_before_they_are_copied(window, notice):
    window.flow.lose()
    window.flow.run()
    _stop(window, window.flow.other, "It broke",
          "\n".join(f"line {i}" for i in range(40)))
    _line(notice)
    QGuiApplication.clipboard().setText("mine")
    _press(notice.trouble, "Copy Details...")
    dialog = notice._details
    text = dialog.text.toPlainText()
    for part in ("Page: Sales", "Data read on: ", "Python ", "It broke",
                 str(window.flow.file), "Step: Sales (Read CSV)",
                 "Step: Other (Show Table)", "line 39"):
        assert part in text, part
    assert "line 20" not in text
    assert QGuiApplication.clipboard().text() == "mine"
    dialog.copy()
    assert QGuiApplication.clipboard().text() == text


# ---------------------------------------------------------- what puts it right

def test_enter_it_and_install(window, notice, monkeypatch):
    done = []
    monkeypatch.setattr(window, "_show_secrets", lambda: done.append("secret"))
    monkeypatch.setattr(window, "show_packages_for", done.append)
    _stop(window, window.flow.sort, kind="secret", name="DATABASE_URL")
    _line(notice)
    _press(notice.trouble, "Enter It...")
    _stop(window, window.flow.sort, kind="package", name="sklearn")
    _line(notice)
    _press(notice.trouble, "Install...")
    assert done == ["secret", ["scikit-learn"]]


@pytest.mark.parametrize("about, says", [
    ({"kind": "held", "name": "a.xlsx"}, []),
    ({"kind": "server", "why": "silent"}, []),
    ({}, []),
    ({"kind": "column", "name": "sold"}, ["Choose Another File..."]),
    ({"kind": "unreadable", "name": "sales"}, ["Choose File..."]),
    ({"kind": "file", "name": "no/setting/has/this.csv"}, []),
])
def test_a_button_only_where_one_helps(window, notice, about, says):
    if about.get("name") == "sales":
        about = {**about, "name": str(window.flow.file)}
    _stop(window, window.flow.sort, **about)
    _line(notice)
    assert _says(notice.trouble) == [*says, "Copy Details..."]


def test_another_file_is_chosen_and_read(qtbot, window, notice, tmp_path,
                                         monkeypatch):
    flow = window.flow
    flow.lose()
    flow.run()
    _line(notice)
    new = tmp_path / "sales_2026_02.csv"
    new.write_text("region,sold\nN,9\n")
    when = datetime(2026, 2, 4, 12).timestamp()
    os.utime(new, (when, when))
    monkeypatch.setattr(QFileDialog, "getOpenFileName",
                        lambda *_: (str(new), ""))
    _press(notice.trouble, "Choose File...")
    assert window.graph.nodes[flow.read].params["path"] == str(new)
    year = "" if datetime.now().year == 2026 else " 2026"
    qtbot.waitUntil(lambda: _news(notice) == (
        f"Now reading sales_2026_02.csv, saved on 4 February{year}."),
        timeout=20_000)
    qtbot.waitUntil(lambda: not window.graph.nodes[flow.table].dirty
                    and not notice.trouble.isVisible(), timeout=20_000)
    window.undo_stack.undo()
    assert window.graph.nodes[flow.read].params["path"] == str(flow.file)
    assert _news(notice) == ""              # it isn't so any more


# ------------------------------------------------------------------- news

def test_news_is_told_once_and_goes_when_answered(window, notice):
    done = []
    notice.say_once("a", "Saved <again>.", ("Open It", lambda: done.append(1)))
    assert _news(notice) == "Saved &lt;again&gt;."
    assert _says(notice.news) == ["Open It", "Not Now"]
    notice.say_once("a", "Saved again.")
    assert _says(notice.news) == ["Open It", "Not Now"]
    _press(notice.news, "Open It")
    assert done == [1] and not notice.isVisible()
    notice.say_once("a", "Saved again.")
    assert not notice.isVisible()


def test_news_with_choices_of_its_own(window, notice):
    done = []
    notice.say_once("a", "Two files.", [("Use That One", lambda: done.append(1)),
                                        ("Go On", None)])
    assert _says(notice.news) == ["Use That One", "Go On"]
    _press(notice.news, "Go On")
    assert not done and not notice.isVisible()


def test_news_waits_until_the_one_after_it_is_answered(window, notice):
    notice.say_once("read", "Just so you know.")
    notice.say_once("a", "First.", ("Do It", lambda: None))
    notice.say_once("b", "Second.", ("Do It", lambda: None))
    said = []
    while notice.news.isVisible():
        said.append(_news(notice))
        _press(notice.news, "Not Now")
    assert said == ["Second.", "First."]    # the other one asked for nothing


def test_news_goes_when_it_is_so_no_more(window, notice):
    notice.say_once("a", "Saved again.")
    notice.unsay("a")
    assert not notice.isVisible()
    notice.say_once("a", "Saved again.")
    assert notice.isVisible()


def test_news_is_for_whoever_makes_the_flow_too(qtbot, window, notice):
    """And with something wrong on the page, there are two lines."""
    window.page_bar.select_page(None)
    notice.say_once("a", "Saved again.")
    assert _news(notice) and not notice.trouble.isVisible()
    _stop(window, window.flow.sort)
    window.page_bar.select_page("sales")
    assert _line(notice) and _news(notice)


def test_the_next_flow_starts_with_nothing_said(window, notice):
    window.flow.lose()
    window.flow.run()
    notice.say_once("a", "Saved again.")
    assert _line(notice)
    notice.clear()
    assert not notice.isVisible() and window.stopped_steps.missing == {}
    notice.say_once("a", "Saved again.")
    assert _news(notice)


def test_from_a_newer_flograph(window, notice, monkeypatch):
    monkeypatch.setattr(places, "kind_of_folder", lambda _: "")
    monkeypatch.setattr(page_notice, "running_version", lambda _="": "0.1.34")
    for made, there in (("0.1.34", False), ("0.1.9", False), ("", False),
                        ("0.1.35", True), ("0.2", True)):
        notice.clear()
        window.graph.made_with = made
        notice.opened("/x/a.flograph")
        assert notice.isVisible() == there, made
    assert "Made with a newer flograph (0.2). This is 0.1.34" in _news(notice)


@pytest.mark.parametrize("kind, from_", [
    ("temp", "a temporary folder"), ("zip", "a zip file"),
    ("mail", "an e-mail"), ("", ""), ("downloads", "")])
def test_from_where_it_can_not_stay(window, notice, monkeypatch, kind, from_):
    monkeypatch.setattr(places, "kind_of_folder", lambda _: kind)
    notice.opened("/x/a.flograph")
    assert (f"Opened from {from_}." in _news(notice)) if from_ \
        else not notice.isVisible()
    if from_:
        assert _says(notice.news) == ["Save As...", "Not Now"]


def test_long_words_go_on_below(qtbot, window, notice):
    """On a narrow window nothing is cut off."""
    notice.say_once("a", "Two words. " * 60)
    window.page_bar.select_page("other")
    qtbot.wait(1)
    words = notice.news.words
    assert words.height() >= words.heightForWidth(words.width())
    assert files_read.short_name("a/b.csv") == "b.csv"
