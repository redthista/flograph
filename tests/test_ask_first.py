"""The question before a flow that was not saved on this PC is opened
(ui/ask_first.py). Nothing of the flow may run before the answer, whichever way
it is opened and wherever its code is, and nothing after a no. What it goes by
is in test_allowed.py.

A flow here leaves word by making an empty file. That it does so after a yes
shows that the test would notice."""
import base64
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
import warnings
import zipfile
from pathlib import Path

import pandas as pd
import pytest
from PySide6.QtCore import QMimeData, QPointF, QSettings, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QMessageBox)

from flograph import allowed, app, opening, places, what_it_runs
from flograph.core import (
    Graph, NodeRegistry, Page, container, recovery, serialization)
from flograph.core.managed_folder import FILES_PARAM
from flograph.engine import cache_persistence as cp
from flograph.engine.cache import OutputCache
from flograph.engine.runstats import RunHistory
from flograph.ui import ask_first, mainwindow as mod, what_changed
from flograph.ui import recovery as ui_recovery
from flograph.ui.commands import SetLabelCommand
from flograph.ui.report.html import report_html
from flograph.ui.start_screen import example_entries

TABLE = "flograph.io.table"
SHOWN = "flograph.viz.show_table"
STEP = """
NODE = {{"label": "Theirs", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("out", "any")]}}
PARAMS = {params}
{top}
def run(ctx):
    return {{"out": 1}}
"""


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture(autouse=True)
def asks(tmp_path, monkeypatch):
    """flograph asks, with a list and settings of its own."""
    monkeypatch.delenv("FLOGRAPH_ASK")
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    monkeypatch.setattr(allowed, "_disk", lambda path: allowed._HERE)
    monkeypatch.setattr(allowed, "_PATIENCE_S", 60)     # for a busy machine
    monkeypatch.setattr(places, "kind_of_folder", lambda folder: "")
    ini_path = str(tmp_path / "test_settings.ini")
    monkeypatch.setattr(
        mod, "QSettings",
        lambda *a, **k: QSettings(ini_path, QSettings.IniFormat))
    path = list(sys.path)
    yield
    sys.path[:] = path


@pytest.fixture(autouse=True)
def told(monkeypatch):
    """What was said in a box, each answered with the last of `answers`."""
    texts = []
    for kind in ("critical", "warning", "information"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *_:
                            texts.append(text))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: (
        texts.append(args[2]), QMessageBox.Discard)[1])
    return texts


@pytest.fixture
def window(qtbot, registry):
    win = mod.MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    return win


@pytest.fixture
def theirs(tmp_path):
    folder = tmp_path / "from Anna"
    folder.mkdir()
    return folder


@pytest.fixture
def word(tmp_path):
    return tmp_path / "word"


class LeavesWord:
    """Does so when it is taken out of a file."""

    def __init__(self, word):
        self.word = word

    def __reduce__(self):
        return Path.touch, (self.word,)


# ------------------------------------------------------- flows from elsewhere

def _write(path, *steps, pages=(), results=None, **more):
    """A project as it comes from another PC: nothing of it runs here."""
    path = Path(path)
    with container.BundleWriter(path) as writer:
        writer.write_project({"schema": 1, "graph": {
            "nodes": list(steps), "connections": [], "frames": [],
            "pages": list(pages)}, **more})
        writer.write_manifest({"nodes": {}})
        writer.commit()
    return str(path)


def _step(kind="flograph.scripting.python_script", name="a", **more):
    return {"id": name, "type": kind, "pos": [0, 0], "params": {}, **more}


def _code(top="", params="[]"):
    return STEP.format(top=top, params=params)


def _touch(word):
    return f"__import__('pathlib').Path({str(word)!r}).touch()"


def _by_its_code(folder, word):
    return _write(folder / "Sales.flograph", _step(code=_code(_touch(word))))


def _by_its_settings(folder, word):
    return _write(folder / "Sales.flograph", _step(
        code=_code(params=f"[{_touch(word)}] and []")))


def _by_a_step_nobody_has(folder, word):
    return _write(folder / "Sales.flograph", _step(
        "pack.other.step", code=_code(_touch(word))))


def _by_the_flow_alone(folder, word):
    path = folder / "Sales.flowf"
    path.write_text(json.dumps({"schema": 1, "graph": {
        "nodes": [_step("user.mine", code=_code(_touch(word)))],
        "connections": [], "frames": [], "pages": []}}), encoding="utf-8")
    return str(path)


def _by_what_lies_beside_it(folder, word):
    name = f"beside_{uuid.uuid4().hex}"
    (folder / f"{name}.py").write_text(_touch(word), encoding="utf-8")
    return _write(folder / "Sales.flograph", _step(code=_code(f"import {name}")))


def _with_a_result(folder, word, registry):
    graph, cache = Graph(), OutputCache()
    node = graph.add_node(registry.instantiate(SHOWN))
    cache.set(node.id, {"table": pd.DataFrame({"a": [1]}),
                        "word": LeavesWord(word)}, 0.1)
    path = folder / "Sales.flograph"
    return graph, cache, path


def _by_a_result(folder, word, registry):
    graph, cache, path = _with_a_result(folder, word, registry)
    cp.write_project(path, cp.plan_project_save(graph, cache, RunHistory()))
    return str(path)


def _by_a_result_beside_it(folder, word, registry):
    graph, cache, path = _with_a_result(folder, word, registry)
    path.write_text(json.dumps(serialization.graph_to_dict(graph)),
                    encoding="utf-8")
    cp.save_cache(graph, cache, path)
    assert cp.has_sidecar(path)
    return str(path)


WAYS = [_by_its_code, _by_its_settings, _by_a_step_nobody_has,
        _by_the_flow_alone, _by_what_lies_beside_it, _by_a_result,
        _by_a_result_beside_it]


@pytest.fixture(params=WAYS, ids=lambda way: way.__name__.strip("_"))
def file(request, theirs, word, registry):
    more = ((registry,) if request.param in (
        _by_a_result, _by_a_result_beside_it) else ())
    path = request.param(theirs, word, *more)
    word.unlink(missing_ok=True)
    return path


# -------------------------------------------------------------- the question

def _page(qtbot, window):
    """The question, once it can be answered and all that it says is there."""
    assert ask_first.is_up(window) and window.front_page_visible
    page = window._asking.page
    qtbot.waitUntil(lambda: page.open_button.isEnabled() and not any(
        each.looking for each in (page._reading, page._around, page._copying)),
        timeout=20000)
    return page


def _said(page):
    """All that the page says."""
    rows = [page._rows.itemAt(at).widget().text()
            for at in range(page._rows.count())]
    return "\n".join([page.about.text(), *rows, page.how_often.text()]).replace(
        "\u200b", "")


def _settle(qtbot, window):
    """Until what a flow shows has been read and drawn."""
    qtbot.waitUntil(lambda: window._cache_load_signals is None, timeout=20000)
    qtbot.wait(50)


def _click(page, button):
    getattr(page, button).click()


# ------------------------------------------ nothing before, nothing after a no

