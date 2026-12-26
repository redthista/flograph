"""`visible_when`: a param row that only appears while a sibling param holds
one of the listed values (params.py) plus the properties-panel rebuild that
makes it happen (params_panel.py).

The Read File node is the reason it exists — five file formats' options in
one node is an unreadable panel if they all show at once.
"""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor, QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QComboBox, QLineEdit,
                               QPlainTextEdit)

from flograph.core import Graph, ParamSpec
from flograph.core.params import controllers
from tests.conftest import make_node

SOURCE = """
NODE = {
    "label": "Reader", "category": "Test",
    "inputs": [], "outputs": [("out", "any")],
}
PARAMS = [
    {"name": "format", "type": "choice", "label": "Format",
     "options": ["auto", "csv", "excel"], "default": "auto"},
    {"name": "separator", "type": "string", "label": "Separator",
     "default": ",", "visible_when": {"format": ["auto", "csv"]}},
    {"name": "sheet", "type": "string", "label": "Sheet",
     "default": "0", "visible_when": {"format": ["auto", "excel"]}},
    {"name": "nrows", "type": "int", "label": "Max rows", "default": 0},
]
def run(ctx):
    return None
"""


class TestVisibleWhenSpec:
    def test_absent_by_default(self):
        spec = ParamSpec.from_dict({"name": "a", "type": "string"})
        assert spec.visible_when == {}
        assert spec.visible_for({"anything": "goes"})

    def test_a_bare_string_is_taken_as_one_value(self):
        spec = ParamSpec.from_dict(
            {"name": "sheet", "type": "string", "visible_when": {"format": "excel"}})
        assert spec.visible_when == {"format": ["excel"]}

    def test_shown_only_for_the_listed_values(self):
        spec = ParamSpec.from_dict(
            {"name": "sep", "type": "string",
             "visible_when": {"format": ["auto", "csv"]}})
        assert spec.visible_for({"format": "csv"})
        assert spec.visible_for({"format": "auto"})
        assert not spec.visible_for({"format": "excel"})

    def test_several_controllers_are_anded(self):
        spec = ParamSpec.from_dict(
            {"name": "x", "type": "string",
             "visible_when": {"format": ["csv"], "mode": ["advanced"]}})
        assert spec.visible_for({"format": "csv", "mode": "advanced"})
        assert not spec.visible_for({"format": "csv", "mode": "basic"})

    def test_an_unknown_controller_leaves_the_row_visible(self):
        """A typo should not make an option unreachable with no way back."""
        spec = ParamSpec.from_dict(
            {"name": "x", "type": "string", "visible_when": {"typo": ["csv"]}})
        assert spec.visible_for({"format": "csv"})

    @pytest.mark.parametrize("text, empty", [
        ("", True), ("  \n ", True), ("a", False), (" a", False)])
    def test_shown_while_a_box_is_empty(self, text, empty):
        spec = ParamSpec.from_dict(
            {"name": "x", "type": "string", "visible_when": {"notes": ""}})
        assert spec.visible_for({"notes": text}) == empty

    def test_hidden_still_wins(self):
        spec = ParamSpec.from_dict(
            {"name": "x", "type": "string", "hidden": True,
             "visible_when": {"format": ["csv"]}})
        assert not spec.visible_for({"format": "csv"})

    def test_non_dict_is_rejected(self):
        with pytest.raises(ValueError, match="not a dict"):
            ParamSpec.from_dict(
                {"name": "x", "type": "string", "visible_when": ["csv"]})

    def test_self_reference_is_rejected(self):
        with pytest.raises(ValueError, match="its own value"):
            ParamSpec.from_dict(
                {"name": "x", "type": "string", "visible_when": {"x": ["a"]}})

    def test_empty_value_list_is_rejected(self):
        with pytest.raises(ValueError, match="could never be shown"):
            ParamSpec.from_dict(
                {"name": "x", "type": "string", "visible_when": {"format": []}})

    def test_controllers_collects_the_deciding_names(self):
        specs = [
            ParamSpec.from_dict({"name": "format", "type": "string"}),
            ParamSpec.from_dict({"name": "sep", "type": "string",
                                 "visible_when": {"format": ["csv"]}}),
            ParamSpec.from_dict({"name": "n", "type": "int"}),
        ]
        assert controllers(specs) == {"format"}


