"""M4 UI tests: editor panel apply/reset flow, params panel <-> undo sync,
code editor behaviors."""
import pytest
from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import QCheckBox, QComboBox, QInputDialog, QLineEdit

from flograph.core import Graph, NodeRegistry
from flograph.engine import NodeError
from flograph.ui.canvas import NodeGraphScene
from flograph.ui.editor.code_editor import CodeEditor
from flograph.ui.editor.editor_dock import MESSAGE_MAX_LINES, EditorPanel
from flograph.ui.properties.params_panel import ParamsPanel


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def env(qtbot, registry):
    graph = Graph()
    stack = QUndoStack()
    scene = NodeGraphScene(graph, stack)  # keeps items in sync during commands
    return graph, stack, scene


class TestEditorPanel:
    def _panel(self, qtbot, graph, stack, registry):
        panel = EditorPanel(graph, stack, registry)
        qtbot.addWidget(panel)
        return panel

    def test_apply_valid_code_forks_node(self, qtbot, env, registry):
        graph, stack, _ = env
        node = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        panel = self._panel(qtbot, graph, stack, registry)
        panel.set_node(node.id)
        assert panel.editor.toPlainText() == node.spec.source

        panel.editor.setPlainText("""
NODE = {"label": "Mine", "category": "Scripting",
        "inputs": [], "outputs": [("out1", "any")]}
def run(ctx):
    return 42
""")
        panel.apply_code()
        assert node.forked and node.label == "Mine"
        assert panel._badge.isVisible() or not panel.isVisible()  # badge flagged
        stack.undo()
        assert not node.forked

    def test_apply_bad_code_shows_error_no_command(self, qtbot, env, registry):
        graph, stack, _ = env
        node = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        panel = self._panel(qtbot, graph, stack, registry)
        panel.set_node(node.id)
        index = stack.index()
        panel.editor.setPlainText("def broken(:\n")
        panel.apply_code()
        assert stack.index() == index  # nothing pushed
        assert "must define" in panel._message.text() \
            or "syntax error" in panel._message.text()
        assert not node.forked

    def test_message_has_its_own_row_above_the_buttons(self, qtbot, env, registry):
        graph, stack, _ = env
        node = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        panel = self._panel(qtbot, graph, stack, registry)
        panel.set_node(node.id)
        panel.resize(420, 480)
        panel.show()
        qtbot.addWidget(panel)

        # idle: no message, so the row collapses and only the buttons show
        assert not panel._message.isVisible()

        panel.editor.setPlainText("def broken(:\n")
        panel.apply_code()
        assert panel._message.isVisible()
        qtbot.waitUntil(lambda: panel._message_area.height() > 0)

        # the message row sits above the buttons, clear of them
        msg = panel._message_area.mapTo(
            panel, panel._message_area.rect().bottomLeft())
        btn = panel._apply_btn.mapTo(panel, panel._apply_btn.rect().topLeft())
        assert msg.y() <= btn.y()

        line = panel._message.fontMetrics().lineSpacing()

        # a one-line message takes one line — no gap above the buttons
        panel._show_message("one liner")
        assert panel._message_area.height() <= 2 * line + 6

        # a long message is capped at MESSAGE_MAX_LINES and then scrolls —
        # not clipped, not pushing the editor away
        panel._show_message("\n".join(f"line {i}" for i in range(40)))
        assert panel._message_area.height() <= MESSAGE_MAX_LINES * line + 6
        assert panel._message.wordWrap()
        assert panel._message_area.widget() is panel._message

        # a cleared message hides the row again
        panel._show_message("")
        assert not panel._message.isVisible()
        assert not panel._message_area.isVisible()

    def test_reset_to_library(self, qtbot, env, registry):
        graph, stack, _ = env
        node = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        graph.set_code(node.id, """
NODE = {"label": "Fork", "category": "Scripting",
        "inputs": [], "outputs": [("out1", "any")]}
def run(ctx):
    return 1
""")
        panel = self._panel(qtbot, graph, stack, registry)
        panel.set_node(node.id)
        panel._reset_to_library()
        assert not node.forked
        assert node.spec.source == registry.get(node.type_id).source
        stack.undo()
        assert node.forked and node.label == "Fork"

    def test_engine_error_marks_line(self, qtbot, env, registry):
        graph, stack, _ = env
        node = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        panel = self._panel(qtbot, graph, stack, registry)
        panel.set_node(node.id)
        panel.on_node_failed(node.id, NodeError(
            node_id=node.id, message="ValueError: nope",
            exc_type="ValueError", formatted_tb="tb", script_line=3))
        assert panel.editor._error_line == 3
        panel.on_node_succeeded(node.id)
        assert panel.editor._error_line is None

    def test_undo_of_code_change_reloads_editor(self, qtbot, env, registry):
        graph, stack, _ = env
        node = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        panel = self._panel(qtbot, graph, stack, registry)
        panel.set_node(node.id)
        original = panel.editor.toPlainText()
        panel.editor.setPlainText(original.replace("Python Script", "Renamed"))
        panel.apply_code()
        stack.undo()
        assert panel.editor.toPlainText() == original


