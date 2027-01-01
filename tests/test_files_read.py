"""Tools ▸ Files This Flow Reads: a row for each file, and another one chosen
in its place."""
from __future__ import annotations

import os
from datetime import datetime

import pytest
from PySide6.QtWidgets import QFileDialog

from flograph.core import Page
from flograph.core.node import NodeInstance
from flograph.core.script import parse_spec
from flograph.places import Place, Start
from flograph.ui import files_read, mainwindow as mw
from flograph.ui.files_read import (
    FILE, FOLDER, GONE, NOT_BY_NAME, READ, SAVED, USED_BY)
from tests.test_missing_files import CSV, Flow

OWN = '''
NODE = {"label": "Mine", "category": "T", "version": "1.0",
        "inputs": [("path", "string")], "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "file", "type": "file_open", "default": ""}]

def run(ctx, path):
    import pandas as pd
    return {"table": pd.read_csv(path)}
'''


@pytest.fixture
def window(qtbot, registry, tmp_path):
    win = mw.MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    win.flow = Flow(qtbot, registry, tmp_path, win.graph, win.engine)
    return win


def _open(qtbot, window, names=()):
    dialog = files_read.show(window, names)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: not dialog._looking.looking, timeout=20_000)
    return dialog


def _rows(dialog):
    tree = dialog.tree
    return [[tree.topLevelItem(i).text(column) for column in range(5)]
            for i in range(tree.topLevelItemCount())]


def _button(dialog, row=0):
    return dialog.tree.itemWidget(dialog.tree.topLevelItem(row),
                                  files_read.CHOOSE)


def _saved_on(path, *day):
    when = datetime(*day).timestamp()
    os.utime(path, (when, when))


def test_it_is_in_the_tools_menu(window):
    window.action_files_read.trigger()
    assert window._files_read_dialog.isVisible()
    assert _rows(window._files_read_dialog)[0][FILE] == "sales.csv"


def test_a_row_says_where_when_and_who(qtbot, window, tmp_path):
    flow = window.flow
    _saved_on(flow.file, 2026, 2, 4, 9, 30)
    dialog = _open(qtbot, window)
    [row] = _rows(dialog)
    assert row == ["sales.csv", str(tmp_path), "4 February 2026 at 09:30",
                   "Not yet", "Sales"]
    flow.run()                                  # it hears of that by itself
    qtbot.waitUntil(lambda: _rows(dialog)[0][READ] != "Not yet",
                    timeout=20_000)
    assert _rows(dialog)[0][READ].startswith(
        f"{datetime.now().day} {datetime.now():%B %Y} at ") or \
        datetime.now().hour == 0                # midnight went by


def test_one_row_for_a_file_that_two_steps_read(qtbot, window, tmp_path):
    flow = window.flow
    window.graph.place = Place(str(tmp_path / "flow.flograph"))
    flow.add(CSV, "Again", path="sales.csv")
    [row] = _rows(_open(qtbot, window))
    assert row[USED_BY] == "Sales, Again"


def test_a_file_that_is_gone(qtbot, window):
    window.flow.run()
    window.flow.lose()
    dialog = _open(qtbot, window)
    qtbot.waitUntil(lambda: _rows(dialog)[0][SAVED] == GONE, timeout=20_000)
    assert _button(dialog).isEnabled()


def test_a_flow_without_files(qtbot, window):
    window.graph.remove_node(window.flow.read)
    dialog = _open(qtbot, window)
    assert _rows(dialog) == []
    assert dialog._summary.text() == "This flow reads no files."


def test_a_path_that_comes_by_wire_has_no_button(qtbot, window, tmp_path):
    other = tmp_path / "other.csv"
    other.write_text("a\n1\n")
    mine = window.graph.add_node(NodeInstance.create(
        parse_spec(OWN, "user.mine")))
    typed = window.flow.add("flograph.input.text", "Path", value=str(other))
    port = window.graph.nodes[typed].spec.outputs[0].name
    window.graph.connect(typed, port, mine.id, "path")
    window.flow.run()
    dialog = _open(qtbot, window)
    rows = _rows(dialog)
    at = [row[FILE] for row in rows].index("other.csv")
    assert rows[at][USED_BY] == "Mine"
    assert not _button(dialog, at).isEnabled()
    assert _button(dialog, at).toolTip() == NOT_BY_NAME
    assert "somebody's own step" in dialog._summary.text()


