"""Spreadsheet widgets: model roles, editing, clipboard, card undo
granularity, and the pop-out editor dialog."""
import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from flograph.core import Graph, NodeRegistry
from flograph.core.sheet import sheet_to_json
from flograph.ui.spreadsheet import (MIME_CELLS, SheetEditorDialog, SheetModel,
                                     SpreadsheetView, block_to_tsv,
                                     parse_paste_text)


def make_model(columns=None, rows=None, types=None):
    columns = columns or ["A", "B"]
    types = types or ["auto"] * len(columns)
    rows = rows or [["", ""] for _ in range(2)]
    return SheetModel({
        "version": 2,
        "columns": [{"name": n, "type": t} for n, t in zip(columns, types)],
        "rows": rows,
    })


class TestSheetModel:
    def test_display_shows_computed_edit_shows_source(self, qtbot):
        model = make_model(rows=[["2", "=A1*3"]])
        index = model.index(0, 1)
        assert index.data(Qt.DisplayRole) == "6"
        assert index.data(Qt.EditRole) == "=A1*3"
        assert index.data(Qt.ToolTipRole) == "=A1*3"

    def test_error_cell_role_and_tooltip(self, qtbot):
        model = make_model(rows=[["=1/0", ""]])
        index = model.index(0, 0)
        assert index.data(Qt.DisplayRole) == "#DIV/0!"
        assert "#DIV/0!" in index.data(Qt.ToolTipRole)

    def test_invalid_typed_entry_flags_background(self, qtbot):
        model = make_model(types=["integer", "auto"], rows=[["3.7", ""]])
        assert model.index(0, 0).data(Qt.BackgroundRole) is not None
        assert model.index(0, 1).data(Qt.BackgroundRole) is None
        assert "whole number" in model.index(0, 0).data(Qt.ToolTipRole)

    @pytest.mark.parametrize("order,texts", [
        ("day", ["25/04/2026", "03/05/2026", "01/06/2026", ""]),
        ("month", ["04/25/2026", "05/03/2026", "06/01/2026", ""]),
        ("day", ["2026-04-25", "3 May 2026", "20260601"]),
        ("month", ["12/31/2025", "01/02/2026", "02/01/2026"]),
    ])
    @pytest.mark.parametrize("col_type", ["date", "auto"])
    def test_the_total_row_goes_by_date(self, qtbot, order, texts, col_type):
        import pandas as pd
        from flograph.core import dates
        from flograph.core.table_totals import aggregate

        if col_type == "auto" and "20260601" in texts:
            texts = texts[:2]
        model = make_model(["Due"], [[t] for t in texts], [col_type])
        model.set_date_order(order)
        filled = [t for t in texts if t]
        shown = {"20260601": "2026-06-01"}
        for how, cell in (("min", filled[0]), ("max", filled[-1])):
            model.set_column_total([0], how)
            if col_type == "auto":      # as the shared totals have it
                with dates.using(order):
                    cell = aggregate(pd.Series(filled), how)
            assert model.total_text(0) == shown.get(cell, cell)
        model.set_column_total([0], "min")
        assert model.total_text(0, rows=[1]) == texts[1]
        if col_type == "date" and order == "day":
            model.set_column_format([0], {"kind": "date",
                                          "pattern": "%Y%m%d"})
            assert model.total_text(0) == "20260425"

    def test_a_date_the_other_way_round_leaves_no_total(self, qtbot):
        model = make_model(["Due"], [["01/15/2027"], ["02/01/2027"]],
                           ["date"])
        model.set_column_total([0], "max")
        assert model.total_text(0) == ""        # and paints without a word

    def test_a_ticked_box_is_what_goes_out_as_true(self, qtbot):
        model = make_model(["Paid"], [["yes"], ["1"], ["no"], [""], ["y"]],
                           ["bool"])
        index = [model.index(r, 0) for r in range(5)]
        assert [i.data(Qt.CheckStateRole) == Qt.Checked for i in index] == [
            True, True, False, False, False]
        assert [bool(i.data(Qt.BackgroundRole)) for i in index] == [
            False, False, False, False, True]

    def test_sorting_takes_formulas_along_and_goes_by_their_answers(
            self, qtbot):
        rows = [["pen", "10", "2", "=B1*C1"], ["desk", "1", "150", "=B2*C2"],
                ["lamp", "4", "20", "=B3*C3"]]
        model = make_model(["Item", "Units", "Price", "Total"], rows)

        def shown():
            return [(model.value_text(r, 0), model.value_text(r, 3))
                    for r in range(3)]
        model.sort_by(0)
        assert shown() == [("desk", "150"), ("lamp", "80"), ("pen", "20")]
        model.sort_by(3)
        assert shown() == [("pen", "20"), ("lamp", "80"), ("desk", "150")]
        model.move_rows([0], 2)
        assert shown() == [("lamp", "80"), ("desk", "150"), ("pen", "20")]
        model.restore_order(rows)
        assert [list(row) for row in model.sheet.rows] == rows

    def test_roles_answer_the_same_as_plain_ints(self, qtbot):
        """data() compares int(role) against ints rather than against
        Qt.DisplayRole and friends, because resolving those enum attributes
        costs ~1.9us each and Qt asks for seven roles per visible cell. The
        answers must not depend on which form the role arrives in."""
        model = make_model(types=["integer", "auto"], rows=[["3.7", "=1/0"]])
        for row, col in ((0, 0), (0, 1)):
            index = model.index(row, col)
            for role in (Qt.DisplayRole, Qt.EditRole, Qt.ToolTipRole,
                         Qt.ForegroundRole, Qt.BackgroundRole,
                         Qt.TextAlignmentRole, Qt.CheckStateRole,
                         Qt.DecorationRole):
                assert model.data(index, role) == model.data(index, int(role))
        assert model.headerData(0, Qt.Horizontal, Qt.DisplayRole) == \
            model.headerData(0, Qt.Horizontal, int(Qt.DisplayRole))
        assert model.headerData(0, Qt.Vertical, int(Qt.DisplayRole)) == 1

    def test_a_bool_column_is_still_checkable(self, qtbot):
        """flags() returns pre-built flag combinations now; the checkable
        bit still has to be added per cell, and only for bool columns."""
        model = make_model(types=["bool", "auto"], rows=[["TRUE", "x"]])
        assert model.flags(model.index(0, 0)) & Qt.ItemIsUserCheckable
        assert not model.flags(model.index(0, 1)) & Qt.ItemIsUserCheckable
        assert model.flags(model.index(0, 1)) & Qt.ItemIsEditable
        assert model.index(0, 0).data(Qt.CheckStateRole) == Qt.Checked
        model.set_read_only(True)
        assert not model.flags(model.index(0, 1)) & Qt.ItemIsEditable

    def test_bool_column_uses_checkboxes(self, qtbot):
        model = make_model(types=["bool", "auto"], rows=[["TRUE", ""]])
        index = model.index(0, 0)
        assert index.data(Qt.CheckStateRole) == Qt.Checked
        assert index.data(Qt.DisplayRole) == ""
        model.setData(index, Qt.Unchecked.value, Qt.CheckStateRole)
        assert model.cell_source(0, 0) == "FALSE"

    def test_setdata_recalculates_dependents(self, qtbot):
        model = make_model(rows=[["2", "=A1+1"]])
        model.setData(model.index(0, 0), "10")
        assert model.index(0, 1).data(Qt.DisplayRole) == "11"

    def test_each_mutation_emits_sheet_edited_once(self, qtbot):
        model = make_model()
        seen = []
        model.sheet_edited.connect(seen.append)
        model.setData(model.index(0, 0), "x")
        model.insert_rows_at(1)
        model.set_cells((0, 0), [["a", "b"], ["c", "d"]])
        assert len(seen) == 3

    def test_insert_and_remove_at_arbitrary_index(self, qtbot):
        model = make_model(rows=[["1", "2"], ["3", "4"]])
        model.insert_rows_at(1)
        assert model.sheet.rows[1] == ["", ""]
        model.insert_columns_at(1)
        assert model.sheet.column_names() == ["A", "C", "B"]
        model.remove_columns_at([1])
        model.remove_rows_at([1])
        assert model.sheet.rows == [["1", "2"], ["3", "4"]]

    def test_never_removes_last_row_or_column(self, qtbot):
        model = make_model(columns=["A"], rows=[["x"]])
        model.remove_rows_at([0])
        model.remove_columns_at([0])
        assert model.rowCount() == 1 and model.columnCount() == 1

    def test_fill_down_translates_formulas(self, qtbot):
        model = make_model(rows=[["1", "=A1*2"], ["2", ""], ["3", ""]])
        model.fill_down(0, 2, [1])
        assert model.cell_source(1, 1) == "=A2*2"
        assert model.cell_source(2, 1) == "=A3*2"
        assert model.index(2, 1).data(Qt.DisplayRole) == "6"

    def test_set_cells_grows_grid(self, qtbot):
        model = make_model()
        model.set_cells((1, 1), [["a", "b"], ["c", "d"]])
        assert model.rowCount() == 3 and model.columnCount() == 3
        assert model.cell_source(2, 2) == "d"

    def test_sort_by_column(self, qtbot):
        model = make_model(rows=[["10", "x"], ["2", "y"]])
        model.sort_by(0, ascending=True)
        assert [r[0] for r in model.sheet.rows] == ["2", "10"]

    def test_changing_column_to_date_normalizes_readable_values(self, qtbot):
        model = make_model(rows=[["23/07/2026", ""], ["Jul 5, 2026", ""],
                                 ["gibberish", ""]])
        model.set_column_type(0, "date")
        assert model.cell_source(0, 0) == "2026-07-23"
        assert model.cell_source(1, 0) == "2026-07-05"
        assert model.cell_source(2, 0) == "gibberish"   # stays, flagged red
        assert model.index(2, 0).data(Qt.BackgroundRole) is not None

    def test_a_month_is_not_written_over_with_its_first_day(self, qtbot):
        model = make_model(rows=[["2026-04", ""], ["Q1 2026", ""],
                                 ["12-05-26", ""], ["", ""]])
        model.set_column_type(0, "date")
        assert [row[0] for row in model.sheet.rows] == [
            "2026-04", "Q1 2026", "2026-05-12", ""]
        assert model.cell_problem(1, 0)

    def test_a_code_in_a_date_column_counts_on_by_the_day(self, qtbot):
        for col_type, after in (("date", "2026-05-13"), ("auto", "12-05-27")):
            model = make_model(types=[col_type, "auto"],
                               rows=[["12-05-26", ""], ["", ""]])
            model.fill_range((0, 0, 0, 0), (0, 0, 1, 0))
            assert model.cell_source(1, 0) == after

    def test_set_column_widths_emits_once_and_skips_no_ops(self, qtbot):
        model = make_model()
        seen = []
        model.sheet_edited.connect(seen.append)
        model.set_column_widths({0: 120, 1: 90})
        model.set_column_widths({0: 120, 1: 90})   # unchanged: no emit
        assert len(seen) == 1
        assert seen[0]["columns"][0]["width"] == 120

    def test_rename_column_rewrites_named_refs(self, qtbot):
        model = make_model(rows=[["2", "=[@A]*3"]])
        model.rename_column(0, "Price")
        assert model.cell_source(0, 1) == "=[@Price]*3"
        assert model.index(0, 1).data(Qt.DisplayRole) == "6"

    def test_fill_down_keeps_named_refs_stable(self, qtbot):
        model = make_model(rows=[["2", "=[@A]*2"], ["3", ""], ["4", ""]])
        model.fill_down(0, 2, [1])
        assert model.cell_source(2, 1) == "=[@A]*2"   # no positional shift
        assert model.index(2, 1).data(Qt.DisplayRole) == "8"

    def test_promote_row_to_header(self, qtbot):
        model = make_model(rows=[["Price", ""], ["1.5", "2"]])
        model.promote_row_to_header(0)
        assert model.sheet.column_names() == ["Price", "B"]   # blank keeps old
        assert model.sheet.rows == [["1.5", "2"]]

    def test_promote_last_row_clears_instead_of_removing(self, qtbot):
        model = make_model(rows=[["x", "y"]])
        model.promote_row_to_header(0)
        assert model.sheet.column_names() == ["x", "y"]
        assert model.sheet.rows == [["", ""]]

    def test_read_only_refuses_every_mutation(self, qtbot):
        model = make_model(rows=[["1", "2"]])
        model.set_read_only(True)
        seen = []
        model.sheet_edited.connect(seen.append)
        assert not model.setData(model.index(0, 0), "x")
        model.set_cells((0, 0), [["y"]])
        model.clear_cells([(0, 0)])
        model.insert_rows_at(0)
        model.remove_columns_at([0])
        model.sort_by(0)
        model.set_column_widths({0: 99})
        assert model.sheet.rows == [["1", "2"]]
        assert not seen
        assert not model.flags(model.index(0, 0)) & Qt.ItemIsEditable
        # set_sheet (sync-in from the linked input) still works
        model.set_sheet({"columns": ["Z"], "rows": [["9"]]})
        assert model.sheet.column_names() == ["Z"]

    def test_set_sheet_same_content_is_a_no_op(self, qtbot):
        model = make_model()
        seen = []
        model.modelReset.connect(lambda: seen.append(1))
        model.set_sheet(model.sheet_dict())
        assert not seen


