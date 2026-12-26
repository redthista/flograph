"""Set Up Results… (ui/properties/results_wizard.py): Group By's results as a
grid that writes the lines of the Results box and leaves alone what it can't
read."""
import pandas as pd
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QUndoStack, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

from flograph.core import Graph, NodeInstance
from flograph.core.summarise import CALCULATIONS, ROWS
from flograph.ui.properties import results_wizard as rw

SALES = pd.DataFrame({"region": ["N", "S"], "amount": [1.0, 2.0],
                      "net, x": [3, 4], "a = b": [5, 6], "note": ["p", "q"]})
TYPED = """# the month's figures
Revenue = SUM of  amount

average of net, x
sum of `a = b`
Total: sum of amount
Who = distinct count of customr
Orders = rows"""


@pytest.fixture
def opened(qtbot):
    def go(results="", sample=SALES, **settings):
        dialog = rw.ResultsWizard(
            {"by": "region", "agg": "sum", "values": "", "results": results,
             **settings}, sample)
        qtbot.addWidget(dialog)
        dialog.show()
        dialog.activateWindow()
        qtbot.waitUntil(dialog.isActiveWindow)
        return dialog
    return go


def name(dialog, row):
    return dialog.table.cellWidget(row, 0)


def how(dialog, row):
    return dialog.table.cellWidget(row, 1)


def column(dialog, row):
    return dialog.table.cellWidget(row, 2)


def fill(dialog, row, called=None, calculation=None, of=None):
    if called is not None:
        name(dialog, row).setText(called)
    if calculation is not None:
        how(dialog, row).setCurrentIndex(how(dialog, row).findData(calculation))
    if of is not None:
        column(dialog, row).setCurrentText(of)


# ----------------------------------------------------------- lines and rows

def test_typed_lines_open_as_rows_and_go_back_as_they_were(opened):
    dialog = opened(TYPED)
    assert dialog.table.rowCount() == 8
    assert dialog.text() == TYPED
    kept = [row for row in range(8) if name(dialog, row) is None]
    assert kept == [0, 2, 5]
    assert dialog.table.item(5, 0).text() == "Total: sum of amount"
    assert (name(dialog, 1).text(), how(dialog, 1).currentData(),
            column(dialog, 1).currentText()) == ("Revenue", "sum", "amount")
    assert name(dialog, 3).text() == ""
    assert name(dialog, 3).placeholderText() == "mean of net, x"
    assert column(dialog, 4).currentText() == "a = b"
    assert not column(dialog, 7).isEnabled()


def test_what_cannot_be_read_is_said_and_kept(opened):
    dialog = opened(TYPED)
    first, second = dialog.problems.text().splitlines()
    assert first.startswith("Row 6 can't be read and stays as it is: 'Total:")
    assert first.endswith("Write it like this: Total = sum of amount")
    assert second.startswith("Row 7: No column called 'customr'.")
    assert dialog.ok.isEnabled()        # the box said the same before


def test_only_the_row_that_was_changed_is_written_anew(opened):
    dialog = opened(TYPED)
    fill(dialog, 6, of="note")
    lines = TYPED.splitlines()
    lines[6] = "Who = distinct count of note"
    assert dialog.text().splitlines() == lines
    assert dialog.preview.toPlainText() == dialog.text()
    fill(dialog, 6, of="customr")       # back again: as it was typed
    assert dialog.text() == TYPED


def test_a_new_row(opened):
    dialog = opened()
    assert dialog.table.rowCount() == 1 and not dialog.ok.isEnabled()
    assert dialog.unfinished.text() == \
        "Row 1: choose a column, or remove the row."
    fill(dialog, 0, "Revenue", "max", "a = b")
    assert dialog.text() == "Revenue = max of `a = b`"
    assert dialog.ok.isEnabled() and not dialog.problems.text()
    fill(dialog, 0, "", ROWS)
    assert dialog.text() == "rows" and dialog.ok.isEnabled()
    fill(dialog, 0, calculation="sum")  # the column was not forgotten
    assert dialog.text() == "sum of `a = b`"


def test_every_calculation_is_there_with_what_it_is(opened):
    choice = how(opened(), 0)
    assert {choice.itemData(at) for at in range(choice.count())} \
        == {*CALCULATIONS, ROWS}
    assert choice.itemText(choice.findData("count")) \
        == "count: how many cells have something in them"


def test_a_name_that_is_taken(opened):
    dialog = opened("sum of amount\nrows")
    fill(dialog, 0, "region")
    assert "the name of a Group by column too" in dialog.problems.text()
    fill(dialog, 0, "rows")
    assert "the name of the result on line 1 too" in dialog.problems.text()


def test_it_starts_from_the_one_aggregation(opened):
    dialog = opened(agg="mean", values='amount, "net, x", region')
    assert dialog.text() == ("amount = mean of amount\n"
                             "net, x = mean of net, x\n"
                             "region_mean = mean of region")
    # and is not asked where the box has something already
    assert opened("rows", values="amount").text() == "rows"


def test_with_no_columns_known_their_names_can_be_typed(opened):
    dialog = opened("Total = sum of amount", sample=None, values="x")
    assert dialog.findChild(QLabel, "wizard_source") is not None
    assert column(dialog, 0).currentText() == "amount"
    assert dialog.text() == "Total = sum of amount"
    dialog.add()
    fill(dialog, 1, of=" a = b ")
    assert dialog.text().splitlines()[1] == "sum of `a = b`"
    assert opened().findChild(QLabel, "wizard_source") is None


def test_two_columns_with_one_heading(opened):
    twins = pd.concat([SALES, SALES[["amount"]]], axis=1)
    dialog = opened("Total = sum of amount", sample=twins)
    assert column(dialog, 0).count() == len(SALES.columns)
    assert dialog.text() == "Total = sum of amount"


