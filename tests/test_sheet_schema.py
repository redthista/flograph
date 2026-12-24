"""Sheet schema: tolerant parsing, structural ops, validation, formatting."""
import json

import pytest

from flograph.core.sheet import (COLUMN_TYPES, ColumnSpec, FormulaError,
                                 Sheet, evaluate_sheet, format_value,
                                 is_formula, literal_value, next_column_name,
                                 normalize_date, parse_sheet, sheet_to_dict,
                                 sheet_to_json, validate_cell, validation)
from flograph.core.sheet.fill import fill_values
from flograph.core.sheet.numfmt import format_value_as, parse_typed
from flograph.core.sheet.paste import combine
from flograph.core.sheet.series import series_values


class TestParseSheet:
    def test_v1_shape_upgrades(self):
        raw = json.dumps({"columns": ["x", "y"], "rows": [["1", "2"]]})
        sheet = parse_sheet(raw)
        assert [c.name for c in sheet.columns] == ["x", "y"]
        assert all(c.type == "auto" for c in sheet.columns)
        assert sheet.rows == [["1", "2"]]
        assert sheet_to_dict(sheet)["version"] == 2

    def test_v2_round_trip(self):
        sheet = Sheet([ColumnSpec("Price", "number"), ColumnSpec("Qty", "integer")],
                      [["1.5", "=A1*2"]])
        again = parse_sheet(sheet_to_json(sheet))
        assert again == sheet

    def test_junk_falls_back_to_minimal_grid(self):
        for raw in ("not json", "", None, "[1,2]", json.dumps({"rows": 7})):
            sheet = parse_sheet(raw)
            assert [c.name for c in sheet.columns] == ["A", "B"]
            assert sheet.rows == [["", ""]]

    def test_rows_padded_and_truncated(self):
        raw = json.dumps({"columns": ["a", "b"],
                          "rows": [["1"], ["1", "2", "3"], "bogus", [None, 5]]})
        sheet = parse_sheet(raw)
        assert sheet.rows == [["1", ""], ["1", "2"], ["", "5"]]

    def test_column_widths_round_trip(self):
        sheet = Sheet([ColumnSpec("a", "auto", 120), ColumnSpec("b")],
                      [["", ""]])
        data = sheet_to_dict(sheet)
        assert data["columns"][0]["width"] == 120
        assert "width" not in data["columns"][1]
        assert parse_sheet(json.dumps(data)) == sheet

    def test_junk_width_is_ignored(self):
        raw = json.dumps({"version": 2,
                          "columns": [{"name": "a", "width": "wide"},
                                      {"name": "b", "width": -5}],
                          "rows": [["", ""]]})
        assert all(c.width is None for c in parse_sheet(raw).columns)

    def test_unknown_column_type_becomes_auto(self):
        raw = json.dumps({"version": 2,
                          "columns": [{"name": "x", "type": "quantum"}],
                          "rows": [["1"]]})
        assert parse_sheet(raw).columns[0].type == "auto"


