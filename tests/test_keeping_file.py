"""What the window does when somebody else has saved its file, or the file or
its folder is not there or not to be written: which question it asks, what
each answer does, and that nothing typed is lost (ui.keeping.Keeping, the part
about the file)."""
import errno
import os
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from flograph.core import (
    Frame, Graph, NodeRegistry, NodeStatus, Page, Tile, container,
    serialization)
from flograph.core.container import stamp
from flograph.engine import cache_persistence as cp
from flograph.engine import date_order
from flograph.engine.cache import OutputCache
from flograph.ui import keeping
from flograph.ui.commands import RemoveSelectionCommand, SetParamCommand
from flograph.ui.files_read import short_folder
from flograph.ui.mainwindow import MainWindow, QFileDialog

from .reader_flow import opened

CONSTANT = "flograph.util.constant"
COPY, REPLACE, CANCEL = 0, 1, -1
ON_THIS_PC, TRY_AGAIN = 0, 1


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def path(tmp_path, registry):
    """Prices and Targets, both worked out, and a page that shows Targets."""
    graph, cache = Graph(), OutputCache()
    graph.date_order = "day"        # or the window that opens it chooses one
    for name in ("Prices", "Targets"):
        node = graph.add_node(registry.instantiate(CONSTANT))
        graph.set_label(node.id, name)
        graph.set_param(node.id, "value", "1")
        cache.set(node.id, {"value": f"{name} at first"}, 0.1)
        cache.get(node.id).timestamp = 1000.0
        node.dirty = False
    graph.add_page(Page(id="page", title="Sales"))
    graph.add_tile("page", Tile(id="t", node_id=node.id,
                                rect=(0, 0, 200, 100)))
    folder = tmp_path / "shared"
    folder.mkdir()
    file = folder / "Monthly sales.flograph"
    cp.write_project(file, cp.plan_project_save(graph, cache))
    return file


@pytest.fixture
def window(qtbot, registry, path, news):
    win = MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    assert win.open_path(str(path))
    win.page_notice.say_once = news
    return win


@pytest.fixture
def news():
    """What the quiet line over the pages was given to say."""
    said = []

    def say(key, text, button=None):
        said.append(SimpleNamespace(key=key, text=text, button=button))
    say.said = said
    return say


@pytest.fixture
def asked(monkeypatch):
    """The questions, each answered with the next of `answers`."""
    seen = SimpleNamespace(answers=[], questions=[], errors=[])

    def choose(_window, title, text, more, first, second):
        seen.questions.append(SimpleNamespace(
            title=title, text=text, more=more, buttons=(first, second)))
        return seen.answers.pop(0)
    monkeypatch.setattr(keeping, "choose", choose)
    monkeypatch.setattr(QMessageBox, "critical",
                        lambda *args: seen.errors.append(args[-1]))
    return seen


@pytest.fixture
def save_as(monkeypatch):
    """What Save As offered, and the name it is given."""
    seen = SimpleNamespace(offered=[], titles=[], path="")

    def ask(_parent, title, suggested, *_rest):
        seen.titles.append(title)
        seen.offered.append(suggested)
        return seen.path, ""
    monkeypatch.setattr(QFileDialog, "getSaveFileName", ask)
    return seen


def _step(graph, name):
    return next(n.id for n in graph.nodes.values() if n.label == name)


def _type(window, name, value):
    window.undo_stack.push(SetParamCommand(
        window.graph, _step(window.graph, name), "value", value))


def _theirs(path, registry, change=None, newer=()):
    """Somebody else opens the file, changes it and saves it."""
    graph, cache = opened(path, registry)
    if change is not None:
        change(graph)
    for name in newer:
        cache.set(_step(graph, name), {"value": f"{name}, newer"}, 0.1)
    cp.write_project(path, cp.plan_project_save(graph, cache))
    return stamp(path)


def _their_targets(graph):
    graph.set_param(_step(graph, "Targets"), "value", "theirs")


def _their_note(graph):
    graph.add_frame(Frame(id="theirs", title="Look at this"))


def _save(qtbot, window):
    window._save()
    _written(qtbot, window)


def _written(qtbot, window):
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)


def _here(window, name):
    """What the window has of a step, read from the file if need be."""
    outputs = window.engine.cache.outputs_for(_step(window.graph, name))
    return next(iter(outputs.values())) if outputs else None


def _at(path):
    return f"{datetime.fromtimestamp(path.stat().st_mtime):%H:%M}"


def _today(text):
    """Without the day, which is in it if midnight has just gone by."""
    return re.sub(r" on \d+ \w+( \d{4})? at ", " at ", text)


def _values(path, registry):
    graph = serialization.load(path, registry)
    return {n.label: n.params["value"] for n in graph.nodes.values()
            if "value" in n.params}


def _results(path, registry):
    graph, cache = serialization.load(path, registry), OutputCache()
    return {graph.nodes[n].label: cache.outputs_for(n)["value"]
            for n in cp.register_cache(graph, cache, path)}


def _loaded(window):
    for name in ("Prices", "Targets"):
        assert window.engine.cache.materialize(_step(window.graph, name))


# -------------------------------------------------- they typed something else

def test_the_question(qtbot, window, path, registry, asked):
    _theirs(path, registry, _their_targets)
    _type(window, "Prices", "mine")
    asked.answers = [CANCEL]
    _save(qtbot, window)
    (question,) = asked.questions
    assert _at(path) in question.text
    assert question.text.endswith("after you opened it.")
    assert "Prices and Targets are different" in question.more
    assert question.buttons == ("Save Mine as a Copy\N{HORIZONTAL ELLIPSIS}",
                                "Replace Theirs with Mine")
    # Cancel: nobody's work has gone anywhere
    assert _values(path, registry) == {"Prices": "1", "Targets": "theirs"}
    assert window.graph.nodes[_step(window.graph, "Prices")].params[
        "value"] == "mine"
    assert not window.undo_stack.isClean() and window._save_failed
    assert not asked.errors