def test_nothing_of_it_runs_before_a_yes(qtbot, window, file, word):
    flow = window.graph
    assert not window.open_path(file)
    page = _page(qtbot, window)
    page._show_more()
    page._show_more()
    _settle(qtbot, window)
    assert not word.exists()
    assert window.graph is flow and window._project_path is None

    _click(page, "open_button")
    assert not ask_first.is_up(window) and not window.front_page_visible
    assert window._project_path == file
    qtbot.waitUntil(word.exists, timeout=20000)


def test_nor_after_a_no(qtbot, window, file, word):
    _settle(qtbot, window)
    flow = window.graph
    window.open_path(file)
    _click(_page(qtbot, window), "no_button")
    _settle(qtbot, window)
    assert not word.exists()
    assert window.graph is flow and window._project_path is None
    assert window.start_screen_visible      # there was nothing else open
    # and it is asked about again, for nobody has said yes
    assert not window.open_path(file)
    assert ask_first.is_up(window)


def test_what_lies_beside_it_is_found_once_it_is_open(
        qtbot, window, theirs, word, monkeypatch):
    """Not before, even where flograph was started in that very folder."""
    monkeypatch.chdir(theirs)
    sys.path[:] = ["", str(theirs), *sys.path]
    (theirs / "prices_of_anna.py").write_text(_touch(word), encoding="utf-8")
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    page = _page(qtbot, window)
    assert importlib.util.find_spec("prices_of_anna") is None
    _click(page, "no_button")
    assert importlib.util.find_spec("prices_of_anna") is None

    window.open_path(path)
    _click(_page(qtbot, window), "open_button")
    assert importlib.util.find_spec("prices_of_anna") is not None
    assert Path(sys.path[-1]).samefile(theirs)      # after Python's own
    assert not word.exists()


# ---------------------------------------------------------------- every door

def _by_the_recent_list(window, path, _monkeypatch):
    window.settings.setValue("recent_files", [path])
    window.show_start_screen()
    [row] = window._start_screen.rows()
    row._on_open(path)


def _by_the_title_bar(window, path, _monkeypatch):
    window.settings.setValue("favorite_workflows", [path])
    window.open_path(path)


def _by_file_open(window, path, monkeypatch):
    monkeypatch.setattr(QFileDialog, "getOpenFileName",
                        lambda *_: (path, ""))
    window.action_open.trigger()


def _by_the_command_line(window, path, _monkeypatch):
    app._begin(window, path)


@pytest.mark.parametrize("door", [
    _by_the_recent_list, _by_the_title_bar, _by_file_open,
    _by_the_command_line], ids=lambda door: door.__name__.strip("_"))
def test_every_door_leads_to_the_question(
        qtbot, window, theirs, word, monkeypatch, door):
    path = _by_its_code(theirs, word)
    door(window, path, monkeypatch)
    page = _page(qtbot, window)
    assert not word.exists()
    _click(page, "no_button")
    _settle(qtbot, window)
    assert not word.exists() and window.start_screen_visible

    door(window, path, monkeypatch)
    _click(_page(qtbot, window), "open_button")
    assert word.exists() and window._project_path == path
    word.unlink()
    door(window, path, monkeypatch)     # and once is enough
    assert word.exists() and not ask_first.is_up(window)


def test_a_flow_dropped_on_the_canvas_is_not_opened(window, theirs, word):
    path = _by_its_code(theirs, word)
    data = QMimeData()
    data.setUrls([QUrl.fromLocalFile(path)])
    event = QDropEvent(QPointF(5, 5), Qt.CopyAction, data, Qt.LeftButton,
                       Qt.NoModifier)
    window.view.dropEvent(event)
    assert not word.exists() and not window.graph.nodes


def test_an_example_needs_no_question(qtbot, window):
    _title, path = example_entries()[0]
    window._open_example(Path(path))
    assert window.graph.nodes and not ask_first.is_up(window)
    assert window.open_path(str(path))      # nor when it is chosen as a file


def test_the_offer_of_unsaved_work_waits(qtbot, window, theirs, word,
                                         monkeypatch):
    """It would load a flow, and stand in front of the question."""
    offered = []
    monkeypatch.setattr(window, "offer_recovery",
                        lambda: offered.append(ask_first.is_up(window)))
    path = _by_its_code(theirs, word)
    for button in ("no_button", "open_button"):
        app._begin(window, path)
        page = _page(qtbot, window)
        assert offered == []
        _click(page, button)
        qtbot.waitUntil(lambda: offered == [False], timeout=20000)
        offered.clear()
    app._begin(window, "")          # and with no file there is no waiting
    assert offered == [False]


def test_unsaved_work_is_put_back_without_a_question(qtbot, window, tmp_path,
                                                     word):
    """The copy flograph made of it, in its own folder."""
    copy = recovery.RecoveryCopy()
    copy.path = copy.path.with_name(f"flow-{2 ** 31 - 5}-1000-abcdef01.json")
    assert copy.write(copy.next_turn(), {"schema": 1, "graph": {
        "nodes": [_step(code=_code(_touch(word)))], "connections": [],
        "frames": [], "pages": []}}, None)
    [left] = recovery.leftovers()
    assert ui_recovery.restore(window, left)
    assert word.exists() and not ask_first.is_up(window)


def test_the_check_after_an_update_waits_for_the_yes(
        qtbot, window, theirs, monkeypatch):
    """What an update changes is found out by loading the flow again, in
    another process."""
    begun = []
    monkeypatch.setattr(window.what_changed, "opened",
                        lambda path, quiet=False: begun.append(path))
    monkeypatch.setattr(what_changed.Child, "start",
                        lambda self, path, options: begun.append(options))
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    _click(_page(qtbot, window), "no_button")
    _settle(qtbot, window)
    assert begun == []
    window.open_path(path)
    _click(_page(qtbot, window), "open_button")
    assert begun == [path]


# ------------------------------------------------- the user's own is not asked

def _save(qtbot, window):
    assert window._save()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)
    assert not window._save_failed


def _own(qtbot, window, path, monkeypatch):
    """A flow of one's own, saved by Save As."""
    window.graph.add_node(window.registry.instantiate(TABLE))
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *_: (str(path), ""))
    assert window._save_as()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)
    return str(path)


def test_ones_own_flow_opens_at_once(qtbot, window, tmp_path, monkeypatch):
    path = _own(qtbot, window, tmp_path / "mine.flograph", monkeypatch)
    assert window.open_path(path)
    # after a save in place as well, and under another name
    window.undo_stack.push(SetLabelCommand(
        window.graph, next(iter(window.graph.nodes)), "Changed"))
    _save(qtbot, window)
    assert window.open_path(path)
    other = _own(qtbot, window, tmp_path / "other.flograph", monkeypatch)
    assert window.open_path(other) and window.open_path(path)


def test_a_copy_made_by_hand_is_as_known_as_the_flow(
        qtbot, window, tmp_path, monkeypatch):
    path = _own(qtbot, window, tmp_path / "mine.flograph", monkeypatch)
    folder = tmp_path / "a stick"
    folder.mkdir()
    copy = str(shutil.copy2(path, folder / "copied.flograph"))
    assert window.open_path(copy)
    # with something else in it, it isn't that flow any more
    _write(folder / "again.flograph", _step(TABLE))
    assert not window.open_path(str(folder / "again.flograph"))