class TestStructuralOps:
    def make(self):
        return Sheet([ColumnSpec("A"), ColumnSpec("B")],
                     [["1", "2"], ["3", "4"]])

    def test_insert_and_remove_rows(self):
        sheet = self.make()
        sheet.insert_rows(1, 2)
        assert sheet.n_rows == 4 and sheet.rows[1] == ["", ""]
        sheet.remove_rows([1, 2])
        assert sheet.rows == [["1", "2"], ["3", "4"]]

    def test_insert_column_in_middle(self):
        sheet = self.make()
        name = sheet.insert_column(1, "mid", "number")
        assert name == "mid"
        assert [c.name for c in sheet.columns] == ["A", "mid", "B"]
        assert sheet.rows[0] == ["1", "", "2"]

    def test_insert_column_auto_names(self):
        sheet = self.make()
        assert sheet.insert_column(2) == "C"

    def test_remove_columns(self):
        sheet = self.make()
        sheet.remove_columns([0])
        assert [c.name for c in sheet.columns] == ["B"]
        assert sheet.rows == [["2"], ["4"]]

    def test_ensure_size_only_grows(self):
        sheet = self.make()
        sheet.ensure_size(4, 3)
        assert (sheet.n_rows, sheet.n_cols) == (4, 3)
        sheet.ensure_size(1, 1)
        assert (sheet.n_rows, sheet.n_cols) == (4, 3)

    def test_sort_numbers_text_blanks(self):
        sheet = Sheet([ColumnSpec("A")], [["banana"], ["10"], [""], ["2"]])
        sheet.sort_by(0)
        assert [r[0] for r in sheet.rows] == ["2", "10", "banana", ""]
        # blanks/unparseable stay at the bottom whichever way round
        sheet.sort_by(0, ascending=False)
        assert [r[0] for r in sheet.rows] == ["banana", "10", "2", ""]

    def test_sort_date_column_is_chronological_not_lexical(self):
        sheet = Sheet(
            [ColumnSpec("When", "date")],
            [["5 Jan 2024"], ["12/03/2023"], ["1 Feb 2024"], [""]])
        sheet.sort_by(0)
        assert [r[0] for r in sheet.rows] == [
            "12/03/2023", "5 Jan 2024", "1 Feb 2024", ""]

    def test_sort_number_column_is_numeric_not_lexical(self):
        sheet = Sheet([ColumnSpec("N", "number")],
                      [["10"], ["9"], ["100"], ["2"]])
        sheet.sort_by(0)
        assert [r[0] for r in sheet.rows] == ["2", "9", "10", "100"]

    def test_sort_number_column_treats_nan_and_inf_as_unparseable(self):
        # float("nan") / float("inf") in the sort key break total ordering
        # and scramble the whole column, so they sort last like other junk.
        sheet = Sheet([ColumnSpec("N", "number")],
                      [["3"], ["nan"], ["1"], ["inf"], ["1e999"], ["2"]])
        sheet.sort_by(0)
        assert [r[0] for r in sheet.rows] == [
            "1", "2", "3", "nan", "inf", "1e999"]
        sheet.sort_by(0, ascending=False)
        assert [r[0] for r in sheet.rows][:3] == ["3", "2", "1"]
        assert set([r[0] for r in sheet.rows][3:]) == {"nan", "inf", "1e999"}

    def test_sort_auto_column_nan_text_is_not_a_number(self):
        sheet = Sheet([ColumnSpec("Mixed")], [["nan"], ["3"], ["1"]])
        sheet.sort_by(0)
        assert [r[0] for r in sheet.rows] == ["1", "3", "nan"]

    def test_sort_auto_column_buckets_numbers_then_dates_then_text(self):
        sheet = Sheet(
            [ColumnSpec("Mixed")],
            [["apple"], ["2024-06-01"], ["3"], ["1"]])
        sheet.sort_by(0)
        assert [r[0] for r in sheet.rows] == [
            "1", "3", "2024-06-01", "apple"]

    # what each row's formula works out must be the same after the rows have
    # changed places: a reference to its own row goes along, and one that is
    # pinned, or names another row or a whole column, stays
    @pytest.mark.parametrize("formula,after", [
        ("=B{n}*C{n}", None), ("=$B{n}*C{n}", None), ("=SUM(B{n}:C{n})", None),
        ("=C{n}/SUM(C1:C4)", None), ("=C{n}/SUM($C$1:$C$4)", None),
        ("=[@Units]*[@Price]", None), ('=B{n}&" of B{n}"', "strings"),
        ("=SUM(B$1:B{n})", [1, 2, 6, 16]),          # a running total runs on
        ("=B{n}*C$1", [150, 150, 600, 1500]),       # C$1 is the first row's
    ])
    def test_rows_that_change_places_keep_their_totals(self, formula, after):
        cells = [["pen", "10", "2"], ["desk", "1", "150"],
                 ["lamp", "4", "20"], ["ink", "1", "7"]]
        order = ["desk", "ink", "lamp", "pen"]

        def sheet():
            return Sheet([ColumnSpec("Item"), ColumnSpec("Units"),
                          ColumnSpec("Price"), ColumnSpec("Total")],
                         [[*row, formula.format(n=i + 1)]
                          for i, row in enumerate(cells)])

        def totals(s):
            return {row[0]: row[3] for row in evaluate_sheet(s).values}

        before = totals(sheet())
        listed = sheet()
        listed.columns[0].choices = order
        moves = [lambda s: s.sort_by(0), lambda s: s.sort_levels([(0, 1, 0)]),
                 lambda s: listed.sort_by_list(0),
                 lambda s: (s.move_rows([0], 3), s.move_rows([1, 2], 1),
                            s.move_rows([2], 1))]
        for move in moves:
            s = sheet()
            move(s)
            s = listed if move is moves[2] else s
            assert [row[0] for row in s.rows] == order
            if after is None:
                assert totals(s) == before
            elif after != "strings":
                assert [row[3] for row in evaluate_sheet(s).values] == after
            else:
                assert [row[3] for row in s.rows] == [
                    f'=B{i + 1}&" of B{n}"' for i, n in enumerate((2, 4, 3, 1))]
            assert not any("#REF!" in row[3] for row in s.rows)

    # a formula filled down that reads the rows around it goes by position: a
    # balance runs on in the new order, and no row is left with #REF!
    @pytest.mark.parametrize("first,rest,want", [
        ("=B1", "=D{p}+B{n}", [1, 2, 6, 16]),
        ("", "=B{n}-B{p}", ["", 0, 3, 6]),
        ("", "=AVERAGE(B{p}:B{n})", ["", 1, 2.5, 7]),
    ])
    def test_a_running_balance_runs_on_in_the_new_order(self, first, rest,
                                                        want):
        sheet = Sheet([ColumnSpec("Item"), ColumnSpec("Units"),
                       ColumnSpec("Price"), ColumnSpec("Balance")],
                      [[item, units, "", rest.format(n=i + 1, p=i) if i
                        else first] for i, (item, units) in enumerate(
                           [("pen", "10"), ("desk", "1"), ("lamp", "4"),
                            ("ink", "1")])])
        sheet.sort_by(0)
        assert [row[0] for row in sheet.rows] == ["desk", "ink", "lamp",
                                                  "pen"]
        got = [row[3] for row in evaluate_sheet(sheet).values]
        assert ["" if v is None else v for v in got] == want

    def test_a_formula_sorts_by_its_answer(self):
        sheet = Sheet([ColumnSpec("N"), ColumnSpec("Double")],
                      [["10", "=A1*2"], ["9", "=A2*2"], ["-3", "=A3*2"],
                       ["", ""], ["", "7"]])
        sheet.sort_levels([(1, True, False)], evaluate_sheet(sheet).values)
        assert sheet.rows == [["-3", "=A1*2"], ["", "7"], ["9", "=A3*2"],
                              ["10", "=A4*2"], ["", ""]]

    def test_long_whole_numbers_keep_their_digits(self):
        long = "9007199254740993"
        after, last = "9007199254740994", "9007199254740995"
        sheet = Sheet([ColumnSpec("N", "integer")], [[after], [long]])
        sheet.sort_by(0)
        assert sheet.rows == [[long], [after]]
        assert fill_values([long, after], 1) == [last]
        assert fill_values([long], 1, series=True) == [after]
        assert series_values(long, 2, "linear") == [after, last]
        assert combine("add", long, 9007199254740993, "1") == after
        assert combine("multiply", long, 9007199254740993, "1") == long
        fmt = {"kind": "number", "decimals": 0, "thousands": True}
        assert parse_typed("9,007,199,254,740,993", fmt) == long
        assert format_value_as(int(long), fmt) == ("9,007,199,254,740,993",
                                                   False)
        # and ordinary ones read as they did
        assert fill_values(["1", "3"], 2) == ["5", "7"]
        assert fill_values(["0.5"], 1, series=True) == ["1.5"]
        assert series_values("2", 3, "growth", "2") == ["4", "8", "16"]
        assert combine("add", "1.5", 1.5, "2") == "3.5"
        assert combine("divide", "7", 7.0, "2") == "3.5"
        assert parse_typed("(1,200)", fmt) == "-1200"
        assert parse_typed("1.0", fmt) == "1.0"

    def test_a_date_the_other_way_round_is_copied_not_counted_on(self):
        assert fill_values(["01/15/2027"], 2) == ["01/15/2027"] * 2
        assert fill_values(["15/01/2027"], 1) == ["2027-01-16"]
        assert fill_values(["Item 1"], 1) == ["Item 2"]
        # a version or a month counts on by its last number
        assert fill_values(["1.10.12"], 2) == ["1.10.13", "1.10.14"]
        assert fill_values(["12-05-26"], 1) == ["12-05-27"]
        assert fill_values(["12-13-26"], 1) == ["12-13-27"]
        assert fill_values(["2026.04.03"], 1) == ["2026.04.04"]
        assert fill_values(["2026-04"], 2) == ["2026-05", "2026-06"]
        assert series_values("2026-04", 1, "date").startswith("The first")
        rule = {"kind": "date", "op": "ge", "a": "2026-01-01"}
        assert "can't be day first" in validation.check("01/15/2027", rule)
        assert "is not a date" in validation.check("soon", rule)

    def test_notes_find_their_rows_again_when_a_sort_is_taken_back(self):
        sheet = Sheet([ColumnSpec("Item"), ColumnSpec("Double")],
                      [["b", "=A1&A1"], ["a", "=A2&A2"], ["c", "=A3&A$1"]])
        sheet.set_note(0, 1, "about b")
        sheet.set_note(2, 0, "about c")
        snapshot = [list(row) for row in sheet.rows]
        sheet.sort_by(0, ascending=False)
        assert sheet.notes == {(1, 1): "about b", (0, 0): "about c"}
        sheet.set_rows(snapshot)
        assert sheet.rows == snapshot
        assert sheet.notes == {(0, 1): "about b", (2, 0): "about c"}

    def test_set_rows_replaces_and_deep_copies(self):
        sheet = Sheet([ColumnSpec("A")], [["1"], ["2"]])
        snapshot = [list(r) for r in sheet.rows]
        sheet.sort_by(0, ascending=False)
        assert [r[0] for r in sheet.rows] == ["2", "1"]
        sheet.set_rows(snapshot)
        assert [r[0] for r in sheet.rows] == ["1", "2"]
        snapshot[0][0] = "mutated"
        assert sheet.rows[0][0] == "1"

    def test_copy_is_deep(self):
        sheet = self.make()
        clone = sheet.copy()
        clone.set_cell(0, 0, "changed")
        clone.rename_column(0, "renamed")
        assert sheet.cell(0, 0) == "1"
        assert sheet.columns[0].name == "A"