class TestClipboardHelpers:
    def test_tsv_round_trip_with_special_cells(self):
        rows = [["plain", "with\ttab"], ["with\nnewline", 'with "quote"']]
        assert parse_paste_text(block_to_tsv(rows)) == rows

    def test_excel_trailing_newline_and_crlf(self):
        assert parse_paste_text("a\tb\r\nc\td\r\n") == [["a", "b"], ["c", "d"]]

    def test_ragged_rows_are_squared_off(self):
        assert parse_paste_text("a\tb\nc") == [["a", "b"], ["c", ""]]


@pytest.fixture
def view(qtbot):
    view = SpreadsheetView()
    model = make_model(columns=["A", "B", "C"],
                       rows=[["1", "2", "=A1+B1"], ["4", "5", ""]])
    model.setParent(view)   # keep C++ destruction ordered at teardown
    view.setModel(model)
    qtbot.addWidget(view)
    return view


@pytest.fixture
def qt_messages():
    """Qt's own warnings (qWarning), which never reach Python otherwise --
    some Qt misuse only ever announces itself on stderr."""
    from PySide6.QtCore import qInstallMessageHandler
    messages: list[str] = []
    previous = qInstallMessageHandler(
        lambda mode, context, message: messages.append(message))
    try:
        yield messages
    finally:
        qInstallMessageHandler(previous)


