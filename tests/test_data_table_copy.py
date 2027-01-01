"""Copying out of the read-only data tables.

The node cards, dashboard tiles and inspector all showed data in plain
QTableViews, which Qt gives no copy handling at all — Ctrl+C did nothing and
the column names could not be got out. These cover the shared view that
fixes that, and in particular the two things easy to get wrong: that the
clipboard carries the real values rather than the rounded display, and that
"the whole table" means the whole frame and not just the rows paged in.
"""
import re
import threading
import weakref

import pandas as pd
import pytest
import shiboken6
from PySide6.QtCore import QItemSelectionModel, QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from flograph.core.table_format import style_payload
from flograph.ui import table_copy
from flograph.ui.data_table import (MAX_COL_WIDTH, MIN_COL_WIDTH,
                                    DataTableView)
from flograph.ui.inspector import pandas_model
from flograph.ui.inspector.pandas_model import (
    PAGE_SIZE, PandasModel, styled_model)
from flograph.ui.report.layout_job import wait_idle
from flograph.ui.spreadsheet.clipboard import parse_paste_text
from flograph.ui.table_copy import (build, cell_text, put_on_clipboard,
                                    selected_cells, whole_table)

FRAME = {"region": ["North", "South", "East"],
         "sales": [1234.5678901234, 99.5, float("nan")],
         "n": [10, 20, 30]}


@pytest.fixture
def view(qtbot):
    table = DataTableView()
    qtbot.addWidget(table)
    table.setModel(PandasModel(pd.DataFrame(FRAME), parent=table))
    return table


def select(view, cells):
    model = view.selectionModel()
    model.clearSelection()
    for row, col in cells:
        model.select(view.model().index(row, col), QItemSelectionModel.Select)


def selection_block(view, with_headings=False):
    cells = selected_cells(view, with_headings)
    return [] if cells is None else parse_paste_text(build(cells)[0])


def whole_block(view):
    cells = whole_table(view)
    return [] if cells is None else parse_paste_text(build(cells)[0])


class TestCellText:
    def test_takes_the_real_value_not_the_rounded_display(self, view):
        """The display rounds to six significant figures so a column reads
        cleanly; pasting that into a spreadsheet would lose precision from
        every float in the table."""
        index = view.model().index(0, 1)
        assert index.data(Qt.DisplayRole) == "1234.57"
        assert cell_text(index) == "1234.5678901234"

    def test_missing_goes_out_empty_not_as_nan(self, view):
        index = view.model().index(2, 1)
        assert index.data(Qt.DisplayRole) == "NaN"
        assert cell_text(index) == ""

    def test_a_numpy_float_is_not_copied_as_its_repr(self, view):
        """numpy scalars are float subclasses whose own repr is
        "np.float64(99.5)" — not a number any spreadsheet will take."""
        assert cell_text(view.model().index(1, 1)) == "99.5"

    def test_falls_back_to_the_display_role(self, qtbot):
        from PySide6.QtGui import QStandardItem, QStandardItemModel
        table = DataTableView()
        qtbot.addWidget(table)
        model = QStandardItemModel(1, 1)
        model.setItem(0, 0, QStandardItem("plain"))
        table.setModel(model)
        assert cell_text(model.index(0, 0)) == "plain"

    def test_a_gappy_selection_of_a_model_without_a_frame(self, qtbot):
        from PySide6.QtGui import QStandardItem, QStandardItemModel
        table = DataTableView()
        qtbot.addWidget(table)
        model = QStandardItemModel(3, 2)
        for row in range(3):
            for col in range(2):
                model.setItem(row, col, QStandardItem(f"{row}{col}"))
        table.setModel(model)
        select(table, [(0, 0), (2, 1)])
        assert selection_block(table) == [["00", ""], ["", "21"]]


class TestSelectionBlock:
    def test_copies_the_selected_rectangle(self, view):
        select(view, [(1, 0), (1, 1)])
        assert selection_block(view) == [["South", "99.5"]]

    def test_headers_are_the_columns_selected(self, view):
        select(view, [(1, 1), (1, 2)])
        assert selection_block(view, True) == [["sales", "n"], ["99.5", "20"]]

    def test_a_gappy_selection_compacts_to_what_was_picked(self, view):
        """Rows 0 and 2 come out adjacent rather than dragging row 1 along
        with them — which is what a spreadsheet does. Cells inside the
        resulting grid that were not selected come out blank."""
        select(view, [(0, 0), (2, 2)])
        assert selection_block(view) == [["North", ""], ["", "30"]]

    def test_a_gappy_selection_keeps_the_columns_it_picked(self, view):
        select(view, [(0, 0), (2, 2)])
        assert selection_block(view, True)[0] == ["region", "n"]

    def test_nothing_selected_is_an_empty_block(self, view):
        view.selectionModel().clearSelection()
        assert selection_block(view, True) == []