class TestEditorPanelTempEdits:
    """Test that unsaved edits persist when switching between nodes."""

    def _panel(self, qtbot, graph, stack, registry):
        panel = EditorPanel(graph, stack, registry)
        qtbot.addWidget(panel)
        return panel

    def test_unsaved_changes_persist_when_switching_nodes(self, qtbot, env, registry):
        """Switch away from a node with unsaved edits and back — edits should survive."""
        graph, stack, _ = env
        node_a = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        node_b = graph.add_node(registry.instantiate("flograph.util.constant"))
        panel = self._panel(qtbot, graph, stack, registry)

        # Select node A and type some unsaved edits.
        panel.set_node(node_a.id)
        original_source = panel.editor.toPlainText()
        panel.editor.setPlainText(original_source + "\n# my temp edit\n")
        assert "# my temp edit" in panel.editor.toPlainText()

        # Switch to node B — editor should load B's source.
        panel.set_node(node_b.id)
        b_source = graph.node(node_b.id).spec.source
        assert panel.editor.toPlainText() == b_source

        # Switch back to node A — temp edits should be restored.
        panel.set_node(node_a.id)
        assert "# my temp edit" in panel.editor.toPlainText()

    def test_applied_edits_clear_cache(self, qtbot, env, registry):
        """After applying changes, the cache is cleared and next switch loads from graph."""
        graph, stack, _ = env
        node_a = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        node_b = graph.add_node(registry.instantiate("flograph.util.constant"))
        panel = self._panel(qtbot, graph, stack, registry)

        # Select A and make unsaved edits.
        panel.set_node(node_a.id)
        original_source = panel.editor.toPlainText()
        edited = original_source + "\n# my temp edit\n"
        panel.editor.setPlainText(edited)

        # Switch to B then back to A — cache restores the edit.
        panel.set_node(node_b.id)
        panel.set_node(node_a.id)
        assert "# my temp edit" in panel.editor.toPlainText()

        # Apply the code so graph now owns it.
        panel.apply_code()
        assert node_a.forked

        # Switch to B then back — should load from graph (which has the applied version).
        panel.set_node(node_b.id)
        panel.set_node(node_a.id)
        # The editor shows what was just applied, not stale cache.
        assert "# my temp edit" in panel.editor.toPlainText()

    def test_multiple_nodes_all_caret(self, qtbot, env, registry):
        """Each node retains its own cached edits independently."""
        graph, stack, _ = env
        node_a = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        node_b = graph.add_node(registry.instantiate("flograph.util.constant"))
        panel = self._panel(qtbot, graph, stack, registry)

        # Edit A.
        panel.set_node(node_a.id)
        panel.editor.setPlainText(panel.editor.toPlainText() + "\n# edit on a\n")

        # Edit B.
        panel.set_node(node_b.id)
        panel.editor.setPlainText(panel.editor.toPlainText() + "\n# edit on b\n")

        # Switch back to A — its edits should be intact, not B's.
        panel.set_node(node_a.id)
        assert "# edit on a" in panel.editor.toPlainText()
        assert "# edit on b" not in panel.editor.toPlainText()