def test_nor_has_one_with_a_variable_in_it(qtbot, window, tmp_path):
    flow = window.flow
    window.graph.set_param(flow.read, "path", "${folder}/sales.csv")
    [row] = _rows(_open(qtbot, window))
    assert row[FILE] == "sales.csv" and row[SAVED] == ""
    assert not _button(window._files_read_dialog).isEnabled()


# ------------------------------------------------------------ another one

@pytest.fixture
def choose(monkeypatch):
    """Whoever is asked for a file or a folder answers with this one."""
    asked = []

    def answer(path):
        monkeypatch.setattr(
            QFileDialog, "getOpenFileName",
            lambda _parent, title, folder: (asked.append((title, folder)),
                                            (str(path), ""))[1])
        monkeypatch.setattr(
            QFileDialog, "getExistingDirectory",
            lambda _parent, title, folder: (asked.append((title, folder)),
                                            str(path))[1])
        return asked
    return answer


def _paths(window, *steps):
    return [window.graph.nodes[step].params["path"] for step in steps]


def test_it_goes_into_every_step_that_names_the_old_one(
        qtbot, window, tmp_path, choose):
    """One step to undo, and beside the flow it is named from there."""
    flow = window.flow
    window.graph.place = Place(str(tmp_path / "flow.flograph"))
    again = flow.add(CSV, "Again", path="sales.csv")
    other = flow.add(CSV, "Other", path="other.csv")
    below = tmp_path / "2026"
    below.mkdir()
    (below / "feb.csv").write_text("region,sold\nN,9\n")
    asked = choose(below / "feb.csv")
    dialog = _open(qtbot, window)
    before = window.undo_stack.count()
    at = [row[FILE] for row in _rows(dialog)].index("sales.csv")
    _button(dialog, at).click()
    assert asked == [("Choose Another for sales.csv", str(tmp_path))]
    assert _paths(window, flow.read, again, other) == [
        "2026/feb.csv", "2026/feb.csv", "other.csv"]
    assert window.undo_stack.count() == before + 1
    window.undo_stack.undo()
    assert _paths(window, flow.read, again) == [str(flow.file), "sales.csv"]


def test_nothing_happens_without_an_answer(qtbot, window, choose):
    choose("")
    before = window.undo_stack.count()
    _button(_open(qtbot, window)).click()
    assert window.undo_stack.count() == before


def test_it_runs_from_a_page_and_not_from_the_canvas(
        qtbot, window, tmp_path, choose, monkeypatch):
    """There Run is a button of its own, and another edit may follow."""
    ran = []
    monkeypatch.setattr(window, "_run_after", ran.append)
    other = tmp_path / "other.csv"
    other.write_text("region,sold\nN,9\n")
    choose(other)
    dialog = _open(qtbot, window)
    _button(dialog).click()
    assert ran == []
    window.graph.add_page(Page(id="p", title="P"))
    window.page_bar.select_page("p")
    choose(window.flow.file)
    dialog.refresh()
    _button(dialog).click()
    assert ran == [window.flow.read]


def test_the_same_file_again_is_read_again(window):
    """It is back, or whoever chose it knows that it is another by now."""
    flow = window.flow
    flow.run()
    assert not window.graph.nodes[flow.read].dirty
    before = window.undo_stack.count()
    files_read.put_in_place(window, str(flow.file), str(flow.file), run=False)
    assert window.graph.nodes[flow.read].dirty
    assert window.undo_stack.count() == before


def test_of_a_folder_another_folder(qtbot, window, tmp_path, choose):
    months, years = tmp_path / "months", tmp_path / "years"
    for folder in (months, years):
        folder.mkdir()
        (folder / "a.csv").write_text("a\n1\n")
    window.graph.remove_node(window.flow.read)
    several = window.flow.add("flograph.io.read_csv_folder", "Months",
                              path=str(months))
    choose(years)
    _button(_open(qtbot, window)).click()
    assert _paths(window, several) == [str(years)]


