"""What the window says as it opens a flow whose names without a folder start
in another folder than its own: before the first Run, if that would write
there (ui/found_files.py). Which folder it is: test_starting_folder.py."""
from __future__ import annotations

import os
import shutil
import threading
from types import SimpleNamespace

import pandas
import pytest

from flograph import places
from flograph.core import Graph, Page, Tile, serialization
from flograph.engine import ExecutionEngine
from flograph.engine.cache_persistence import plan_project_save, write_project
from flograph.ui import in_time, mainwindow as mw
from flograph.ui.files_read import short_folder
from tests.conftest import make_node
from tests.test_places_window import (
    CSV, LONG, buttons, news, press, put, sold_by)

WRITE = "flograph.io.write_csv"

#: Two of somebody's own: one with a name of the flow in its code, and one
#: that reads nothing.
OWN = '''
NODE = {"label": "Own", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
def run(ctx):
    import os
    return {"value": os.path.exists("data/sales.csv")}
'''
TABLE = '''
NODE = {"label": "Typed", "category": "Test", "inputs": [],
        "outputs": [("table", "dataframe")]}
def run(ctx):
    import pandas
    return {"table": pandas.DataFrame({"sold": [7]})}
'''


@pytest.fixture
def months(qtbot, registry, tmp_path, monkeypatch):
    """A folder for December, with a flow of the release before that reads
    data/sales.csv, writes out.csv and shows both on a page. January's folder
    is a copy with a file of its own. `months.open()` opens the copy."""
    old, new = tmp_path / "2026-12", tmp_path / "2027-01"
    put(old / "data" / "sales.csv", 100, days_old=20)
    monkeypatch.chdir(old)
    # what is said of a flow in a temporary folder
    monkeypatch.setattr(places, "kind_of_folder", lambda _folder: "")
    graph = Graph()
    read, write = (graph.add_node(registry.instantiate(type_id))
                   for type_id in (CSV, WRITE))
    for node, label, path in ((read, "Sales", "data/sales.csv"),
                              (write, "Write", "out.csv")):
        graph.set_label(node.id, label)
        graph.set_param(node.id, "path", path)
    graph.connect(read.id, "table", write.id, "table")
    graph.add_page(Page(id="p", title="P"))
    graph.add_tile("p", Tile(id="t", node_id=read.id, port="table",
                             rect=(0, 0, 300, 200)))

    def save(starts_from=None):
        graph.place = places.place_of(graph, str(old / "f.flograph"))
        engine = ExecutionEngine(graph)
        with qtbot.waitSignal(engine.run_finished, timeout=LONG):
            engine.run_all()
        graph.starts_from = starts_from
        write_project(old / "f.flograph",
                      plan_project_save(graph, engine.cache))
        shutil.rmtree(new, ignore_errors=True)
        shutil.copytree(old, new)
        put(new / "data" / "sales.csv", 200)

    def open_(started_in, path=new / "f.flograph"):
        started_in.mkdir(exist_ok=True)
        monkeypatch.chdir(started_in)
        window = mw.MainWindow(registry)
        window.confirm_close = False
        qtbot.addWidget(window)
        assert window.open_path(str(path), confirm=False)
        qtbot.waitUntil(lambda: not window._cache_still_loading(),
                        timeout=LONG)
        window.page_bar.select_page("p")
        window.show()
        return window

    def run(window):
        window.engine.run_all()
        qtbot.waitUntil(lambda: not window.engine.active
                        and not window.engine.checking, timeout=LONG)

    def written():
        return {folder.name: sum(pandas.read_csv(folder / "out.csv")["sold"])
                for folder in (old, new)}
    save()
    return SimpleNamespace(
        old=old, new=new, read=read.id, write=write.id, graph=graph,
        elsewhere=tmp_path / "elsewhere", save=save, open=open_, run=run,
        written=written, qtbot=qtbot)


def test_a_flow_that_writes_into_another_folder_says_so_when_opened(months):
    """Before the first Run: that would write."""
    window = months.open(months.elsewhere)
    assert news(window) == (
        "Names without a folder start from {0}, and not from the folder this "
        "flow is in. “Write” changes files in {0}, and will do so beside this "
        "flow if you use those.".format(short_folder(str(months.old))))
    assert buttons(window) == ["Use Those Beside This Flow", "Show Files...",
                               "Go On"]
    months.run(window)                      # and it isn't asked twice
    assert news(window).startswith("Names without a folder start from ")
    press(window, "Use Those Beside This Flow")
    assert not window.page_notice.says("start")
    months.qtbot.waitUntil(lambda: sold_by(window, months.read) == 200,
                           timeout=LONG)
    months.run(window)
    assert months.written() == {"2026-12": 100, "2027-01": 200}
    assert not window.page_notice.says("which")
    window.undo_stack.undo()
    months.run(window)
    assert window.page_notice.says("which")


