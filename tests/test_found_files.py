"""The line over a page about files that are not where the flow names them
(ui/found_files.py): one for all of them, with one answer, and only for as long
as it is so."""
from __future__ import annotations

import os
import re
import shutil

import pytest
from PySide6.QtWidgets import QLabel

from flograph.core import Page, Tile
from flograph.core.serialization import graph_from_dict, graph_to_dict
from flograph.engine.scheduler import SourceCheck
from flograph.places import Place, Start
from flograph.ui import files_read, mainwindow as mw, page_notice
from flograph.ui.properties.params_panel import ParamsPanel
from tests.conftest import make_node
from tests.test_missing_files import Flow, _calls
from tests.test_places_window import (
    CSV, DUCK, LONG, buttons, news, press, put, sold_by)

WRITE = "flograph.io.write_csv"

#: Hands on what it is given once there is a file "go" beside the flow.
WAITS = '''
NODE = {"label": "Waits", "category": "Test",
        "inputs": [("a", "any")], "outputs": [("value", "any")]}
PARAMS = [{"name": "until", "type": "string", "default": ""}]
def run(ctx, a):
    import os, time
    while not os.path.exists(ctx.params["until"]):
        ctx.check_cancelled()
        time.sleep(0.01)
    return {"value": a}
'''


class Made:
    """A flow in the folder "maker" that reads four files, brings the first to
    a file of its own and reads that again, with all of it on a page."""

    def __init__(self, qtbot, registry, tmp_path, there=("a", "b", "c", "d")):
        self.window = window = mw.MainWindow(registry)
        window.confirm_close = False
        qtbot.addWidget(window)
        self.qtbot, self.graph = qtbot, window.graph
        self.maker, self.mine = tmp_path / "maker", tmp_path / "mine"
        self.flow = flow = Flow(qtbot, registry, tmp_path, self.graph,
                                window.engine)
        for node_id in list(self.graph.nodes):
            self.graph.remove_node(node_id)
        self.graph.place = Place(str(self.maker / "f.flograph"))
        self.reads = {name: flow.add(CSV, name, path=put(
            self.maker / "data" / f"{name}.csv", 1, days_old=40))
            for name in there}
        self.graph.add_page(Page(id="p", title="P"))
        for name, node_id in self.reads.items():
            self.show(name, node_id)
        window.page_bar.select_page("p")
        window.resize(1000, 700)
        window.show()

    def show(self, name, node_id, port="table"):
        self.graph.add_tile("p", Tile(id=name, node_id=node_id, port=port,
                                      rect=(0, 0, 300, 200)))

    def totals(self):
        """What a writes, and the step that reads it."""
        path = self.maker / "out" / "totals.csv"
        path.parent.mkdir()
        self.keep = self.flow.add(WRITE, "Keep", path=str(path))
        self.graph.connect(self.reads["a"], "table", self.keep, "table")
        self.run()
        self.again = self.flow.add(CSV, "Again", path=str(path))
        self.show("again", self.again)

    def run(self):
        return self.flow.run()

    def copied(self, *names, sold=2):
        """The folder is copied, and the files in it are newer ones."""
        self.run()
        for name in names or self.reads:
            put(self.mine / "data" / f"{name}.csv", sold)
        if (self.maker / "out").is_dir():
            shutil.copytree(self.maker / "out", self.mine / "out")
        self.graph.place = Place(str(self.mine / "f.flograph"),
                                 (str(self.maker),))

    def idle(self):
        self.qtbot.waitUntil(lambda: not self.window.engine.active
                             and not self.window.engine.pending_request,
                             timeout=LONG)

    def path(self, node_id):
        return self.graph.nodes[node_id].params["path"]

    @property
    def paths(self):
        return {node.label: node.params["path"]
                for node in self.graph.nodes.values()}


@pytest.fixture
def made(qtbot, registry, tmp_path):
    return Made(qtbot, registry, tmp_path)