def test_a_copy_beside_theirs(qtbot, window, path, registry, asked, save_as,
                              tmp_path):
    before = _theirs(path, registry, _their_targets)
    _loaded(window)
    _type(window, "Prices", "mine")
    asked.answers = [COPY]
    copy = tmp_path / "shared" / "mine.flograph"
    save_as.path = str(copy)
    _save(qtbot, window)
    offered = Path(save_as.offered[0])
    assert offered.parent == path.parent
    assert offered.name.startswith("Monthly sales 20")
    assert offered.suffix == ".flograph"
    assert stamp(path) == before
    assert _values(copy, registry) == {"Prices": "mine", "Targets": "1"}
    assert window._project_path == str(copy) and window.undo_stack.isClean()
    assert window.keeping.stamp == stamp(copy)


def test_the_copy_s_name_has_one_date(window):
    window.keeping._elsewhere = "copy"
    once = window.keeping.name_for("Sales.flograph")
    assert keeping._DATED.search(Path(once).stem)
    assert keeping._DATED.sub("", Path(window.keeping.name_for(once)).stem
                              ) == "Sales"


def test_no_name_for_the_copy_after_all(qtbot, window, path, registry, asked,
                                        save_as):
    before = _theirs(path, registry, _their_targets)
    _type(window, "Prices", "mine")
    asked.answers = [COPY]
    _save(qtbot, window)
    assert stamp(path) == before
    assert not window.undo_stack.isClean() and window._save_failed


def test_replace_theirs(qtbot, window, path, registry, asked):
    _theirs(path, registry, _their_targets)
    _loaded(window)
    _type(window, "Prices", "mine")
    asked.answers = [REPLACE]
    _save(qtbot, window)
    assert _values(path, registry) == {"Prices": "mine", "Targets": "1"}
    assert window.undo_stack.isClean() and not window._save_failed
    assert window.keeping.stamp == stamp(path)
    _type(window, "Prices", "mine again")
    _save(qtbot, window)
    assert len(asked.questions) == 1


def test_a_third_save_before_the_answer(qtbot, window, path, registry,
                                        monkeypatch):
    """"Replace Theirs" was said of what the question was about."""
    _theirs(path, registry, _their_targets)
    _type(window, "Prices", "mine")
    seen = []

    def choose(_window, _title, _text, more, *_buttons):
        seen.append(more)
        if len(seen) == 1:
            _theirs(path, registry, _their_note)
            return REPLACE
        return CANCEL
    monkeypatch.setattr(keeping, "choose", choose)
    _save(qtbot, window)
    assert len(seen) == 2
    assert "theirs" in serialization.load(path, registry).frames


def test_a_flow_without_results(qtbot, window, path, registry, asked):
    """That one is written on the spot, without a thread."""
    window.engine.cache.clear()
    _theirs(path, registry, _their_targets)
    _type(window, "Prices", "mine")
    asked.answers = [CANCEL, REPLACE]
    assert not window._save()
    assert window._cache_save_signals is None
    assert window._save()
    assert _values(path, registry)["Prices"] == "mine"


def test_closing_waits_for_the_answer(qtbot, window, path, registry, asked,
                                      monkeypatch):
    _theirs(path, registry, _their_targets)
    _type(window, "Prices", "mine")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *_: QMessageBox.Save)
    asked.answers = [CANCEL, REPLACE]
    assert not window._confirm_discard()
    assert window._confirm_discard()
    assert _values(path, registry)["Prices"] == "mine"


def test_save_as_onto_the_same_file(qtbot, window, path, registry, asked,
                                    save_as):
    """Whoever picks it takes it for the file as it was."""
    _theirs(path, registry, _their_targets)
    _type(window, "Prices", "mine")
    save_as.path = path.as_posix()
    asked.answers = [CANCEL]
    window._save_as()
    _written(qtbot, window)
    assert len(asked.questions) == 1
    assert _values(path, registry)["Targets"] == "theirs"


def test_a_clock_that_is_wrong(qtbot, window, path, registry, asked):
    _theirs(path, registry, _their_targets)
    _type(window, "Prices", "mine")
    for when in (1000.0, time.time() + 90000):
        os.utime(path, (when, when))
        asked.answers = [CANCEL]
        _save(qtbot, window)
        assert asked.questions[-1].text == (
            "This file was saved again after you opened it.")