@pytest.mark.parametrize("started_in", ["old", "new", "elsewhere"])
def test_a_flow_that_writes_beside_itself_has_nothing_to_say(months,
                                                             started_in):
    """The copy, with flograph started in its folder, and the first one."""
    path = months.new if started_in == "new" else months.old
    window = months.open(getattr(months, started_in), path / "f.flograph")
    assert not news(window)
    window.graph.mark_dirty(months.read)
    months.run(window)
    assert not news(window) and window.graph.place.base == str(path)
    assert months.written() == {
        "2026-12": 100, "2027-01": 200 if path == months.new else 100}


def test_going_on_with_another_folder_is_asked_once(months):
    window = months.open(months.elsewhere)
    press(window, "Show Files...")
    months.qtbot.addWidget(window._files_read_dialog)
    assert window._files_read_dialog.isVisible()
    press(window, "Go On")                  # it is still there
    months.run(window)
    assert not news(window)
    again = months.open(months.elsewhere)
    months.run(again)
    assert not news(again)
    # the next month is another folder
    shutil.copytree(months.new, months.new.with_name("2027-02"))
    assert news(months.open(months.elsewhere, months.new.with_name("2027-02")
                            / "f.flograph")).startswith("Names without ")


def test_a_flow_that_names_another_folder_says_so_too(months):
    """Saved by this release while its names started somewhere else, and then
    copied."""
    months.save(starts_from=str(months.old))
    for started_in in (months.new, months.elsewhere):
        assert news(months.open(started_in)).startswith("Names without ")


def test_only_what_is_there_is_offered(months):
    """The flow alone was copied, or a step has one of the names in its own
    code. A flow that only reads there says nothing until it has run."""
    os.remove(months.new / "data" / "sales.csv")
    window = months.open(months.elsewhere)
    assert news(window).endswith("“Write” changes files in "
                                 f"{short_folder(str(months.old))}.")
    assert buttons(window) == ["Show Files...", "Go On"]
    window.graph.remove_node(months.write)
    months.qtbot.waitUntil(lambda: not news(window), timeout=LONG)
    put(months.new / "data" / "sales.csv", 200)
    months.graph.add_node(make_node(OWN, "user.own"))
    months.save(starts_from=str(months.old))
    window = months.open(months.elsewhere)
    assert "“Own” names data/sales.csv in a way of its own." in news(window)
    assert buttons(window) == ["Show Files...", "Go On"]


def test_unsaved_work_that_is_shown_again(months, registry):
    months.save(starts_from=str(months.old))
    window = months.open(months.old, months.old / "f.flograph")
    assert not news(window)
    window.show_unsaved_graph(serialization.load(
        str(months.new / "f.flograph"), registry), str(
            months.new / "f.flograph"), "f", "Recovered")
    window.page_bar.select_page("p")
    assert news(window).startswith("Names without a folder start from ")


def test_a_reader_is_told_as_well(months):
    months.graph.opens_as_app = True
    months.save()
    window = months.open(months.elsewhere)
    assert window.app_view.on
    press(window, "Use Those Beside This Flow")
    months.qtbot.waitUntil(lambda: sold_by(window, months.read) == 200,
                           timeout=LONG)
    # nothing on the page is read from what it writes
    assert months.written() == {"2026-12": 100, "2027-01": 100}


def test_what_only_writes_can_go_beside_the_flow(months):
    months.graph.remove_node(months.read)
    table = months.graph.add_node(make_node(TABLE, "user.table"))
    months.graph.connect(table.id, "table", months.write, "table")
    months.save(starts_from=str(months.old))
    window = months.open(months.elsewhere)
    assert buttons(window)[0] == "Write Beside This Flow"
    press(window, "Write Beside This Flow")
    assert window.graph.starts_from == ""
    os.remove(months.new / "out.csv")
    months.run(window)
    assert (months.new / "out.csv").exists()


def test_a_slow_drive_says_so_later(months, monkeypatch):
    """The window doesn't wait for it, and the line comes when it answers."""
    go, there = threading.Event(), places._there

    def slowly(path, memo=None):
        go.wait(LONG / 1000)
        return there(path, memo)
    monkeypatch.setattr(places, "_there", slowly)
    monkeypatch.setattr(in_time, "PATIENCE_S", 0.05)
    window = months.open(months.elsewhere)
    assert not news(window)
    go.set()
    months.qtbot.waitUntil(lambda: news(window).startswith("Names without "),
                           timeout=LONG)
    in_time._silent.clear()