def test_a_pattern_stays_one(window, choose, monkeypatch):
    """It is the folder that is another."""
    put = []
    monkeypatch.setattr(files_read, "put_in_place",
                        lambda _window, name, chosen, run: put.append(chosen))
    asked = choose("/new/place")
    files_read.choose_another(window, "/old/2025/*/sales*.csv", several=True)
    assert put == ["/new/place/*/sales*.csv"]
    assert asked[0][0] == "Choose Another for sales*.csv"


def test_a_drive_that_does_not_answer_holds_nobody_up(window, choose,
                                                      monkeypatch, tmp_path):
    """The dialog opens in the folder of the flow then."""
    import threading
    window._project_path = str(tmp_path / "flow.flograph")
    asked, answer = choose(""), threading.Event()
    monkeypatch.setattr(files_read, "PATIENCE_S", 0.05)
    real = os.path.isdir
    monkeypatch.setattr(os.path, "isdir", lambda path: (
        answer.wait(30) and False
        if threading.current_thread().name == "flograph-look" else real(path)))
    try:
        files_read.choose_another(window, str(tmp_path / "far" / "a.csv"))
        assert asked == [("Choose Another for a.csv", str(tmp_path))]
    finally:
        answer.set()


def test_the_rows_asked_for_are_picked(qtbot, window):
    dialog = _open(qtbot, window, [str(window.flow.file)])
    [item] = dialog.tree.selectedItems()
    assert item.text(FILE) == "sales.csv"
    dialog.refresh()                            # and stay so
    assert len(dialog.tree.selectedItems()) == 1


@pytest.mark.parametrize("path, folder, pattern", [
    ("/a/b/c.csv", "/a/b/c.csv", ""), ("/a/b/*.csv", "/a/b", "*.csv"),
    ("/a/*/c.csv", "/a", "*/c.csv"), (r"C:\a\*.csv", "C:/a", "*.csv"),
    ("*.csv", "", "*.csv")])
def test_a_path_up_to_its_pattern(path, folder, pattern):
    assert files_read.split_pattern(path) == (folder, pattern)


def test_where_names_without_a_folder_start(qtbot, window, tmp_path):
    """Said once for the whole flow, with one step to undo."""
    flow, graph = window.flow, window.graph
    own, before = tmp_path / "own", tmp_path / "before"
    for n, folder in enumerate((own, before)):
        folder.mkdir()
        (folder / "sales.csv").write_text("a\n%d\n" % n)
    dialog = _open(qtbot, window)
    assert dialog._start.isHidden()         # only whole paths
    graph.set_param(flow.read, "path", "sales.csv")
    graph.set_starts_from(str(before))
    graph.place = Place(str(own / "f.flograph"),
                        start=Start(str(own), str(before)))
    qtbot.waitUntil(lambda: dialog._start.text() == (
        f"Names without a folder start from {before}."), timeout=20_000)
    assert not dialog._beside.isHidden()
    assert _rows(dialog)[0][FOLDER] == str(before)
    dialog._beside.click()
    assert graph.starts_from == "" and graph.place.base == str(own)
    qtbot.waitUntil(lambda: dialog._start.text() == (
        f"Names without a folder start from {own}."), timeout=20_000)
    assert dialog._beside.isHidden()
    window.page_stack.undo()
    assert graph.place.base == str(before)
    qtbot.waitUntil(lambda: not dialog._beside.isHidden(), timeout=20_000)
    # a step's own code that has the name would go on reading the other one
    step = graph.add_node(NodeInstance.create(parse_spec(OWN.replace(
        "read_csv(path)", "read_csv('sales.csv')"), "user.own")))
    dialog.refresh()
    qtbot.waitUntil(lambda: dialog._start.text() == (
        f"Names without a folder start from {before}. They can't start beside "
        "this flow: “Mine” names sales.csv in a way of its own."),
        timeout=20_000)
    assert dialog._beside.isHidden()
    graph.remove_node(step.id)
