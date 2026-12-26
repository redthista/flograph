"""What a filter, a folded group or Hide takes out of sight in the Table grid
stays as it is: a command on a selection takes the rows and columns on show.
And what the grid's copies say to other programs, and theirs to it, about a
cell that is text."""
import pytest
from PySide6.QtCore import QItemSelection, QItemSelectionModel, QMimeData, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from flograph.ui import table_copy
from flograph.ui.spreadsheet import SheetModel, SpreadsheetView
from flograph.ui.spreadsheet.clipboard import (block_to_html, mark_codes,
                                               parse_paste_text, text_columns)

ROWS = [["North", "1", "a"], ["South", "2", "b"], ["North", "3", "c"],
        ["South", "4", "d"], ["North", "5", "e"]]


def grid(qtbot, rows, columns=("region", "sales", "note")):
    model = SheetModel({
        "version": 2, "rows": rows,
        "columns": [{"name": c} if isinstance(c, str) else c
                    for c in columns]})
    view = SpreadsheetView()
    model.setParent(view)
    view.setModel(model)
    qtbot.addWidget(view)
    view.said = []
    view.say = view.said.append
    view.edits = []
    model.sheet_edited.connect(view.edits.append)
    return view


def _filter(view):
    view.set_column_filter(0, {"North"})


def _fold(view):
    model = view.model()
    for row in (1, 3):
        assert model.group_rows(row, row) is None
    model.set_folded(model.groups, True)


def _hide(view):
    assert view.model().hide_rows([1, 3])


@pytest.fixture(params=[_filter, _fold, _hide])
def view(request, qtbot):
    """Rows 2 and 4, the southern ones, are out of sight."""
    view = grid(qtbot, ROWS)
    request.param(view)
    assert view.on_show(range(5), range(3)) == ([0, 2, 4], [0, 1, 2])
    view.edits.clear()
    return view


@pytest.fixture
def said(monkeypatch):
    """The status line."""
    lines = []
    monkeypatch.setattr(table_copy, "say", lambda _w, text: lines.append(text))
    return lines


def select(view, r0, c0, r1, c1):
    model = view.model()
    view.setCurrentIndex(model.index(r0, c0))
    view.selectionModel().select(
        QItemSelection(model.index(r0, c0), model.index(r1, c1)),
        QItemSelectionModel.ClearAndSelect)


def column(view, col):
    model = view.model()
    return [model.cell_source(r, col) for r in range(model.rowCount())]


def settled(view):
    """As after a pause: heights and widths are kept with a delay."""
    for timer in (view._width_commit_timer, view._height_commit_timer):
        if timer.isActive():
            timer.stop()
            timer.timeout.emit()
    return view.edits


def copied():
    return parse_paste_text(QApplication.clipboard().text())


def put_table(rows, marked=()):
    """On the clipboard as a result table has it."""
    mime = QMimeData()
    mime.setText("\n".join("\t".join(row) for row in rows))
    mime.setHtml(block_to_html(rows, [[c in marked for c in range(len(row))]
                                      for row in rows]))
    QApplication.clipboard().setMimeData(mime)