# ------------------------------------------------- one line for all of them

def test_a_copied_folder_is_one_question(made):
    """However many files there are, and however many steps read each."""
    twice = made.flow.add(CSV, "a too", path=made.path(made.reads["a"]))
    made.copied()
    assert made.run() == []
    said = news(made.window)
    assert said.startswith("4 files are read from ")
    assert said.endswith("maker{}data. There are files with the same names "
                         "beside this flow.".format(os.sep))
    assert buttons(made.window) == ["Use Those Beside This Flow",
                                    "Show Files...", "Go On"]
    before = made.paths
    count = made.window.undo_stack.count()
    press(made.window, "Use Those Beside This Flow")
    assert made.paths == {name: f"data/{name[0]}.csv" for name in before}
    assert made.window.undo_stack.count() == count + 1
    made.idle()
    assert [sold_by(made.window, step) for step in
            (*made.reads.values(), twice)] == [2] * 5
    made.qtbot.waitUntil(lambda: news(made.window) == "Now reading the 4 "
                         "files beside this flow.", timeout=LONG)
    made.run()
    assert "same names" not in news(made.window)
    made.window.undo_stack.undo()
    assert made.paths == before


def test_go_on_is_for_all_of_them_too(made):
    made.copied("a", "b", "c")
    made.run()
    assert news(made.window).startswith("3 files are read from ")
    press(made.window, "Go On")
    made.run()
    assert not news(made.window)
    put(made.mine / "data" / "d.csv", 3)        # that one nobody was asked
    made.run()
    assert news(made.window).startswith("d is read from ")
    assert buttons(made.window) == [
        "Use Those Beside This Flow", "Choose File...", "Go On"]


def test_go_on_is_remembered_for_the_two_files(made):
    """On this PC, also when the flow is opened again."""
    made.copied("a", "b")
    made.run()
    press(made.window, "Go On")
    copy = graph_from_dict(graph_to_dict(made.graph), made.window.registry)
    copy.place = made.graph.place
    made.window._replace_graph(copy)
    made.window.page_bar.select_page("p")
    made.run()
    assert not news(made.window)
    made.graph.place = Place(str(made.mine.parent / "third" / "f.flograph"),
                             made.graph.place.was)
    put(made.mine.parent / "third" / "data" / "a.csv", 3)
    made.run()
    assert news(made.window).startswith("a is read from ")


def test_the_question_is_still_there_after_a_look_at_the_files(made):
    made.copied()
    made.run()
    said = news(made.window)
    press(made.window, "Show Files...")
    dialog = made.window._files_read_dialog
    made.qtbot.addWidget(dialog)
    assert len(dialog.tree.selectedItems()) == 4
    assert news(made.window) == said


def test_files_that_only_have_the_name_are_one_question_too(made):
    """A flow that remembers no folder."""
    made.copied()
    made.graph.place = Place(made.graph.place.flow)
    shutil.rmtree(made.maker)
    made.run()
    assert news(made.window) == (
        "4 files are not where this flow names them. There are files with the "
        "same names beside it: a.csv, b.csv, c.csv and 1 more. They are not "
        "read unless you choose them.")
    press(made.window, "Use Those")
    made.idle()
    assert set(made.paths.values()) == {f"data/{n}.csv" for n in "abcd"}
    assert sold_by(made.window, made.reads["d"]) == 2


def test_all_that_lies_in_the_old_folder_goes_along(made):
    """Or half of the page would go on showing last year. A file that isn't
    beside the flow is missing then, and the page says so."""
    made.copied("a", "b", "c")
    made.run()
    press(made.window, "Use Those Beside This Flow")
    made.idle()
    assert made.path(made.reads["d"]) == "data/d.csv"
    made.run()
    line = made.window.page_notice.trouble
    made.qtbot.waitUntil(line.isVisible, timeout=LONG)
    assert "d.csv isn" in line.words.text()