# ------------------------------------------------------ the mouse and the keys

def button(dialog, starts):
    return next(b for says, b in dialog._buttons.items() if starts in says)


def test_remove_and_move_act_on_the_row_that_was_clicked(opened):
    dialog = opened("# note\nA = rows\nB = sum of amount\nmin of note")
    QTest.mouseClick(name(dialog, 2), Qt.LeftButton)
    QTest.mouseClick(button(dialog, "Up"), Qt.LeftButton)
    assert dialog.text() == "# note\nB = sum of amount\nA = rows\nmin of note"
    QTest.mouseClick(button(dialog, "Up"), Qt.LeftButton)
    assert dialog.text() == "B = sum of amount\n# note\nA = rows\nmin of note"
    assert not button(dialog, "Up").isEnabled()
    QTest.mouseClick(column(dialog, 3).lineEdit(), Qt.LeftButton)
    assert not button(dialog, "Down").isEnabled()
    QTest.mouseClick(button(dialog, "Remove"), Qt.LeftButton)
    assert dialog.text() == "B = sum of amount\n# note\nA = rows"


def test_an_unfinished_row_can_be_moved(opened):
    dialog = opened("rows")
    dialog.add()
    fill(dialog, 1, "Total", "median")
    dialog.move_row(-1)
    assert name(dialog, 0).text() == "Total"
    assert how(dialog, 0).currentData() == "median"
    assert "Row 1: choose a column" in dialog.unfinished.text()
    fill(dialog, 0, of="amount")
    assert dialog.text() == "Total = median of amount\nrows"


def test_all_removed_empties_the_box(opened):
    dialog = opened("rows\nsum of amount")
    dialog.remove()
    dialog.remove()
    assert dialog.text() == "" and dialog.ok.isEnabled()
    assert not button(dialog, "Remove").isEnabled()


def test_tab_goes_through_the_rows(opened):
    """The grid took the keyboard to its own current cell at every Tab, and
    selecting the row moved that cell: round and round until it crashed."""
    dialog = opened("A = sum of amount\nB = sum of amount")
    name(dialog, 0).setFocus()
    went = []
    for _ in range(6):
        cell = QApplication.focusWidget()
        went.append(next((row, at) for row in range(2) for at in range(3)
                         if dialog.table.cellWidget(row, at) in
                         (cell, cell.parentWidget())))
        assert dialog.table.currentRow() == went[-1][0]
        QTest.keyClick(dialog.windowHandle(), Qt.Key_Tab)
    assert went == [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2)]
    assert QApplication.focusWidget() is button(dialog, "Add")


def test_the_wheel_over_a_list_does_not_change_it(opened):
    dialog = opened("sum of amount")
    turn = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, -120),
                       Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    for cell in (how(dialog, 0), column(dialog, 0)):
        QApplication.sendEvent(cell, turn)
    assert dialog.text() == "sum of amount"


# --------------------------------------------------------- from the properties

@pytest.fixture
def panel(qtbot, registry):
    from flograph.ui.properties.params_panel import ParamsPanel
    graph, stack = Graph(), QUndoStack()
    node = NodeInstance.create(registry.get("flograph.transform.group_by"))
    graph.add_node(node)
    panel = ParamsPanel(graph, stack)
    qtbot.addWidget(panel)
    panel.set_node(node.id)
    return panel, graph, node, stack


def press(panel, monkeypatch, do):
    """Click the button, and do what a person does in the window."""
    def shown(dialog):
        answer = do(dialog)
        return QDialog.Rejected if answer is False else QDialog.Accepted
    monkeypatch.setattr(rw.ResultsWizard, "exec", shown)
    row = panel.tree.itemWidget(panel._rows["results"], 1)
    push = row.findChild(QPushButton, "param_results_wizard")
    assert push.text() == "Set Up Results…"
    push.click()


def test_ok_is_one_undo_step(panel, qtbot, monkeypatch):
    panel, graph, node, stack = panel

    def two_rows(dialog):
        fill(dialog, 0, "Total", "sum", "amount")
        dialog.add()
        fill(dialog, 1, "Orders", ROWS)
    press(panel, monkeypatch, two_rows)
    text = "Total = sum of amount\nOrders = rows"
    assert node.params["results"] == text and stack.count() == 1
    qtbot.waitUntil(lambda: "agg" not in panel._rows)
    press(panel, monkeypatch, lambda dialog: fill(dialog, 0, "Sum"))
    assert stack.count() == 2               # not joined to the one before
    stack.undo()
    assert node.params["results"] == text
    stack.undo()
    assert node.params["results"] == ""


@pytest.mark.parametrize("do", [
    lambda dialog: None,                                # OK, nothing changed
    lambda dialog: fill(dialog, 0, "Other") or False,   # Cancel
])
def test_nothing_changed_is_no_undo_step(panel, monkeypatch, do):
    panel, graph, node, stack = panel
    graph.set_param(node.id, "results", "rows\n")
    press(panel, monkeypatch, do)
    assert node.params["results"] == "rows\n" and stack.count() == 0


def test_a_line_typed_just_now_is_in_the_window(panel, monkeypatch):
    panel, graph, node, _stack = panel
    seen = []
    panel._commit_typed("results", "rows", node.id)     # still waiting
    assert node.params["results"] == ""
    press(panel, monkeypatch, lambda dialog: seen.append(dialog.text()))
    assert seen == ["rows"]


def test_a_step_that_was_deleted_meanwhile(panel, monkeypatch):
    panel, graph, node, stack = panel
    graph.set_param(node.id, "results", "rows")

    def deleted(dialog):
        fill(dialog, 0, "Orders")
        graph.remove_node(node.id)
    press(panel, monkeypatch, deleted)
    assert stack.count() == 0