class TestWholeBlock:
    def test_leads_with_the_column_names(self, view):
        assert whole_block(view)[0] == ["region", "sales", "n"]

    def test_carries_every_row(self, view):
        assert len(whole_block(view)) == 4

    def test_reaches_past_the_rows_paged_in(self, qtbot):
        """The model loads 500 rows at a time. Copying "the whole table" off
        the view alone would hand back the first page and say nothing."""
        table = DataTableView()
        qtbot.addWidget(table)
        table.setModel(PandasModel(pd.DataFrame({"a": range(1200)}),
                                   parent=table))
        assert table.model().rowCount() == PAGE_SIZE
        assert len(whole_block(table)) == 1201

    def test_a_model_without_a_frame_still_copies(self, qtbot):
        from PySide6.QtGui import QStandardItem, QStandardItemModel
        table = DataTableView()
        qtbot.addWidget(table)
        model = QStandardItemModel(2, 1)
        model.setHorizontalHeaderLabels(["thing"])
        for row in range(2):
            model.setItem(row, 0, QStandardItem(f"v{row}"))
        table.setModel(model)
        assert whole_block(table) == [["thing"], ["v0"], ["v1"]]

    def test_no_model_is_no_block(self, qtbot):
        table = DataTableView()
        qtbot.addWidget(table)
        assert whole_block(table) == []


class TestClipboard:
    def test_puts_both_flavours_on_at_once(self, view):
        assert put_on_clipboard("a\tb\n1\t2",
                                "<table><tr><td>1</td></tr></table>")
        data = QGuiApplication.clipboard().mimeData()
        assert data.text() == "a\tb\n1\t2"
        assert "<table>" in data.html() and "<td>1</td>" in data.html()

    def test_no_table_leaves_the_clipboard_alone(self, qtbot):
        QGuiApplication.clipboard().setText("before")
        table = DataTableView()
        qtbot.addWidget(table)
        assert table.copy_selection() is False
        assert QGuiApplication.clipboard().text() == "before"


def table_of(qtbot, data, rules="", **options):
    from flograph.core.table_format import parse_rules
    table = DataTableView()
    qtbot.addWidget(table)
    frame = data if isinstance(data, pd.DataFrame) else pd.DataFrame(data)
    table.setModel(PandasModel(frame, parent=table, rules=parse_rules(rules),
                               **options))
    return table


def marked(cells):
    """The cells Excel is told to leave as the text they are."""
    return re.findall(r"number-format:'\\@'\">([^<]*)<", build(cells)[1])


class TestRowsNotLoadedYet:
    """A table loads its rows 500 at a time, and Ctrl+A used to copy those
    and not say so."""

    def test_select_all_takes_every_row(self, qtbot):
        table = table_of(qtbot, {"a": range(1200), "b": range(1200)})
        table.selectAll()
        block = selection_block(table)
        assert len(block) == 1201 and block[0] == ["a", "b"]
        assert block[-1] == ["1199", "1199"]

    def test_and_goes_on_doing_so_once_more_are_loaded(self, qtbot):
        """The rows that come in as the table is scrolled are not selected
        by themselves, which left half of it out again."""
        table = table_of(qtbot, {"a": range(1200), "b": range(1200),
                                 "c": range(1200)})
        table.selectColumn(0)
        table.selectionModel().select(
            table.model().index(0, 2), QItemSelectionModel.Select
            | QItemSelectionModel.Columns)
        table.model().fetchMore()
        assert table.model().rowCount() == 2 * PAGE_SIZE
        # one range a column, or a long table would get slower with each page
        assert len(table.selectionModel().selection()) == 2
        block = selection_block(table)
        assert len(block) == 1201 and block[0] == ["a", "c"]

    def test_rows_selected_by_hand_stay_those_rows(self, qtbot):
        table = table_of(qtbot, {"a": range(1200), "b": range(1200)})
        select(table, [(row, col) for row in range(3, 6) for col in (0, 1)])
        table.model().fetchMore()
        assert selection_block(table) == [[str(n)] * 2 for n in (3, 4, 5)]

    def test_a_cell_beside_a_whole_column(self, qtbot):
        table = table_of(qtbot, {"a": range(1200), "b": range(1200)})
        table.selectColumn(0)
        table.selectionModel().select(table.model().index(2, 1),
                                      QItemSelectionModel.Select)
        block = selection_block(table)
        assert len(block) == 1201
        assert block[:5] == [["a", "b"], ["0", ""], ["1", ""], ["2", "2"],
                             ["3", ""]]

    def test_what_a_click_to_filter_matched(self, qtbot, monkeypatch):
        """It is selected in the rows that are loaded, and those further down
        may not match: neither they nor silence would be right."""
        said = []
        monkeypatch.setattr(table_copy, "say", lambda _view, text:
                            said.append(text))
        table = table_of(qtbot, {"a": ["x"] * PAGE_SIZE + ["y"] * 700,
                                 "b": range(1200)})
        table.set_pick_mode("select many")
        table.set_picks('{"cells": {"a": ["x"]}}')
        assert table_copy.selected_spans(table) == {0: ((0, PAGE_SIZE - 1),)}
        assert table.copy_selection()
        assert parse_paste_text(QGuiApplication.clipboard().text()) \
            == [["a"]] + [["x"]] * PAGE_SIZE
        assert said == ["Copied 500 rows and 1 column, with their headings. "
                        "The table has more rows to load, further down."]
        table.model().fetchMore()
        assert table_copy.selected_spans(table) == {0: ((0, PAGE_SIZE - 1),)}
        table.selectAll()
        assert len(selection_block(table)) == 1201