class TestRowsOutOfSight:
    @pytest.mark.parametrize("key", [Qt.Key_Delete, Qt.Key_X])
    def test_delete_and_cut(self, view, key):
        select(view, 0, 1, 4, 2)
        QTest.keyClick(view, key, Qt.ControlModifier if key == Qt.Key_X
                       else Qt.NoModifier)
        assert column(view, 1) == ["", "2", "", "4", ""]
        assert column(view, 2) == ["", "b", "", "d", ""]
        assert len(view.edits) == 1
        if key == Qt.Key_X:
            assert copied() == [["1", "a"], ["3", "c"], ["5", "e"]]

    def test_copies(self, view):
        select(view, 0, 0, 4, 1)
        QTest.keyClick(view, Qt.Key_C, Qt.ControlModifier)
        assert copied() == [["North", "1"], ["North", "3"], ["North", "5"]]
        view.copy_selection_with_headers()
        assert copied() == [["region", "sales"], ["North", "1"],
                            ["North", "3"], ["North", "5"]]
        view.clearSelection()                       # the whole table
        view.copy_selection_with_headers()
        assert [row[1] for row in copied()] == ["sales", "1", "3", "5"]

    def test_a_selection_that_is_out_of_sight(self, view):
        select(view, 1, 1, 1, 1)
        QApplication.clipboard().setText("before")
        view.copy_selection()
        assert QApplication.clipboard().text() == "before"
        for command in (view.edit_current, lambda: QTest.keyClick(view, "9"),
                        view.delete_selection, view.paste_clipboard,
                        view.cut_selection, view.fill_down_selection,
                        view.fill_right_selection, view.paste_values,
                        view.paste_transposed, view.fill_series,
                        view.autosum, view.start_painter,
                        view.open_paste_special):
            view.said.clear()
            command()
            assert "out of sight" in view.said[0]
            assert view.state() == view.State.NoState       # no editor
        assert not view.edits
        assert view.currentIndex().row() == 1       # "9" was not looked up

    def test_a_block_goes_to_the_rows_on_show(self, view):
        QApplication.clipboard().setText("10\n30\n50\n60")
        select(view, 0, 1, 0, 1)
        view.paste_clipboard()
        assert column(view, 1) == ["10", "2", "30", "4", "50", "60"]
        assert len(view.edits) == 1
        assert "out of sight" in view.said[-1]

    def test_what_was_cut_goes_back_where_it_was(self, view):
        select(view, 0, 1, 4, 2)
        view.cut_selection()
        view.paste_clipboard()
        assert [column(view, c) for c in range(3)] == [
            list(each) for each in zip(*ROWS)]

    @pytest.mark.parametrize("inside", [True, False])
    def test_one_cell_over_a_selection(self, view, inside):
        if inside:
            select(view, 4, 2, 4, 2)
            view.copy_selection()
        else:
            QApplication.clipboard().setText("e")
        select(view, 0, 1, 4, 1)
        view.paste_clipboard()
        assert column(view, 1) == ["e", "2", "e", "4", "e"]

    def test_special_pastes(self, view):
        select(view, 0, 1, 4, 1)
        view.copy_selection()
        view.paste_special(op="add")
        assert column(view, 1) == ["2", "2", "6", "4", "10"]
        select(view, 0, 2, 0, 2)
        view.paste_values()
        assert column(view, 2) == ["1", "b", "3", "d", "5"]
        QApplication.clipboard().setText("x\ty\tz")
        view.paste_transposed()
        assert column(view, 2) == ["x", "b", "y", "d", "z"]

    def test_paste_values_of_one_cell_fills_the_selection(self, view):
        model = view.model()
        model.set_cells((4, 2), [["=B5*2"]])
        select(view, 4, 2, 4, 2)
        view.copy_selection()
        select(view, 0, 1, 2, 2)
        view.paste_values()
        assert column(view, 1) == ["10", "2", "10", "4", "5"]
        assert column(view, 2) == ["10", "b", "10", "d", "=B5*2"]

    def test_the_dialog_shows_the_rows_it_pastes_into(self, view, qtbot):
        from flograph.ui.spreadsheet.paste_dialog import PasteSpecialDialog
        QApplication.clipboard().setText("10\n30\n50\n60")
        select(view, 0, 1, 0, 1)
        dialog = PasteSpecialDialog(view)
        qtbot.addWidget(dialog)
        table = dialog.preview
        assert [table.verticalHeaderItem(r).text() for r in range(4)] == [
            "1", "3", "5", "6"]
        assert table.item(1, 0).toolTip() == "Was: 3"
        assert "the table grows to fit" in dialog.where.text()

    def test_fill_down(self, view):
        model = view.model()
        model.set_cells((0, 2), [["=B1*2"]])
        select(view, 0, 2, 4, 2)
        view.fill_down_selection()
        assert column(view, 2) == ["=B1*2", "b", "=B3*2", "d", "=B5*2"]
        select(view, 2, 1, 2, 1)            # one row: from the one above it
        view.fill_down_selection()
        assert column(view, 1) == ["1", "2", "1", "4", "5"]

    def test_the_fill_handle(self, view):
        model = view.model()
        model.set_cells((0, 2), [["=B1"]])
        args = (0, 1, 0, 2), (0, 1, 4, 2)
        ends = [line[-1] for line in model.fill_lines(
            *args, True, view.on_show)]
        model.fill_range(*args, series=True, on_show=view.on_show)
        assert column(view, 1) == ["1", "2", "2", "4", "3"]
        assert column(view, 2) == ["=B1", "b", "=B3", "d", "=B5"]
        assert ends == [((4, 1), "3"), ((4, 2), "=B5")]
        model.fill_range((4, 2, 4, 2), (0, 2, 4, 2), on_show=view.on_show)
        assert column(view, 2)[:3] == ["=B1", "b", "=B3"]       # and upwards

    def test_a_series(self, view, qtbot):
        from flograph.ui.spreadsheet.series_dialog import SeriesDialog
        select(view, 0, 1, 4, 1)
        dialog = SeriesDialog(view, view._selection_rect())
        qtbot.addWidget(dialog)
        dialog.step.setText("10")
        plan = dialog.plan()
        assert plan == [((0, 1), ["11", "21"])]
        view.write_series(plan, True)
        assert column(view, 1) == ["1", "2", "11", "4", "21"]

    def test_the_same_typed_into_all(self, view):
        select(view, 0, 1, 4, 1)
        assert view._fill_targets() == [(0, 1), (2, 1), (4, 1)]

    def test_formats_and_notes(self, view):
        model = view.model()
        for row in range(5):
            model.set_note(row, 1, "look")
        model.format_cells([(0, 0)], b=True)
        select(view, 0, 0, 0, 0)
        view.start_painter()
        select(view, 0, 2, 4, 2)
        view.painter_landed()
        view.format_selection(i=True)
        select(view, 0, 0, 0, 0)
        view.copy_selection()
        select(view, 0, 1, 4, 1)
        view.paste_special(what="formats")
        view.delete_notes()
        assert model.note_cells() == [(1, 1), (3, 1)]
        for row in range(5):
            shown = row % 2 == 0
            assert model.cell_format(row, 2) == (
                {"b": True, "i": True} if shown else {})
            assert model.cell_format(row, 1) == ({"b": True} if shown else {})

    def test_replace_in_the_selection(self, view, qtbot):
        from flograph.ui.spreadsheet.find import FindDialog
        dialog = FindDialog(view)
        qtbot.addWidget(dialog)
        select(view, 0, 0, 4, 0)
        dialog.find_edit.setText("th")
        dialog.replace_edit.setText("t")
        dialog.in_selection.setChecked(True)
        dialog.replace_all()
        assert column(view, 0) == ["Nort", "South", "Nort", "South", "Nort"]

    def test_rows_moved_by_their_headings(self, view):
        view.select_rows([0, 1, 2])
        assert view._row_move._selected() == [0, 2]

    def test_the_total_says_what_it_adds_up(self, view):
        select(view, 0, 1, 4, 1)
        view.autosum()
        assert column(view, 1)[5:] == ["=SUM(B1:B5)"]
        assert "is in the total too" in view.said.pop()
        view.model().set_cells((6, 0), [["North"]])
        select(view, 4, 1, 4, 1)                    # one cell, being typed
        view.autosum()
        assert "is in the total too" in view.said.pop()
        select(view, 0, 1, 2, 1)
        view.model().set_cells((3, 1), [[""]])      # empty, but out of sight
        view.autosum()
        assert column(view, 1)[3] == ""
        assert column(view, 1)[6] == "=SUM(B1:B3)"
        assert "is in the total too" in view.said.pop()

    def test_the_keys_walk_over_them(self, view):
        select(view, 0, 1, 0, 1)
        QTest.keyClick(view, Qt.Key_Return)
        assert view.currentIndex().row() == 2
        QTest.keyClick(view, Qt.Key_Return, Qt.ShiftModifier)
        assert view.currentIndex().row() == 0
        view.model().set_cells((4, 1), [[""]])
        view.jump(1, 0)
        assert view.currentIndex().row() == 2


