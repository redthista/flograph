"""What is typed around a save, or as flograph closes, is in the flow, in the
file, or asked about: letters typed while the file is being written, code
nobody applied, a note left open, a wiki page still being edited.

Real keys, as in test_run_takes_in_typing.
"""
import errno
import json
import pathlib
import threading

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from flograph.core import (
    Graph, NodeRegistry, Page, container, recovery, serialization,
)
from flograph.core.graph import Tile
from flograph.engine import cache_persistence
from flograph.ui import mainwindow as mw
from flograph.ui.commands import SetCodeCommand, SetParamCommand
from flograph.ui.editor.completion import JediWorker
from flograph.ui.mainwindow import MainWindow

TEXT = "flograph.input.text"
SCRIPT = "flograph.scripting.python_script"


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture(autouse=True)
def no_suggestions(monkeypatch):
    """Typing code starts helper programs of jedi's for every window, and
    letting go of so many at once can hang."""
    for work in ("complete", "signatures"):
        monkeypatch.setattr(JediWorker, work, lambda *_args: None)


@pytest.fixture
def window(qtbot, registry, tmp_path, monkeypatch):
    ini_path = str(tmp_path / "test_settings.ini")
    monkeypatch.setattr(
        mw, "QSettings",
        lambda *a, **k: QSettings(ini_path, QSettings.IniFormat))
    win = MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    win.resize(1400, 900)
    with qtbot.waitActive(win):
        win.show()
        win.activateWindow()
    win._project_path = str(tmp_path / "sales.flograph")
    return win


@pytest.fixture
def asked(monkeypatch):
    """What was asked. Each is answered with the first of `asked.answers`,
    and with Cancel once those are used up."""
    class Asked(list):
        answers: list = []

    said = Asked()

    def question(_parent, _title, text, *_buttons):
        said.append(text)
        return (said.answers.pop(0) if said.answers
                else mw.QMessageBox.Cancel)

    monkeypatch.setattr(mw.QMessageBox, "question", question)
    return said


def _step(window, type_id, label="", **params):
    node = window.registry.instantiate(type_id, pos=(40, 40))
    node.label_override = label or None
    node.params.update(params)
    window.graph.add_node(node)
    QApplication.processEvents()
    return node


def _shown(window, node, where):
    """The item that shows it: its card, or a new tile."""
    if where == "card":
        return window.scene.node_items[node.id]
    window.graph.add_page(Page(id="p", title="Board"))
    window.graph.add_tile("p", Tile(
        id="t", node_id=node.id, rect=(20.0, 20.0, 500.0, 400.0)))
    window.page_bar.select_page("p")
    QApplication.processEvents()
    return window._dashboard_pages["p"].scene.tile_items["t"]


def _select(window, node):
    window.scene.clearSelection()
    window.scene.select_items([window.scene.node_items[node.id]])
    QApplication.processEvents()


def _keyboard():
    box = QApplication.focusWidget()
    assert box is not None      # Qt ends the program over a key for nobody
    return box


def _keys(text):
    QTest.keyClicks(_keyboard(), text)


def _press(key, *modifiers):
    QTest.keyClick(_keyboard(), key, *modifiers)


def _save(window, qtbot):
    _press(Qt.Key_S, Qt.ControlModifier)
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=10000)


def _in_file(window, node):
    path = window._project_path
    return serialization.load(path, window.registry).nodes[node.id]


# ------------------------------------------------- while the file is written

@pytest.fixture
def slow_save(window, qtbot, monkeypatch):
    """Ctrl+S, then whatever is given, then the file is written to its end."""
    node = _step(window, "flograph.util.constant")
    window.engine.cache.set(node.id, {"value": "a result"}, wall_time=0.01)
    go_on = threading.Event()
    write = cache_persistence.write_project

    def waits(*args, **kwargs):
        assert go_on.wait(20)
        return write(*args, **kwargs)

    monkeypatch.setattr(cache_persistence, "write_project", waits)

    def run(during):
        try:
            _press(Qt.Key_S, Qt.ControlModifier)
            assert window._cache_save_signals is not None
            during()
        finally:
            go_on.set()
        qtbot.waitUntil(lambda: window._cache_save_signals is None,
                        timeout=10000)
    return run