def test_what_can_t_be_read(qtbot, window, path, asked):
    whole = path.read_bytes()
    path.write_bytes(whole[:len(whole) // 2])
    _type(window, "Prices", "mine")
    asked.answers = [CANCEL]
    _save(qtbot, window)
    assert "can't be read" in asked.questions[0].more
    assert path.read_bytes() == whole[:len(whole) // 2]


def test_what_can_only_be_said_in_general(qtbot, window, path, registry,
                                          asked):
    _theirs(path, registry, _their_note)
    _type(window, "Prices", "1.0")
    window.undo_stack.undo()
    window.graph.set_label(_step(window.graph, "Prices"), "Prices")
    window.graph.add_frame(Frame(id="mine"))
    asked.answers = [CANCEL]
    _save(qtbot, window)
    assert asked.questions[0].more.startswith("In it the steps are placed")


def _as_an_earlier_flograph_has_it(path, graph):
    """Without a setting of Group By that it didn't know of, and without the
    order of dates and where names without a folder start."""
    plan = cp.plan_project_save(graph, OutputCache())
    for unknown in ("date_order", "starts_from"):
        plan.project["graph"].pop(unknown, None)
    for node in plan.project["graph"]["nodes"]:
        node["params"].pop("results", None)
    cp.write_project(path, plan)


def _open_older(window, path, registry):
    graph = serialization.load(path, registry)
    node = graph.add_node(registry.instantiate("flograph.transform.group_by"))
    graph.set_label(node.id, "Sales by region")
    _as_an_earlier_flograph_has_it(path, graph)
    window.open_path(str(path), confirm=False)


def test_a_file_from_an_earlier_flograph(qtbot, window, path, registry,
                                         asked):
    """They open it and save it, and that writes down what the steps have by
    now. Nobody has changed anything."""
    _open_older(window, path, registry)
    _theirs(path, registry, lambda graph: graph.set_date_order(
        date_order.for_this_pc()))
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert not asked.questions
    assert _values(path, registry)["Prices"] == "mine"


def test_their_pc_writes_dates_the_other_way(qtbot, window, path, registry,
                                              asked):
    """Then the file isn't the same any more, and it is said how."""
    _open_older(window, path, registry)
    other = "month" if window.graph.date_order == "day" else "day"
    _theirs(path, registry, lambda graph: graph.set_date_order(other))
    asked.answers = [CANCEL]
    _save(qtbot, window)
    assert "It reads a date like 03/04/2026 the other way round." \
        in asked.questions[0].more


@pytest.mark.parametrize("alike", [False, True])
def test_their_names_start_from_another_folder(
        qtbot, window, path, registry, asked, monkeypatch, tmp_path, alike):
    """She has had them start beside the flow. Mine start where they did, and
    the file from before said nothing of it. Two folders that would be
    shortened to the same text are written out."""
    own = path.parent
    old = tmp_path / "a" / tmp_path.name / (own.name if alike else "2025")
    (old / "data").mkdir(parents=True)
    (old / "data" / "sales.csv").write_text("sold\n21\n")
    monkeypatch.chdir(old)
    graph = serialization.load(path, registry)
    node = graph.add_node(registry.instantiate("flograph.io.read_csv"))
    graph.set_param(node.id, "path", "data/sales.csv")
    _as_an_earlier_flograph_has_it(path, graph)
    window.open_path(str(path), confirm=False)
    _theirs(path, registry, lambda graph: (
        graph.set_date_order(date_order.for_this_pc()),
        graph.set_starts_from("")))
    asked.answers = [CANCEL]
    window.engine.cache.set(_step(window.graph, "Prices"), {"value": 7}, 0.1)
    _save(qtbot, window)
    folders = str(own), str(old)
    if not alike:
        folders = map(short_folder, folders)
    assert asked.questions[0].more.startswith(
        "Names without a folder start from {} in it, and from {} in yours."
        .format(*folders))
    # what is read here is still as it was, for whoever says so
    asked.answers = [REPLACE]
    _save(qtbot, window)
    assert stamp(path).flow["starts_from"] == str(old)


def test_a_colleague_with_an_earlier_flograph(qtbot, window, path, registry,
                                              asked):
    """That one leaves out what it doesn't know."""
    _open_older(window, path, registry)
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    _as_an_earlier_flograph_has_it(path, serialization.load(path, registry))
    _type(window, "Prices", "mine again")
    _save(qtbot, window)
    assert not asked.questions
    assert _values(path, registry)["Prices"] == "mine again"


def test_a_step_i_have_deleted_since(qtbot, window, path, registry, asked):
    """What it has when nobody sets it is still known."""
    _open_older(window, path, registry)
    step = _step(window.graph, "Sales by region")
    _theirs(path, registry, lambda graph: graph.set_date_order(
        date_order.for_this_pc()))
    window.undo_stack.push(RemoveSelectionCommand(window.graph, [step]))
    _save(qtbot, window)
    assert not asked.questions
    assert step not in serialization.load(path, registry).nodes


@pytest.mark.parametrize("name", [
    "05_interactive_slicer_dashboard", "07_retail_ops_command_center",
    "15_report_page", "29_model_canvases", "37_input_panel",
    "42_managed_folder"])
def test_opening_a_flow_is_not_changing_it(qtbot, window, registry, tmp_path,
                                           name):
    """Or it would be asked about when two people have only looked."""
    from importlib.resources import files
    source = files("flograph.templates") / f"{name}.flograph"
    graph = serialization.load(source, registry)
    graph.date_order = "day"
    one, other = tmp_path / "one.flograph", tmp_path / "other.flograph"
    cp.write_project(one, cp.plan_project_save(graph, OutputCache()))
    window.open_path(str(one), confirm=False)
    QApplication.processEvents()
    for page_id in window.graph.pages:
        window.page_bar.select_page(page_id)
        QApplication.processEvents()
    window._capture_view_state()
    cp.write_project(other, cp.plan_project_save(window.graph, OutputCache()))
    first, again = (container.flow_in(container.flow_and_results(
        container.ProjectFile(each))[0]) for each in (one, other))
    assert again == first


# ------------------------------------------------------- they only ran it

def test_nothing_of_mine_is_newer(qtbot, window, path, registry, asked, news):
    before = _theirs(path, registry, newer=["Targets"])
    _save(qtbot, window)
    assert stamp(path) == before
    assert not asked.questions and not window._save_failed
    assert window.undo_stack.isClean() and window.keeping.stamp == before
    assert _today(window._status_label.text()) == (
        f"Saved already at {_at(path)}, with figures as new as yours.")
    (said,) = news.said
    assert _today(said.text) == (
        f"Newer figures that were saved at {_at(path)} are in this window now.")
    assert _here(window, "Targets") == "Targets, newer"
    assert not any(node.dirty for node in window.graph.nodes.values())


def _without(path, registry, *names):
    """Somebody else saves it without these results, as after Reset Caches."""
    graph, cache = opened(path, registry)
    for name in names:
        cache.evict(_step(graph, name))
    cp.write_project(path, cp.plan_project_save(graph, cache))
    return stamp(path)


def test_the_file_has_no_figures_any_more(qtbot, window, path, registry,
                                          asked, news):
    """Then mine go in, and nothing is said of figures as new as yours."""
    _loaded(window)
    _without(path, registry, "Prices", "Targets")
    _save(qtbot, window)
    assert _results(path, registry) == {
        "Prices": "Prices at first", "Targets": "Targets at first"}
    assert not asked.questions and not news.said


def test_what_is_said_of_a_figure_that_is_gone(qtbot, window, path, registry,
                                               asked, news):
    assert window.engine.cache.materialize(_step(window.graph, "Targets"))
    assert not window.engine.cache.is_resident(_step(window.graph, "Prices"))
    before = _without(path, registry, "Prices")
    _save(qtbot, window)
    assert stamp(path) == before
    (said,) = news.said
    assert said.text == (
        "The last result of Prices was only in the old file. Prices is out of "
        "date until it is run again.")


def test_both_go_in(qtbot, window, path, registry, asked, news):
    """What I typed and what they have worked out, also where I have an older
    result of that in memory."""
    _loaded(window)
    _theirs(path, registry, newer=["Targets"])
    at = _at(path)
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert not asked.questions
    assert _values(path, registry)["Prices"] == "mine"
    assert _results(path, registry) == {"Targets": "Targets, newer"}
    assert _here(window, "Targets") == "Targets, newer"
    (said,) = news.said
    assert _today(said.text) == (
        f"Newer figures that were saved at {at} are in this window now.")


def test_one_result_of_mine_is_no_reason_to_replace_theirs(
        qtbot, window, path, registry, asked):
    """Whether the file has it already or not: each step gets the newer one."""
    _theirs(path, registry, newer=["Targets"])
    step = _step(window.graph, "Prices")
    window.engine.cache.set(step, {"value": "Prices, mine"}, 0.1)
    _save(qtbot, window)
    assert _results(path, registry) == {"Prices": "Prices, mine",
                                        "Targets": "Targets, newer"}
    assert not asked.questions


def test_a_result_no_file_can_hold(qtbot, window, path, registry, asked):
    """That one is here and never there."""
    step = _step(window.graph, "Prices")
    window.engine.cache.set(step, {"value": threading.Lock()}, 0.1)
    _theirs(path, registry, newer=["Targets"])
    for _ in range(2):
        _save(qtbot, window)
        assert _results(path, registry)["Targets"] == "Targets, newer"
    assert not asked.questions


# --------------------------------------------------- where it can't be written

@pytest.mark.parametrize("gone", ["file", "folder"])
def test_what_isn_t_there(qtbot, window, path, registry, asked, save_as,
                          tmp_path, gone):
    _loaded(window)
    if gone == "file":
        path.unlink()
    else:
        path.parent.rename(tmp_path / "away")
    _type(window, "Prices", "mine")
    copy = tmp_path / "here.flograph"
    save_as.path = str(copy)
    asked.answers = [TRY_AGAIN, ON_THIS_PC]
    _save(qtbot, window)
    assert len(asked.questions) == 2
    question = asked.questions[0]
    assert question.text.endswith("Nothing is lost yet.")
    assert "shared" in question.text
    assert ("can't be reached" in question.text) == (gone == "folder")
    assert question.buttons == (
        "Save a Copy on This PC\N{HORIZONTAL ELLIPSIS}", "Try Again")
    assert Path(save_as.offered[0]).parent != path.parent
    assert Path(save_as.offered[0]).name == path.name
    assert not path.exists()
    assert _values(copy, registry)["Prices"] == "mine"


def test_the_folder_comes_back(qtbot, window, path, registry, monkeypatch,
                               tmp_path):
    path.parent.rename(tmp_path / "away")
    _type(window, "Prices", "mine")

    def choose(*_args):
        (tmp_path / "away").rename(path.parent)
        return TRY_AGAIN
    monkeypatch.setattr(keeping, "choose", choose)
    _save(qtbot, window)
    assert _values(path, registry)["Prices"] == "mine"


def test_the_window_doesn_t_wait_for_a_drive(qtbot, window, path, monkeypatch):
    """Of a file on the network, nothing is asked on the window's own thread:
    a server that is away can take a minute to say so."""
    monkeypatch.setattr(keeping, "far_away", lambda _path: True)
    here, waited = threading.current_thread(), []

    def watched(real):
        def look(place, *args, **options):
            if (threading.current_thread() is here
                    and str(path.name) in str(place)):
                waited.append(str(place))
            return real(place, *args, **options)
        return look
    _type(window, "Prices", "mine")
    with monkeypatch.context() as patched:
        for name in ("stat", "lstat", "scandir", "listdir", "open"):
            patched.setattr(os, name, watched(getattr(os, name)))
        for name in ("isdir", "isfile", "exists", "getmtime"):
            patched.setattr(os.path, name, watched(getattr(os.path, name)))
        for name in ("is_dir", "is_file", "exists", "stat", "open"):
            patched.setattr(Path, name, watched(getattr(Path, name)))
        window._save()
        began = list(waited)
        _written(qtbot, window)
    assert began == []


@pytest.mark.parametrize("where", ["plan_project_save", "write_project"])
@pytest.mark.parametrize("far", [False, True], ids=["here", "far"])
@pytest.mark.parametrize("results", [False, True], ids=["flow", "results"])
@pytest.mark.parametrize("problem", [
    OSError(errno.EIO, "The drive is out of order"),
    ValueError("Something nobody has thought of")], ids=["disk", "fault"])
def test_a_save_that_fails_leaves_the_window_open(
        qtbot, window, path, asked, monkeypatch, where, results, far, problem):
    """Whatever it is that went wrong."""
    if not results:
        window.engine.cache.clear()
    monkeypatch.setattr(keeping, "far_away", lambda _path: far)
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *_args, **_options: QMessageBox.Save)

    def fail(*_args, **_options):
        raise problem
    monkeypatch.setattr(cp, where, fail)
    monkeypatch.setattr(sys, "excepthook", lambda *_: None)
    _type(window, "Prices", "mine")
    window.show()
    window.confirm_close = True
    assert not window.close()
    window.confirm_close = False
    assert window.isVisible()
    assert not window.undo_stack.isClean()
    (said,) = asked.errors
    assert str(problem.args[-1]) in said


def test_so_does_a_question_that_fails(qtbot, window, path, registry, asked,
                                       monkeypatch):
    """What the save found out comes back from its thread."""
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *_args, **_options: QMessageBox.Save)
    monkeypatch.setattr(sys, "excepthook", lambda *_: None)

    def fail(*_args):
        raise ValueError("Something nobody has thought of")
    monkeypatch.setattr(keeping, "choose", fail)
    _theirs(path, registry, _their_targets)
    _type(window, "Prices", "mine")
    window.confirm_close = True
    assert not window.close()
    window.confirm_close = False
    (said,) = asked.errors
    assert "nobody has thought of" in said


def test_a_file_that_can_only_be_read(qtbot, window, path, asked, save_as,
                                      monkeypatch):
    before = path.read_bytes()
    monkeypatch.setattr(container.os, "access", lambda *_: False)
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert not asked.questions and not asked.errors
    assert save_as.titles == [keeping._TITLES["read only"]]
    assert Path(save_as.offered[0]).parent != path.parent
    assert path.read_bytes() == before and not window.undo_stack.isClean()


def test_a_full_disk_is_said_as_before(qtbot, window, path, asked,
                                       monkeypatch):
    def full(*_args, **_options):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    monkeypatch.setattr(cp, "_write_planned_blobs", full)
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert not asked.questions and len(asked.errors) == 1
    assert window._save_failed and not window.undo_stack.isClean()


@pytest.mark.parametrize("kind, stays", [
    ("temp", False), ("mail", False), ("zip", False),
    ("downloads", True), ("desktop", True), ("", True)])
def test_a_folder_that_is_emptied(qtbot, window, path, save_as, monkeypatch,
                                  tmp_path, registry, kind, stays):
    monkeypatch.delenv("FLOGRAPH_ASK")
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    monkeypatch.setattr(keeping.places, "kind_of_folder", lambda _: kind)
    _type(window, "Prices", "mine")
    save_as.path = str(tmp_path / "kept.flograph")
    _save(qtbot, window)
    assert bool(save_as.offered) == (not stays)
    if not stays:
        assert save_as.titles == [keeping._TITLES["passing"]]
        assert _values(path, registry)["Prices"] == "1"
        # where they have put it themselves it stays, whatever folder that is
        _type(window, "Prices", "mine again")
        _save(qtbot, window)
        assert len(save_as.offered) == 1
        assert _values(save_as.path, registry)["Prices"] == "mine again"


# ------------------------------------------- results that were in the old file

def _only_there(window, path, registry):
    """They have run both steps, and this window has read neither result."""
    return _theirs(path, registry, _their_note, newer=["Prices", "Targets"])


def test_replaced_with_the_figures_they_have(qtbot, window, path, registry,
                                             asked, news):
    """What they changed is gone, and not what they worked out."""
    _only_there(window, path, registry)
    ran = []
    window.engine.node_started.connect(ran.append)
    asked.answers = [REPLACE]
    _save(qtbot, window)
    assert _results(path, registry) == {"Prices": "Prices, newer",
                                        "Targets": "Targets, newer"}
    assert "theirs" not in serialization.load(path, registry).frames
    assert window.undo_stack.isClean() and ran == []
    assert _here(window, "Targets") == "Targets, newer"


@pytest.mark.parametrize("gone", ["saved over", "the folder"])
def test_a_copy_has_what_there_is(qtbot, window, path, registry, asked, news,
                                  save_as, tmp_path, gone):
    if gone == "saved over":
        _only_there(window, path, registry)
        asked.answers = [COPY]
    else:
        path.parent.rename(tmp_path / "away")
        asked.answers = [ON_THIS_PC]
    copy = tmp_path / "mine.flograph"
    save_as.path = str(copy)
    _save(qtbot, window)
    assert _results(copy, registry) == ({
        "Prices": "Prices, newer", "Targets": "Targets, newer"}
        # a page shows Targets, and that can be worked out: it reads nothing
        if gone == "saved over" else {"Targets": "1"})
    assert len(save_as.offered) == 1 and window.undo_stack.isClean()
    assert ("only in the old file" in news.said[-1].text) == (
        gone == "the folder")


@pytest.mark.parametrize("held", ["frozen", "manual"])
def test_what_is_only_run_when_asked_is_not_run(qtbot, window, path, registry,
                                                asked, news, held):
    """It gets the result that somebody else gave it. Here it was neither for
    them, and a frozen step has one of its own or none."""
    step = _step(window.graph, "Targets")
    getattr(window.graph, f"set_{held}")(step, True)
    _only_there(window, path, registry)
    ran = []
    window.engine.node_started.connect(ran.append)
    asked.answers = [REPLACE]
    _save(qtbot, window)
    assert ran == []
    assert ("Targets" in _results(path, registry)) == (held == "manual")
    assert ("The last result of Targets" in news.said[-1].text) == (
        held == "frozen")


# ... with steps above them

@pytest.fixture
def sales(window, qtbot, tmp_path):
    """Sales, read from a CSV file. A page shows Table and Sorted, both made
    from it, and Out writes it to a file. Only Table is in memory."""
    csv = tmp_path / "sales.csv"
    csv.write_text("n\n1\n2\n")
    graph, steps = window.graph, {}
    for name, kind, params in (
            ("Sales", "flograph.io.read_csv", {"path": str(csv)}),
            ("Table", "flograph.viz.show_table", {}),
            ("Sorted", "flograph.transform.sort", {"by": "n"}),
            ("Out", "flograph.io.write_csv",
             {"path": str(tmp_path / "out.csv")})):
        node = graph.add_node(window.registry.instantiate(kind))
        steps[name] = node.id
        graph.set_label(node.id, name)
        for setting, value in params.items():
            graph.set_param(node.id, setting, value)
        if name != "Sales":
            graph.connect(steps["Sales"], "table", node.id,
                          node.spec.inputs[0].name)
    for name in ("Table", "Sorted"):
        graph.add_tile("page", Tile(id=name, node_id=steps[name],
                                    rect=(0, 0, 200, 100)))
    window.engine.run_targets(list(steps.values()))
    qtbot.waitUntil(lambda: not window.engine.active, timeout=30000)
    window._save()
    _written(qtbot, window)
    window.open_path(window._project_path, confirm=False)
    assert window.engine.cache.materialize(steps["Table"])
    _on_disk_only(window, "Sales", "Sorted")
    ran = []
    window.engine.node_started.connect(
        lambda step, *_: ran.append(window.graph.nodes[step].label))
    return SimpleNamespace(csv=csv, steps=steps, ran=ran)


def _on_disk_only(window, *names):
    for name in names:
        entry = window.engine.cache.get(_step(window.graph, name))
        entry.outputs, entry.spilled = {}, True


def _they_refresh(path, registry, *names):
    """Their figures are a hundred times mine."""
    graph, cache = opened(path, registry)
    for name in names or ("Sales", "Table", "Sorted", "Out"):
        step = _step(graph, name)
        cache.set(step, {
            port: value * 100 if hasattr(value, "columns") else value
            for port, value in cache.outputs_for(step).items()}, 0.1)
    cp.write_project(path, cp.plan_project_save(graph, cache))
    return stamp(path)


def _sums(path, registry):
    return {name: int(value["n"].sum()) for name, value
            in _all_results(path, registry).items() if hasattr(value, "columns")}


def _all_results(path, registry):
    graph, cache = serialization.load(path, registry), OutputCache()
    return {graph.nodes[n].label: next(iter(cache.outputs_for(n).values()))
            for n in cp.register_cache(graph, cache, path)}


THEIRS = {"Sales": 300, "Table": 300, "Sorted": 300, "Out": 300}


def _state(window):
    """{step: what it has, or None for one that is out of date}."""
    return {name: None if node.dirty else int(_here(window, name)["n"].sum())
            for node in window.graph.nodes.values()
            if (name := node.label) in THEIRS}


@pytest.mark.parametrize("source", ["there", "changed", "gone"])
def test_all_their_figures(qtbot, window, path, registry, asked, news, sales,
                           source):
    """Nothing is run for that, so it doesn't matter what has become of the
    file that Sales reads."""
    _they_refresh(path, registry)
    if source == "gone":
        sales.csv.unlink()
    elif source == "changed":
        sales.csv.write_text("n\n10\n20\n")
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert _sums(path, registry) == THEIRS == _state(window)
    assert _values(path, registry)["Prices"] == "mine"
    assert not asked.questions and window.undo_stack.isClean()
    assert sales.ran == []


def test_a_flow_without_a_page(qtbot, window, path, registry, asked, sales):
    """No page has to show a figure for it to be kept."""
    window.graph.remove_page("page")
    _save(qtbot, window)
    _on_disk_only(window, "Sales", "Sorted")
    _they_refresh(path, registry)
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert _sums(path, registry) == THEIRS == _state(window)


def test_what_stands_below_is_worked_out_from_it(
        qtbot, window, path, registry, asked, news, sales, tmp_path):
    """If a page shows it. Sales itself is not read, and Out, which writes a
    file, waits until somebody presses Run."""
    _they_refresh(path, registry, "Sales")
    (tmp_path / "out.csv").unlink()
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert sorted(sales.ran) == ["Sorted", "Table"]
    assert _sums(path, registry) == {**THEIRS, "Out": 3}
    assert _state(window) == {**THEIRS, "Out": None}
    assert not (tmp_path / "out.csv").exists()
    assert news.said[-1].text.endswith(
        "in this window now. Out is out of date until it is run again.")
    assert window.undo_stack.isClean() and not asked.questions


@pytest.fixture
def chain(qtbot, window, sales):
    """And First, made from Sales, Second from that and Last from that. A page
    shows only Last. None of them is in memory."""
    graph, above, names = window.graph, "Sales", ("First", "Second", "Last")
    for name in names:
        node = graph.add_node(window.registry.instantiate(
            "flograph.transform.sort"))
        graph.set_label(node.id, name)
        graph.set_param(node.id, "by", "n")
        graph.connect(_step(graph, above), "table", node.id, "table")
        above = name
    graph.add_tile("page", Tile(id="last", node_id=_step(graph, "Last"),
                                rect=(0, 0, 200, 100)))
    _run(qtbot, window, "Last")
    _save(qtbot, window)
    _on_disk_only(window, "Sales", "Sorted", *names)
    sales.ran.clear()
    return names


def _run(qtbot, window, *names):
    window.engine.run_targets([_step(window.graph, name) for name in names])
    qtbot.waitUntil(lambda: not window.engine.active, timeout=30000)


@pytest.mark.parametrize("typed", [False, True])
def test_and_what_is_between_that_and_the_page(
        qtbot, window, path, registry, asked, sales, chain, typed):
    """Or Last would be made from the old result of Second."""
    if typed:       # so that nothing below First is in their file
        window.undo_stack.push(SetParamCommand(
            window.graph, _step(window.graph, "First"), "descending", True))
        _run(qtbot, window, "Last")
        sales.ran.clear()
    _they_refresh(path, registry, *(
        ["Sales", *chain] if typed else ["Sales"]))
    _save(qtbot, window)
    assert sorted(sales.ran) == ["First", "Last", "Second", "Sorted", "Table"]
    sums = _sums(path, registry)
    for name in ("Sales", *chain):
        assert not window.graph.nodes[_step(window.graph, name)].dirty
        assert sums[name] == 300 == _here(window, name)["n"].sum()
    current = opened(path, registry)[0]
    assert [node.label for node in current.nodes.values() if node.dirty] == [
        "Out"]


def test_a_result_that_was_worked_out_again_is_not_lost(
        qtbot, window, path, registry, asked, news, sales, chain):
    """They have set First another way and run it. Mine goes over theirs, whose
    results don't fit, and those I had were only in the file as it was."""
    def other(graph):
        graph.set_param(_step(graph, "First"), "descending", True)
    _theirs(path, registry, other, newer=chain)
    asked.answers = [REPLACE]
    _save(qtbot, window)
    assert len(asked.questions) == 1
    assert sorted(sales.ran) == sorted(chain)
    assert {_sums(path, registry)[name] for name in chain} == {3}
    assert not any("only in the old file" in said.text for said in news.said)


def test_a_failure_here_is_not_forgotten(qtbot, window, path, registry, asked,
                                         sales, chain):
    """First can't use the newest sales. Their older result of it goes in, and
    a page can still say why it is not a newer one."""
    _they_refresh(path, registry, "Sales", *chain)
    sales.csv.write_text("other\n10\n20\n")
    _run(qtbot, window, "Last")
    first = window.graph.nodes[_step(window.graph, "First")]
    failed = first.error
    assert first.status is NodeStatus.ERROR and failed is not None
    sales.ran.clear()
    _save(qtbot, window)
    assert first.status is NodeStatus.ERROR and first.error is failed
    assert sales.ran == []              # it would only fail once more
    for name in chain:
        assert window.graph.nodes[_step(window.graph, name)].dirty
        assert _all_results(path, registry)[name]["n"].sum() == 300


def test_a_page_that_shows_a_step_which_writes(
        qtbot, window, path, registry, asked, sales, tmp_path):
    window.graph.add_tile("page", Tile(id="out", node_id=sales.steps["Out"],
                                       rect=(0, 0, 200, 100)))
    _save(qtbot, window)
    _they_refresh(path, registry, "Sales")
    (tmp_path / "out.csv").unlink()
    _save(qtbot, window)
    assert not (tmp_path / "out.csv").exists() and "Out" not in sales.ran
    assert _sums(path, registry) == {**THEIRS, "Out": 3}
    assert _state(window)["Out"] is None


def test_nor_by_way_of_what_is_above_it(qtbot, window, path, registry, asked,
                                        sales, tmp_path):
    """They have found Goals out of date. A page shows it, so it is worked out,
    and what writes it to a file waits, although I have run that since."""
    graph, filed = window.graph, tmp_path / "goals.csv"
    goals = graph.add_node(window.registry.instantiate("flograph.io.table"))
    graph.set_label(goals.id, "Goals")
    writes = graph.add_node(window.registry.instantiate(
        "flograph.io.write_csv"))
    graph.set_label(writes.id, "Filed")
    graph.set_param(writes.id, "path", str(filed))
    graph.connect(goals.id, goals.spec.outputs[0].name,
                  writes.id, writes.spec.inputs[0].name)
    graph.add_tile("page", Tile(id="goals", node_id=goals.id,
                                rect=(0, 0, 200, 100)))
    window.engine.run_targets([writes.id])
    qtbot.waitUntil(lambda: not window.engine.active, timeout=30000)
    _save(qtbot, window)
    theirs, results = opened(path, registry)
    for step in (goals.id, writes.id):
        theirs.mark_behind(step)
    window.engine.refresh([writes.id])
    window.engine.run_targets([writes.id])
    qtbot.waitUntil(lambda: not window.engine.active, timeout=30000)
    assert filed.exists() and "Filed" in sales.ran
    filed.unlink()
    sales.ran.clear()
    cp.write_project(path, cp.plan_project_save(theirs, results))
    _save(qtbot, window)
    assert sales.ran == ["Goals"] and not filed.exists()
    assert not graph.nodes[goals.id].dirty and graph.nodes[writes.id].dirty


@pytest.mark.parametrize("held", ["frozen", "manual"])
def test_a_step_that_waits_has_their_result(qtbot, window, path, registry,
                                            asked, sales, held):
    """It is the one somebody gave it, and it is not run."""
    getattr(window.graph, f"set_{held}")(sales.steps["Sales"], True)
    _save(qtbot, window)
    _on_disk_only(window, "Sales", "Sorted")
    _they_refresh(path, registry)
    sales.csv.write_text("n\n10\n20\n")
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert _sums(path, registry) == THEIRS == _state(window)
    assert sales.ran == [] and not asked.questions


def test_their_file_is_complete_and_mine_is_not(qtbot, window, path, registry,
                                                asked, sales):
    """After an edit that I took back, and with something that only I have
    run: Sorted has no older result here, and gets theirs all the same."""
    window.undo_stack.push(SetParamCommand(
        window.graph, sales.steps["Sorted"], "descending", True))
    window.undo_stack.undo()
    assert not window.engine.cache.has(sales.steps["Sorted"])
    _they_refresh(path, registry)
    window.engine.cache.set(_step(window.graph, "Prices"),
                            {"value": "Prices, mine"}, 0.1)
    _save(qtbot, window)
    assert _all_results(path, registry)["Prices"] == "Prices, mine"
    assert _sums(path, registry) == THEIRS == _state(window)


@pytest.mark.parametrize("answer", [COPY, REPLACE])
def test_theirs_has_other_settings_and_newer_figures(
        qtbot, window, path, registry, asked, sales, save_as, tmp_path,
        answer):
    _they_refresh(path, registry)
    theirs = _theirs(path, registry, _their_note)
    sales.csv.unlink()
    _type(window, "Prices", "mine")
    asked.answers = [answer]
    save_as.path = str(tmp_path / "mine.flograph")
    _save(qtbot, window)
    file = path if answer == REPLACE else save_as.path
    assert (stamp(path) == theirs) == (answer == COPY)
    assert _sums(file, registry) == THEIRS == _state(window)
    assert _values(file, registry)["Prices"] == "mine"
    assert len(asked.questions) == 1 and window.undo_stack.isClean()


def _of_newer_figures(news):
    return [said.text for said in news.said if "Newer figures" in said.text]


def _all_there_is(window):
    return {node.label: (
        node.dirty, node.status, (entry := window.engine.cache.get(node.id))
        and (entry.timestamp, entry.resident))
        for node in window.graph.nodes.values()}


@pytest.mark.parametrize("why", ["cancelled", "a full disk"])
def test_no_save_and_nothing_is_different(qtbot, window, path, registry, asked,
                                          news, sales, monkeypatch, why):
    """Also where nothing that is on disk only could be worked out again."""
    _they_refresh(path, registry)
    sales.csv.unlink()
    if why == "cancelled":
        _theirs(path, registry, _their_note)
        asked.answers = [CANCEL]
    else:
        def full(*_args, **_options):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        monkeypatch.setattr(cp, "_write_planned_blobs", full)
    _type(window, "Prices", "mine")
    before, stands = _all_there_is(window), window.keeping.stamp
    theirs = stamp(path)
    _save(qtbot, window)
    assert _all_there_is(window) == before and sales.ran == []
    assert stamp(path) == theirs and window.keeping.stamp is stands
    assert not window.undo_stack.isClean() and window._save_failed
    assert not _of_newer_figures(news)
    monkeypatch.undo()


def test_a_result_that_was_found_to_be_gone(qtbot, window, path, registry,
                                            asked, sales):
    """Somebody wanted to look at Sorted before the save. It has no result
    since, and gets theirs."""
    _they_refresh(path, registry)
    window.engine.warm_entries([sales.steps["Sorted"]])
    qtbot.waitUntil(lambda: window.graph.nodes[sales.steps["Sorted"]].dirty,
                    timeout=30000)
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert _sums(path, registry) == THEIRS == _state(window)


def test_a_result_that_went_with_an_edit(qtbot, window, path, registry, asked,
                                         sales):
    """That one waits for Run, as it does without anybody else."""
    _they_refresh(path, registry)
    window.undo_stack.push(SetParamCommand(
        window.graph, sales.steps["Sorted"], "descending", True))
    _save(qtbot, window)
    assert sales.ran == [] and "Sorted" not in _sums(path, registry)
    assert _state(window) == {**THEIRS, "Sorted": None}


def test_a_run_is_not_disturbed(qtbot, window, path, registry, asked, news,
                                sales, monkeypatch):
    """The file has their figures at once, and the window when it is over."""
    _they_refresh(path, registry, "Table")
    engine = window.engine
    with monkeypatch.context() as patched:
        patched.setattr(type(engine), "active", True)
        _type(window, "Prices", "mine")
        _save(qtbot, window)
        assert _sums(path, registry)["Table"] == 300
        assert _state(window)["Table"] == 3 and not _of_newer_figures(news)
        # and a save before that writes them once more, and not my own
        _type(window, "Prices", "mine again")
        _save(qtbot, window)
        assert _sums(path, registry)["Table"] == 300
    engine.run_finished.emit(True)
    assert _state(window)["Table"] == 300 and _of_newer_figures(news)


def test_somebody_who_never_stops_saving(qtbot, window, path, registry, asked,
                                         monkeypatch):
    """A few times, and then it is said that the file is in use."""
    write, times = cp.write_project, []

    def they_first(file, plan, **options):
        times.append(1)
        monkeypatch.setattr(cp, "write_project", write)
        _theirs(path, registry, newer=["Targets"])
        monkeypatch.setattr(cp, "write_project", they_first)
        return write(file, plan, **options)
    monkeypatch.setattr(cp, "write_project", they_first)
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert 1 < len(times) < 20 and len(asked.errors) == 1
    monkeypatch.setattr(cp, "write_project", write)
    assert _results(path, registry)["Targets"] == "Targets, newer"
    assert window._save_failed and not window.undo_stack.isClean()


# --------------------------------------------------------- the quiet line

def _to_the_front(window):
    QApplication.sendEvent(window, QEvent(QEvent.WindowActivate))


def _looked(qtbot, window):
    qtbot.waitUntil(lambda: not window.keeping._looking.looking, timeout=20000)


def test_coming_to_the_front(qtbot, window, path, registry, asked, news,
                             monkeypatch):
    _to_the_front(window)
    _looked(qtbot, window)
    assert news.said == []
    _theirs(path, registry, _their_targets)
    _type(window, "Prices", "mine")
    _to_the_front(window)
    _looked(qtbot, window)
    (said,) = news.said
    assert _today(said.text) == f"This file was saved again at {_at(path)}."
    assert not asked.questions          # and nobody is interrupted
    opened = []
    monkeypatch.setattr(window, "open_path", opened.append)
    said.button[1]()
    qtbot.waitUntil(lambda: opened == [str(path)], timeout=20000)


def test_it_is_not_offered_any_more(qtbot, window, path, registry, asked,
                                    news, monkeypatch):
    """Once it was replaced, or another has come after it."""
    gone = []
    monkeypatch.setattr(window.page_notice, "unsay", gone.append)
    for _ in range(2):
        _theirs(path, registry, newer=["Targets"])
        window.keeping.look()
        _looked(qtbot, window)
    first, second = (said.key for said in news.said)
    assert first in gone and second not in gone
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    assert gone[-1] == second


def test_open_the_newer_one(qtbot, window, path, registry, news, monkeypatch):
    """With unsaved changes that asks about them first, as opening does."""
    _theirs(path, registry, _their_targets)
    window.keeping.look()
    _looked(qtbot, window)
    _type(window, "Prices", "mine")
    answers = [QMessageBox.Cancel, QMessageBox.Discard]
    monkeypatch.setattr(QMessageBox, "question", lambda *_: answers.pop(0))
    news.said[0].button[1]()
    qtbot.waitUntil(lambda: len(answers) == 1, timeout=20000)
    assert window.graph.nodes[_step(window.graph, "Prices")].params[
        "value"] == "mine"
    news.said[0].button[1]()
    qtbot.waitUntil(lambda: not answers, timeout=20000)
    assert window.graph.nodes[_step(window.graph, "Targets")].params[
        "value"] == "theirs"
    assert window.keeping.stamp == stamp(path)


def test_only_its_time_is_another(qtbot, window, path, news):
    os.utime(path, (5000.0, 5000.0))
    window.keeping.look()
    _looked(qtbot, window)
    assert news.said == []
    assert window.keeping.stamp == stamp(path)


def test_its_own_save_is_no_news(qtbot, window, path, news):
    """Not even to a look that was under way."""
    before = window.keeping.stamp
    _type(window, "Prices", "mine")
    _save(qtbot, window)
    window.keeping._say_newer((before, stamp(path)))
    assert news.said == []


@pytest.mark.parametrize("what", ["gone", "half of it"])
def test_what_can_t_be_told_is_not_said(qtbot, window, path, news, what):
    if what == "gone":
        path.unlink()
    else:
        path.write_bytes(path.read_bytes()[:200])
    window.keeping.look()
    _looked(qtbot, window)
    assert news.said == []


def test_a_flow_without_a_file_has_nothing_to_look_at(window):
    window._new_project()
    window.keeping.look()
    assert not window.keeping._looking.looking


# ------------------------------------------------------------- in words

def test_the_time_in_words():
    now = datetime.now()
    before = container.Stamp(1, 0, "a")

    def at(when, earlier=before):
        return keeping._at(container.Stamp(
            1, int(when.timestamp() * 1e9), "b"), earlier)
    assert at(now) == f" at {now:%H:%M}"
    old = now.replace(year=now.year - 1, day=3, month=2, hour=7, minute=5)
    assert at(old) == f" on 3 {old:%B} {old.year} at 07:05"
    assert at(old, container.Stamp(1, int(now.timestamp() * 1e9), "a")) == ""


@pytest.mark.parametrize("names, said", [
    (["A"], "A"), (["A", "B"], "A and B"), (["A", "B", "C"], "A, B and C"),
    (["A", "B", "C", "D", "E"], "A, B and 3 others"), (["A", "A"], "A")])
def test_names_in_words(names, said):
    assert keeping._listed(names) == said


@pytest.mark.parametrize("button, answer", [
    ("First...", 0), ("Second", 1), ("", -1)])
def test_the_box_itself(qtbot, window, button, answer):
    def click():
        box = QApplication.activeModalWidget()
        assert box.defaultButton().text() == "First..."
        if not button:
            return box.reject()
        next(b for b in box.buttons() if b.text() == button).click()
    QTimer.singleShot(0, click)
    assert keeping.choose(window, "Title", "Text", "More", "First...",
                          "Second") == answer