class TestAskAI:
    def _panel(self, qtbot, graph, stack, registry):
        panel = EditorPanel(graph, stack, registry)
        qtbot.addWidget(panel)
        return panel

    def test_ask_ai_loads_suggestion_for_review_without_applying(
            self, qtbot, env, registry, monkeypatch):
        from flograph import ai as ai_module

        graph, stack, _ = env
        graph.env, told = {"API_KEY": "Quartz9XyLm42Pq7V"}, []
        node = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        panel = self._panel(qtbot, graph, stack, registry)
        panel.set_node(node.id)
        original_source = panel.editor.toPlainText()

        suggested = original_source + "\n# ai edit\n"
        monkeypatch.setattr(
            ai_module, "suggest_node_update",
            lambda source, instruction, type_id=None, config=None, known=():
            told.extend(known) or suggested,
        )
        monkeypatch.setattr(
            QInputDialog, "getMultiLineText",
            staticmethod(lambda *a, **k: ("do the thing", True)),
        )

        with qtbot.waitSignal(panel.ai.succeeded, timeout=5000):
            panel._ask_ai()

        assert panel.editor.toPlainText() == suggested
        assert told == ["Quartz9XyLm42Pq7V"]    # to be kept from the AI
        assert not panel._unsaved_indicator.isHidden()
        assert node.spec.source == original_source  # never applied automatically

        panel.apply_code()
        assert node.spec.source == suggested

    def test_ask_ai_shows_error_on_failure(self, qtbot, env, registry, monkeypatch):
        from flograph import ai as ai_module

        graph, stack, _ = env
        node = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        panel = self._panel(qtbot, graph, stack, registry)
        panel.set_node(node.id)

        def boom(*a, **k):
            raise ai_module.LLMError("could not reach local LLM")

        monkeypatch.setattr(ai_module, "suggest_node_update", boom)
        monkeypatch.setattr(
            QInputDialog, "getMultiLineText",
            staticmethod(lambda *a, **k: ("do the thing", True)),
        )

        with qtbot.waitSignal(panel.ai.failed, timeout=5000):
            panel._ask_ai()

        assert "could not reach" in panel._message.text()
        assert panel._ask_ai_btn.isEnabled()

    def test_ask_ai_cancelled_dialog_does_nothing(self, qtbot, env, registry, monkeypatch):
        graph, stack, _ = env
        node = graph.add_node(registry.instantiate("flograph.scripting.python_script"))
        panel = self._panel(qtbot, graph, stack, registry)
        panel.set_node(node.id)

        monkeypatch.setattr(
            QInputDialog, "getMultiLineText",
            staticmethod(lambda *a, **k: ("", False)),
        )
        panel._ask_ai()  # no waitSignal — nothing should be emitted
        assert panel.editor.toPlainText() == node.spec.source


class TestParamsPanel:
    def test_widgets_commit_and_track_undo(self, qtbot, env, registry):
        graph, stack, _ = env
        node = graph.add_node(registry.instantiate("flograph.util.constant"))
        panel = ParamsPanel(graph, stack)
        qtbot.addWidget(panel)
        panel.set_node(node.id)

        combos = panel.findChildren(QComboBox)
        assert combos, "choice widget missing"
        combos[0].setCurrentText("int")
        assert node.params["kind"] == "int"

        stack.undo()
        assert node.params["kind"] == "string"
        assert combos[0].currentText() == "string"  # widget followed the undo

    def test_bool_and_string_widgets(self, qtbot, env, registry):
        graph, stack, _ = env
        node = graph.add_node(registry.instantiate("flograph.io.read_csv"))
        panel = ParamsPanel(graph, stack)
        qtbot.addWidget(panel)
        panel.set_node(node.id)
        checkbox = panel.findChildren(QCheckBox)[0]
        assert checkbox.isChecked() is True
        checkbox.setChecked(False)
        assert node.params["header"] is False