def test_a_folder_named_in_another_way_stands_in_the_way(made):
    """Nothing is changed by half: not where a variable, or somebody's own
    code, goes on naming the folder."""
    made.totals()
    made.copied()
    names = made.flow.add("flograph.util.variables", "Names",
                          assignments=f"base = {made.maker}")
    made.graph.set_param(made.keep, "path", "${base}/out/totals.csv")
    made.run()
    assert "Use Those Beside This Flow" not in buttons(made.window)
    assert news(made.window).endswith(
        "Those beside this flow can't be used in one go: “Names” names that "
        "folder in a way of its own.")
    made.graph.set_param(names, "assignments", f"base = {made.mine}")
    made.run()
    assert "Use Those Beside This Flow" in buttons(made.window)


def test_a_folder_that_a_control_names_comes_along(made):
    """The control is changed, and so is all that goes by it."""
    pick = made.flow.add("flograph.input.file_pick", "Pick", variable="sales",
                         value=made.path(made.reads["a"]))
    made.graph.set_param(made.reads["a"], "path", "${sales}")
    made.copied()
    made.run()
    press(made.window, "Use Those Beside This Flow")
    made.idle()
    assert made.graph.nodes[pick].params["value"] == "data/a.csv"
    made.run()
    assert sold_by(made.window, made.reads["a"]) == 2
    assert not made.window.page_notice.says("which")


def test_two_files_never_become_one(made):
    """This month and last month, in a folder that is copied every month."""
    here, last = made.mine.parent / "march", made.mine.parent / "january"
    made.run()
    for folder, sold in ((last, 1), (made.maker, 2), (here, 3)):
        put(folder / "sales.csv", sold)
    made.graph.set_param(made.reads["a"], "path", str(last / "sales.csv"))
    made.graph.set_param(made.reads["b"], "path",
                         str(made.maker / "sales.csv"))
    made.graph.place = Place(str(here / "f.flograph"),
                             (str(made.maker), str(last)))
    for name in "cd":
        made.graph.remove_node(made.reads[name])
    made.run()
    assert news(made.window).endswith(
        "“a” and “b” would have the same sales.csv.")
    assert buttons(made.window) == ["Show Files...", "Go On"]


def test_what_is_put_away_is_put_away_beside_the_flow(made):
    """Its Source is a text like any other, and names a file all the same."""
    away = made.flow.add(
        "flograph.automation.file_operations", "Put away", operation="move",
        source=made.path(made.reads["a"]),
        destination=str(made.maker / "done"))
    made.copied()
    change = files_read.beside(made.graph, {})
    assert change.values[away, "source"] == "data/a.csv"
    assert change.values[away, "destination"] == "done"
    assert change.writes == [away] and not change.in_the_way


def test_a_list_of_files_in_a_text(made):
    old = str(made.maker / "data").replace("\\", "/")
    duck = made.flow.add(DUCK, "Duck", files=(
        f"# all of them\nx = {old}/a.csv\ny = {old}/b.csv\nz = ${{v}}/c.csv"))
    made.copied()
    change = files_read.change(made.graph, {
        f"{old}/{name}.csv": str(made.mine / "data" / f"{name}.csv")
        for name in "ab"})
    assert change.values[duck, "files"] == (
        "# all of them\nx = data/a.csv\ny = data/b.csv\nz = ${v}/c.csv")
    assert change.writes == [] and not change.in_the_way


def test_the_work_grows_with_the_flow_and_no_faster(
        qtbot, registry, tmp_path, monkeypatch):
    """Not with the files times the steps, and not once more for each setting
    that is changed in one go."""
    work, said = [], []
    for n in (8, 16):
        folder = tmp_path / str(n)
        folder.mkdir()
        made = Made(qtbot, registry, folder, [f"m{i:02}" for i in range(n)])
        made.copied()
        made.run()
        found = made.window.found_files
        assert news(made.window).startswith(f"{n} files are read from ")
        work.append(_calls(found._say))
        with monkeypatch.context() as patched:
            patched.setattr(made.window.page_notice, "say",
                            lambda *args, **_kw: said.append(args[1]))
            for step in list(made.reads.values())[2:]:
                made.graph.set_param(step, "path", "other.csv")
            qtbot.waitUntil(lambda: bool(said), timeout=LONG)
        assert [text[:7] for text in said] == ["2 files"]
        said.clear()
        made.window.hide()
    assert work[1] < 3 * work[0]            # twice as many of everything