class TestWhatACellHolds:
    @pytest.mark.parametrize("dtype, texts", [
        ("float32", ["0.1", "", "2.5"]), ("float64", ["0.1", "", "2.5"]),
        ("Float64", ["0.1", "", "2.5"]), ("object", ["0.1", "", "2.5"])])
    def test_a_number_as_it_would_be_typed(self, qtbot, dtype, texts):
        table = table_of(qtbot, pd.DataFrame(
            {"a": pd.Series([0.1, None, 2.5], dtype=dtype)}))
        assert [row for [row] in whole_block(table)] == ["a", *texts]

    def test_whole_numbers_yes_and_no_and_dates(self, qtbot):
        table = table_of(qtbot, pd.DataFrame({
            "n": pd.array([1, None, -3], dtype="Int64"),
            "ok": pd.array([True, None, False], dtype="boolean"),
            "flag": [True, False, True],
            "day": [pd.Timestamp("2026-01-05"), None,
                    pd.Timestamp("2026-02-01 10:30")],
        }))
        assert whole_block(table)[1:] == [
            ["1", "True", "True", "2026-01-05 00:00:00"],
            ["", "", "False", ""],
            ["-3", "False", "True", "2026-02-01 10:30:00"]]

    def test_every_cell_says_what_the_model_does(self, qtbot):
        """The copy reads the frame and not the model, for speed. They have
        to agree."""
        import datetime
        import decimal
        import numpy as np
        odd = [1, 2.5, "text", None, float("nan"), pd.NaT, pd.NA, True,
               decimal.Decimal("1.10"), datetime.date(2026, 1, 5),
               np.float64(0.1), np.float32(0.1), np.int64(7), [1, 2],
               np.array([1, 2]), {"a": 1}]
        table = table_of(qtbot, pd.DataFrame(
            {"o": pd.Series(odd, dtype=object)}))
        model = table.model()
        assert [row for [row] in whole_block(table)][1:] == [
            cell_text(model.index(row, 0)) for row in range(len(odd))]

    def test_arrow_columns(self, qtbot):
        pytest.importorskip("pyarrow")
        table = table_of(qtbot, pd.DataFrame({
            "code": pd.array(["007", None, "1-2"], dtype="string[pyarrow]"),
            "n": pd.array([1, None, 3], dtype="int64[pyarrow]"),
            "x": pd.array([0.1, None, 2.5], dtype="double[pyarrow]")}))
        assert whole_block(table)[1:] == [
            ["007", "1", "0.1"], ["", "", ""], ["1-2", "3", "2.5"]]
        assert marked(whole_table(table))[3:] == ["007", "1-2"]

    def test_two_columns_of_one_name_and_names_with_commas(self, qtbot):
        table = table_of(qtbot, pd.DataFrame(
            [[1, 2, 3]] * 2, columns=["a, b", "a, b", 2026]))
        assert whole_block(table)[:2] == [["a, b", "a, b", "2026"],
                                          ["1", "2", "3"]]

    def test_a_table_of_one_row(self, qtbot):
        """A cell of it is a cell, though it is all there is of its column."""
        table = table_of(qtbot, {"a": [1], "b": [2]})
        select(table, [(0, 1)])
        assert selection_block(table) == [["2"]]
        table.selectAll()
        assert selection_block(table) == [["a", "b"], ["1", "2"]]

    def test_a_table_of_no_rows(self, qtbot):
        table = table_of(qtbot, {"a": [], "b": []})
        table.selectAll()
        assert table.copy_selection()
        assert QGuiApplication.clipboard().text() == "a\tb"


class TestRowLabels:
    """They go with the whole table, where the table shows any that are more
    than row numbers."""

    LABELLED = pd.DataFrame({"n": [1, 2]},
                            index=pd.Index(["x", "y"], name="key"))

    def test_with_the_whole_table_and_not_with_a_column(self, qtbot):
        table = table_of(qtbot, self.LABELLED)
        rows = [["key", "n"], ["x", "1"], ["y", "2"]]
        assert whole_block(table) == rows
        table.selectAll()
        assert selection_block(table) == rows
        select(table, [(1, 0)])
        assert selection_block(table) == [["2"]]

    def test_not_where_the_table_hides_them(self, qtbot):
        table = table_of(qtbot, self.LABELLED)
        table.verticalHeader().hide()
        assert whole_block(table) == [["n"], ["1"], ["2"]]

    def test_row_numbers_are_left_out(self, qtbot):
        table = table_of(qtbot, pd.DataFrame({"n": [1, 2]}, index=[5, 9]))
        assert whole_block(table) == [["n"], ["1"], ["2"]]

    @pytest.mark.parametrize("labels, taken", [
        ([2021, 2022], True), ([1, 0], False), ([0, 0], True)])
    def test_whole_numbers_the_table_was_told_to_show(
            self, qtbot, labels, taken):
        """Years, say: Show Table keeps its row index to itself unless Show
        row index is on. In a preview they are what a filter left."""
        table = table_of(qtbot, {})
        frame = pd.DataFrame({"n": [1.5, 2.5]}, index=labels)
        table.setModel(styled_model(frame, style_payload({"row_index": True}),
                                    parent=table))
        block = [["n"], ["1.5"], ["2.5"]]
        assert whole_block(table) == ([
            [str(label), *row] for label, row in zip(["", *labels], block)]
            if taken else block)

    def test_several_of_them(self, qtbot):
        table = table_of(qtbot, pd.DataFrame(
            {"n": [1, 2]}, index=pd.MultiIndex.from_tuples(
                [("x", 1), ("y", 2)], names=["key", None])))
        assert whole_block(table) == [["key", "", "n"], ["x", "1", "1"],
                                      ["y", "2", "2"]]


