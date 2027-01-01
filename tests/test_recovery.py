"""Crash recovery (flograph issue #1): the copy of unsaved work follows the
undo history, a session that never closed leaves it behind, and restoring one
gives back an unsaved flow without touching the project file. Also the window
side of a damaged project and of saving over a file in use."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest
from PySide6.QtCore import QSettings

from flograph.core import (Frame, NodeRegistry, container, recovery,
                           serialization)
from flograph.engine import meanwhile
from flograph.ui import keeping
from flograph.ui import mainwindow as mod
from flograph.ui import recovery as ui_recovery
from flograph.ui.commands import SetParamCommand

#: a pid no process has: far past what any system hands out
GONE = 2 ** 31 - 5


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    ini_path = str(tmp_path / "test_settings.ini")
    monkeypatch.setattr(
        mod, "QSettings",
        lambda *a, **k: QSettings(ini_path, QSettings.IniFormat))
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def window(qtbot, registry):
    win = mod.MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    win.start_recovery()
    win.recovery_keeper.WAIT_S = win.recovery_keeper._wait_s = 0.01
    yield win
    win.close()


def _copies():
    folder = recovery.recovery_dir()
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _read_when_free(qtbot, path):
    """Windows won't open a file that something else, such as a virus
    scanner, has only just picked up."""
    read = []

    def attempt():
        try:
            read.append(path.read_text(encoding="utf-8"))
        except PermissionError:
            return False
        return True
    qtbot.waitUntil(attempt, timeout=5000)
    return read[0]


def _constant(window, value="saved"):
    node = window.registry.instantiate("flograph.util.constant")
    window.graph.add_node(node)
    window.graph.set_param(node.id, "value", value)
    return node


def _edit(window, node, value):
    window.undo_stack.push(
        SetParamCommand(window.graph, node.id, "value", value))


def _saved(qtbot, window, path):
    window._project_path = str(path)
    assert window._save()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=10000)


def _leave_behind(window, project_path, pid=GONE):
    """The file a crashed session would have left for this window's flow."""
    copy = recovery.RecoveryCopy()
    copy.path = copy.path.with_name(f"flow-{pid}-1000-abcdef01.json")
    path = str(project_path) if project_path else None
    assert copy.write(copy.next_turn(),
                      serialization.graph_to_dict(window.graph), path,
                      window.keeping.expected(path))
    return copy.path


def _saved_by_another(path, registry, value="theirs"):
    """Somebody else has the project open too, and saves it."""
    graph = serialization.load(path, registry)
    node = next(iter(graph.nodes.values()))
    graph.set_param(node.id, "value", value)
    with container.BundleWriter(path) as writer:
        writer.write_project(serialization.graph_to_dict(graph))
        writer.commit()


def test_a_child_that_has_ended_is_not_running():
    """On Linux it stays listed until its parent asks how it went."""
    child = subprocess.Popen([sys.executable, "-c", "input()"],
                             stdin=subprocess.PIPE)
    try:
        began = recovery._started_ms(child.pid)
        assert recovery._still_running(child.pid, began)
        child.kill()
        until = time.monotonic() + 30
        while (recovery._still_running(child.pid, began)
               and time.monotonic() < until):
            time.sleep(0.02)        # and never poll(), which would ask
        assert not recovery._still_running(child.pid, began)
    finally:
        child.kill()
        child.communicate()


class TestTheFile:
    def test_a_snapshot_overtaken_by_a_save_is_not_put_back(self, tmp_path):
        copy = recovery.RecoveryCopy(tmp_path / "r")
        turn = copy.next_turn()
        copy.discard()
        assert copy.write(turn, {"graph": {"nodes": []}}, None) is False
        assert list((tmp_path / "r").iterdir()) == []

    def test_a_running_session_is_not_a_leftover(self, tmp_path):
        copy = recovery.RecoveryCopy(tmp_path)
        assert copy.write(copy.next_turn(), {"graph": {"nodes": [1, 2]}}, None)
        assert recovery.leftovers(tmp_path) == []
        # the same file under a process that has gone, and under this pid
        # as some earlier process had it
        for name in (f"flow-{GONE}-1000-aa.json", f"flow-{os.getpid()}-1000-bb.json"):
            (tmp_path / name).write_bytes(copy.path.read_bytes())
        assert [item.nodes for item in recovery.leftovers(tmp_path)] == [2, 2]

    def test_half_written_and_foreign_files(self, tmp_path):
        half = tmp_path / f"flow-{GONE}-1000-aa.json.tmp"
        half.write_text("{")
        (tmp_path / f"flow-{GONE}-1000-bb.json").write_text("not json")
        (tmp_path / "notes.txt").write_text("mine")
        assert recovery.leftovers(tmp_path) == []
        assert not half.exists()
        assert (tmp_path / "notes.txt").exists()