def select_rect(view, r0, c0, r1, c1):
    model = view.model()
    view.setCurrentIndex(model.index(r0, c0))
    selection = view.selectionModel()
    selection.clearSelection()
    from PySide6.QtCore import QItemSelection, QItemSelectionModel
    selection.select(QItemSelection(model.index(r0, c0), model.index(r1, c1)),
                     QItemSelectionModel.Select)


class TestSpreadsheetView:
    def test_copy_puts_values_and_sources_on_clipboard(self, view):
        select_rect(view, 0, 0, 0, 2)
        view.copy_selection()
        mime = QApplication.clipboard().mimeData()
        assert mime.text() == "1\t2\t3"   # computed values for the outside world
        assert mime.hasFormat(MIME_CELLS)
        payload = json.loads(bytes(mime.data(MIME_CELLS).data()).decode())
        assert payload["cells"] == [["1", "2", "=A1+B1"]]

    def test_copy_with_headers_puts_a_header_row_on_top(self, view):
        select_rect(view, 0, 0, 1, 2)
        view.copy_selection_with_headers()
        mime = QApplication.clipboard().mimeData()
        assert mime.text() == "A\tB\tC\n1\t2\t3\n4\t5\t"
        assert not mime.hasFormat(MIME_CELLS)   # not meant for repasting in

    def test_copy_with_headers_and_nothing_selected_copies_the_whole_table(
            self, view):
        assert not view.selectionModel().hasSelection()
        view.copy_selection_with_headers()
        mime = QApplication.clipboard().mimeData()
        assert mime.text() == "A\tB\tC\n1\t2\t3\n4\t5\t"

    def test_internal_paste_shifts_relative_refs(self, view):
        select_rect(view, 0, 2, 0, 2)   # the =A1+B1 cell
        view.copy_selection()
        select_rect(view, 1, 2, 1, 2)
        view.paste_clipboard()
        model = view.model()
        assert model.cell_source(1, 2) == "=A2+B2"
        assert model.index(1, 2).data(Qt.DisplayRole) == "9"

    def test_plain_text_paste_grows_grid(self, view):
        QApplication.clipboard().setText("x\ty\nz\tw\n")
        select_rect(view, 1, 2, 1, 2)
        view.paste_clipboard()
        model = view.model()
        assert model.rowCount() == 3 and model.columnCount() == 4
        assert model.cell_source(2, 3) == "w"

    def test_single_cell_paste_replicates_over_selection(self, view):
        QApplication.clipboard().setText("9")
        select_rect(view, 0, 0, 1, 1)
        view.paste_clipboard()
        model = view.model()
        assert [model.cell_source(r, c) for r in (0, 1) for c in (0, 1)] == ["9"] * 4

    def test_delete_clears_selection(self, view):
        select_rect(view, 0, 0, 1, 1)
        view.delete_selection()
        model = view.model()
        assert model.cell_source(0, 0) == "" and model.cell_source(1, 1) == ""
        assert model.cell_source(0, 2) == "=A1+B1"   # untouched

    def test_fill_down_selection(self, view):
        select_rect(view, 0, 2, 1, 2)
        view.fill_down_selection()
        assert view.model().cell_source(1, 2) == "=A2+B2"

    def test_enter_steps_down_and_shift_enter_steps_up(self, view):
        view.setCurrentIndex(view.model().index(0, 1))
        QTest.keyClick(view, Qt.Key_Return)
        assert (view.currentIndex().row(), view.currentIndex().column()) == (1, 1)
        QTest.keyClick(view, Qt.Key_Return, Qt.ShiftModifier)
        assert view.currentIndex().row() == 0

    def test_enter_in_an_open_editor_commits_once_and_steps_down(
            self, view, qtbot, qt_messages):
        """Enter used to be handled twice -- once by the view (stepping the
        current cell) and once by the open editor's own commit -- so the
        step moved the current index out from under the editor before Qt
        committed it, and Qt then warned about committing an editor the view
        had already released. The editor owns Enter; closeEditor() steps."""
        view.show()
        qtbot.waitExposed(view)
        view.setCurrentIndex(view.model().index(0, 0))
        view.edit(view.model().index(0, 0))
        qtbot.wait(20)
        editor = view.viewport().focusWidget()
        assert editor is not None

        QTest.keyClicks(editor, "42")
        QTest.keyClick(editor, Qt.Key_Return)
        qtbot.wait(50)

        assert view.model().cell_source(0, 0) == "42"
        assert view.currentIndex().row() == 1       # moved down, like Excel
        assert not [m for m in qt_messages if "commitData" in m], qt_messages

    def test_autosize_columns_fits_content_and_header(self, view):
        model = view.model()
        model.setData(model.index(0, 0), "a much longer cell value here")
        model.rename_column(1, "a rather long column header")
        view.setColumnWidth(0, 40)
        view.setColumnWidth(1, 40)
        view.autosize_columns()
        assert view.columnWidth(0) > 40
        assert view.columnWidth(1) > 40   # header text counts too

    def test_autosize_from_border_double_click_uses_selection(self, view):
        select_rect(view, 0, 0, 1, 1)
        view.setColumnWidth(0, 40)
        view.setColumnWidth(1, 40)
        view.model().setData(view.model().index(0, 1), "wide wide wide wide")
        view._autosize_from_handle(0)   # border of a selected column
        assert view.columnWidth(1) > 40

    def test_manual_resize_persists_width_into_sheet(self, view):
        view.setColumnWidth(0, 137)
        view._persist_pending_widths()   # what the debounce timer fires
        assert view.model().sheet.columns[0].width == 137
        assert view.model().sheet_dict()["columns"][0]["width"] == 137

    def test_stored_widths_apply_on_load(self, qtbot, monkeypatch):
        from flograph.ui.spreadsheet import view as view_module
        monkeypatch.setattr(view_module, "autosize_default_enabled",
                            lambda: False)   # auto-fit (the default) skips stored widths
        fresh = SpreadsheetView()
        model = make_model()
        model.sheet.columns[0].width = 143
        model.setParent(fresh)
        fresh.setModel(model)
        qtbot.addWidget(fresh)
        assert fresh.columnWidth(0) == 143

    def test_load_without_autosize_still_fits_a_long_header(self, qtbot,
                                                            monkeypatch):
        """R1 — with auto-fit off and no stored width a column sat at the
        72px default, which swallows a longer header."""
        from flograph.ui.spreadsheet import view as view_module
        monkeypatch.setattr(view_module, "autosize_default_enabled",
                            lambda: False)
        fresh = SpreadsheetView()
        model = make_model()
        model.rename_column(0, "a decidedly long column header")
        model.setParent(fresh)
        fresh.setModel(model)
        qtbot.addWidget(fresh)
        assert fresh.columnWidth(0) > 72
        assert model.sheet.columns[0].width in (None, 0)   # not persisted

    def test_date_formats_setting_reaches_the_core(self):
        from flograph.core.sheet import extra_date_formats
        from flograph.core.sheet.schema import typed_date
        from flograph.ui.spreadsheet import (date_formats_setting,
                                             set_date_formats_setting)
        previous = date_formats_setting()
        try:
            set_date_formats_setting("%Y.%m.%d, %d|%m|%Y")
            assert extra_date_formats() == ("%Y.%m.%d", "%d|%m|%Y")
            assert typed_date("23|07|2026") == "2026-07-23"
        finally:
            set_date_formats_setting(previous)

    def test_autosize_button_persists_widths(self, view):
        view.model().setData(view.model().index(0, 0), "a long cell value here")
        view.autosize_columns()
        assert view.model().sheet.columns[0].width == view.columnWidth(0)

    def test_typing_does_not_refit_every_keystroke(self, view, qtbot,
                                                   monkeypatch):
        """The fit reads every row of every column, and a single edit marks
        the whole grid changed — so doing it inline made each character cost
        the whole sheet. It has to wait for the typing to stop."""
        from flograph.ui.spreadsheet import view as view_module
        monkeypatch.setattr(view_module, "autosize_default_enabled",
                            lambda: True)
        fits = []
        # on the instance, not the class: other views from earlier tests are
        # still alive and their own timers would land in the count
        monkeypatch.setattr(view, "autosize_columns",
                            lambda *a, **k: fits.append(1))
        model = view.model()
        for text in ("a very wide value indeed", "wider still", "and again"):
            model.setData(model.index(0, 0), text)
        assert fits == []                       # nothing yet
        qtbot.wait(view_module.AUTOFIT_IDLE_MS + 80)
        assert len(fits) == 1                   # one fit for the burst

    def test_the_settled_fit_still_widens_the_column(self, view, qtbot,
                                                    monkeypatch):
        """Coalescing must not lose the fit — only defer it."""
        from flograph.ui.spreadsheet import view as view_module
        monkeypatch.setattr(view_module, "autosize_default_enabled",
                            lambda: True)
        view.setColumnWidth(0, 40)
        view.model().setData(view.model().index(0, 0),
                             "a much longer cell value here")
        qtbot.wait(view_module.AUTOFIT_IDLE_MS + 80)
        assert view.columnWidth(0) > 40

    def test_autosize_default_setting_overrides_stored_widths(self, qtbot, monkeypatch):
        from flograph.ui.spreadsheet import view as view_module
        monkeypatch.setattr(view_module, "autosize_default_enabled",
                            lambda: True)
        fresh = SpreadsheetView()
        model = make_model()
        model.sheet.columns[0].width = 400   # stored, but auto mode wins
        model.setParent(fresh)
        fresh.setModel(model)
        qtbot.addWidget(fresh)
        assert fresh.columnWidth(0) < 400
        # and the automatic fit did not write widths back
        assert model.sheet.columns[0].width == 400