class TestGroups:
    DATA = {"region": ["N", "S", "N"], "city": ["a", "b", "c"],
            "v": [1, 2, 3.5]}
    RULES = "group region\ntotal sum"

    def test_a_copy_has_the_rows_on_show_without_their_arrows(self, qtbot):
        table = table_of(qtbot, self.DATA, self.RULES)
        table.selectAll()
        assert selection_block(table) == [
            ["region", "city", "v"],
            ["N", "", "4.5"], ["", "a", "1.0"], ["", "c", "3.5"],
            ["S", "", "2.0"], ["", "b", "2.0"], ["Total", "", "6.5"]]

    def test_the_whole_table_is_its_own_rows(self, qtbot, monkeypatch):
        """In the table's order, with the group on each row, and the rows of
        a folded group among them."""
        table = table_of(qtbot, self.DATA, self.RULES)
        table.model().toggle_group(0)
        said = []
        monkeypatch.setattr(table_copy, "say", lambda _view, text:
                            said.append(text))
        assert table.copy_all()
        assert parse_paste_text(QGuiApplication.clipboard().text()) == [
            ["region", "city", "v"],
            ["N", "a", "1.0"], ["N", "c", "3.5"], ["S", "b", "2.0"]]
        assert said == [
            "Copied 3 rows and 3 columns, with their headings. Subtotals and "
            "totals are left out: to have them, select all rows and copy."]

    def test_a_group_column_on_show_is_there_once(self, qtbot):
        table = table_of(qtbot, self.DATA, self.RULES,
                         shown=["city", "region"])
        assert whole_block(table) == [
            ["city", "region"], ["a", "N"], ["c", "N"], ["b", "S"]]

    @pytest.mark.parametrize("fold", ["", " sum", " keep v"])
    def test_columns_under_a_folded_heading_are_the_tables_too(
            self, qtbot, fold):
        """Folded, a heading shows a summary or nothing where its columns
        are, and Copy Whole Table copied that."""
        data = {"city": ["a", "b"], "u": [1, 2], "x": ["p", "q"],
                "v": [3, 4], "w": [5, 6]}
        table = table_of(
            qtbot, data, f'u, v heading "Money › In" folded{fold}\n'
                         f'heading "Money" folded{fold}', hidden=["w"])
        opened = [["city", "u", "v", "x"], ["a", "1", "3", "p"],
                  ["b", "2", "4", "q"]]
        assert table.model().columnCount() == 3
        assert whole_block(table) == opened
        table.model().toggle_heading(("Money",))
        assert whole_block(table) == opened

    def test_opening_a_group_keeps_a_column_whole(self, qtbot):
        table = table_of(qtbot, self.DATA, self.RULES)
        table.model().toggle_group(0)
        table.selectColumn(2)
        table.model().toggle_group(0)
        assert selection_block(table) == [
            ["v"], ["4.5"], ["1.0"], ["3.5"], ["2.0"], ["2.0"], ["6.5"]]

    def test_a_total_without_groups(self, qtbot):
        table = table_of(qtbot, self.DATA, "total sum")
        table.selectAll()
        assert selection_block(table)[-1] == ["Total", "", "6.5"]
        assert whole_block(table)[-1] == ["N", "c", "3.5"]