class TestColumnsOutOfSight:
    @pytest.fixture
    def view(self, qtbot):
        view = grid(qtbot, [[*"1234"], [*"5678"]], "ABCD")
        assert view.model().hide_columns([1])
        view.edits.clear()
        return view

    def test_copy_cut_and_paste(self, view):
        select(view, 0, 0, 1, 2)
        view.cut_selection()
        assert copied() == [["1", "3"], ["5", "7"]]
        assert view.model().sheet.rows == [["", "2", "", "4"],
                                           ["", "6", "", "8"]]
        QApplication.clipboard().setText("x\ty\tz\tnew")
        select(view, 1, 0, 1, 0)
        view.paste_clipboard()
        assert view.model().sheet.rows[1] == ["x", "6", "y", "z", "new"]

    def test_fill_right(self, view):
        view.model().set_cells((0, 0), [["=E1"]])
        select(view, 0, 0, 0, 3)
        view.fill_right_selection()
        assert view.model().sheet.rows[0] == ["=E1", "2", "=G1", "=H1"]
        select(view, 1, 2, 1, 2)                  # one column: from its left
        view.fill_right_selection()
        assert view.model().sheet.rows[1] == ["5", "6", "5", "8"]

    def test_commands_for_columns(self, view):
        view.select_columns([0, 1, 2])
        assert view.target_columns() == [0, 2]
        assert view._col_move._selected() == [0, 2]
        view.unhide_selected_columns()            # this one is for them
        assert not view.model().column_hidden(1)

    def test_totals_and_go_to(self, view):
        select(view, 0, 0, 1, 3)
        view.autosum()
        assert "in the total" not in view.said.pop()
        assert view.model().sheet.rows[2] == ["=SUM(A1:A2)", "",
                                              "=SUM(C1:C2)", "=SUM(D1:D2)"]
        select(view, 0, 0, 0, 0)
        assert view.select_special("constants") == 6