class TestFormulaCompleter:
    @staticmethod
    def make(qtbot, text, columns=("Price", "Qty")):
        from PySide6.QtWidgets import QLineEdit
        from flograph.ui.spreadsheet import FormulaCompleter
        edit = QLineEdit()
        qtbot.addWidget(edit)
        completer = FormulaCompleter(edit, lambda: list(columns))
        edit.setText(text)
        edit.setCursorPosition(len(text))
        edit.textEdited.emit(text)   # what typing would fire
        return edit, completer

    def test_function_suggestions_after_two_letters(self, qtbot):
        edit, fc = self.make(qtbot, "=su")
        assert fc._completer.popup().isVisible()
        assert fc._completer.currentCompletion() == "SUM"

    def test_single_letter_stays_quiet(self, qtbot):
        edit, fc = self.make(qtbot, "=a")   # probably an A1 ref
        assert not fc._completer.popup().isVisible()

    def test_no_suggestions_outside_formulas(self, qtbot):
        edit, fc = self.make(qtbot, "supper")
        assert not fc._completer.popup().isVisible()

    def test_function_insert_appends_paren(self, qtbot):
        edit, fc = self.make(qtbot, "=1+su")
        fc._insert("SUM")
        assert edit.text() == "=1+SUM("
        assert edit.cursorPosition() == len("=1+SUM(")

    def test_true_inserts_bare(self, qtbot):
        edit, fc = self.make(qtbot, "=tr")
        fc._insert("TRUE")
        assert edit.text() == "=TRUE"

    def test_column_suggestions_inside_bracket(self, qtbot):
        edit, fc = self.make(qtbot, "=[@pr")
        assert fc._completer.popup().isVisible()
        fc._insert("Price")
        assert edit.text() == "=[@Price]"

    def test_plain_bracket_completes_whole_column(self, qtbot):
        edit, fc = self.make(qtbot, "=SUM([q")
        fc._insert("Qty")
        assert edit.text() == "=SUM([Qty]"

    def test_enter_on_popup_accepts_highlighted(self, qtbot):
        from PySide6.QtTest import QTest
        edit, fc = self.make(qtbot, "=su")
        popup = fc._completer.popup()
        assert popup.isVisible()
        QTest.keyClick(popup, Qt.Key_Return)
        assert edit.text() == "=SUM("
        assert not popup.isVisible()

    def test_tab_on_popup_accepts_highlighted(self, qtbot):
        from PySide6.QtTest import QTest
        edit, fc = self.make(qtbot, "=[@q")
        QTest.keyClick(fc._completer.popup(), Qt.Key_Tab)
        assert edit.text() == "=[@Qty]"