def _caption_box(window, node):
    _select(window, node)
    box = window.params_panel.tree.itemWidget(
        window.params_panel._rows["caption"], 1)
    box = box if isinstance(box, QLineEdit) else box.findChild(QLineEdit)
    box.setFocus()
    return box


def test_letters_typed_during_a_save(window, slow_save, asked):
    node = _step(window, TEXT)
    _caption_box(window, node)
    _keys("Sales for")

    def type_on():
        _keys(" March")
        window.params_panel.flush_pending()     # as its timer does

    before = window.undo_stack.index()
    slow_save(type_on)
    assert window.undo_stack.index() == before + 1      # all one undo step
    assert _in_file(window, node).params["caption"] == "Sales for"
    assert node.params["caption"] == "Sales for March"
    assert window.isWindowModified()
    assert window._confirm_discard() is False and len(asked) == 1


def test_letters_typed_in_a_report_during_a_save(window, slow_save, asked):
    window.graph.add_page(Page(id="r", title="Report", kind="report"))
    window.page_bar.select_page("r")
    window._dashboard_pages["r"].editor.setFocus()
    _keys("Sales for")
    slow_save(lambda: _keys(" March"))
    assert window.graph.pages["r"].body == "Sales for March"
    assert window.isWindowModified()
    assert window._confirm_discard() is False and len(asked) == 1


@pytest.mark.parametrize("what", [
    "undo", "undo and redo", "undo and an edit", "code"])
def test_other_changes_during_a_save(window, slow_save, asked, what):
    stack = window.undo_stack
    node = _step(window, TEXT)

    def edit(value):
        stack.push(SetParamCommand(window.graph, node.id, "caption", value,
                                   merge=False))

    edit("one")
    stack.setClean()        # the file as it was before this save
    edit("two")

    def change():
        if what == "code":
            stack.push(SetCodeCommand(
                window.graph, node.id, node.source + "\n# changed\n"))
            return
        stack.undo()
        if what == "undo and redo":
            stack.redo()
        elif what == "undo and an edit":
            edit("three")

    slow_save(change)
    assert window.isWindowModified()
    assert window._confirm_discard() is False and len(asked) == 1


def test_a_flow_left_alone_during_a_save_is_clean(window, slow_save, asked):
    node = _step(window, TEXT)
    _caption_box(window, node)
    _keys("Sales")
    slow_save(lambda: None)
    assert not window.isWindowModified()
    assert window._confirm_discard() is True and not asked


def test_the_copy_for_a_crash_stays(window, slow_save, qtbot, tmp_path,
                                    monkeypatch):
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    window.start_recovery()
    node = _step(window, TEXT)
    _caption_box(window, node)
    _keys("Sales for")

    def type_on():
        _keys(" March")
        window.params_panel.flush_pending()
        assert window.recovery_keeper.keep_now()

    slow_save(type_on)
    copies = list(recovery.recovery_dir().iterdir())
    window.recovery_keeper.finish()
    assert copies


# ------------------------------------------------------ code nobody applied

def _type_code(window, node, text="# an hour of work"):
    _select(window, node)
    window.editor_dock.show()
    window.editor_dock.raise_()
    window.editor_panel.editor.setFocus()
    _press(Qt.Key_End, Qt.ControlModifier)
    _keys(text)
    assert text in window.editor_panel.editor.toPlainText()


@pytest.fixture
def typed_code(window, qtbot):
    """A saved flow of two steps, with code typed for the one called Tidy."""
    node = _step(window, SCRIPT, "Tidy")
    _step(window, TEXT, "Other")
    window.view.setFocus()
    _save(window, qtbot)
    _type_code(window, node)
    return node


@pytest.mark.parametrize("elsewhere", [False, True])
def test_saving_says_which_code_is_left_out(window, qtbot, typed_code,
                                            elsewhere):
    if elsewhere:       # its step is no longer the one on show
        _select(window, next(n for n in window.graph.nodes.values()
                             if n.label == "Other"))
        window.view.setFocus()
    _save(window, qtbot)
    said = window.status_message()
    assert "Tidy" in said and "isn't applied" in said and "Saved" in said
    assert "Other" not in said
    assert "an hour of work" not in _in_file(window, typed_code).source
    assert typed_code.code_override is None     # and nobody applied it