class TestVisibleWhenPanel:
    @pytest.fixture
    def panel(self, qtbot):
        from flograph.ui.properties.params_panel import ParamsPanel
        graph = Graph()
        node = make_node(SOURCE, "test.reader")
        graph.add_node(node)
        panel = ParamsPanel(graph, QUndoStack())
        qtbot.addWidget(panel)
        panel.set_node(node.id)
        return panel, graph, node

    def _labels(self, panel):
        tree = panel.tree
        return [tree.topLevelItem(i).text(0)
                for i in range(tree.topLevelItemCount())]

    def _format_combo(self, panel):
        tree = panel.tree
        for i in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(i)
            if item.text(0) == "Format":
                widget = tree.itemWidget(item, 1)
                assert isinstance(widget, QComboBox)
                return widget
        raise AssertionError("no Format row")

    def test_auto_shows_every_format_s_options(self, panel):
        panel, _graph, _node = panel
        labels = self._labels(panel)
        assert "Separator" in labels
        assert "Sheet" in labels

    def test_choosing_a_format_hides_the_others(self, panel, qtbot):
        panel, graph, node = panel
        self._format_combo(panel).setCurrentText("csv")
        qtbot.waitUntil(lambda: "Sheet" not in self._labels(panel))
        labels = self._labels(panel)
        assert "Separator" in labels
        assert "Max rows" in labels      # no visible_when, always shown
        assert graph.node(node.id).params["format"] == "csv"

    def test_switching_back_brings_the_row_back(self, panel, qtbot):
        panel, _graph, _node = panel
        combo = self._format_combo(panel)
        combo.setCurrentText("csv")
        qtbot.waitUntil(lambda: "Sheet" not in self._labels(panel))
        self._format_combo(panel).setCurrentText("excel")
        qtbot.waitUntil(lambda: "Sheet" in self._labels(panel))
        assert "Separator" not in self._labels(panel)

    def test_a_hidden_param_keeps_its_value(self, panel, qtbot):
        """Hiding a row must not clear it — run() still receives the value."""
        panel, graph, node = panel
        self._format_combo(panel).setCurrentText("excel")
        qtbot.waitUntil(lambda: "Separator" not in self._labels(panel))
        assert graph.node(node.id).params["separator"] == ","

    def test_the_panel_survives_switching_format_repeatedly(self, panel, qtbot):
        """The rebuild deletes the very combo that triggered it; deferring it
        to the next event-loop turn is what keeps that from crashing."""
        panel, _graph, _node = panel
        for value in ("csv", "excel", "auto", "csv", "excel"):
            self._format_combo(panel).setCurrentText(value)
            qtbot.wait(1)
        assert "Sheet" in self._labels(panel)