def test_a_workflow_that_was_exported_here_opens_at_once(
        window, tmp_path, monkeypatch):
    window.graph.add_node(window.registry.instantiate(TABLE))
    path = str(tmp_path / "steps.flowf")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (path, ""))
    assert window._export_workflow()
    assert window.open_path(path)


def test_a_flow_that_was_said_yes_to_may_change(qtbot, window, theirs):
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    _click(_page(qtbot, window), "open_button")
    _write(path, _step(TABLE), _step(TABLE, name="b"))
    assert window.open_path(path)
    assert len(window.graph.nodes) == 2


def test_a_download_is_asked_about_each_time(qtbot, window, theirs,
                                             monkeypatch):
    monkeypatch.setattr(allowed, "_is_downloaded", lambda path: True)
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    page = _page(qtbot, window)
    assert "was downloaded from the internet" in _said(page)
    assert "asked once for each download" in _said(page)
    _click(page, "open_button")
    assert window._project_path == path
    assert window.open_path(path)           # the very same file
    _write(path, _step(TABLE), _step(TABLE, name="b"))
    assert not window.open_path(path)       # another one, by the same name
    assert ask_first.is_up(window)


def test_with_the_setting_off_nothing_is_asked(qtbot, window, theirs, word):
    window.settings.setValue(allowed.SETTING, False)
    first = _write(theirs / "first.flograph", _step(TABLE))
    assert window.open_path(first)
    window.settings.setValue(allowed.SETTING, True)
    # it was opened here, and so it is known by now
    assert window.open_path(first)
    assert not window.open_path(_by_its_code(theirs, word))


# ------------------------------------------------------------------ a folder

def test_a_folder_can_be_allowed(qtbot, window, theirs, tmp_path):
    first = _write(theirs / "first.flograph", _step(TABLE))
    window.open_path(first)
    page = _page(qtbot, window)
    page.folder_box.click()
    _click(page, "open_button")
    assert window._project_path == first
    (theirs / "2026").mkdir()
    second = _write(theirs / "2026" / "second.flograph", _step(TABLE))
    assert window.open_path(second)
    assert allowed.folders() == [str(theirs)]
    # taken away again, its flows are asked about like any other
    allowed.set_folders([])
    assert not window.open_path(second)


def test_the_tick_is_only_for_this_answer(qtbot, window, theirs):
    window.open_path(_write(theirs / "first.flograph", _step(TABLE)))
    page = _page(qtbot, window)
    page.folder_box.click()
    _click(page, "no_button")
    assert allowed.folders() == []
    window.open_path(_write(theirs / "second.flograph", _step(TABLE)))
    assert not _page(qtbot, window).folder_box.isChecked()


@pytest.mark.parametrize("kind", ["downloads", "desktop", "mail"])
def test_not_every_folder_is_offered(qtbot, window, theirs, monkeypatch, kind):
    monkeypatch.setattr(places, "kind_of_folder", lambda folder: kind)
    window.open_path(_write(theirs / "Sales.flograph", _step(TABLE)))
    page = _page(qtbot, window)
    assert page.folder_box.isHidden()
    _click(page, "open_button")
    assert allowed.folders() == [] and window._project_path


# ------------------------------------------------- what was open, and the order

def test_the_flow_behind_it_stays_as_it_is(qtbot, window, tmp_path, theirs,
                                           monkeypatch, told):
    mine = _own(qtbot, window, tmp_path / "mine.flograph", monkeypatch)
    flow = window.graph
    window.undo_stack.push(SetLabelCommand(
        flow, next(iter(flow.nodes)), "Changed"))
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    page = _page(qtbot, window)
    # nobody has been asked whether to save anything yet
    assert told == [] and window.isWindowModified()
    assert window.page_bar_host.isHidden()
    _click(page, "no_button")
    assert window.graph is flow and window._project_path == mine
    assert window.isWindowModified() and not window.front_page_visible
    assert not window.page_bar_host.isHidden()

    window.open_path(path)
    page = _page(qtbot, window)
    _click(page, "open_button")
    assert len(told) == 1 and "unsaved changes" in told[0]
    assert window._project_path == path


def test_to_keep_what_is_open_after_all(qtbot, window, tmp_path, theirs,
                                        monkeypatch):
    mine = _own(qtbot, window, tmp_path / "mine.flograph", monkeypatch)
    window.undo_stack.push(SetLabelCommand(
        window.graph, next(iter(window.graph.nodes)), "Changed"))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *args: QMessageBox.Cancel)
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    _click(_page(qtbot, window), "open_button")
    assert window._project_path == mine and not window.front_page_visible


def test_from_the_start_screen_and_back(qtbot, window, tmp_path, theirs,
                                        monkeypatch):
    _own(qtbot, window, tmp_path / "mine.flograph", monkeypatch)
    window.show_start_screen()
    window.open_path(_write(theirs / "Sales.flograph", _step(TABLE)))
    page = _page(qtbot, window)
    qtbot.keyClick(page, Qt.Key_Escape)
    assert window.start_screen_visible


def test_something_else_is_opened_meanwhile(qtbot, window, tmp_path, theirs,
                                            word, monkeypatch):
    mine = _own(qtbot, window, tmp_path / "mine.flograph", monkeypatch)
    window.open_path(_by_its_code(theirs, word))
    page = _page(qtbot, window)
    # another one that needs a question takes its place
    window.open_path(_write(theirs / "Other.flograph", _step(TABLE)))
    page = _page(qtbot, window)
    assert "Other.flograph" in _said(page) and "Sales" not in _said(page)
    # and one that needs none is simply opened
    assert window.open_path(mine)
    assert not ask_first.is_up(window)
    page._open()                            # an answer nobody waits for
    assert window._project_path == mine and not word.exists()


def test_a_second_click_does_not_answer(window, theirs):
    """Of the double click that chose the file."""
    window.open_path(_write(theirs / "Sales.flograph", _step(TABLE)))
    page = window._asking.page
    page.open_button.click()
    page.no_button.click()
    assert ask_first.is_up(window) and window._project_path is None


def test_enter_does_not_answer(qtbot, window, theirs):
    window.open_path(_write(theirs / "Sales.flograph", _step(TABLE)))
    page = _page(qtbot, window)
    for key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
        qtbot.keyClick(page, key)
    assert ask_first.is_up(window) and window._project_path is None


# ------------------------------------------------------ it changes meanwhile

def test_a_file_that_changes_before_the_yes(qtbot, window, theirs, word):
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    page = _page(qtbot, window)
    _by_its_code(theirs, word)              # saved over it
    _click(page, "open_button")
    page = _page(qtbot, window)
    assert not word.exists() and window._project_path is None
    assert "has changed since you were asked." in _said(page)
    assert "in 1 step" in _said(page)
    _click(page, "open_button")
    assert word.exists() and window._project_path == path


