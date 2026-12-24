"""Structural edits keep formulas honest: inserting, deleting or moving rows
and columns rewrites A1 references the way Excel does, and the sheet's newer
settings (dropdown lists, freeze panes) survive a save and a linked refresh."""
import pytest

from flograph.core.sheet import (Sheet, evaluate_sheet, merge_linked_sheet,
                                 parse_sheet, sheet_to_dict,
                                 shift_for_structure, translate,
                                 validate_cell)
from flograph.core.sheet.schema import ColumnSpec


class TestShiftForStructure:
    def test_insert_rows_moves_references_at_or_past_the_gap(self):
        assert shift_for_structure("=A1+A3", "row", 1, 2) == "=A1+A5"

    def test_insert_moves_pinned_references_too(self):
        # a $ pin is about copying, not about the sheet changing shape
        assert shift_for_structure("=$A$3", "row", 0, 1) == "=$A$4"

    def test_delete_a_referenced_row_is_ref_error(self):
        assert shift_for_structure("=A2*2", "row", 1, -1) == "=#REF!*2"

    def test_delete_moves_later_references_back(self):
        assert shift_for_structure("=B5", "row", 1, -2) == "=B3"

    def test_range_shrinks_when_an_end_is_deleted(self):
        assert shift_for_structure("=SUM(A1:A5)", "row", 4, -1) == \
            "=SUM(A1:A4)"
        assert shift_for_structure("=SUM(A2:A5)", "row", 0, -2) == \
            "=SUM(A1:A3)"

    def test_range_grows_when_rows_inserted_inside(self):
        assert shift_for_structure("=SUM(A1:A5)", "row", 2, 3) == \
            "=SUM(A1:A8)"

    def test_range_fully_deleted_is_ref_error(self):
        assert shift_for_structure("=SUM(A2:A3)", "row", 1, -2) == \
            "=SUM(#REF!)"

    def test_columns(self):
        assert shift_for_structure("=A1+C1", "col", 1, 1) == "=A1+D1"
        assert shift_for_structure("=A1+C1", "col", 1, -1) == "=A1+B1"
        assert shift_for_structure("=B1", "col", 1, -1) == "=#REF!"

    def test_column_name_references_are_left_alone(self):
        src = "=[@Price]*SUM([Qty])"
        assert shift_for_structure(src, "row", 0, 1) == src
        assert shift_for_structure(src, "col", 0, -1) == src

    def test_non_formulas_untouched(self):
        assert shift_for_structure("A1", "row", 0, 1) == "A1"
        assert shift_for_structure("=(", "row", 0, 1) == "=("