# ------------------------------------------- what the flow writes comes along

def test_what_is_written_there_goes_beside_the_flow_as_well(made):
    """Or the flow would go on writing into last year's folder, and the step
    that reads that file again would never hear of it."""
    made.totals()
    made.copied()
    assert made.run() == []
    said = news(made.window)
    assert said.startswith("5 files are read from ")
    assert said.endswith(
        "“Keep” changes files in {}, and will do so beside this flow if you "
        "use those.".format(files_read.short_folder(str(made.maker / "out"))))
    count = made.window.undo_stack.count()
    press(made.window, "Use Those Beside This Flow")
    assert made.window.undo_stack.count() == count + 1
    assert made.path(made.keep) == made.path(made.again) == "out/totals.csv"
    old = (made.maker / "out" / "totals.csv").read_text()
    made.idle()
    made.run()
    made.run()
    assert sold_by(made.window, made.again) == 2
    assert (made.maker / "out" / "totals.csv").read_text() == old


def test_a_file_that_the_flow_writes_is_not_changed_alone(made):
    """Not for the steps that read it, whatever was asked about."""
    made.totals()
    made.copied("a")
    shutil.rmtree(made.mine / "out")
    made.run()
    assert news(made.window).startswith("a is read from ")
    press(made.window, "Use Those Beside This Flow")
    assert made.path(made.keep) == made.path(made.again) == "out/totals.csv"


def test_another_folder_stays_as_it_is(made, tmp_path):
    """Only what lies below the folder that the flow was in."""
    out = str(tmp_path / "somewhere" / "report.csv")
    keep = made.flow.add(WRITE, "Report", path=out)
    made.copied()
    made.run()
    assert "Report" not in news(made.window)
    press(made.window, "Use Those Beside This Flow")
    assert made.path(keep) == out


def test_a_file_that_only_has_the_name_moves_nothing_else(made):
    """It says nothing of where the flow was, and what is written stays where
    it is."""
    made.totals()
    made.run()
    keep = made.path(made.keep)
    put(made.mine / "a.csv", 7)
    os.remove(made.path(made.reads["a"]))
    made.graph.place = Place(str(made.mine / "f.flograph"))
    made.run()
    press(made.window, "Use That One")
    made.idle()
    assert made.path(made.reads["a"]) == "a.csv"
    assert made.path(made.keep) == keep


def test_names_that_start_somewhere_else(made):
    """One undo step has them start beside the flow, all of them."""
    for step in made.reads.values():
        path = made.path(step)
        made.graph.set_param(step, "path", f"data/{os.path.basename(path)}")
    made.graph.set_starts_from(str(made.maker))
    made.graph.place = Place(str(made.mine / "f.flograph"),
                             start=Start(str(made.mine), str(made.maker)))
    made.run()
    for name in "ab":
        put(made.mine / "data" / f"{name}.csv", 9)
    made.run()
    assert news(made.window).startswith("2 files are read from ")
    press(made.window, "Use Those Beside This Flow")
    assert made.graph.starts_from == ""
    made.idle()
    assert sold_by(made.window, made.reads["a"]) == 9
    made.window.undo_stack.undo()
    assert made.graph.starts_from == str(made.maker)
    made.run()
    assert sold_by(made.window, made.reads["a"]) == 1