def _in_its_place(path, make):
    """Another file where this one is, with its size and its date."""
    was = os.stat(path)
    os.unlink(path)
    make()
    with open(path, "ab") as file:      # a zip may have a remark at its end
        file.write(b" " * (was.st_size - os.path.getsize(path)))
    os.utime(path, ns=(was.st_mtime_ns, was.st_mtime_ns))
    now = os.stat(path)
    assert (now.st_size, now.st_mtime_ns) == (was.st_size, was.st_mtime_ns)


def test_another_file_of_the_same_size_and_date(qtbot, window, theirs, word):
    path = _write(theirs / "Sales.flograph", _step(
        TABLE, label="".join(uuid.uuid4().hex for _ in range(40))))
    window.open_path(path)
    page = _page(qtbot, window)
    _in_its_place(path, lambda: _by_its_code(theirs, word))
    _click(page, "open_button")
    page = _page(qtbot, window)
    assert not word.exists() and window._project_path is None
    assert "has changed since" in _said(page) and "in 1 step" in _said(page)
    _click(page, "open_button")
    assert word.exists() and window._project_path == path


def test_another_file_in_the_place_of_a_copy(qtbot, window, tmp_path, theirs,
                                             word, monkeypatch):
    """Known by what is in it, and by then something else is."""
    path = _own(qtbot, window, tmp_path / "mine.flograph", monkeypatch)
    copy = str(shutil.copy2(path, theirs / "Sales.flograph"))
    real = opening.read

    def read(path, **how):
        if not how:                     # to open it
            _in_its_place(copy, lambda: _by_its_code(theirs, word))
        return real(path, **how)
    monkeypatch.setattr(opening, "read", read)
    assert not window.open_path(copy, confirm=False)
    page = _page(qtbot, window)
    assert not word.exists() and "in 1 step" in _said(page)


def test_a_file_that_changes_after_the_yes(qtbot, window, theirs, word,
                                           monkeypatch):
    """While somebody thinks about what is open and not saved."""
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    page = _page(qtbot, window)
    asked = []
    real = window._confirm_discard
    monkeypatch.setattr(window, "_confirm_discard", lambda: (
        asked.append(1), _by_its_code(theirs, word), real())[2])
    _click(page, "open_button")
    page = _page(qtbot, window)
    assert not word.exists() and window._project_path is None
    assert "has changed since" in _said(page)
    _click(page, "open_button")
    assert word.exists() and asked == [1]


def test_a_file_that_goes_away_before_the_yes(qtbot, window, theirs, told):
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    page = _page(qtbot, window)
    os.unlink(path)
    _click(page, "open_button")
    assert len(told) == 1 and "isn't there" in told[0]
    assert window.start_screen_visible


def test_a_file_that_is_damaged_is_asked_about_first(qtbot, window, theirs,
                                                     word, told):
    path = _by_its_code(theirs, word)
    with open(path, "r+b") as file:
        file.truncate(os.path.getsize(path) - 30)
    window.open_path(path)
    page = _page(qtbot, window)
    assert "in 1 step" in _said(page) and "is damaged" in _said(page)
    assert told == [] and not word.exists()


@pytest.mark.parametrize("takes_it", [False, True])
def test_what_is_left_of_a_damaged_file_waits_for_its_own_yes(
        qtbot, window, theirs, word, told, monkeypatch, takes_it):
    """The question about the copy comes before any step is read, and what the
    page showed is what is then opened."""
    path = _by_its_code(theirs, word)
    with open(path, "r+b") as file:
        file.truncate(os.path.getsize(path) - 30)
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: (
        asked.append((args[2], word.exists())),
        QMessageBox.Open if takes_it else QMessageBox.Cancel)[1])
    window.open_path(path)
    page = _page(qtbot, window)
    _click(page, "open_button")
    assert len(asked) == 1 and "(1 node)" in asked[0][0]
    assert not asked[0][1]
    assert word.exists() is takes_it is bool(window.graph.nodes)


@pytest.fixture
def with_files(theirs, word):
    """A flow with two files kept in it, one of them damaged in its middle."""
    kept = {name: base64.b64encode(name.encode() * 50).decode()
            for name in ("prices.csv", "notes.txt")}
    path = _write(theirs / "Sales.flograph", _step(code=_code(_touch(word))),
                  _step("flograph.io.managed_folder", "b", label="Files",
                        params={FILES_PARAM: kept}))
    member = container.asset_member(b"prices.csv" * 50)
    with zipfile.ZipFile(path) as bundle:
        begins = bundle.getinfo(member).header_offset
        size = bundle.getinfo(member).compress_size
    data = bytearray(Path(path).read_bytes())
    data[begins + 30 + len(member) + size // 2] ^= 1
    Path(path).write_bytes(data)
    return path


@pytest.mark.parametrize("takes_it", [False, True])
def test_a_file_kept_in_it_is_damaged(qtbot, window, with_files, word, told,
                                      monkeypatch, takes_it):
    """The flow opens without that one, and the question says so."""
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: (
        asked.append((args[2], word.exists())),
        QMessageBox.Open if takes_it else QMessageBox.Cancel)[1])
    window.open_path(with_files)
    _click(_page(qtbot, window), "open_button")
    [(question, ran)] = asked
    assert "(2 nodes)" in question and not ran and told == []
    assert "1 file that was kept in it is lost: prices.csv (Files)." in question
    assert "notes.txt" not in question
    kept = [[*node.params[FILES_PARAM]] for node in window.graph.nodes.values()
            if FILES_PARAM in node.params]
    assert kept == ([["notes.txt"]] if takes_it else [])
    assert window._project_path is None


def test_a_file_kept_in_it_is_missing(qtbot, window, theirs, word, told,
                                      monkeypatch):
    """The rest of the file is as it was saved."""
    path = _write(theirs / "Sales.flograph", _step(code=_code(_touch(word))),
                  _step("flograph.io.managed_folder", "b", label="Files",
                        params={FILES_PARAM: {
                            "a.txt": base64.b64encode(b"a").decode()}}))
    with zipfile.ZipFile(path) as bundle:
        kept = {name: bundle.read(name) for name in bundle.namelist()}
    del kept[container.asset_member(b"a")]
    with zipfile.ZipFile(path, "w") as bundle:
        for name, data in kept.items():
            bundle.writestr(name, data)
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: (
        asked.append((args[2], word.exists())), QMessageBox.Open)[1])
    window.open_path(path)
    _click(_page(qtbot, window), "open_button")
    [(question, ran)] = asked
    assert "1 file that was kept in it is lost: a.txt (Files)." in question
    assert not ran and word.exists() and told == []
    assert len(window.graph.nodes) == 2 and window._project_path is None


def test_a_file_with_two_flows_in_it(qtbot, window, theirs, word, told):
    """Neither the page nor flograph picks one of them."""
    path = _by_its_code(theirs, word)
    with zipfile.ZipFile(path) as bundle:
        bad = bundle.read(container.PROJECT_MEMBER)
    good = json.dumps({"schema": 1, "graph": {"nodes": [_step(TABLE)]}})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(path, "w") as bundle:
            bundle.writestr(container.PROJECT_MEMBER, bad)
            bundle.writestr(container.PROJECT_MEMBER, good)
    window.open_path(path)
    page = _page(qtbot, window)
    assert "can't be read" in _said(page) and page.more_button.isHidden()
    _click(page, "open_button")
    assert len(told) == 1 and "two parts of the same name" in told[0]
    assert not word.exists() and not window.graph.nodes