class TestKeepingACopy:
    def test_it_follows_the_undo_history(self, qtbot, window, tmp_path):
        node = _constant(window)
        assert _copies() == []
        _edit(window, node, "unsaved")
        qtbot.waitUntil(lambda: len(_copies()) == 1
                        and _copies()[0].suffix == ".json", timeout=5000)
        copy = _read_when_free(qtbot, _copies()[0])
        about, project = copy.split("\n", 1)
        assert json.loads(about)["nodes"] == 1
        assert json.loads(project)["graph"]["nodes"][0]["params"]["value"] \
            == "unsaved"

        window.undo_stack.undo()
        assert window.undo_stack.isClean()
        qtbot.waitUntil(lambda: _copies() == [], timeout=5000)

    def test_saving_removes_it(self, qtbot, window, tmp_path):
        node = _constant(window)
        _edit(window, node, "unsaved")
        assert window.recovery_keeper.keep_now()
        _saved(qtbot, window, tmp_path / "p.flograph")
        assert _copies() == []

    @pytest.mark.parametrize("where", ["Save", "Save As"])
    def test_what_is_typed_during_a_save_belongs_to_what_it_wrote(
            self, qtbot, window, tmp_path, monkeypatch, where):
        """That file was saved here, and by nobody else."""
        monkeypatch.setattr(keeping, "far_away", lambda _path: True)
        node = _constant(window)
        path = tmp_path / "p.flograph"
        _saved(qtbot, window, path)
        _edit(window, node, "in the file")
        write, go_on = meanwhile.save, threading.Event()

        def held(*args, **options):
            go_on.wait(30)
            return write(*args, **options)
        monkeypatch.setattr(meanwhile, "save", held)
        if where == "Save As":
            path = tmp_path / "q.flograph"
            window._project_path = str(path)
            window.keeping.now_at(str(path))
        assert window._save()
        _edit(window, node, "typed since")
        assert window.recovery_keeper.keep_now()
        go_on.set()
        qtbot.waitUntil(lambda: window._cache_save_signals is None,
                        timeout=20000)
        assert not window.undo_stack.isClean()

        is_now = container.stamp(path).content
        qtbot.waitUntil(lambda: is_now in _read_when_free(
            qtbot, window.recovery_keeper._copy.path).split("\n", 1)[0],
            timeout=20000)
        monkeypatch.setattr(recovery, "_still_running", lambda *_: False)
        (item,) = recovery.leftovers()
        assert item.belongs_to_file
        assert item.project_path == str(path)
        assert item.project()["graph"]["nodes"][0]["params"]["value"] \
            == "typed since"

    def test_closing_removes_it(self, window):
        _edit(window, _constant(window), "let go of on purpose")
        assert window.recovery_keeper.keep_now()
        window.close()
        assert _copies() == []

    def test_it_says_what_a_waiting_frame_holds(self, qtbot, window):
        """As a save does, so that `flograph run` can run a recovered flow."""
        node = _constant(window)
        window.graph.add_frame(Frame(id="f", title="F", manual=True,
                                     rect=(-60, -80, 600, 600)))
        _edit(window, node, "unsaved")
        assert window.recovery_keeper.keep_now()
        _about, project = _copies()[0].read_text(
            encoding="utf-8").split("\n", 1)
        (frame,) = json.loads(project)["graph"]["frames"]
        assert frame["holds"] == [node.id]

    def test_a_window_nobody_asked_keeps_none(self, qtbot, registry):
        win = mod.MainWindow(registry)
        win.confirm_close = False
        qtbot.addWidget(win)
        _edit(win, _constant(win), "x")
        assert win.recovery_keeper is None