class TestValidation:
    def test_number(self):
        assert validate_cell("1.5", "number") is None
        assert validate_cell("abc", "number") is not None

    def test_integer(self):
        assert validate_cell("42", "integer") is None
        assert validate_cell("3.7", "integer") is not None

    # red means it won't go out as it stands (nodes/io/table.py)
    @pytest.mark.parametrize("col_type,fine,red", [
        ("number", ["5.0", "1e3", "-0.5", "inf", "9007199254740992"],
         ["nan", "1,000", "9007199254740993", "-12345678901234567890"]),
        ("integer", ["5.0", "1.", "1e3", "-7", "9007199254740993",
                     "-9223372036854775808"],
         ["0.5", "nan", "inf", "9223372036854775808",
          "12345678901234567890"]),
        ("bool", ["yes", "No", "1", "0", "true"], ["y", "on", "2"]),
    ])
    def test_red_is_what_will_not_go_out(self, col_type, fine, red):
        assert [t for t in fine if validate_cell(t, col_type)] == []
        assert [t for t in red if not validate_cell(t, col_type)] == []

    def test_date(self):
        assert validate_cell("2026-07-23", "date") is None
        assert validate_cell("23/07/2026", "date") is None
        assert validate_cell("not a date", "date") is not None

    def test_bool(self):
        assert validate_cell("TRUE", "bool") is None
        assert validate_cell("false", "bool") is None
        assert validate_cell("maybe", "bool") is not None

    def test_normalize_date(self):
        assert normalize_date("2026-07-23") == "2026-07-23"
        assert normalize_date("23/07/2026") == "2026-07-23"
        assert normalize_date("2026/07/23") == "2026-07-23"
        assert normalize_date("Jul 5, 2026") == "2026-07-05"
        assert normalize_date("5 July 2026") == "2026-07-05"
        assert normalize_date("07-Mar-12") == "2012-03-07"
        assert normalize_date("07-Mar-2012") == "2012-03-07"
        assert normalize_date("2026-07-23 14:30") == "2026-07-23 14:30:00"
        assert normalize_date("not a date") is None
        assert normalize_date("") is None

    def test_custom_date_formats_are_for_what_is_typed(self):
        from flograph.core.sheet import set_extra_date_formats
        from flograph.core.sheet.schema import typed_date
        try:
            set_extra_date_formats(["%Y|%m|%d", "%m/%d/%Y"])
            assert typed_date("2026|07|23") == "2026-07-23"
            assert typed_date("03/04/2026") == "2026-03-04"
            # what is stored already reads the same on every PC
            assert normalize_date("03/04/2026") == "2026-04-03"
            assert validate_cell("2026|07|23", "date") is not None
        finally:
            set_extra_date_formats([])
        assert typed_date("03/04/2026") == "03/04/2026"

    def test_formulas_and_blanks_always_pass(self):
        for col_type in COLUMN_TYPES:
            assert validate_cell("=A1+1", col_type) is None
            assert validate_cell("", col_type) is None

    def test_auto_and_text_accept_anything(self):
        assert validate_cell("whatever", "auto") is None
        assert validate_cell("whatever", "text") is None