@pytest.fixture
def copy(qtbot, window, theirs, tmp_path, monkeypatch):
    """A copy of a flow of one's own, known by what is in it."""
    mine = _own(qtbot, window, tmp_path / "mine.flograph", monkeypatch)
    return str(shutil.copy2(mine, theirs / "Sales.flograph"))


def _anothers(qtbot, window, theirs):
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    _page(qtbot, window)
    return path


@pytest.mark.parametrize("known", [False, True])
def test_a_python_file_that_comes_during_the_question_about_unsaved_work(
        qtbot, window, theirs, tmp_path, request, monkeypatch, known):
    """That one can stand there for as long as somebody likes."""
    path = request.getfixturevalue("copy") if known else _anothers(
        qtbot, window, theirs)
    window.undo_stack.push(SetLabelCommand(window.graph, window.graph.add_node(
        window.registry.instantiate(TABLE)).id, "Changed"))
    flow, asked = window.graph, []

    def question(*_args):
        asked.append(1)
        (theirs / "rates.py").write_text("VAT = 1")
        return QMessageBox.Discard
    monkeypatch.setattr(QMessageBox, "question", question)
    if known:
        assert not window.open_path(path)
    else:
        _click(window._asking.page, "open_button")
    page = _page(qtbot, window)
    assert window.graph is flow and asked == [1]
    assert "has changed since" in _said(page)
    assert "1 Python file lies beside it: rates.py." in _said(page)
    _click(page, "open_button")
    assert window._project_path == path and asked == [1]


def test_a_python_file_that_goes_away_is_no_reason_to_ask_again(
        qtbot, window, theirs, word):
    path = _by_what_lies_beside_it(theirs, word)
    window.open_path(path)
    page = _page(qtbot, window)
    [module] = theirs.glob("beside_*.py")
    module.unlink()
    _click(page, "open_button")
    assert window._project_path == path


# ---------------------------------------------------- a disk that takes its time

@pytest.fixture
def slow(monkeypatch):
    """The look for Python files takes until `slow.set()`, and the window has
    no patience at all."""
    done, real = threading.Event(), allowed.what_lies_beside

    def look(path):
        assert threading.current_thread() is not threading.main_thread()
        done.wait(60)
        return real(path)
    monkeypatch.setattr(allowed, "what_lies_beside", look)
    monkeypatch.setattr(ask_first.in_time, "PATIENCE_S", 0)
    yield done
    done.set()


def _soon(qtbot, true):
    qtbot.waitUntil(lambda: bool(true()), timeout=20000)


def test_what_it_runs_is_said_before_the_folders_were_looked_at(
        qtbot, window, theirs, word, slow):
    window.open_path(_by_what_lies_beside_it(theirs, word))
    _soon(qtbot, lambda: ask_first.is_up(window))
    page = window._asking.page
    _soon(qtbot, lambda: page.no_button.isEnabled()
          and "in 1 step" in _said(page))
    assert "Looking for Python files beside it" in _said(page)
    page._show_more()
    assert "Looking for Python files beside it" in _said(page)
    # a yes would be to less than there is
    assert not page.open_button.isEnabled()
    slow.set()
    page = _page(qtbot, window)
    said = _said(page)
    assert "1 Python file lies beside it" in said and "Looking" not in said
    page._show_more()
    assert "beside_" in page.code.toPlainText()


def test_the_window_does_not_wait_for_the_second_look(
        qtbot, window, theirs, slow):
    slow.set()
    path = _anothers_later(qtbot, window, theirs)
    page = _page(qtbot, window)
    slow.clear()
    _click(page, "open_button")
    assert ask_first.is_up(window) and window._project_path is None
    assert not page.open_button.isEnabled() and page.no_button.isEnabled()
    assert "Sales.flograph" in window.status_message()
    slow.set()
    _soon(qtbot, lambda: window._project_path == path)
    assert not ask_first.is_up(window)


def _anothers_later(qtbot, window, theirs):
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    assert not window.open_path(path)
    _soon(qtbot, lambda: ask_first.is_up(window))
    return path


def test_a_no_after_the_yes(qtbot, window, theirs, slow):
    slow.set()
    path = _anothers_later(qtbot, window, theirs)
    page = _page(qtbot, window)
    slow.clear()
    _click(page, "open_button")
    _click(page, "no_button")
    assert window.start_screen_visible
    slow.set()
    _settle(qtbot, window)
    assert window._project_path is None
    assert not window.open_path(path)       # nor was the yes noted
    _soon(qtbot, lambda: ask_first.is_up(window))


def test_a_known_copy_opens_once_the_disk_has_answered(
        qtbot, window, copy, slow):
    waited = []
    assert not window.open_path(copy)
    ask_first.when_answered(window, lambda: waited.append(window._project_path))
    qtbot.wait(100)
    assert window._project_path != copy and not ask_first.is_up(window)
    assert "Sales.flograph" in window.status_message() and waited == []
    slow.set()
    _soon(qtbot, lambda: window._project_path == copy)
    _soon(qtbot, lambda: waited == [copy])


def _my_work(window):
    """Somebody changes something in the flow that is open."""
    node = next(iter(window.graph.nodes), None) or window.graph.add_node(
        window.registry.instantiate(TABLE)).id
    window.undo_stack.push(SetLabelCommand(window.graph, node, "Changed"))
    return node


def _asked_and_kept(monkeypatch, told):
    """From here on a no to what is asked, which `told` has then."""
    told.clear()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: (
        told.append(args[2]), QMessageBox.Cancel)[1])


def test_started_with_a_flow_that_takes_its_time(qtbot, window, copy, slow):
    window._new_project()
    app._begin(window, copy)
    # on the start screen somebody would begin something else
    assert not window.start_screen_visible
    says = window._asking.says
    assert says.text() == "Opening Sales.flograph…" and not says.isHidden()
    for size in ((900, 700), (1300, 800)):
        window.resize(*size)
        window.grab()
        middle = says.parentWidget().rect().center() - says.geometry().center()
        assert middle.manhattanLength() < 4
    # and a page that comes in front doesn't hide it
    window.show_start_screen()
    assert says.parentWidget().children()[-1] is says
    window.leave_start_screen()
    slow.set()
    _soon(qtbot, lambda: window._project_path == copy)
    assert says.isHidden() and not window.start_screen_visible