def test_frozen_rows_and_columns_are_on_show(qtbot):
    """The grid itself hides them, as a pane shows them."""
    view = grid(qtbot, ROWS)
    view.model().set_freeze(2, 2)
    assert view.isRowHidden(0) and view.isColumnHidden(1)
    select(view, 0, 0, 2, 1)
    view.copy_selection()
    assert copied() == [row[:2] for row in ROWS[:3]]
    assert [c[0] for c in view.chart_columns()] == ["region", "sales"]
    select(view, 0, 0, 0, 0)
    assert len(view.pivot_columns()) == 3
    select(view, 0, 1, 2, 1)
    assert "Sum: 6" in view.selection_summary_text(["sum"])
    view.delete_selection()
    assert column(view, 1) == ["", "", "", "4", "5"]


@pytest.mark.parametrize("frozen, at", [(1, 0), (2, 0), (2, 1), (2, 2)])
def test_a_row_put_in_with_rows_frozen(qtbot, frozen, at):
    """The frozen row it moved down was to be seen nowhere, and Delete emptied
    it with the rest. Put in again with Ctrl+Y, the last row came on top."""
    view = grid(qtbot, ROWS)
    model = view.model()
    model.set_freeze(frozen, 0)
    before = model.sheet_dict()
    model.insert_rows_at(at)
    for sheet in (model.sheet_dict(), before, model.sheet_dict()):
        model.set_sheet(sheet)
        QApplication.processEvents()
        shown = [[row for row in range(model.rowCount())
                  if not part.isRowHidden(row)]
                 for part in (view.frozen_panes.panes()["rows"], view)]
        rows = list(range(len(sheet["rows"])))
        assert shown == [rows[:frozen], rows[frozen:]]


@pytest.mark.parametrize("frozen", [0, 1])
def test_looking_is_no_edit(qtbot, frozen):
    """A row or column that was shown again passed for one dragged to a
    size. That was stored: an undo step that did nothing, the step and all
    after it out of date, and nothing left to redo."""
    view = grid(qtbot, ROWS)
    model = view.model()
    model.group_rows(2, 3)
    model.set_freeze(frozen, frozen)
    settled(view).clear()
    for show in (lambda: view.set_column_filter(0, {"North"}),
                 view.clear_filters,
                 lambda: view.fold_all(True), lambda: view.fold_all(False)):
        show()
        assert not settled(view)
    # to hide some is kept in the table, and that is all of it
    for change in (lambda: model.hide_rows([2, 3]), model.unhide_rows,
                   lambda: model.hide_columns([1, 2]), model.unhide_columns):
        change()
        assert len(settled(view)) == 1
        view.edits.clear()
    view.verticalHeader().resizeSection(2, 50)              # and a drag is
    view.horizontalHeader().resizeSection(2, 90)
    assert settled(view)[-1]["row_heights"] == [[2, 50]]
    assert view.edits[-1]["columns"][2]["width"] == 90