class TestSheetStructure:
    def _sheet(self):
        return Sheet([ColumnSpec("a"), ColumnSpec("b")],
                     [["1", "=A3"], ["2", ""], ["3", "=SUM(A1:A3)"]])

    def test_delete_row_keeps_formula_on_its_cell(self):
        sheet = self._sheet()
        sheet.remove_rows([1])
        assert sheet.rows[0][1] == "=A2"
        assert sheet.rows[1][1] == "=SUM(A1:A2)"
        values = evaluate_sheet(sheet).values
        assert values[0][1] == 3.0 and values[1][1] == 4.0

    def test_insert_row_inside_keeps_formula_on_its_cell(self):
        sheet = self._sheet()
        sheet.insert_rows(0, 1)
        assert sheet.rows[1][1] == "=A4"

    def test_append_shifts_nothing(self):
        sheet = Sheet([ColumnSpec("a")], [["=SUM(A1:A999)"]])
        sheet.insert_rows(1, 2)
        assert sheet.rows[0][0] == "=SUM(A1:A999)"

    def test_move_rows_and_columns(self):
        sheet = Sheet([ColumnSpec("a"), ColumnSpec("b"), ColumnSpec("c")],
                      [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"]])
        sheet.move_rows([2], 0)
        assert [r[0] for r in sheet.rows] == ["7", "1", "4"]
        sheet.move_columns([0], 2)
        assert sheet.column_names() == ["b", "c", "a"]
        assert sheet.rows[0] == ["8", "9", "7"]

    def test_a_formula_with_a_name_in_it_moves_too(self):
        # it was left as it stood, and read another cell
        sheet = Sheet([ColumnSpec("Item"), ColumnSpec("Paid"),
                       ColumnSpec("Tax")],
                      [["x", "10", "=B1*TaxRate"], ["y", "20", ""],
                       ["", "0.5", ""]])
        sheet.names = {"TaxRate": "$B$3"}
        assert translate("=B1*TaxRate", 1, 0) == "=B2*TaxRate"
        sheet.insert_column(0)
        assert sheet.rows[0][3] == "=C1*TaxRate"
        assert sheet.names == {"TaxRate": "$C$3"}
        assert evaluate_sheet(sheet).values[0][3] == 5


class TestMoveColumns:
    """A moved column takes its letter along, in every formula and name."""

    def _moved(self, formula, picked, to, names=None, first=()):
        sheet = Sheet([ColumnSpec(n) for n in ("Item", "Qty", "Price",
                                               "Weight", "Total")],
                      [["Pen", "3", "2", "50", formula],
                       ["Ink", "4", "10", "80", ""]])
        sheet.names = dict(names or {})
        before = evaluate_sheet(sheet).values[0][4]
        landed, check = sheet.move_columns(picked, to, first)
        total = sheet.column_names().index("Total")
        return (sheet, sheet.rows[0][total],
                evaluate_sheet(sheet).values[0][total] == before,
                landed, check)

    @pytest.mark.parametrize("formula,picked,to,after", [
        ("=B1*C1", [3], 1, "=C1*D1"),
        ("=$B1*C$1+$D$1", [3], 1, "=$C1*D$1+$B$1"),
        ("=SUM(B1:C2)", [3], 1, "=SUM(C1:D2)"),
        ("=SUM(C2:B1)", [3], 1, "=SUM(C1:D2)"),
        ("=SUM(B1:D1)", [3], 1, "=SUM(B1:D1)"),     # the same three
        ("=SUM(A1:Z2)", [1, 2], 0, "=SUM(A1:Z2)"),  # and past the grid
        ("=B1+G9", [0, 1], 3, "=E1+G9"),
        ("=[@Qty]*C1", [2], 0, "=[@Qty]*A1"),
        ("=VLOOKUP(\"Ink\", A1:C2, 3, FALSE)", [4], 0,
         "=VLOOKUP(\"Ink\", B1:D2, 3, FALSE)"),
        ("=B1*", [3], 1, "=B1*"),
        ("Qty in B1", [3], 1, "Qty in B1"),
    ])
    def test_a_formula_reads_what_it_read(self, formula, picked, to, after):
        _sheet, text, same, _landed, check = self._moved(formula, picked, to)
        assert (text.replace(" ", ""), same, check) == (
            after.replace(" ", ""), True, "")

    @pytest.mark.parametrize("function,named", [
        ("=SUM(A1:B1)", False), ("=COUNTIF(A1:B1, 5)", False),
        ("=SUMPRODUCT(A1:B1, C1:D1)", True), ("=CONCAT(A1:B1)", True),
        ('=SUMIF(A1:B1, ">2", C1:D1)', True), ("=MATCH(5, A1:B1, 0)", True),
        ('=MAXIFS(A1:B1, C1:D1, ">2")', True),
    ])
    def test_another_order_is_named_where_it_counts(self, function, named):
        sheet = Sheet([ColumnSpec(n) for n in "ABCDE"],
                      [["5", "1", "2", "7", function]])
        before = evaluate_sheet(sheet).values[0][4]
        _landed, check = sheet.move_columns([0], 1)
        assert check == ("E1" if named else "")
        assert (evaluate_sheet(sheet).values[0][4] != before) == named

    @pytest.mark.parametrize("formula,picked,to,after", [
        ("=SUM(B1:C1)", [3], 2, "=SUM(B1:D1)"),     # dropped among them
        ("=SUM(B1:D1)", [2], 0, "=SUM(C1:D1)"),     # taken out
        ("=VLOOKUP(\"Pen\",A1:D2,3,FALSE)", [3], 1,
         "=VLOOKUP(\"Pen\",A1:D2,3,FALSE)"),        # the third is another
    ])
    def test_what_cannot_be_followed_is_named(self, formula, picked, to,
                                              after):
        _sheet, text, same, _landed, check = self._moved(formula, picked, to)
        assert (text, same, check) == (after, False, "E1")

    @pytest.mark.parametrize("formula,name,picked,to,after,same", [
        # a range can end in a name, which moves by itself
        ("=SUM(B1:Last)", "$D$1", [3], 1, "=SUM(D1:Last)", True),
        ("=SUM(B1:Last)", "$D$1", [0], 4, "=SUM(A1:Last)", True),
        ("=SUM(B1:Last)", "$D$1", [2], 1, "=SUM(B1:Last)", True),
        ("=SUM(B1:Last)", "$D$1", [2], 0, "=SUM(C1:Last)", False),
        ("=SUM(Last:D1)", "$B$1", [1], 2, "=SUM(Last:D1)", False),
        ("=SUM(B1:Last)", "$C$1", [3], 0, "=SUM(C1:Last)", True),
        ("=SUM(Last:D1)", "$B$1", [2], 0, "=SUM(Last:D1)", False),
        ("=SUM(B1:Last)", "$C$1", [3], 2, "=SUM(B1:Last)", False),
        ("=SUM(B1:last)*C1", "$C$1", [0], 4, "=SUM(A1:last)*B1", True),
        ("=C1*Last", "$B$1", [3], 1, "=D1*Last", True),
    ])
    def test_a_range_that_ends_in_a_name(self, formula, name, picked, to,
                                         after, same):
        """A figure that isn't the same is named, whatever the ends."""
        _sheet, text, kept, _landed, check = self._moved(
            formula, picked, to, {"Last": name})
        assert (text, kept) == (after, same)
        assert check == ("" if same else "E1")

    def test_names_move_along(self):
        sheet, text, same, _landed, check = self._moved(
            "=Prices*2", [2], 0, {"Prices": "$C$1"})
        assert (text, same, check) == ("=Prices*2", True, "")
        assert sheet.names == {"Prices": "$A$1"}
        *_rest, check = self._moved("=SUM(Both)", [3], 2,
                                    {"Both": "$B$1:$C$1"})
        assert check == "Both"

    def test_the_inputs_columns_stay_in_front(self):
        """The next run puts them back there; letters rewritten for another
        order would read other columns from then on."""
        first = ["Item", "Qty", "Price"]
        sheet, text, same, landed, _check = self._moved(
            "=B1*D1", [3, 4], 0, first=first)
        assert sheet.column_names()[:3] == first and text == "=B1*D1"
        assert (same, landed) == (True, [3, 4])
        sheet, text, same, landed, _check = self._moved(
            "=B1*D1", [4], 3, first=first)
        assert (text, same, landed) == ("=B1*E1", True, [3])
        base = Sheet([ColumnSpec(n) for n in first],
                     [["Pen", "3", "2"], ["Ink", "4", "10"]])
        again = merge_linked_sheet(base, sheet)
        assert again.column_names() == sheet.column_names()
        assert evaluate_sheet(again).values[0][3] == 150

    def test_nothing_to_move(self):
        sheet = Sheet([ColumnSpec("a")], [["=A2"], ["1"]])
        assert sheet.move_columns([0], 5) == ([0], "")
        assert sheet.move_columns([7], 0) == ([], "")
        assert sheet.rows[0] == ["=A2"]


class TestChoicesAndFreeze:
    def test_round_trip(self):
        sheet = parse_sheet({
            "columns": [{"name": "status", "type": "text",
                         "choices": ["open", "closed"], "strict": True},
                        {"name": "n"}],
            "rows": [["open", "1"], ["closed", "2"]],
            "freeze": {"rows": 1, "cols": 1}})
        assert sheet.columns[0].choices == ["open", "closed"]
        assert sheet.columns[0].strict
        assert (sheet.freeze_rows, sheet.freeze_cols) == (1, 1)
        again = parse_sheet(sheet_to_dict(sheet))
        assert sheet_to_dict(again) == sheet_to_dict(sheet)

    def test_unset_freeze_is_not_written(self):
        assert "freeze" not in sheet_to_dict(parse_sheet(None))

    def test_strict_list_flags_values_off_it(self):
        assert validate_cell("Open", "text", ["open"], strict=True) is None
        assert "not on this column's list" in validate_cell(
            "maybe", "text", ["open"], strict=True)
        assert validate_cell("maybe", "text", ["open"], strict=False) is None
        assert validate_cell("", "text", ["open"], strict=True) is None

    def test_linked_refresh_keeps_the_users_list_and_freeze(self):
        base = Sheet([ColumnSpec("status")], [["open"], ["closed"]])
        stored = parse_sheet({
            "columns": [{"name": "status", "choices": ["open", "closed"]},
                        {"name": "note", "choices": ["ok", "chase"]}],
            "rows": [["open", "ok"]],
            "freeze": {"cols": 1}})
        merged = merge_linked_sheet(base, stored)
        assert merged.columns[0].choices == ["open", "closed"]
        assert merged.columns[1].choices == ["ok", "chase"]
        assert merged.freeze_cols == 1