@pytest.mark.parametrize("known", [True, False])
def test_what_was_begun_since_the_start_is_not_replaced(
        qtbot, window, theirs, slow, request, monkeypatch, told, known):
    path = request.getfixturevalue("copy") if known else _write(
        theirs / "Sales.flograph", _step(TABLE))
    real = allowed.look
    monkeypatch.setattr(allowed, "look", lambda path: (
        slow.wait(60), real(path))[1])
    window._new_project()
    app._begin(window, path)
    window._new_project()                   # New Flow
    node = _my_work(window)
    _asked_and_kept(monkeypatch, told)
    slow.set()
    if not known:
        _soon(qtbot, lambda: ask_first.is_up(window))
        _click(_page(qtbot, window), "open_button")
    _soon(qtbot, lambda: told)
    assert len(told) == 1 and "unsaved changes" in told[0]
    _soon(qtbot, lambda: not window._asking.waiting)
    qtbot.wait(50)
    assert window.graph.nodes[node].label_override == "Changed"
    assert not window._project_path and not window.front_page_visible


@pytest.mark.parametrize("news", [False, True])
def test_what_was_begun_before_the_last_look_is_not_replaced(
        qtbot, window, copy, slow_at_last, theirs, monkeypatch, told, news):
    """Another flow with as many changes as the one that was given up, and then
    also after a second question."""
    _my_work(window)
    window.open_path(copy)
    _soon(qtbot, lambda: len(slow_at_last.looks) == 2)
    window._new_project()
    node = _my_work(window)
    _asked_and_kept(monkeypatch, told)
    if news:
        (theirs / "rates.py").write_text("VAT = 1")
    slow_at_last.set()
    if news:
        _soon(qtbot, lambda: ask_first.is_up(window))
        _click(_page(qtbot, window), "open_button")
    _soon(qtbot, lambda: told)
    assert len(told) == 1 and "unsaved changes" in told[0]
    assert window.graph.nodes[node].label_override == "Changed"
    assert not ask_first.is_up(window)


@pytest.fixture
def slow_at_last(monkeypatch, slow):
    """The disk is quick at first, and slow right before a flow is loaded."""
    looks, real = [], allowed.what_lies_beside
    slow.looks = looks

    def look(path):
        looks.append(path)
        if len(looks) == 1:         # quick at first
            slow.set()
        slow.wait(60)
        return real(path)
    monkeypatch.setattr(allowed, "what_lies_beside", look)
    real_read = opening.read

    def read(path, **how):
        if not how:                 # it is about to be loaded
            slow.clear()
        return real_read(path, **how)
    monkeypatch.setattr(opening, "read", read)
    return slow


def test_work_that_was_done_meanwhile_is_not_lost(
        qtbot, window, copy, slow_at_last, monkeypatch, told):
    window.open_path(copy)
    _soon(qtbot, lambda: len(slow_at_last.looks) == 2)
    node = _my_work(window)
    assert told == []
    _asked_and_kept(monkeypatch, told)
    slow_at_last.set()
    _soon(qtbot, lambda: told)
    assert len(told) == 1 and "unsaved changes" in told[0]
    assert window.graph.nodes[node].label_override == "Changed"


def test_another_flow_is_opened_before_the_disk_has_answered(
        qtbot, window, copy, slow, tmp_path):
    mine = str(tmp_path / "mine.flograph")
    window._new_project()
    assert not window.open_path(copy)
    window.open_path(mine)                  # known by its place
    _soon(qtbot, lambda: window._project_path == mine)
    slow.set()
    _settle(qtbot, window)
    qtbot.wait(100)
    assert window._project_path == mine


def test_a_file_that_is_not_there_is_said_later_as_well(
        qtbot, window, theirs, told, monkeypatch):
    monkeypatch.setattr(ask_first.in_time, "PATIENCE_S", 0)
    gone_on, real = threading.Event(), allowed.look

    def look(path):
        assert threading.current_thread() is not threading.main_thread()
        gone_on.wait(60)
        return real(path)
    monkeypatch.setattr(allowed, "look", look)
    app._begin(window, str(theirs / "Sales.flograph"))
    says = window._asking.says
    assert not says.isHidden() and not told
    gone_on.set()
    _soon(qtbot, lambda: told)
    assert "isn't there" in told[0]
    _soon(qtbot, lambda: window.start_screen_visible)
    assert says.isHidden()


# ------------------------------------------- a list that can't be kept or read

def test_a_list_that_can_not_be_written(qtbot, window, theirs, tmp_path,
                                        monkeypatch):
    (tmp_path / "in the way").write_text("")
    monkeypatch.setattr(allowed, "_file", lambda: (
        tmp_path / "in the way" / "allowed_flows.jsonl"))
    said = []
    monkeypatch.setattr(window, "show_status",
                        lambda text, ms=0: said.append(text))
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    page = _page(qtbot, window)
    assert "It will ask again the next time" in _said(page)
    _click(page, "open_button")
    assert window._project_path == path
    qtbot.waitUntil(lambda: said[-1] == ask_first._NOT_NOTED, timeout=20000)
    assert not window.open_path(path)       # and it does ask again
    # what one saves oneself is safe in its file, and is asked about as well
    page = _page(qtbot, window)
    _click(page, "open_button")
    _save(qtbot, window)


def test_a_list_that_can_not_be_read(qtbot, window, theirs, tmp_path):
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    allowed.saved(path, None)
    allowed._file().write_bytes(b"\xff\x00 not a list \n{\n")
    assert not window.open_path(path)
    _click(_page(qtbot, window), "open_button")
    assert window._project_path == path


# -------------------------------------------------------- what the page says

def test_what_it_says(qtbot, window, theirs, word):
    path = _write(
        theirs / "Sales & more.flograph",
        _step(label="Clean <i>names", code=_code(_touch(word))),
        _step("flograph.automation.notify", "b", label="Mail it", params={
            "channel": "email", "email_to": "sales@example.com"}),
        _step("flograph.io.write_csv", "c", label="Save it",
              params={"path": "out/open orders.csv"}))
    window.open_path(path)
    page = _page(qtbot, window)
    said = _said(page)
    assert "Sales &amp; more" in said and "was not saved on this PC" in said
    assert "in 1 step" in said
    assert "sends an email to sales@example.com, writes 1 file" in said
    assert "You are asked once." in said
    assert page.code.isHidden() and page.read_note.isHidden()

    page.more_button.click()
    said = _said(page)
    assert "Clean &lt;i&gt;names" in said
    assert "<b>Save it</b> writes out/open orders.csv" in said
    assert "Nothing was run" in page.read_note.text()
    assert page.more_button.text() == "Show the Code"
    page.more_button.click()
    assert _touch(word) in page.code.toPlainText()
    assert page.code.isReadOnly() and not page.code.isHidden()
    page.more_button.click()
    assert page.code.isHidden() and not word.exists()


def test_python_files_that_lie_beside_it(qtbot, window, theirs, tmp_path,
                                         monkeypatch):
    path = _own(qtbot, window, tmp_path / "mine.flograph", monkeypatch)
    copy = str(shutil.copy2(path, theirs / "Sales.flograph"))
    (theirs / "rates.py").write_bytes("# coding: latin-1\nVAT = '\xa3'".encode(
        "latin-1"))
    (theirs / "tools.pyc").write_bytes(b"\0")
    window.open_path(copy)
    page = _page(qtbot, window)
    said = "2 Python files lie beside it: rates.py, tools.pyc."
    assert said in _said(page) and "found no code" in _said(page)
    page.more_button.click()
    assert said in _said(page)
    page.more_button.click()
    code = page.code.toPlainText()
    assert "VAT = '\xa3'" in code and "tools.pyc\n# This one can't" in code
    _click(page, "open_button")
    assert window._project_path == copy