def test_it_is_said_during_a_run_too(window, qtbot, typed_code, monkeypatch):
    window.engine.cache.set(typed_code.id, {"out1": "a result"},
                            wall_time=0.01)
    monkeypatch.setattr(type(window.engine), "active",
                        property(lambda self: True))
    _save(window, qtbot)
    assert "Tidy" in window.status_message()


@pytest.mark.parametrize("leave", ["close", "_new_project", "open"])
def test_leaving_a_saved_flow_asks_about_typed_code(
        window, typed_code, asked, leave, tmp_path):
    other = tmp_path / "other.flograph"
    serialization.save(Graph(), other)
    assert not window.isWindowModified()
    window.confirm_close = True
    try:
        go = (getattr(window, leave) if leave != "open"
              else lambda: window.open_path(str(other)))
        go()
        assert len(asked) == 1 and "Tidy" in asked[0]
        assert "Other" not in asked[0]
        assert window.isVisible() and typed_code.id in window.graph.nodes
        assert "an hour" in window.editor_panel.editor.toPlainText()

        asked.answers = [mw.QMessageBox.Discard]
        go()
        assert len(asked) == 2
        assert not window.isVisible() or not window.graph.nodes
    finally:
        window.confirm_close = False


def test_code_let_go_does_not_come_back(window, typed_code, asked):
    _select(window, next(n for n in window.graph.nodes.values()
                         if n.label == "Other"))
    asked.answers = [mw.QMessageBox.Discard]
    assert window.open_path(window._project_path)
    _select(window, window.graph.nodes[typed_code.id])
    assert "an hour" not in window.editor_panel.editor.toPlainText()
    assert window._confirm_discard() is True and len(asked) == 1


def test_no_question_when_the_code_is_the_steps_own(window, qtbot, asked):
    # an editor gives a hard space back as a space
    source = window.registry.get(SCRIPT).source + "\n# 1\u00a0000 rows\n"
    node = _step(window, SCRIPT, "Tidy")
    other = _step(window, TEXT, "Other")
    window.undo_stack.push(SetCodeCommand(window.graph, node.id, source))
    window.undo_stack.push(
        SetCodeCommand(window.graph, node.id, source + "# more\n"))
    _select(window, node)
    _select(window, other)
    window.undo_stack.undo()        # the code changes, and not in the editor
    window.view.setFocus()
    for shown in (other, node):
        _select(window, shown)
        _save(window, qtbot)
        assert window.status_message().startswith("Saved ")
        assert window._confirm_discard() is True
    # typed, and taken out again
    _type_code(window, node, "x")
    _press(Qt.Key_Backspace)
    assert window._confirm_discard() is True and not asked


def _own_window(window, node, text="# an hour of work"):
    window.open_node_window(node.id, "code")
    own = window._node_windows[node.id]
    own.editor_panel.editor.setFocus()
    QTest.keyClick(own.editor_panel.editor, Qt.Key_End, Qt.ControlModifier)
    QTest.keyClicks(own.editor_panel.editor, text)
    return own


def test_code_in_a_steps_own_window(window, asked):
    node = _step(window, SCRIPT, "Tidy")
    _own_window(window, node)
    assert window._confirm_discard() is False
    assert len(asked) == 1 and "Tidy" in asked[0]


@pytest.mark.parametrize("how", ["closed", "Esc"])
def test_the_steps_own_window_closed_with_code_in_it(window, qtbot, asked,
                                                     how):
    node = _step(window, SCRIPT, "Tidy")
    own = _own_window(window, node)
    if how == "closed":
        own.close()
    else:
        QTest.keyClick(own.editor_panel.editor, Qt.Key_Escape)
    qtbot.waitUntil(lambda: not window._node_windows)
    assert "Tidy" in window.status_message()
    assert window._confirm_discard() is False
    assert len(asked) == 1 and "Tidy" in asked[0]
    _select(window, node)
    assert "an hour" in window.editor_panel.editor.toPlainText()
    # and flograph goes on saving
    with qtbot.waitActive(window):
        window.activateWindow()
    window.view.setFocus()
    _save(window, qtbot)
    assert node.id in serialization.load(
        window._project_path, window.registry).nodes