def test_own_code_with_one_of_the_names_stays_behind(made):
    """It reads that file in the working folder, wherever the flow starts. So
    the others stay with it, and the line says because of whom."""
    for step in made.reads.values():
        made.graph.set_param(step, "path", "data/" + os.path.basename(
            made.path(step)))
    own = made.graph.add_node(make_node(WAITS.replace("import os, time", (
        "import os, time; open('data/a.csv')")), "user.own"))
    made.graph.set_starts_from(str(made.maker))
    made.graph.place = Place(str(made.mine / "f.flograph"),
                             start=Start(str(made.mine), str(made.maker)))
    put(made.mine / "data" / "a.csv", 9)
    made.run()
    assert news(made.window).endswith(
        " Those beside this flow can't be used in one go: “Waits” names "
        "data/a.csv in a way of its own.")
    assert "Use Those Beside This Flow" not in buttons(made.window)
    # a name that is new to the flow counts as well
    made.graph.remove_node(own.id)
    made.graph.set_starts_from("")
    made.graph.set_param(made.reads["b"], "path",
                         str(made.maker / "data" / "b.csv"))
    made.graph.place = Place(str(made.mine / "f.flograph"),
                             (str(made.maker),))
    chosen = {made.path(made.reads["b"]): str(made.mine / "data" / "b.csv")}
    assert not files_read.beside(made.graph, chosen).in_the_way
    for name, held in (("a", False), ("b", True)):  # a's was there before
        node = made.graph.add_node(make_node(WAITS.replace(
            "import os, time", f"import os, time; open('data/{name}.csv')"),
            "user.own"))
        assert bool(files_read.beside(made.graph, chosen).in_the_way) == held
        made.graph.remove_node(node.id)


def test_a_file_by_its_name_and_by_its_whole_path(made):
    """One was put beside the flow a year ago, the other was added with
    Browse. They have been one file ever since, and are one again."""
    made.graph.set_param(made.reads["b"], "path", made.path(made.reads["a"]))
    made.graph.set_param(made.reads["a"], "path", "data/a.csv")
    made.copied("a")
    made.run()
    assert sold_by(made.window, made.reads["a"]) == 2
    assert sold_by(made.window, made.reads["b"]) == 1
    # who has one file for each year by its whole path is told
    assert news(made.window).endswith(
        "“a” and “b” will have the same a.csv then.")
    press(made.window, "Use Those Beside This Flow")
    assert made.path(made.reads["b"]) == "data/a.csv"
    made.idle()
    assert sold_by(made.window, made.reads["b"]) == 2


def test_several_of_those(made):
    for name, other in (("a", "b"), ("c", "d")):
        made.graph.set_param(made.reads[other], "path",
                             made.path(made.reads[name]))
        made.graph.set_param(made.reads[name], "path", f"data/{name}.csv")
    made.copied("a", "c")
    made.run()
    assert news(made.window).endswith(
        " 2 files that the steps name in two ways will be one file each then.")
    assert "Use Those Beside This Flow" in buttons(made.window)


def test_what_reads_it_waits_for_run_in_the_editing_window(made):
    """The button there only runs the step that writes. The tile of the one
    that reads it is out of date, and the page says what to do."""
    made.totals()
    made.copied()
    shutil.rmtree(made.maker)
    made.run()
    window, line = made.window, made.window.page_notice.trouble
    made.qtbot.waitUntil(lambda: line.isVisible(), timeout=LONG)
    [button] = [each for each in line.buttons
                if each.text() == "Write Beside This Flow"]
    button.click()
    made.idle()
    assert made.graph.nodes[made.again].dirty
    assert news(window) == ("What “Keep” writes is beside this flow now. "
                            "Press Run to read what it has written.")
    made.run()
    assert sold_by(window, made.again) == 2
    assert not news(window)