class TestHelpers:
    def test_is_formula(self):
        assert is_formula("=1+1")
        assert not is_formula("=")
        assert not is_formula("plain")
        assert not is_formula(None)

    def test_next_column_name_wraps_to_c_numbers(self):
        import string
        assert next_column_name([]) == "A"
        assert next_column_name(["A", "B"]) == "C"
        all_letters = list(string.ascii_uppercase)
        assert next_column_name(all_letters) == "C1"
        assert next_column_name(all_letters + ["C1"]) == "C2"

    def test_literal_value(self):
        assert literal_value("5") == 5.0
        assert literal_value("TRUE") is True
        assert literal_value("") is None
        assert literal_value("hello") == "hello"
        assert literal_value("5", "text") == "5"
        assert literal_value("nan") == "nan"   # not a silent float NaN
        # all its digits, where a float would drop the last
        assert literal_value("9007199254740993") == 9007199254740993
        assert literal_value("1" * 400) == "1" * 400
        # a date to the grid and the output, so to a formula too
        assert literal_value("20260403", "date") == "2026-04-03"
        assert literal_value("12-05-26", "date") == "2026-05-12"
        assert literal_value("12-05-26") == "12-05-26"
        assert literal_value("2026-04", "date") == "2026-04"
        assert literal_value("2026", "date") == 2026.0
        assert literal_value("20260403") == 20260403.0

    def test_format_value(self):
        assert format_value(None) == ""
        assert format_value(5.0) == "5"
        assert format_value(0.1 + 0.2) == "0.3"
        assert format_value(True) == "TRUE"
        assert format_value(FormulaError("#DIV/0!")) == "#DIV/0!"