@pytest.mark.parametrize("answer, kept", [
    (mw.QMessageBox.Yes, "# in the window"),
    (mw.QMessageBox.No, "# in the panel")], ids=["yes", "no"])
def test_other_code_in_the_panel_is_not_replaced_unasked(
        window, asked, answer, kept):
    node = _step(window, SCRIPT, "Tidy")
    _type_code(window, node, "# in the panel")
    own = _own_window(window, node, "# in the window")
    asked.answers = [answer]
    own.close()
    assert len(asked) == 1 and "Tidy" in asked[0]
    assert window.editor_panel.unapplied()[node.id].endswith(kept)


# ------------------------------------------------------- notes and wiki pages

def test_a_note_open_behind_another_window(window, qtbot, asked):
    node = _step(window, "flograph.util.note", text="Read ")
    window.undo_stack.setClean()
    item = window.scene.node_items[node.id]
    window.view.setFocus()
    item.start_note_edit()
    _keys("me")
    elsewhere = QLineEdit()
    qtbot.addWidget(elsewhere)
    with qtbot.waitActive(elsewhere):
        elsewhere.show()
        elsewhere.activateWindow()
    assert item._note_editor_widget is not None
    assert node.params["text"] == "Read "

    assert window._confirm_discard() is False
    assert len(asked) == 1 and node.params["text"] == "Read me"
    assert item._note_editor_widget is not None     # to go on typing


@pytest.mark.parametrize("where", ["card", "tile"])
def test_a_form_that_is_not_submitted(window, asked, monkeypatch, where):
    """Its entries are in no file until then, and nobody was told."""
    monkeypatch.setattr(window.engine, "request_run", lambda *a, **k: None)
    node = _step(window, "flograph.input.user_form", label="Visit",
                 fields="who|text*|Who|Guest\nnotes|textarea|Notes|")
    form = _shown(window, node, where)._control_widget

    def asks(**typed):
        for name, text in typed.items():
            form._editors[name].selectAll()
            QTest.keyClicks(form._editors[name], text)
        asked.clear()
        window.undo_stack.setClean()
        return not window._confirm_discard() and "in Visit aren't" in asked[0]

    assert not asks()
    assert asks(who="Ada", notes="late")
    form._submit_button.click()
    assert not asks(who="Ada")          # it says what was submitted
    assert asks(who="Eve")
    form._reset_form_button.click()
    assert not asks() and not asks(who="Guest")


@pytest.mark.parametrize("where", ["card", "tile"])
def test_a_wiki_page_being_edited(window, asked, tmp_path, where):
    folder = tmp_path / "wiki"
    folder.mkdir()
    (folder / "Home.md").write_text("# Welcome\n", encoding="utf-8")
    node = _step(window, "flograph.viz.markdown_wiki", folder=str(folder))
    item = _shown(window, node, where)
    window.undo_stack.setClean()
    view = item._wiki_view
    view.set_folder(str(folder))
    view._edit.click()
    assert window._confirm_discard() is True and not asked

    view._edit.setChecked(True)
    QTest.keyClicks(view.editor, "News ")
    assert window._confirm_discard() is False
    assert len(asked) == 1 and "Welcome" in asked[0]


# --------------------------------------------------------------- the export

def test_an_export_that_fails_leaves_the_last_one(window, tmp_path,
                                                  monkeypatch):
    node = _step(window, TEXT, caption="first")
    path = tmp_path / "sales.flowf"
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName",
                        lambda *a, **k: (str(path), ""))
    failures = []
    monkeypatch.setattr(mw.QMessageBox, "critical",
                        lambda *a: failures.append(a[2]))
    assert window._export_workflow()
    whole = path.read_text(encoding="utf-8")
    node.params["caption"] = "second"

    def full_disk(self, text, **_kwargs):
        with open(self, "w", encoding="utf-8") as fh:
            fh.write(text[:40])
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(pathlib.Path, "write_text", full_disk)
        assert not window._export_workflow()
    assert len(failures) == 1 and "full" in failures[0]
    assert path.read_text(encoding="utf-8") == whole
    assert [p.name for p in tmp_path.glob("sales.flowf*")] == ["sales.flowf"]

    assert window._export_workflow()
    assert "second" in path.read_text(encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8"))
    assert not container.is_bundle(path)