class TestRestoring:
    def test_it_comes_back_unsaved_with_its_results(self, qtbot, window,
                                                    tmp_path):
        kept, changed = _constant(window, "a"), _constant(window, "b")
        for node in (kept, changed):
            window.engine.cache.set(node.id, {"value": "result"}, 0.1)
        path = tmp_path / "p.flograph"
        _saved(qtbot, window, path)
        on_disk = path.read_bytes()
        window.graph.set_param(changed.id, "value", "never saved")
        left = _leave_behind(window, path)
        window._new_project()

        (item,) = recovery.leftovers()
        assert ui_recovery.restore(window, item)

        assert window.graph.nodes[changed.id].params["value"] == "never saved"
        assert window._project_path == str(path)
        assert not window.undo_stack.isClean()
        assert window.engine.cache.has(kept.id)
        assert not window.engine.cache.has(changed.id)
        assert path.read_bytes() == on_disk
        # handed over: this window's own copy now, not the crashed one's
        assert not left.exists() and len(_copies()) == 1

    @pytest.mark.parametrize("what", ["saved again", "deleted",
                                      "a copy from before 0.1.32"])
    def test_it_opens_as_a_copy(self, qtbot, window, registry, tmp_path, what):
        _constant(window)
        path = tmp_path / "p.flograph"
        _saved(qtbot, window, path)
        if what == "a copy from before 0.1.32":
            window.keeping.stamp = None
        _leave_behind(window, path)
        if what == "saved again":
            _saved_by_another(path, registry)
            os.utime(path, (1.0, 1.0))      # their clock says long ago
        elif what == "deleted":
            path.unlink()

        (item,) = recovery.leftovers()
        dialog = ui_recovery.RecoverDialog(window, [item])
        qtbot.addWidget(dialog)
        qtbot.waitUntil(lambda: "separate copy" in dialog._note.text(),
                        timeout=20000)
        assert ui_recovery.restore(window, item)
        assert window._project_path is None
        assert window._suggested_name == "p (recovered).flograph"

    def test_the_time_of_the_file_says_nothing(self, qtbot, window, tmp_path):
        """A sync program changes it, and two PCs have two clocks."""
        _constant(window)
        path = tmp_path / "p.flograph"
        _saved(qtbot, window, path)
        _leave_behind(window, path)
        later = path.stat().st_mtime + 90000
        os.utime(path, (later, later))
        (item,) = recovery.leftovers()
        assert ui_recovery.restore(window, item)
        assert window._project_path == str(path)

    def test_a_save_goes_by_the_file_it_came_from(
            self, qtbot, window, registry, tmp_path, monkeypatch):
        """And so does the next copy, should this window crash as well."""
        _constant(window)
        path = tmp_path / "p.flograph"
        _saved(qtbot, window, path)
        was = window.keeping.stamp
        _leave_behind(window, path)
        window._new_project()
        (item,) = recovery.leftovers()
        assert item.belongs_to_file
        _saved_by_another(path, registry)   # while the question was up
        assert ui_recovery.restore(window, item)
        assert window.keeping.expected(str(path)) == was
        monkeypatch.setattr(recovery, "_still_running", lambda *_: False)
        (again,) = recovery.leftovers()
        assert again.stamp == was and not again.belongs_to_file

    def test_what_the_file_holds_is_known_again(self, qtbot, window,
                                                tmp_path):
        """Or a colleague's flograph that only wrote down a new setting would
        count as somebody who has changed the flow."""
        node = _constant(window)
        path = tmp_path / "p.flograph"
        _saved(qtbot, window, path)
        left = _leave_behind(window, path)
        assert "flow" not in json.loads(left.read_text(
            encoding="utf-8").split("\n", 1)[0])["file"]
        window._new_project()
        (item,) = recovery.leftovers()
        assert ui_recovery.restore(window, item)
        assert node.id in window.keeping.expected(str(path)).flow["nodes"]

    def test_an_unreadable_one_is_kept_and_said(self, window, monkeypatch):
        _constant(window)
        left = _leave_behind(window, None)
        first = left.read_text(encoding="utf-8").split("\n", 1)[0]
        left.write_text(first + "\n{broken", encoding="utf-8")
        told = []
        monkeypatch.setattr(ui_recovery.QMessageBox, "critical",
                            lambda *a, **k: told.append(a[-1]))
        (item,) = recovery.leftovers()
        assert not ui_recovery.restore(window, item)
        assert told and left.exists()

    def test_the_dialog(self, qtbot, window, monkeypatch):
        _constant(window)
        left = _leave_behind(window, None)
        dialog = ui_recovery.RecoverDialog(window, recovery.leftovers())
        qtbot.addWidget(dialog)
        assert "Untitled flow" in dialog.list.item(0).text()
        assert "1 node" in dialog.list.item(0).text()
        dialog.restore_btn.click()
        assert dialog.chosen.path == left

        monkeypatch.setattr(ui_recovery.QMessageBox, "question",
                            lambda *a, **k: ui_recovery.QMessageBox.Yes)
        dialog.delete_btn.click()
        assert not left.exists() and dialog.list.count() == 0

    def test_it_does_not_replace_unsaved_work_unasked(self, window, monkeypatch):
        node = _constant(window)
        left = _leave_behind(window, None)
        _edit(window, node, "not saved either")
        monkeypatch.setattr(mod.QMessageBox, "question",
                            lambda *a, **k: mod.QMessageBox.Cancel)
        (item,) = recovery.leftovers()
        assert not ui_recovery.restore(window, item)
        assert window.graph.nodes[node.id].params["value"] == "not saved either"
        assert left.exists()

    def test_it_waits_for_results_still_loading(self, qtbot, window,
                                                monkeypatch):
        _constant(window)
        _leave_behind(window, None)
        asked = []
        monkeypatch.setattr(window, "offer_recovery", lambda: asked.append(1))
        monkeypatch.setattr(window, "_cache_load_signals", object())
        assert ui_recovery.offer(window) is False
        assert asked == []
        qtbot.waitUntil(lambda: asked == [1], timeout=5000)
        window._cache_load_signals = None

    def test_nothing_left_behind_asks_nothing(self, window, monkeypatch):
        monkeypatch.setattr(ui_recovery, "RecoverDialog", None)
        assert ui_recovery.offer(window) is False