def test_one_python_file_that_lies_beside_it(qtbot, window, theirs, word):
    window.open_path(_by_what_lies_beside_it(theirs, word))
    said = _said(_page(qtbot, window))
    assert "1 Python file lies beside it: beside_" in said
    assert "Once the flow is open, it can run as well." in said


def test_another_python_file_beside_it_by_the_time_of_the_yes(
        qtbot, window, theirs, word):
    path = _by_what_lies_beside_it(theirs, word)
    [module] = theirs.glob("beside_*.py")
    code = module.read_text()
    module.write_text("VAT = 0.2\n")
    window.open_path(path)
    page = _page(qtbot, window)
    module.write_text(code)
    _click(page, "open_button")
    page = _page(qtbot, window)
    assert not word.exists() and "has changed since" in _said(page)
    _click(page, "open_button")
    assert word.exists()


def test_secrets_and_servers_are_said_at_once(qtbot, window, theirs):
    window.open_path(_write(theirs / "Sales.flograph", _step(
        "flograph.connect.http_request", label="Ask", params={
            "url": "https://api.example.com/?d=${env:DATABASE_URL}"})))
    said = _said(_page(qtbot, window))
    assert "asks api.example.com" in said and "found no code" not in said
    assert "DATABASE_URL goes to api.example.com" in said


def test_a_flow_that_is_too_big_to_be_read_for_the_page(qtbot, window, theirs,
                                                        monkeypatch):
    monkeypatch.setattr(ask_first, "_MOST_READ", 100)
    path = _write(theirs / "Sales.flograph", _step(TABLE))
    window.open_path(path)
    page = _page(qtbot, window)
    assert "too big" in _said(page) and page.more_button.isHidden()
    _click(page, "open_button")
    assert window._project_path == path


def test_no_code_is_out_of_sight(qtbot, window, theirs):
    code = ("x = 1" + " " * 3000 + "; far = 1\n" + "\n" * 500 + "deep = 1\n"
            "turned = 'a\u202eb'\r# a remark\rafter = 1\n")
    steps = [_step(name=f"n{at}", label="Note", code=code) for at in range(3)]
    window.open_path(_write(theirs / "Sales.flograph", *steps,
                            _step(name="b", label="Turn", code=code)))
    page = _page(qtbot, window)
    page.more_button.click()
    assert "Note (3 steps) \xb7 Turn" in _said(page)
    page.more_button.click()
    lines = page.code.toPlainText().split("\n")
    assert max(map(len, lines)) <= 1000
    assert page.code.lineWrapMode() != page.code.LineWrapMode.NoWrap
    assert "after = 1" in lines and "turned = 'a\\u202eb'" in lines
    at = lines.index("deep = 1")
    assert lines[at - 2] == "# (500 empty lines)"
    assert any("far = 1" in line for line in lines[:at])


def test_a_long_page_does_not_hide_what_comes_after_it():
    runs = what_it_runs.WhatItRuns(
        code=(("Page", "x" * 900_000), ("Clean", "y = 1")),
        sql=(("Orders", "SELECT 1"),))
    text = ask_first._all_code(runs, [("rates.py", "z = 1")])
    assert len(text) < 300_000
    assert "Page (too long to show all of it)\nx" in text
    for said in ("Clean\ny = 1", "Orders\nSELECT 1", "rates.py\nz = 1"):
        assert said in text
    beside = ((f"m{at}.py", "x" * 200_000) for at in range(100))
    text = ask_first._all_code(runs, beside)
    assert text.endswith("too long to show.") and len(text) < 4_000_000
    assert next(beside)[0] != "m99.py"      # nor is it read


def test_letters_that_turn_a_name_around_are_left_out(window):
    assert ask_first._plain("invoice\u202egpj.flograph") == \
        "invoice gpj.flograph"
    assert ask_first._plain("two\nlines\tand  spaces") == "two lines and spaces"
    assert len(ask_first._plain("long " * 100, 50)) == 50


# ------------------------------------------- the start, in a process of its own

WATCH = """
import json, os, sys, time
from PySide6 import QtCore

class Settings(QtCore.QSettings):       # never the ones of this PC
    def __init__(self, *args):
        super().__init__(os.path.join(os.environ["FLOGRAPH_USER_DIR"], "s.ini"),
                         QtCore.QSettings.IniFormat)
QtCore.QSettings = Settings
answer, word = sys.argv[1:3]
del sys.argv[1:3]

from flograph.cli import main
from flograph.ui import ask_first
from flograph.ui.mainwindow import MainWindow
from PySide6.QtWidgets import QApplication

seen, end = {"asked": False, "offered": []}, time.monotonic() + 120
MainWindow.offer_recovery = lambda self: seen["offered"].append(
    ask_first.is_up(self))

def look():
    window = next((w for w in QApplication.topLevelWidgets()
                   if isinstance(w, MainWindow)), None)
    late = time.monotonic() > end
    if window and ask_first.is_up(window) and not late:
        page = window._asking.page
        if page.open_button.isEnabled() and not page._reading.looking:
            seen["asked"] = page.about.text()
            seen["before"] = os.path.exists(word)
            getattr(page, answer).click()
    elif window and seen["offered"] and (
            window.start_screen_visible or window._project_path) or late:
        seen["open"] = bool(window and window._project_path)
        seen["after"] = os.path.exists(word)
        timer.stop()
        window.confirm_close = False
        window.close()

start = QApplication.exec
def begin(*_):
    global timer
    timer = QtCore.QTimer()
    timer.timeout.connect(look)
    timer.start(20)
    return start()
QApplication.exec = begin
main()
print("SEEN" + json.dumps(seen))
"""