class TestAClickOnAHeading:
    """It selects the column and sorts by it. The sort used to take the
    selection away, and Ctrl+C a second later copied the whole table."""

    @pytest.mark.parametrize("rows", ["at once", "on a thread"])
    def test_its_column_stays_selected(self, qtbot, monkeypatch, rows):
        if rows == "on a thread":
            monkeypatch.setattr(pandas_model, "SORT_AT_ONCE_ROWS", 2)
        table = table_of(qtbot, {"a": [3, 1, 2], "b": ["x", "y", "z"]})
        table.resize(400, 200)
        table.show()
        header = table.horizontalHeader()
        with qtbot.waitSignal(table.model().modelReset, timeout=20_000):
            QTest.mouseClick(
                header.viewport(), Qt.LeftButton, Qt.NoModifier,
                QPoint(header.sectionViewportPosition(0) + 5,
                       header.height() // 2))
            assert table_copy.selected_spans(table) == {0: ((0, 2),)}
        assert selection_block(table) == [["a"], ["1"], ["2"], ["3"]]

    def test_cells_are_not_as_the_order_has_changed(self, qtbot):
        table = table_of(qtbot, {"a": [3, 1, 2], "b": ["x", "y", "z"]})
        table.selectColumn(0)
        table.selectionModel().select(table.model().index(1, 1),
                                      QItemSelectionModel.Select)
        table.model().sort(0)
        assert table_copy.selected_spans(table) == {}

    def test_nor_what_has_become_another_column(self, qtbot):
        table = table_of(qtbot, {"a": [1, 2], "b": [3, 4], "c": [5, 6]},
                         'a, b heading "H"')
        table.selectColumn(1)
        table.selectColumn(2)
        table.model().set_all_headings(True)
        assert table_copy.selected_spans(table) == {}


class TestForExcel:
    """Excel makes 7 of 007 and a date of 1-2, and starts a new row at a line
    break, unless it is told not to."""

    def test_codes_are_marked_a_column_at_a_time(self, qtbot):
        table = table_of(qtbot, {
            "code": ["007", "12", ""], "size": ["1-2", "3", "4"],
            "amount": ["1,200", "12.50", "-3"], "n": [1234.5, 2, 3],
            "id": [12345678901234567, 1, 2]})
        cells = whole_table(table)
        assert marked(cells) == [
            "code", "size", "amount", "n", "id",
            "007", "1-2", "12345678901234567", "12", "3", "1", "4", "2"]
        assert cells.numbers_as_text == ["code", "size"]

    @pytest.mark.parametrize("text", [
        "007", "1-2", "1e5", "=1+1", "=A", "+3", "@x", "-x", "2026-01-05",
        "12 kg", "\u00a31,200", "1.234,56", "12345678901234567"])
    def test_what_excel_would_make_something_else_of(self, qtbot, text):
        table = table_of(qtbot, {"a": [text, "5"]})
        select(table, [(0, 0), (1, 0)])
        assert marked(selected_cells(table)) == ["a", text, "5"]

    @pytest.mark.parametrize("text", [
        "n/a", "-", "closed", "\u2013", "12%", "12.5 %", "-3", ""])
    def test_what_it_leaves_and_so_the_numbers_stay_numbers(
            self, qtbot, text):
        """One n/a in a column of amounts made text of them all."""
        table = table_of(qtbot, {"a": [text, "5"]})
        select(table, [(0, 0), (1, 0)])
        cells = selected_cells(table)
        assert marked(cells) == ["a"] and cells.numbers_as_text == []

    def test_numbers_that_went_as_text_are_named(self, qtbot, monkeypatch):
        said = []
        monkeypatch.setattr(table_copy, "say", lambda _view, text:
                            said.append(text))
        table = table_of(qtbot, {"size": ["1-2", "3"], "n": [1, 2],
                                 "code": ["007", "012"]})
        select(table, [(0, 0), (1, 0)])
        assert table.copy_selection()
        note = (' The numbers in "size" went as text, because of codes or '
                "other text among them.")
        assert said == [
            "Copied 2 rows and 1 column, with their headings." + note]
        select(table, [(0, 1), (1, 2)])         # a few cells: no words
        assert table.copy_selection() and len(said) == 1

    @pytest.mark.parametrize("names, listed", [
        (["a", "b"], '"a" and "b"'),
        (["a", ""], '"a" and a column without a name'),
        (list("abcd"), '"a", "b", "c" and "d"'),
        (list("abcde"), '"a", "b", "c" and 2 other columns')])
    def test_and_a_long_list_of_them_is_cut_short(self, names, listed):
        assert table_copy.as_text_note(names).startswith(
            f" The numbers in {listed} went as text")

    def test_text_as_numbers_stays_free_to_add_up(self, qtbot):
        table = table_of(qtbot, {"amount": ["1200", "0.5", "", None]})
        select(table, [(0, 0), (1, 0), (2, 0)])
        assert marked(selected_cells(table)) == []

    def test_a_number_among_words_is_still_a_number(self, qtbot):
        table = table_of(qtbot, pd.DataFrame(
            {"mixed": pd.Series(["1-2", 12.5, 3, "007"], dtype=object)}))
        select(table, [(row, 0) for row in range(3)])
        cells = selected_cells(table)
        assert marked(cells) == ["1-2"] and cells.numbers_as_text == []

    def test_a_line_break_stays_in_its_cell(self, qtbot):
        table = table_of(qtbot, {"note": ["two\nlines", "a\r\nb"]})
        rich = build(whole_table(table))[1]
        assert rich.count("<tr>") == 3
        assert 'two<br style="mso-data-placement:same-cell;">lines' in rich
        assert 'a<br style="mso-data-placement:same-cell;">b' in rich
        assert whole_block(table)[1] == ["two\nlines"]

    def test_markup_is_text(self, qtbot):
        table = table_of(qtbot, {"a": ["<b>&\"", "x"]})
        assert "&lt;b&gt;&amp;&quot;" in build(whole_table(table))[1]


def no_copy_is_being_made(qtbot):
    """One that was stopped has nothing to show for it, and counts as over
    only once the window has been told so: the window has to go on."""
    qtbot.waitUntil(lambda: wait_idle(0.01), timeout=20_000)


class TestABigCopy:
    """It is made on a thread, in pieces, with a note over the table."""

    @pytest.fixture
    def big(self, qtbot, monkeypatch):
        monkeypatch.setattr(table_copy, "AT_ONCE", 100)
        monkeypatch.setattr(table_copy, "SLICE", 300)
        self.said = []
        monkeypatch.setattr(table_copy, "say", lambda _view, text:
                            self.said.append(text))
        table = table_of(qtbot, {"a": range(1000), "b": ["x"] * 1000})
        table.resize(300, 200)
        table.show()
        QGuiApplication.clipboard().setText("before")
        return table

    @pytest.fixture
    def held(self, qtbot, monkeypatch):
        """Nothing is made before `held.set()`."""
        gate, make = threading.Event(), table_copy.build

        def build_later(cells, *args):
            gate.wait(10)
            return make(cells, *args)
        monkeypatch.setattr(table_copy, "build", build_later)
        yield gate
        gate.set()
        no_copy_is_being_made(qtbot)

    def test_pieces_are_the_same_text(self, big):
        cells = whole_table(big)
        pieces = build(cells)
        table_copy.SLICE = 10 ** 6
        assert build(cells) == pieces
        assert pieces[0].splitlines()[-1] == "999\tx"

    def test_it_arrives_and_says_so(self, qtbot, big, held):
        assert big.copy_all()
        assert QGuiApplication.clipboard().text() == "before"
        qtbot.waitUntil(big._sort_note.isVisible)
        assert big._sort_note.text() == "Copying 2,000 cells\u2026"
        assert big.rect().contains(big._sort_note.geometry())
        held.set()
        qtbot.waitUntil(lambda: bool(self.said))
        assert self.said == [
            "Copied 1,000 rows and 2 columns, with their headings."]
        assert big._sort_note.isHidden()
        assert len(QGuiApplication.clipboard().text().splitlines()) == 1001

    @pytest.mark.parametrize("since", ["another program", "a small copy"])
    def test_what_is_copied_later_stays(self, qtbot, big, held, since):
        big.copy_all()
        if since == "a small copy":
            select(big, [(0, 0), (0, 1)])
            big.copy_selection()
        else:
            QGuiApplication.clipboard().setText("later")
        later = QGuiApplication.clipboard().text()
        held.set()
        qtbot.waitUntil(lambda: bool(self.said))
        assert self.said == [
            "The copy of 1,000 rows and 2 columns was dropped: something "
            "else was copied before it was ready."]
        assert QGuiApplication.clipboard().text() == later != "before"
        assert big._sort_note.isHidden()

    def test_the_first_of_two_takes_nothing_with_it(
            self, qtbot, big, monkeypatch):
        """Each hears the clipboard by itself. PySide doesn't watch either:
        a copy may be let go on its own thread (flograph issue #225)."""
        make, gates = table_copy.build, [threading.Event(), threading.Event()]
        waiting = list(gates)

        def build_later(cells, *args):
            waiting.pop(0).wait(10)
            return make(cells, *args)
        monkeypatch.setattr(table_copy, "build", build_later)
        big.copy_all()
        qtbot.waitUntil(lambda: len(waiting) == 1)
        first = weakref.ref(table_copy.CopyJob.latest)
        assert weakref.getweakrefcount(first()) == 1            # this one
        big.selectColumn(0)
        big.copy_selection()
        gates[0].set()
        qtbot.waitUntil(lambda: first() is None)
        QGuiApplication.clipboard().setText("later")
        gates[1].set()
        qtbot.waitUntil(lambda: bool(self.said))
        no_copy_is_being_made(qtbot)
        assert len(self.said) == 1 and "was dropped" in self.said[0]
        assert QGuiApplication.clipboard().text() == "later"

    def test_the_last_of_two_big_ones_counts(self, qtbot, big, held):
        big.copy_all()
        big.selectColumn(0)
        big.copy_selection()
        held.set()
        qtbot.waitUntil(lambda: bool(self.said))
        no_copy_is_being_made(qtbot)
        assert self.said == [
            "Copied 1,000 rows and 1 column, with their headings."]
        assert QGuiApplication.clipboard().text().startswith("a\n0\n1\n")

    def test_the_question_is_asked_once(self, qtbot, big, held, monkeypatch):
        monkeypatch.setattr(table_copy, "ASK_ABOVE", 1500)
        asked = []
        monkeypatch.setattr(table_copy, "go_ahead",
                            lambda *_: asked.append(1) or True)
        big.selectAll()
        for _ in range(3):                  # the key held down
            assert big.copy_selection()
        assert asked == [1]
        held.set()
        qtbot.waitUntil(lambda: bool(self.said))
        assert len(self.said) == 1

    def test_no_is_no(self, big, monkeypatch):
        monkeypatch.setattr(table_copy, "ASK_ABOVE", 1500)
        monkeypatch.setattr(table_copy, "go_ahead", lambda *_: False)
        assert big.copy_all() is False
        assert table_copy.being_copied(big) is None
        assert QGuiApplication.clipboard().text() == "before"

    def test_a_table_closed_meanwhile_is_copied_all_the_same(
            self, qtbot, big, held):
        table = DataTableView()
        table.setModel(PandasModel(pd.DataFrame({"a": range(500)}),
                                   parent=table))
        assert table.copy_all()
        shiboken6.delete(table)
        held.set()
        qtbot.waitUntil(
            lambda: QGuiApplication.clipboard().text() != "before")

    def test_a_new_result_meanwhile_changes_nothing(self, qtbot, big, held):
        big.copy_all()
        big.setModel(PandasModel(pd.DataFrame({"new": [1]}), parent=big))
        held.set()
        qtbot.waitUntil(lambda: bool(self.said))
        assert QGuiApplication.clipboard().text().startswith("a\tb\n0\tx")

    def test_too_little_memory_is_said(self, qtbot, big, monkeypatch):
        def fail(*_):
            raise MemoryError
        monkeypatch.setattr(table_copy, "build", fail)
        big.copy_all()
        qtbot.waitUntil(lambda: bool(self.said))
        assert self.said[0].startswith("Nothing copied: there is not enough")
        assert QGuiApplication.clipboard().text() == "before"


class TestCopyActions:
    def test_ctrl_c_on_whole_columns_brings_the_names(self, view):
        """The case the whole thing is for: select the table, paste into
        Excel, get the column names with it."""
        view.selectAll()
        assert view.copy_selection()
        assert QGuiApplication.clipboard().text().startswith("region\tsales\tn\n")

    def test_ctrl_c_on_a_few_cells_does_not(self, view):
        select(view, [(1, 0), (1, 1)])
        assert view.copy_selection()
        assert QGuiApplication.clipboard().text() == "South\t99.5"

    def test_ctrl_c_with_nothing_selected_copies_everything(self, view):
        view.selectionModel().clearSelection()
        assert view.copy_selection()
        text = QGuiApplication.clipboard().text()
        assert text.startswith("region\tsales\tn\n")
        assert len(text.splitlines()) == 4

    def test_copy_with_headers_forces_them_onto_a_partial_selection(self, view):
        select(view, [(1, 1)])
        assert view.copy_selection_with_headers()
        assert QGuiApplication.clipboard().text() == "sales\n99.5"

    def test_copy_all_ignores_the_selection(self, view):
        select(view, [(0, 0)])
        assert view.copy_all()
        assert len(QGuiApplication.clipboard().text().splitlines()) == 4

    def test_a_huge_table_asks_first(self, qtbot, monkeypatch):
        monkeypatch.setattr(table_copy, "AT_ONCE", 5)
        monkeypatch.setattr(table_copy, "ASK_ABOVE", 8)
        table = DataTableView()
        qtbot.addWidget(table)
        table.setModel(PandasModel(pd.DataFrame(FRAME), parent=table))
        asked = []
        monkeypatch.setattr(
            table_copy.QMessageBox, "question",
            lambda _parent, _title, text, *_: asked.append(text)
            or table_copy.QMessageBox.No)
        assert table.copy_all() is False
        [text] = asked
        assert "9 cells: 3 rows and 3 columns" in text
        assert text.endswith("Copy anyway?")

    def test_an_ordinary_table_does_not_ask(self, view, monkeypatch):
        monkeypatch.setattr(
            table_copy, "go_ahead",
            lambda *_: pytest.fail("should not have asked"))
        assert view.copy_all()


class TestKeyboard:
    """Ctrl+C is handled in keyPressEvent, not by a QShortcut.

    A QShortcut is the obvious way to do this and silently does not work on
    the table people reach for first: the one on a node card lives inside a
    QGraphicsProxyWidget, and an embedded widget is not in the window focus
    chain Qt matches shortcuts against.
    """

    def test_ctrl_c_copies(self, qtbot, view):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        view.selectAll()
        QGuiApplication.clipboard().clear()
        view.keyPressEvent(
            QKeyEvent(QEvent.KeyPress, Qt.Key_C, Qt.ControlModifier))
        assert QGuiApplication.clipboard().text().startswith("region\tsales\tn")

    def test_ctrl_a_selects_everything(self, qtbot, view):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        view.selectionModel().clearSelection()
        view.keyPressEvent(
            QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.ControlModifier))
        assert view.selectionModel().hasSelection()

    def test_other_keys_are_left_alone(self, qtbot, view):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        QGuiApplication.clipboard().clear()
        view.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Down,
                                     Qt.NoModifier))
        assert QGuiApplication.clipboard().text() == ""

    def test_ctrl_c_works_inside_a_graphics_proxy(self, qtbot):
        """The node-card case, end to end: a table embedded in a scene, sent
        the key the way the canvas sends it."""
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import (QGraphicsProxyWidget, QGraphicsScene,
                                       QGraphicsView, QVBoxLayout, QWidget)

        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        table = DataTableView()
        table.setModel(PandasModel(pd.DataFrame(FRAME), parent=table))
        layout.addWidget(table)

        scene = QGraphicsScene()
        graphics_view = QGraphicsView(scene)
        qtbot.addWidget(graphics_view)
        proxy = QGraphicsProxyWidget()
        proxy.setWidget(host)
        scene.addItem(proxy)
        graphics_view.resize(400, 300)
        graphics_view.show()

        table.selectAll()
        table.setFocus()
        QGuiApplication.clipboard().clear()
        scene.sendEvent(proxy, QKeyEvent(QEvent.KeyPress, Qt.Key_C,
                                         Qt.ControlModifier))
        assert QGuiApplication.clipboard().text().startswith("region\tsales\tn")