@pytest.mark.parametrize("numbers, on_show, more", [
    (["10", "20", "30", "40", "50"], {"North"},
     " 3 rows were added at the end, and the filter hides them."),
    (["10", "20", "30"], {"North"},
     " 1 row was added at the end, and the filter hides it."),
    (["10", "20", "30"], {"North", ""}, "")])
def test_rows_that_a_paste_adds_out_of_sight(qtbot, numbers, on_show, more):
    """Two of five numbers were to be seen, and the note said that all went
    into cells on show."""
    view = grid(qtbot, ROWS)
    view.set_column_filter(0, on_show)
    QApplication.clipboard().setText("\n".join(numbers))
    select(view, 2, 1, 2, 1)
    view.paste_clipboard()
    assert column(view, 1) == ["1", "2", "10", "4", *numbers[1:]]
    assert view.said == [
        "Pasted into the cells on show. Those out of sight in between are as "
        "they were." + more]


def test_a_formula_goes_on_by_how_far_it_was_moved(qtbot):
    """Rows 1, 3 and 5 into rows 1 to 3: the last one goes two rows up."""
    view = grid(qtbot, [[region, f"=C{i}", ""]
                        for i, (region, _s, _n) in enumerate(ROWS, 1)])
    _filter(view)
    select(view, 0, 1, 4, 1)
    view.copy_selection()
    view.clear_filters()
    select(view, 0, 2, 0, 2)
    view.paste_clipboard()
    assert column(view, 2) == ["=D1", "=D2", "=D3", "", ""]
    view.paste_transposed()
    assert view.model().sheet.rows[0][2:] == ["=D1", "=E1", "=F1"]


class TestTextForExcel:
    def test_marked_as_in_a_result_table(self, qtbot, said):
        view = grid(
            qtbot,
            [["007", "2026-01-02", "n/a", "1", "=1+1", "7"],
             ["12", "2026-01-03", "5", "2", "=A1", "12345678901234567"]],
            [{"name": "code", "type": "text"}, {"name": "day", "type": "date"},
             "words", {"name": "n", "type": "integer"}, "sums", "order"])
        view.selectAll()
        view.copy_selection()
        html = QApplication.clipboard().mimeData().html()
        assert text_columns(html, copied()) == [0, 4, 5]
        assert said == ['Copied. The numbers in "code" went as text, because '
                        'of codes or other text among them.']
        view.copy_selection_with_headers()
        rows = html_rows(QApplication.clipboard().mimeData().html())
        assert rows[0] == [True] * 6
        assert rows[1] == [True, False, False, False, False, True]
        assert rows[2] == [True, False, False, False, True, True]

    def test_the_rule_is_the_result_tables_own(self):
        marks, numbered = mark_codes(
            [["1", "1"], ["1-2", "n/a"], ["", "2"]],
            [[True, True], [True, True], [False, True]])
        assert marks == [[True, False], [True, False], [False, False]]
        assert numbered == [0]
        long = [["1234567890123456"], ["7"], ["1.5"], [""]]
        assert mark_codes(long, [[False]] * 4) == (
            [[True], [True], [False], [False]], [])


def html_rows(html):
    import re
    return [["mso-number-format" in cell
             for cell in re.findall(r"<td[^>]*>", row)]
            for row in html.split("<tr>")[1:]]


EXCEL = """<html><head><style>
<!--table {mso-displayed-decimal-separator:"\\.";}
.xl65
\t{mso-style-parent:style0;
\tmso-number-format:"\\@";}
.xl66
\t{mso-style-parent:style0;
\tmso-number-format:"0\\.00";}
--></style></head><body><table><!--StartFragment-->
 <tr height=20>
  <td height=20 class=xl65 width=64 style='height:15.0pt'>007</td>
  <td class=xl66>1.50</td>
 </tr>
 <tr><td class="xl65">12</td><td class=xl66>2.00</td></tr>
<!--EndFragment--></table></body></html>"""