def test_a_step_that_writes_into_a_folder_that_is_gone(made):
    """The page names it, and one click has it write beside the flow."""
    made.totals()
    made.copied()
    shutil.rmtree(made.maker)
    window = made.window
    window.app_view.enter()
    window.app_view.refresh()
    made.qtbot.waitUntil(lambda: not window.app_view.fresh.running,
                         timeout=LONG)
    line = window.page_notice.trouble
    made.qtbot.waitUntil(lambda: line.isVisible(), timeout=LONG)
    assert "“Keep” writes totals.csv into " in line.words.text()
    assert "where this flow was before" in line.words.text()
    [button] = [each for each in line.buttons
                if each.text() == "Write Beside This Flow"]
    button.click()
    made.qtbot.waitUntil(lambda: not window.app_view.fresh.running,
                         timeout=LONG)
    assert made.path(made.keep) == made.path(made.again) == "out/totals.csv"
    assert sold_by(window, made.again) == 2
    made.qtbot.waitUntil(lambda: not line.isVisible(), timeout=LONG)


def test_nor_does_the_page_look_right_after_a_run_on_the_canvas(made):
    """The step that reads has read the file from before, and is done. The one
    that was to write it has stopped."""
    made.totals()
    made.copied()
    shutil.rmtree(made.maker)
    line = made.window.page_notice.trouble
    for _ in range(2):
        made.graph.mark_dirty(made.keep)
        made.run()
        made.window.page_bar.select_page("p")
        made.qtbot.waitUntil(line.isVisible, timeout=LONG)
        assert "“Keep” writes totals.csv into " in line.words.text()
    [button] = [each for each in line.buttons
                if each.text() == "Write Beside This Flow"]
    button.click()
    made.idle()
    made.run()
    assert sold_by(made.window, made.again) == 2
    made.qtbot.waitUntil(lambda: not line.isVisible(), timeout=LONG)


# --------------------------------------------------- for as long as it is so

@pytest.mark.parametrize("how", ["another", "gone", "back", "moved"])
def test_a_question_goes_when_it_is_one_no_more(made, how):
    made.run()
    step = made.reads["a"]
    away = made.maker / "data" / "a.away"
    (made.maker / "data" / "a.csv").rename(away)
    put(made.mine / "a.csv", 7)
    made.graph.place = Place(str(made.mine / "f.flograph"))
    made.run()
    assert "It is not read unless you choose it" in news(made.window)
    if how == "another":
        made.graph.set_param(step, "path", put(made.mine / "b.csv"))
    elif how == "gone":
        made.graph.remove_node(step)
    elif how == "back":
        away.rename(away.with_suffix(".csv"))
        made.run()
    else:
        made.window.found_files.moved()
    made.qtbot.waitUntil(lambda: not news(made.window), timeout=LONG)


def test_nor_is_it_asked_where_the_flow_was_saved_since(
        made, tmp_path, monkeypatch):
    """What lies beside it there is another question."""
    made.copied()
    made.run()
    assert news(made.window).startswith("4 files are read from ")
    new = tmp_path / "new"
    new.mkdir()
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", staticmethod(
        lambda *_args, **_kw: (str(new / "f.flograph"), "")))
    assert made.window._save_as()
    assert not news(made.window)
    made.qtbot.waitUntil(lambda: made.window._cache_save_signals is None,
                         timeout=LONG)
    made.run()
    assert not news(made.window)


def test_the_line_that_ends_a_run_speaks_of_files_that_changed(made):
    """Not of the same file at another place, and no less for a second look
    that had nothing to add."""
    window, (one, two, *_) = made.window, made.reads.values()
    window._ran_this_run = {one, two}
    window._note_sources(SourceCheck(looked=[one, two], changed=[one, two],
                                     elsewhere=[two]))
    window._note_sources(SourceCheck(looked=[one]))
    assert window._sources_note() == (
        " · read again because its file had changed: a")


def test_only_what_is_still_so_is_in_it(made):
    made.copied()
    made.run()
    assert news(made.window).startswith("4 files are read from ")
    made.graph.set_param(made.reads["b"], "path", "data/b.csv")
    made.qtbot.waitUntil(lambda: news(made.window).startswith(
        "3 files are read from "), timeout=LONG)
    (made.mine / "data" / "c.csv").unlink()
    made.run()
    assert news(made.window).startswith("2 files are read from ")