class TestMenu:
    def test_offers_the_copy_actions(self, view):
        labels = [a.text() for a in view.build_menu().actions() if a.text()]
        assert labels == ["Copy", "Copy with Column Names",
                          "Copy Whole Table", "Save as Excel…", "Select All",
                          "Text Size"]

    def test_selection_actions_are_off_with_nothing_selected(self, view):
        view.selectionModel().clearSelection()
        actions = {a.text(): a for a in view.build_menu().actions() if a.text()}
        assert not actions["Copy"].isEnabled()
        assert not actions["Copy with Column Names"].isEnabled()
        assert actions["Copy Whole Table"].isEnabled()

    def test_selection_actions_come_on_with_a_selection(self, view):
        select(view, [(0, 0)])
        actions = {a.text(): a for a in view.build_menu().actions() if a.text()}
        assert actions["Copy"].isEnabled()
        assert actions["Copy with Column Names"].isEnabled()


class TestEveryTableIsCopyable:
    """The point of one shared subclass — miss a site and that table is
    silently back to having no copy at all."""

    def test_the_inspector_builds_one(self):
        from flograph.ui.inspector.view_for import view_for
        assert isinstance(view_for(pd.DataFrame(FRAME)), DataTableView)

    def test_a_series_gets_one_too(self):
        from flograph.ui.inspector.view_for import view_for
        assert isinstance(view_for(pd.Series([1, 2, 3])), DataTableView)

    def test_the_node_card_and_tile_use_it(self):
        import inspect

        from flograph.ui.canvas import node_item
        from flograph.ui.dashboard import tile_item
        for module in (node_item, tile_item):
            assert "DataTableView()" in inspect.getsource(module)