class TestCodeEditorCompletion:
    def test_enter_and_tab_insert_the_suggestion(self, qtbot):
        from PySide6.QtCore import QStringListModel
        from PySide6.QtTest import QTest
        from flograph.ui.editor.code_editor import CodeEditor
        from flograph.ui.editor.completion import CompletionController

        # torn down explicitly at the end (deleteLater + drain) — leaving
        # the jedi controller to the GC segfaults later tests
        editor = CodeEditor()
        controller = CompletionController(editor)
        try:
            for key, expected in ((Qt.Key_Return, "foo_bar"),
                                  (Qt.Key_Tab, "foo_bar")):
                editor.setPlainText("foo")
                cursor = editor.textCursor()
                cursor.movePosition(cursor.MoveOperation.End)
                editor.setTextCursor(cursor)
                controller._suffixes = {"foo_bar": "_bar"}
                controller._completer.setModel(
                    QStringListModel(["foo_bar"], controller._completer))
                controller._completer.setCompletionPrefix("foo")
                controller._completer.complete(editor.cursorRect())
                popup = controller._completer.popup()
                popup.setCurrentIndex(
                    controller._completer.completionModel().index(0, 0))
                assert popup.isVisible()
                QTest.keyClick(popup, key)
                # the fix: the suggestion lands instead of indent/newline
                assert editor.toPlainText() == expected
                assert not popup.isVisible()
        finally:
            controller.shutdown()
            editor.deleteLater()
            QApplication.processEvents()
            QApplication.processEvents()


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