def test_what_was_chosen_is_said_until_it_is_gone(made):
    made.copied("a")
    made.run()
    press(made.window, "Use Those Beside This Flow")
    made.qtbot.waitUntil(lambda: "Now reading a.csv" in news(made.window),
                         timeout=LONG)
    made.idle()
    made.run()
    assert "Now reading a.csv" in news(made.window)
    (made.mine / "data" / "a.csv").unlink()
    made.run()
    assert "Now reading" not in news(made.window)


def test_nor_when_its_time_was_rounded_another_way(made):
    """The disk and the record of a run each give the time as a fraction."""
    made.copied("a")
    file = made.mine / "data" / "a.csv"
    first = 1_766_886_000_123_456_700
    if not any(_seconds(file, ns) != ns / 1e9
               for ns in range(first, first + 100_000, 100)):
        pytest.skip("this disk keeps no time as fine as that")
    made.run()
    press(made.window, "Use Those Beside This Flow")
    made.qtbot.waitUntil(lambda: "Now reading a.csv" in news(made.window),
                         timeout=LONG)
    made.idle()
    made.run()
    assert "Now reading a.csv" in news(made.window)
    put(file, 5)
    made.run()
    assert "Now reading" not in news(made.window)


def _seconds(file, ns: int) -> float:
    os.utime(file, ns=(ns, ns))
    return os.stat(file).st_mtime


def test_nothing_of_it_is_said_over_the_next_flow(made, tmp_path):
    """Another flow can have the very same steps: a copy of the file does."""
    go = tmp_path / "go"
    waits = made.graph.add_node(make_node(WAITS, "user.waits"))
    made.graph.set_param(waits.id, "until", str(go))
    made.graph.connect(made.reads["a"], "table", waits.id, "a")
    go.write_text("")
    made.copied()
    go.unlink()
    shutil.rmtree(made.maker)
    window, engine = made.window, made.window.engine
    found = []
    engine.files_found.connect(lambda *_: found.append(1))
    for step in made.reads.values():
        made.graph.mark_dirty(step)
    try:
        engine.run_all()
        made.qtbot.waitUntil(lambda: len(found) == 4, timeout=LONG)
        copy = graph_from_dict(graph_to_dict(made.graph), window.registry)
        copy.place = Place(str(tmp_path / "other" / "f.flograph"))
        window._replace_graph(copy)
    finally:
        go.write_text("")
    window.page_bar.select_page("p")
    made.idle()
    made.qtbot.waitUntil(lambda: not engine.abandoned_nodes, timeout=LONG)
    assert made.reads["a"] in window.graph.nodes and not news(window)


def test_nor_which_file_somebody_chose_in_the_one_before(made):
    made.copied("a")
    files_read.put_in_place(made.window, made.path(made.reads["a"]),
                            str(made.mine / "data" / "a.csv"), run=False)
    made.window.page_notice.clear()
    made.qtbot.wait(300)            # the answer of the disk is there by now
    assert not news(made.window)


# --------------------------------------------------- older than the figures

def _older_here(made, *names):
    """The flow came with older files, and the old folder is gone."""
    made.run()
    shutil.copytree(made.maker, made.mine)
    for name in names:
        put(made.mine / "data" / f"{name}.csv", 123456, days_old=400)
    shutil.rmtree(made.maker)
    made.graph.place = Place(str(made.mine / "f.flograph"),
                             (str(made.maker),))