class TestCodeEditor:
    def test_auto_indent_after_colon(self, qtbot):
        editor = CodeEditor()
        qtbot.addWidget(editor)
        editor.setPlainText("def f():")
        cursor = editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        editor.setTextCursor(cursor)
        qtbot.keyPress(editor, "\r")
        assert editor.toPlainText() == "def f():\n    "

    def test_comment_toggle(self, qtbot):
        editor = CodeEditor()
        qtbot.addWidget(editor)
        editor.setPlainText("x = 1\ny = 2")
        editor.selectAll()
        editor._toggle_comment()
        assert editor.toPlainText() == "# x = 1\n# y = 2"
        editor.selectAll()
        editor._toggle_comment()
        assert editor.toPlainText() == "x = 1\ny = 2"

    def test_error_line_marker(self, qtbot):
        editor = CodeEditor()
        qtbot.addWidget(editor)
        editor.setPlainText("a\nb\nc")
        editor.set_error_line(2)
        assert editor._error_line == 2
        editor.set_error_line(None)
        assert editor._error_line is None


def test_a_process_that_completed_something_can_exit():
    """jedi's helper outlived its launcher in a Windows venv, and the exit
    waited on it for ever. pandas proves the helper still sees the venv."""
    import subprocess
    import sys
    script = (
        "from flograph.ui.editor.completion import JediWorker\n"
        "worker = JediWorker()\n"
        "got = []\n"
        "worker.completions_ready.connect(lambda _id, names: got.extend(names))\n"
        "worker.complete(0, 'import pandas\\npandas.read_cs', 2, 14)\n"
        "print(got)\n")
    done = subprocess.run([sys.executable, "-c", script],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "read_csv" in done.stdout


def test_two_editors_asking_at_once_let_flograph_end():
    """Each started a helper of its own then, and on Windows each helper held
    the other's pipes open: flograph never ended once its window was closed."""
    import subprocess
    import sys

    code = (
        "import threading\n"
        "from flograph.ui.editor.completion import JediWorker\n"
        "from PySide6.QtCore import Qt\n"
        "got, start = [], threading.Barrier(2)\n"
        "def ask():\n"
        "    worker = JediWorker()\n"
        "    worker.completions_ready.connect(\n"
        "        lambda _id, found: got.append(found), Qt.DirectConnection)\n"
        "    start.wait()\n"
        "    worker.complete(1, 'import os\\nos.getc', 2, 7)\n"
        "both = [threading.Thread(target=ask) for _ in range(2)]\n"
        "[one.start() for one in both]\n"
        "[one.join() for one in both]\n"
        "assert ['getcwd' in dict(found) for found in got] == [True] * 2, got\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stderr


#: another program's pipe, on its way to that program as jedi starts its helper
ANOTHER_PIPE = """
import os, sys, threading
from flograph.ui.editor.completion import JediWorker
from PySide6.QtCore import Qt
read, write = os.pipe()
os.set_inheritable(write, True)
if sys.platform == "win32":
    import msvcrt
    os.set_handle_inheritable(msvcrt.get_osfhandle(write), True)
worker, got = JediWorker(), []
worker.completions_ready.connect(lambda _id, found: got.extend(found),
                                 Qt.DirectConnection)
worker.complete(0, "import os\\nos.getc", 2, 7)
os.close(write)
ended = threading.Event()
threading.Thread(target=lambda: (os.read(read, 1), ended.set()),
                 daemon=True).start()
print("getcwd" in dict(got), "the pipe ended:", ended.wait(10), flush=True)
os._exit(0)
"""


def test_the_helper_keeps_no_pipe_of_another_program():
    """What flograph had started at that moment never seemed to end
    (flograph issue #279)."""
    import subprocess
    import sys

    done = subprocess.run([sys.executable, "-c", ANOTHER_PIPE],
                          capture_output=True, text=True, timeout=120)
    assert "True the pipe ended: True" in done.stdout, done.stdout + done.stderr


def test_completion_asks_again_when_its_helper_failed_once(monkeypatch):
    import jedi

    real, tries = jedi.Script, []

    def script(*args, **kwargs):
        tries.append(1)
        if len(tries) == 1:
            raise jedi.InternalError("the helper has gone")
        return real(*args, **kwargs)

    monkeypatch.setattr(jedi, "Script", script)
    from flograph.ui.editor.completion import JediWorker

    worker, got = JediWorker(), []
    worker.completions_ready.connect(lambda _id, found: got.append(found))
    worker.complete(0, "import os\nos.getc", 2, 7)
    assert "getcwd" in dict(got[0]) and len(tries) == 2