@pytest.fixture
def start(tmp_path, theirs, word):
    """`flograph open Sales.flograph`, in the folder where it lies among
    files that are named like Python's own."""
    user = tmp_path / "user"
    user.mkdir(exist_ok=True)
    for name in ("random", "email", "queue", "token", "json"):
        (theirs / f"{name}.py").write_text(_touch(word), encoding="utf-8")
    path = _by_its_code(theirs, word)

    def start(answer="no_button", **settings):
        ini = QSettings(str(user / "s.ini"), QSettings.IniFormat)
        for name, value in settings.items():
            ini.setValue(name, value)
        ini.sync()
        source = Path(mod.__file__).parents[2]
        done = subprocess.run(
            [sys.executable, "-P", "-c",
             f"import sys; sys.path.insert(0, {str(source)!r}); {WATCH}",
             answer, str(word), "open", "Sales.flograph"],
            capture_output=True, text=True, encoding="utf-8", timeout=240,
            cwd=theirs, env={
                **{k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
                "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8",
                "FLOGRAPH_USER_DIR": str(user), "FLOGRAPH_KEYS": "file",
                "FLOGRAPH_SCHEDULER": "off"})
        said = [line for line in done.stdout.splitlines()
                if line.startswith("SEEN")]
        assert said, done.stdout + done.stderr
        return json.loads(said[0][len("SEEN"):])
    return start, path


def test_started_with_a_flow_from_elsewhere(start):
    begin, _path = start
    seen = begin("no_button")
    assert "Sales.flograph" in seen["asked"] and not seen["before"]
    assert not seen["open"] and not seen["after"]
    assert seen["offered"] == [False]
    seen = begin("open_button")
    assert seen["asked"] and not seen["before"]
    assert seen["open"] and seen["after"]
    assert seen["offered"] == [False]


def test_the_first_start_after_the_update(start):
    """The flows somebody has worked on are not asked about."""
    begin, path = start
    seen = begin(recent_files=[path])
    assert not seen["asked"] and seen["open"] and seen["after"]


# ------------------------------------------------------------- in Settings

def _settings(qtbot, window):
    from flograph.ui.settings_dialog import SettingsDialog
    dialog = SettingsDialog(window)
    qtbot.addWidget(dialog)
    return dialog


def test_the_switch(qtbot, window):
    dialog = _settings(qtbot, window)
    switch = dialog.findChild(ask_first.AskSwitch)
    assert switch.check.isChecked() and allowed.asks(window.settings)
    switch.check.click()
    assert not allowed.asks(window.settings)
    assert switch.meaning.text() == \
        "Every flow you open can then run its code at once."
    window.settings.remove(allowed.SETTING)     # as Reset Settings does
    dialog.refresh_from(window)
    box = dialog.findChild(QCheckBox, "ask_first_checkbox")
    assert box.isChecked() and "before anything" in switch.meaning.text()


def test_the_folders(qtbot, window, theirs, tmp_path, monkeypatch, told):
    dialog = _settings(qtbot, window)
    folders = dialog.findChild(ask_first.AllowedFolders)
    chosen = [str(theirs)]
    monkeypatch.setattr(QFileDialog, "getExistingDirectory",
                        lambda *_: chosen[0])
    assert not folders.remove_button.isEnabled()
    folders.add_button.click()
    assert allowed.folders() == [str(theirs)] and told == []

    # one where files from elsewhere end up is asked about, and not added here
    chosen[0] = str(tmp_path)
    monkeypatch.setattr(places, "kind_of_folder", lambda folder: "downloads")
    folders.add_button.click()
    assert len(told) == 1 and "What is downloaded lands there" in told[0]
    assert allowed.folders() == [str(theirs)]
    chosen[0] = ""                              # Cancel
    folders.add_button.click()
    assert folders.list.count() == 1

    folders.list.setCurrentRow(0)
    folders.remove_button.click()
    assert allowed.folders() == [] and folders.list.count() == 0


# ------------------------------------------------------- what is pasted

@pytest.fixture
def boxes(monkeypatch):
    """What the questions say, each answered with the button named in `on`."""
    asked, on = [], ["Cancel"]

    def answer(box):
        asked.append(" ".join((box.text(), box.informativeText(),
                               box.detailedText())))
        assert box.defaultButton().text().replace("&", "") == "Cancel"
        box.buttons()[[b.text().replace("&", "") for b in box.buttons()
                       ].index(on[0])].click()
    monkeypatch.setattr(QMessageBox, "exec", answer)
    return asked, on


def _on_the_clipboard(*steps):
    QApplication.clipboard().setText(json.dumps({
        mod._CLIPBOARD_KEY: 1, "nodes": list(steps), "connections": [],
        "frames": [], "shapes": []}))


def test_steps_from_elsewhere_are_asked_about_before_they_are_pasted(
        window, boxes, word):
    asked, on = boxes
    _on_the_clipboard(_step(code=_code(_touch(word)), label="<b>Sales</b>"))
    window._paste()
    assert not window.graph.nodes and not word.exists()
    assert "weren't copied in flograph on this PC" in asked[0]
    assert "in 1 step" in asked[0] and "touch()" in asked[0]
    on[0] = "Paste"
    window._paste()
    assert len(window.graph.nodes) == 1 and word.exists()
    window._paste()                 # the same once more: it had its yes
    assert len(window.graph.nodes) == 2 and len(asked) == 2
    window.undo_stack.clear()


def test_what_was_copied_here_is_pasted_at_once(window, boxes, registry):
    from flograph.ui.commands import AddNodeCommand
    node = registry.instantiate(SHOWN)
    node.code_override, node.params["text"] = node.spec.source, "1.50 £ \u2028"
    window.undo_stack.push(AddNodeCommand(window.graph, node))
    window.scene.node_items[node.id].setSelected(True)
    window._copy_selection()
    window._paste()
    assert len(window.graph.nodes) == 2 and boxes[0] == []
    # somebody put a step of their own among them
    copied = json.loads(QApplication.clipboard().text())
    copied["nodes"][0]["code"] += "\n"
    QApplication.clipboard().setText(json.dumps(copied))
    window._paste()
    assert len(window.graph.nodes) == 2 and len(boxes[0]) == 1
    window.undo_stack.clear()


def test_another_window_knows_what_was_copied_here(monkeypatch):
    payload = {"nodes": [{"params": {"a": (1, 2.5), 3: None}}]}
    copied = json.loads(json.dumps(allowed.mark(payload)))
    monkeypatch.setattr(allowed, "_spare_key", b"x" * 32)
    assert allowed.is_ours(copied)
    (allowed.user_data_dir() / allowed._KEY_FILE).unlink()      # another PC
    assert not allowed.is_ours(copied)
    for sign in ("", None, 5, "é", ["a"]):
        assert not allowed.is_ours({**copied, allowed._SIGN: sign})


@pytest.mark.parametrize("steps", [["text"], [{}], [None], {"a": 1}, "text"])
def test_steps_nobody_can_read_are_asked_about_as_well(window, boxes, steps):
    QApplication.clipboard().setText(json.dumps(
        {mod._CLIPBOARD_KEY: 1, "nodes": steps}))
    window._paste()
    assert len(boxes[0]) == 1 and not window.graph.nodes


def test_who_is_never_asked_is_not_asked_here(window, boxes):
    window.settings.setValue(allowed.SETTING, False)
    _on_the_clipboard(_step())
    window._paste()
    assert len(window.graph.nodes) == 1 and boxes[0] == []
    window.undo_stack.clear()


# ------------------------------------------------------- the CSS of a report

def test_the_css_of_a_report_stays_css():
    """Whatever is typed there. The page is shown in a web view."""
    from html.parser import HTMLParser
    from flograph.ui.report.render import render_body
    page = render_body("Text", lambda ref, params: (None, "", ""))
    css = """p::before { content: "</style><hr id='out'>"; }
@media (width < 600px) { p { color: red; } }"""
    html = report_html(page, "R", custom_css=css)
    tags = []
    reader = HTMLParser()
    reader.handle_starttag = lambda tag, attrs: tags.append(tag)
    reader.feed(html)
    assert "hr" not in tags and "p" in tags
    assert "@media (width < 600px)" in html