def test_older_files_are_one_line_too(made):
    _older_here(made, "a", "b")
    assert made.run() == []
    window = made.window
    window.page_notice.unsay("led")
    assert news(window) == (
        "2 files are not where this flow names them. Those beside it are "
        "older than the ones the figures are from: a.csv, b.csv.")
    assert buttons(window) == ["Use the Older Files", "Show Files...",
                               "Not Now"]
    line = window.page_notice.trouble
    made.qtbot.waitUntil(line.isVisible, timeout=LONG)
    assert "a.csv isn" in line.words.text()
    press(window, "Use the Older Files")
    made.idle()
    assert [sold_by(window, made.reads[name]) for name in "abcd"] == [
        123456, 123456, 1, 1]
    assert made.path(made.reads["a"]) == "data/a.csv"
    made.run()
    assert not window.page_notice.says("older")
    made.qtbot.waitUntil(lambda: not line.isVisible(), timeout=LONG)


def test_the_line_stays_if_no_file_is_chosen(made, monkeypatch):
    _older_here(made, "a")
    made.run()
    window = made.window
    window.page_notice.unsay("led")
    said = news(window)
    assert "The one beside this flow is older (saved on " in said
    monkeypatch.setattr(files_read.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *_args, **_kw: ("", "")))
    press(window, "Choose File...")
    assert news(window) == said


def test_a_step_that_stopped_for_an_older_file(made):
    """It had let go of its result, and has to read the file for something
    else to run."""
    window, step = made.window, made.reads["a"]
    kept = made.flow.add("flograph.transform.filter_rows", "Kept",
                         query="sold > 0")
    made.graph.connect(step, "table", kept, "table")
    made.show("kept", kept, "filtered")
    made.graph.set_drop_output(step, True)
    _older_here(made, "a")
    made.graph.set_param(kept, "query", "sold > 1")
    line = window.page_notice.trouble
    for _ in range(2):
        made.run()
        made.qtbot.waitUntil(line.isVisible, timeout=LONG)
        assert "a.csv isn" in line.words.text()
        window.page_notice.unsay("led")
        assert "The one beside this flow is older" in news(window)
    press(window, "Use the Older File")
    made.idle()
    assert list(window.engine.cache.outputs_for(kept)["filtered"]["sold"]) \
        == [123456]
    made.qtbot.waitUntil(lambda: not line.isVisible(), timeout=LONG)


def test_an_older_file_by_name_was_read_and_is_said_in_amber(made):
    """Until OK."""
    step, window = made.reads["a"], made.window
    made.graph.set_param(step, "path", "data/a.csv")
    made.run()
    put(made.mine / "data" / "a.csv", 7, days_old=400)
    made.graph.place = Place(str(made.mine / "f.flograph"))
    made.run()
    assert sold_by(window, step) == 7
    assert "is older than the one the figures came from" in news(window)
    assert window.page_notice.news.styleSheet() == page_notice.AMBER
    made.run()
    assert window.page_notice.says("aged")
    press(window, "OK")
    made.run()
    assert not window.page_notice.says("aged")


# ------------------------------------------------------------- in Properties

def _said_of(panel, setting="path") -> str:
    line = panel.findChild(QLabel, f"param_{setting}_where")
    return re.sub("\N{ZERO WIDTH SPACE}", "", line.text())


def test_properties_say_who_writes_a_file(made, qtbot):
    """This step alone reading another would never hear of it again."""
    made.totals()
    made.copied()
    panel = ParamsPanel(made.graph, made.window.undo_stack)
    qtbot.addWidget(panel)
    panel.show()
    panel.set_node(made.again)
    qtbot.waitUntil(lambda: "There is also a totals.csv" in _said_of(panel),
                    timeout=LONG)
    assert _said_of(panel).endswith(
        "“Keep” writes the file that is named here.")
    panel.set_node(made.reads["a"])
    qtbot.waitUntil(lambda: "Use that one" in _said_of(panel), timeout=LONG)
    panel.set_node(made.keep)
    before = "This is in the folder where the flow was before"
    qtbot.waitUntil(lambda: before in _said_of(panel), timeout=LONG)
    made.graph.set_param(made.keep, "path", "out/totals.csv")
    qtbot.waitUntil(lambda: not _said_of(panel), timeout=LONG)