class TestTypingInABoxThatDecides:
    """Group By's Results: the first letter hides two rows, which rebuilds
    the panel and used to take the keyboard away from whoever was typing."""

    @pytest.fixture
    def panel(self, qtbot, registry):
        from flograph.core import NodeInstance
        from flograph.ui.properties.params_panel import ParamsPanel
        graph, stack = Graph(), QUndoStack()
        node = NodeInstance.create(
            registry.get("flograph.transform.group_by"))
        graph.add_node(node)
        panel = ParamsPanel(graph, stack)
        qtbot.addWidget(panel)
        panel.resize(400, 500)
        panel.set_node(node.id)
        panel.show()
        panel.activateWindow()
        qtbot.waitUntil(panel.isActiveWindow)
        panel.built = 0
        rebuild = panel._rebuild

        def counted():
            panel.built += 1
            rebuild()
        panel._rebuild = counted
        return panel, node, stack

    def _box(self, panel, name="results", kind=QPlainTextEdit):
        widget = panel.tree.itemWidget(panel._rows[name], 1)
        return widget if isinstance(widget, kind) else widget.findChild(kind)

    def _type(self, qtbot, panel, text, pause=0):
        """Keys go to the window, as from a keyboard, and not to a box."""
        for letter in text:
            if letter == "\n":
                if popup := QApplication.activePopupWidget():
                    popup.hide()
                QTest.keyClick(panel.windowHandle(), Qt.Key_Return)
            else:
                QTest.keyClick(panel.windowHandle(), letter)
            qtbot.wait(pause)

    def _settled(self, qtbot, panel):
        qtbot.waitUntil(lambda: not panel._pending)
        qtbot.wait(20)

    def test_every_key_arrives(self, panel, qtbot):
        panel, node, stack = panel
        self._box(panel).setFocus()
        self._type(qtbot, panel, "T")
        self._settled(qtbot, panel)         # a pause: written, and rebuilt
        assert panel.built == 1
        assert set(panel._rows) == {"__label__", "by", "results"}
        self._type(qtbot, panel, "otal = sum of a\n")
        self._settled(qtbot, panel)
        self._type(qtbot, panel, "Orders = rows")
        self._settled(qtbot, panel)
        text = "Total = sum of a\nOrders = rows"
        assert node.params["results"] == text
        assert self._box(panel).toPlainText() == text
        assert QApplication.focusWidget() is self._box(panel)
        assert panel.built == 1             # not one for each letter

        assert stack.count() == 1
        stack.undo()
        qtbot.waitUntil(lambda: "agg" in panel._rows)
        assert node.params["results"] == self._box(panel).toPlainText() == ""
        stack.redo()
        qtbot.waitUntil(lambda: "agg" not in panel._rows)
        assert node.params["results"] == text

    def test_the_caret_and_the_selection_stay(self, panel, qtbot):
        panel, node, _stack = panel
        self._box(panel).setPlainText("rows")
        cursor = self._box(panel).textCursor()
        cursor.setPosition(3)
        cursor.setPosition(1, QTextCursor.KeepAnchor)
        self._box(panel).setTextCursor(cursor)
        self._box(panel).setFocus()
        old = self._box(panel)
        qtbot.waitUntil(lambda: "agg" not in panel._rows)
        assert self._box(panel) is not old
        cursor = self._box(panel).textCursor()
        assert (cursor.anchor(), cursor.position()) == (3, 1)
        self._type(qtbot, panel, "ew")
        self._settled(qtbot, panel)
        assert node.params["results"] == "rews"

    def test_a_list_of_words_that_is_open_stays_open(self, panel, qtbot):
        panel, node, _stack = panel
        self._box(panel).setFocus()
        self._type(qtbot, panel, "med")
        assert self._box(panel).completer.popup.isVisible()
        self._settled(qtbot, panel)
        assert panel.built == 1
        assert self._box(panel).completer.popup.isVisible()
        QTest.keyClick(panel.windowHandle(), Qt.Key_Return)
        self._settled(qtbot, panel)
        assert node.params["results"] == "median"

    def test_a_key_just_before_the_rebuild_is_not_lost(self, panel, qtbot):
        panel, node, _stack = panel
        self._box(panel).setFocus()
        self._type(qtbot, panel, "r")
        panel.flush_pending()               # written, the rebuild is to come
        QTest.keyClick(panel.windowHandle(), "o")
        self._settled(qtbot, panel)
        assert node.params["results"] == self._box(panel).toPlainText() == "ro"

    def test_another_setting_keeps_the_keyboard(self, panel, qtbot):
        """An undo, or Flo, changes Results while Group by is typed in."""
        panel, node, _stack = panel
        by = self._box(panel, "by", QLineEdit)
        by.setFocus()
        self._type(qtbot, panel, "region")
        by.setCursorPosition(2)
        panel._graph.set_param(node.id, "results", "rows")
        qtbot.waitUntil(lambda: "agg" not in panel._rows)
        again = self._box(panel, "by", QLineEdit)
        assert again is not by and QApplication.focusWidget() is again
        assert (again.text(), again.cursorPosition()) == ("region", 2)

    def test_a_panel_without_the_keyboard_does_not_take_it(self, panel,
                                                           qtbot):
        panel, node, _stack = panel
        other = QLineEdit()
        qtbot.addWidget(other)
        other.show()
        other.activateWindow()
        other.setFocus()
        qtbot.waitUntil(other.hasFocus)
        panel._graph.set_param(node.id, "results", "rows")
        qtbot.waitUntil(lambda: "agg" not in panel._rows)
        assert QApplication.focusWidget() is other

    def test_the_two_hidden_settings_keep_their_values(self, panel, qtbot):
        panel, node, _stack = panel
        graph = panel._graph
        graph.set_param(node.id, "agg", "max")
        graph.set_param(node.id, "values", "amount")
        graph.set_param(node.id, "results", "rows")
        qtbot.waitUntil(lambda: "agg" not in panel._rows)
        assert (node.params["agg"], node.params["values"]) == ("max", "amount")
        graph.set_param(node.id, "results", "")
        qtbot.waitUntil(lambda: "agg" in panel._rows)
        assert self._box(panel, "agg", QComboBox).currentText() == "max"