class TestColumnFit:
    """R1 — a read-only column is at least as wide as its own name. The
    plain QTableView did no sizing, so every column sat at Qt's 100px
    default and a longer header was clipped."""

    def test_a_long_header_widens_its_column(self, qtbot):
        table = DataTableView()
        qtbot.addWidget(table)
        df = pd.DataFrame({"a_decidedly_long_header_that_needs_room": [1, 2],
                           "x": [1, 2]})
        table.setModel(PandasModel(df, parent=table))
        assert table.columnWidth(0) > table.columnWidth(1)
        assert table.columnWidth(0) > 100   # wider than Qt's old default

    def test_a_narrow_column_still_shows_its_name(self, qtbot):
        table = DataTableView()
        qtbot.addWidget(table)
        table.setModel(PandasModel(pd.DataFrame({"n": [1, 2, 3]}), parent=table))
        assert table.columnWidth(0) >= MIN_COL_WIDTH

    def test_one_huge_value_cannot_run_the_column_off_the_view(self, qtbot):
        table = DataTableView()
        qtbot.addWidget(table)
        df = pd.DataFrame({"c": ["x" * 4000, "y"]})
        table.setModel(PandasModel(df, parent=table))
        assert table.columnWidth(0) == MAX_COL_WIDTH

    def test_an_empty_result_still_fits_its_headers(self, qtbot):
        table = DataTableView()
        qtbot.addWidget(table)
        df = pd.DataFrame({"a_decidedly_long_header_that_needs_room": []})
        table.setModel(PandasModel(df, parent=table))
        assert table.columnWidth(0) > 100

    def test_a_copy_carries_the_real_column_name(self, qtbot):
        """A `label` rule renames the header on screen. The values below it
        copy raw, so a header row of presentation names would describe the
        block wrongly in whatever spreadsheet it lands in."""
        from flograph.core.table_format import parse_rules

        table = DataTableView()
        qtbot.addWidget(table)
        df = pd.DataFrame({"revenue": [1]})
        table.setModel(PandasModel(df, parent=table,
                                   rules=parse_rules('revenue label "Money"')))
        assert whole_block(table)[0] == ["revenue"]
        assert table.model().headerData(
            0, Qt.Horizontal, Qt.DisplayRole) == "Money"

    def test_a_width_rule_is_obeyed_not_negotiated(self, qtbot):
        """The whole point of asking for a fixed column is that the content
        stops having a vote — including the auto-fit's own clamps."""
        from flograph.core.table_format import parse_rules

        table = DataTableView()
        qtbot.addWidget(table)
        df = pd.DataFrame({"n": [1], "c": ["x" * 4000]})
        table.setModel(PandasModel(df, parent=table,
                                   rules=parse_rules("n width 400\nc width 90")))
        assert table.columnWidth(0) == 400        # wider than its content
        assert table.columnWidth(1) == 90         # narrower than MAX_COL_WIDTH

    def test_an_unnamed_column_still_fits_itself(self, qtbot):
        from flograph.core.table_format import parse_rules

        table = DataTableView()
        qtbot.addWidget(table)
        df = pd.DataFrame({"n": [1], "a_header_with_room_to_need": [2]})
        table.setModel(PandasModel(df, parent=table,
                                   rules=parse_rules("n width 400")))
        assert table.columnWidth(1) > 100

    def test_wrap_lets_the_rows_grow(self, qtbot):
        from flograph.core.table_format import parse_rules

        table = DataTableView()
        qtbot.addWidget(table)
        df = pd.DataFrame({"note": ["a long note that will not fit at all "
                                    "inside a narrow column"]})
        table.setModel(PandasModel(df, parent=table,
                                   rules=parse_rules("note width 120\nwrap")))
        assert table.rows_size_to_content()
        assert (table.rowHeight(0)
                > table.verticalHeader().defaultSectionSize())

    def test_without_a_wrap_rule_the_rows_are_left_alone(self, qtbot):
        table = DataTableView()
        qtbot.addWidget(table)
        table.setModel(PandasModel(pd.DataFrame({"a": [1]}), parent=table))
        assert not table.rows_size_to_content()

    def test_a_bar_only_column_is_wide_enough_to_read_the_bar(self, qtbot):
        """`units bar blue only` leaves no text to fit to, and a column
        sized to the header alone would make the bar — the entire content
        of the column — a few pixels long."""
        from flograph.core.table_format import parse_rules
        from flograph.ui.data_table import BAR_ONLY_WIDTH

        table = DataTableView()
        qtbot.addWidget(table)
        df = pd.DataFrame({"n": [1, 200]})
        table.setModel(PandasModel(df, parent=table,
                                   rules=parse_rules("n bar blue only")))
        assert table.columnWidth(0) >= BAR_ONLY_WIDTH