class TestCardIntegration:
    def test_cell_edits_are_separate_undo_steps(self, qtbot, registry):
        from flograph.ui.canvas import NodeGraphScene
        graph = Graph()
        stack = QUndoStack()
        scene = NodeGraphScene(graph, stack, registry=registry)
        node = graph.add_node(registry.instantiate("flograph.io.table"))
        model = scene.node_items[node.id]._table_model

        index_before = stack.index()
        model.setData(model.index(0, 0), "first")
        model.setData(model.index(0, 1), "second")
        assert stack.index() == index_before + 2   # merge=False held

        stack.undo()
        data = json.loads(graph.node(node.id).params["data"])
        assert data["rows"][0] == ["first", ""]
        stack.undo()
        data = json.loads(graph.node(node.id).params["data"])
        assert data["rows"][0] == ["", ""]
        # free the pushed commands while graph/scene are alive — leaving
        # them to ~QUndoStack at GC time double-frees under some GC orders
        stack.clear()

    def test_data_param_is_hidden_from_properties(self, registry):
        spec = registry.get("flograph.io.table")
        assert spec.param("data").hidden
        assert not spec.param("width").hidden


class TestSheetEditorDialog:
    def test_dialog_local_undo_and_result(self, qtbot):
        sheet_json = sheet_to_json(make_model().sheet)
        dialog = SheetEditorDialog(sheet_json, title="t")
        qtbot.addWidget(dialog)
        model = dialog.model
        model.setData(model.index(0, 0), "hello")
        model.setData(model.index(0, 1), "world")
        assert dialog.sheet_dict()["rows"][0] == ["hello", "world"]

        dialog.undo_stack.undo()
        assert dialog.sheet_dict()["rows"][0] == ["hello", ""]
        dialog.undo_stack.undo()
        assert dialog.sheet_dict()["rows"][0] == ["", ""]
        dialog.undo_stack.redo()
        assert dialog.sheet_dict()["rows"][0] == ["hello", ""]

        # edit after undo: the before-snapshot must be the undone state
        model.setData(model.index(1, 0), "next")
        dialog.undo_stack.undo()
        assert dialog.sheet_dict()["rows"][0] == ["hello", ""]
        assert dialog.sheet_dict()["rows"][1] == ["", ""]

    def test_formula_bar_tracks_current_cell(self, qtbot):
        model = make_model(rows=[["2", "=A1*3"]])
        dialog = SheetEditorDialog(model.sheet_dict(), title="t")
        qtbot.addWidget(dialog)
        dialog.view.setCurrentIndex(dialog.model.index(0, 1))
        assert dialog._formula_bar.cell_label.text() == "B1"
        assert dialog._formula_bar.edit.text() == "=A1*3"

    def test_dialog_can_maximize(self, qtbot):
        # a QDialog gets only a close button unless it asks for more
        dialog = SheetEditorDialog(sheet_to_json(make_model().sheet), title="t")
        qtbot.addWidget(dialog)
        assert dialog.windowFlags() & Qt.WindowMaximizeButtonHint
        assert dialog.windowFlags() & Qt.Dialog   # still a dialog
        dialog.show()
        dialog.toggle_maximized()
        assert dialog.isMaximized()
        dialog.toggle_maximized()
        assert not dialog.isMaximized()
        dialog.close()

    def test_fx_button_shows_formula_reference(self, qtbot):
        dialog = SheetEditorDialog(sheet_to_json(make_model().sheet), title="t")
        qtbot.addWidget(dialog)
        bar = dialog._formula_bar
        bar.show_reference()
        reference = bar._reference
        assert reference is not None and reference.isVisible()
        browser = reference.layout().itemAt(0).widget()
        assert "SUM(A1:A10)" in browser.toPlainText()
        assert "IF(condition" in browser.toPlainText()
        # second click reuses the same window
        bar.show_reference()
        assert bar._reference is reference

    def test_enter_while_editing_commits_cell_not_ok_button(self, qtbot):
        from PySide6.QtTest import QTest

        from flograph.ui.spreadsheet.delegates import CellEdit

        dialog = SheetEditorDialog(sheet_to_json(make_model().sheet), title="t")
        qtbot.addWidget(dialog)
        dialog.show()
        index = dialog.model.index(0, 0)
        dialog.view.setCurrentIndex(index)
        dialog.view.edit(index)
        editor = dialog.view.findChild(CellEdit)
        assert editor is not None
        QTest.keyClicks(editor, "42")
        QTest.keyClick(editor, Qt.Key_Return)
        assert dialog.isVisible()   # Enter must not "click" OK
        # the delegate commits an open editor through a queued call, so the
        # model catches up on the next trip round the event loop
        qtbot.waitUntil(lambda: dialog.model.cell_source(0, 0) == "42")
        assert dialog.view.currentIndex().row() == 1   # and moved down
        dialog.close()

    def test_dialog_buttons_are_not_default_even_after_show(self, qtbot):
        dialog = SheetEditorDialog(sheet_to_json(make_model().sheet), title="t")
        qtbot.addWidget(dialog)
        dialog.show()   # QDialogButtonBox re-promotes OK to default on Show
        qtbot.waitUntil(lambda: not any(
            b.isDefault() or b.autoDefault() for b in dialog._buttons.buttons()))
        dialog.close()

    def test_stray_enter_never_closes_the_dialog(self, qtbot):
        from PySide6.QtTest import QTest
        dialog = SheetEditorDialog(sheet_to_json(make_model().sheet), title="t")
        qtbot.addWidget(dialog)
        dialog.show()
        # worst case: the key reaches the dialog itself unconsumed
        QTest.keyClick(dialog, Qt.Key_Return)
        QTest.keyClick(dialog, Qt.Key_Enter)
        assert dialog.isVisible()
        dialog.close()

    def test_apply_callback_receives_sheet(self, qtbot):
        dialog = SheetEditorDialog(sheet_to_json(make_model().sheet), title="t")
        qtbot.addWidget(dialog)
        seen = []
        dialog.on_apply = seen.append
        dialog.model.setData(dialog.model.index(0, 0), "x")
        dialog._apply()
        assert seen and seen[0]["rows"][0][0] == "x"