class TestTextIntoTheGrid:
    @pytest.fixture
    def view(self, qtbot):
        return grid(qtbot, [["", "", "x"], ["", "", ""]], "ABC")

    def types(self, view):
        return [c.type for c in view.model().sheet.columns]

    def values(self, view, col):
        model = view.model()
        return [model.computed_value(r, col) for r in range(model.rowCount())]

    def test_an_empty_column_takes_it_as_text(self, view, said):
        put_table([["code", "n"], ["007", "1"], ["12", "2"]], marked=[0])
        select(view, 0, 0, 0, 0)
        view.paste_clipboard()
        assert self.types(view) == ["text", "auto", "auto"]
        assert self.values(view, 0) == ["code", "007", "12"]
        assert self.values(view, 1) == ["n", 1, 2]
        assert len(view.edits) == 1
        assert "“A”" in said[-1] and "Text" in said[-1]

    def test_new_columns_and_one_cell(self, view, said):
        put_table([["007"]], marked=[0])
        select(view, 1, 0, 1, 1)
        view.paste_clipboard()
        assert self.types(view) == ["text", "text", "auto"]
        assert self.values(view, 1) == [None, "007"]
        put_table([["y", "1-2", "=1+1"]], marked=[1, 2])
        select(view, 1, 2, 1, 2)
        view.paste_values()
        assert self.types(view) == ["text", "text", "auto", "text", "text"]
        assert self.values(view, 4) == [None, 2]
        assert "“A”, “B”" in said[0] and "formula" not in said[0]
        assert "worked out here as a formula" in said[1]

    def test_a_column_in_use_stays_what_it_is(self, view, said):
        put_table([["007"], ["012"]], marked=[0])
        select(view, 0, 2, 0, 2)
        view.paste_clipboard()
        view.model().set_column_type(1, "number")
        select(view, 0, 1, 0, 1)
        view.paste_clipboard()
        assert self.types(view) == ["auto", "number", "auto"]
        assert not said

    def test_plain_cells_are_read_as_ever(self, view, said):
        for marked in ((), (0,)):
            # a heading is marked over numbers as well
            put_table([["size"], ["007"], ["12"]])
            mime = QMimeData()
            mime.setText("size\n007\n12")
            mime.setHtml(block_to_html([["size"], ["007"], ["12"]], [
                [bool(marked)], [False], [False]]))
            QApplication.clipboard().setMimeData(mime)
            select(view, 0, 0, 0, 0)
            view.paste_clipboard()
            assert self.types(view) == ["auto"] * 3
            assert self.values(view, 0) == ["size", 7, 12]
            view.model().set_cells((0, 0), [[""], [""], [""]])
        assert not said

    def test_out_of_excel(self, view):
        mime = QMimeData()
        mime.setText("007\t1.50\n12\t2.00\n")
        mime.setHtml(EXCEL)
        QApplication.clipboard().setMimeData(mime)
        select(view, 0, 0, 0, 0)
        view.paste_clipboard()
        assert self.types(view) == ["text", "auto", "auto"]
        assert self.values(view, 0) == ["007", "12"]

    def test_out_of_another_table(self, view, qtbot, said):
        other = grid(qtbot, [["12", "1-2"], ["34", "5"]],
                     [{"name": "code", "type": "text"}, "mixed"])
        other.selectAll()
        other.copy_selection()
        select(view, 0, 0, 0, 0)
        view.paste_clipboard()
        assert self.types(view) == ["text", "auto", "auto"]
        assert self.values(view, 0) == ["12", "34"]
        assert self.values(view, 1) == ["1-2", 5]

    def test_blank_cells_say_nothing(self, view, qtbot, said):
        other = grid(qtbot, [[""], [""]], [{"name": "code", "type": "text"}])
        other.selectAll()
        other.copy_selection()
        select(view, 0, 2, 0, 2)
        view.paste_special(skip_blanks=True)
        select(view, 0, 0, 0, 0)
        view.paste_clipboard()
        assert self.types(view) == ["auto"] * 3 and not said

    def test_a_table_of_another_shape_is_left_alone(self):
        html = block_to_html([["007", "x"]], [[True, False]])
        assert text_columns(html, [["007", "x"]]) == [0]
        assert text_columns(html, [["007"]]) == []
        assert text_columns("", [["007"]]) == []