class TestDamagedProject:
    def _damaged(self, qtbot, window, path):
        node = _constant(window)
        window.engine.cache.set(node.id, {"value": "x" * 5000}, 0.1)
        _saved(qtbot, window, path)
        path.write_bytes(path.read_bytes()[:-60])
        window._new_project()
        return node, path.read_bytes()

    def test_opens_what_is_left_as_a_new_copy(self, qtbot, window, tmp_path,
                                              monkeypatch):
        path = tmp_path / "p.flograph"
        node, damaged = self._damaged(qtbot, window, path)
        monkeypatch.setattr(mod.QMessageBox, "question",
                            lambda *a, **k: mod.QMessageBox.Open)
        assert window.open_path(str(path))
        assert node.id in window.graph.nodes
        assert window._project_path is None
        assert window._suggested_name == "p (recovered).flograph"
        assert not window.undo_stack.isClean()
        assert path.read_bytes() == damaged

    def test_saying_no_changes_nothing(self, qtbot, window, tmp_path,
                                       monkeypatch):
        path = tmp_path / "p.flograph"
        self._damaged(qtbot, window, path)
        monkeypatch.setattr(mod.QMessageBox, "question",
                            lambda *a, **k: mod.QMessageBox.Cancel)
        assert not window.open_path(str(path))
        assert not window.graph.nodes

    def test_too_damaged_says_so(self, window, tmp_path, monkeypatch):
        path = tmp_path / "p.flograph"
        path.write_bytes(container.ZIP_MAGIC + b"\0" * 50)
        told = []
        monkeypatch.setattr(mod.QMessageBox, "critical",
                            lambda *a, **k: told.append(a[-1]))
        assert not window.open_path(str(path))
        assert "damaged" in told[0]


class TestSavingOverABusyFile:
    def test_a_save_with_no_results_waits_off_the_window(
            self, qtbot, window, tmp_path, monkeypatch):
        """The quick save runs on the GUI thread and must not wait there."""
        _constant(window)
        path = tmp_path / "p.flograph"
        _saved(qtbot, window, path)
        monkeypatch.setattr(container, "_READERS_BLOCK_SWAP", True)
        real, refusals = container.os.replace, []

        def replace(src, dst):
            if len(refusals) < 3:
                refusals.append(1)
                raise PermissionError(13, "Access is denied")
            real(src, dst)
        monkeypatch.setattr(container.os, "replace", replace)

        _edit(window, next(iter(window.graph.nodes.values())), "new")
        assert window._save()
        assert len(refusals) == 1 and window._cache_save_signals is not None
        qtbot.waitUntil(lambda: window._cache_save_signals is None,
                        timeout=10000)
        assert window.undo_stack.isClean()
        saved = serialization.load(path, window.registry)
        assert [n.params["value"] for n in saved.nodes.values()] == ["new"]