class TestExternalSyncKeepsYourPlace:
    """A linked table gets a set_sheet every time its run finishes — which on
    a slow flow lands long after the edit that caused it, wherever the user
    has got to by then."""

    def sheet(self, rows):
        return {"version": 2,
                "columns": [{"name": "A", "type": "auto"},
                            {"name": "B", "type": "auto"}],
                "rows": rows}

    def test_refreshed_values_keep_the_selection_and_scroll(self, qtbot):
        model = make_model(rows=[[str(n), ""] for n in range(60)])
        view = SpreadsheetView()
        qtbot.addWidget(view)
        view.setModel(model)
        view.resize(300, 200)
        view.show()
        view.setCurrentIndex(model.index(40, 1))
        view.scrollTo(model.index(40, 1))
        offset = view.verticalScrollBar().value()
        assert offset > 0

        resets = []
        model.modelReset.connect(lambda: resets.append(1))
        model.set_sheet(self.sheet([[str(n * 2), ""] for n in range(60)]))

        assert resets == []                            # no reset, no upheaval
        assert model.index(3, 0).data(Qt.DisplayRole) == "6"   # values did land
        assert view.currentIndex().row() == 40
        assert view.verticalScrollBar().value() == offset

    def test_layout_change_still_resets(self, qtbot):
        """A different shape can't be swapped in under the view."""
        model = make_model(rows=[["1", ""], ["2", ""]])
        resets = []
        model.modelReset.connect(lambda: resets.append(1))
        model.set_sheet(self.sheet([["1", ""], ["2", ""], ["3", ""]]))
        assert resets == [1]
        assert model.rowCount() == 3

    def test_renamed_column_still_resets(self, qtbot):
        model = make_model(rows=[["1", ""]])
        resets = []
        model.modelReset.connect(lambda: resets.append(1))
        model.set_sheet({"version": 2,
                         "columns": [{"name": "Renamed", "type": "auto"},
                                     {"name": "B", "type": "auto"}],
                         "rows": [["1", ""]]})
        assert resets == [1]

    def test_a_landing_run_does_not_overwrite_the_cell_being_typed(self, qtbot):
        model = make_model(rows=[["1", "2"], ["3", "4"]])
        view = SpreadsheetView()
        qtbot.addWidget(view)
        view.setModel(model)
        view.show()
        view.setCurrentIndex(model.index(1, 1))
        view.edit(model.index(1, 1))
        editor = view.indexWidget(model.index(1, 1)) or view.focusWidget()
        editor.setText("half-typed")

        model.set_sheet(self.sheet([["10", "20"], ["30", "40"]]))

        assert editor.text() == "half-typed"           # not re-seeded as "40"
        assert model.index(0, 0).data(Qt.DisplayRole) == "10"

    def test_an_untouched_cell_is_still_refreshed_under_an_open_editor(
            self, qtbot):
        """The cut-out is one cell wide: everything around it still updates."""
        model = make_model(rows=[["1", "2"], ["3", "4"]])
        view = SpreadsheetView()
        qtbot.addWidget(view)
        view.setModel(model)
        view.show()
        view.setCurrentIndex(model.index(0, 0))
        view.edit(model.index(0, 0))

        changed = []
        view.model().dataChanged.connect(
            lambda tl, br, roles=None: changed.append((tl.row(), br.row())))
        model.set_sheet(self.sheet([["1", "20"], ["30", "40"]]))
        assert changed                                  # the view was told
        assert model.index(1, 1).data(Qt.DisplayRole) == "40"


class TestHeaderClickSort:
    def _view(self, qtbot, columns=None, rows=None, types=None):
        model = make_model(columns=columns, rows=rows, types=types)
        view = SpreadsheetView()
        model.setParent(view)
        view.setModel(model)
        qtbot.addWidget(view)
        return view, model

    def _rows(self, model):
        return [list(r) for r in model.sheet.rows]

    def test_header_click_selects_the_column_not_sorts(self, qtbot):
        """A spreadsheet's header click selects the column (what Delete,
        Move and Insert then act on); sorting is on the ▾, the ribbon and
        the menus."""
        view, model = self._view(
            qtbot, columns=["A", "B"],
            rows=[["10", "x"], ["2", "y"], ["30", "z"]])
        from PySide6.QtCore import QPoint
        from PySide6.QtTest import QTest
        header = view.horizontalHeader()
        view.resize(400, 300)
        view.show()
        x = header.sectionViewportPosition(0) + 10
        QTest.mouseClick(header.viewport(), Qt.LeftButton, pos=QPoint(x, 5))
        assert view.whole_columns_selected()
        assert view.selected_columns() == [0]
        assert [r[0] for r in self._rows(model)] == ["10", "2", "30"]

    def test_column_edge_resizes_rather_than_opening_the_menu(self, qtbot):
        """The ▾ sits by a column's right edge; a press on the edge itself
        is Qt's resize grip, never the button or a column move — even when
        the column is selected."""
        view, model = self._view(qtbot, columns=["A", "B"],
                                 rows=[["1", "2"]])
        from PySide6.QtCore import QPoint
        from PySide6.QtTest import QTest
        header = view.horizontalHeader()
        view.resize(400, 300)
        view.show()
        opened = []
        header.menu_button_clicked.connect(opened.append)
        view.select_columns([0])
        width = header.sectionSize(0)
        edge = header.sectionViewportPosition(0) + width - 1
        button = header.button_rect(0)
        assert not header.on_grip(QPoint(button.right(), 5))
        assert header.on_grip(QPoint(edge, 5))
        assert header._button_at(QPoint(edge, 5)) == -1
        QTest.mousePress(header.viewport(), Qt.LeftButton, pos=QPoint(edge, 5))
        QTest.mouseMove(header.viewport(), QPoint(edge + 40, 5))
        QTest.mouseRelease(header.viewport(), Qt.LeftButton,
                           pos=QPoint(edge + 40, 5))
        assert opened == []
        assert header.sectionSize(0) > width
        assert [list(r) for r in model.sheet.rows] == [["1", "2"]]
        # the button itself still opens the menu
        QTest.mouseClick(header.viewport(), Qt.LeftButton,
                         pos=header.button_rect(1).center())
        assert opened == [1]

    def test_date_column_sorts_chronologically_not_lexically(self, qtbot):
        view, model = self._view(
            qtbot, columns=["When"], types=["date"],
            rows=[["5 Jan 2024"], ["12 Mar 2023"], ["1 Feb 2024"]])
        view._header_sort(0, "asc")
        # rows reordered chronologically; the cell text is left as typed
        assert [r[0] for r in self._rows(model)] == [
            "12 Mar 2023", "5 Jan 2024", "1 Feb 2024"]

    def test_clear_sort_menu_entry_reverses_a_menu_sort(self, qtbot):
        view, model = self._view(
            qtbot, columns=["A"], rows=[["3"], ["1"], ["2"]])
        view._header_sort(0, "asc")
        assert [r[0] for r in self._rows(model)] == ["1", "2", "3"]
        assert view.has_active_sort
        view.clear_sort()
        assert [r[0] for r in self._rows(model)] == ["3", "1", "2"]
        assert not view.has_active_sort

    def test_read_only_grid_ignores_header_sort(self, qtbot):
        view, model = self._view(
            qtbot, columns=["A"], rows=[["3"], ["1"], ["2"]])
        model.set_read_only(True)
        view._header_sort(0, "asc")
        assert [r[0] for r in self._rows(model)] == ["3", "1", "2"]

    def test_an_edit_between_sorts_drops_the_restore_point(self, qtbot):
        view, model = self._view(
            qtbot, columns=["A", "B"], rows=[["3", ""], ["1", ""], ["2", ""]])
        view._header_sort(0, "asc")
        assert view.has_active_sort
        model.setData(model.index(0, 1), "edited", Qt.EditRole)
        assert not view.has_active_sort
