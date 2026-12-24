"""The steps that tidy and turn a table: which column a setting means, whole
numbers beside blanks, what goes into a blank, what a replacement finds, what
PII Scan takes for personal data, and the order Write CSV adds rows in. The
answers are worked out by hand."""
import datetime as dt
from decimal import Decimal

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from flograph.core import dates
from flograph.core.amounts import NotNumbers
from flograph.core.script import compile_run

from tests.conftest import FakeContext

NA = None
D = Decimal
DAYS = pd.to_datetime(["2026-01-05", NA])


def T(**columns):
    return pd.DataFrame(columns)


def cells(column) -> list:
    """A column's cells, None for every blank."""
    return [None if pd.isna(v) else v for v in column.tolist()]


@pytest.fixture
def step(registry):
    """step("fill", settings, table) -> (result, context)"""
    def go(name, settings, table, **more):
        spec = registry.get(f"flograph.{'io' if name == 'write_csv' else 'transform'}.{name}")
        ctx = FakeContext({**spec.default_params(), **settings})
        out = compile_run(spec.source, f"test-{name}")(ctx, table=table, **more)
        return (out["table"] if name == "pii_scan" else out), ctx
    return go


# --------------------------------------------- whole numbers beside a blank

ORDERS = T(region=["N", "S"], order=[1001.0, NA], note=["a-1", "b-2"])


@pytest.mark.parametrize("name, settings, column, want", [
    ("merge_columns", dict(columns="region, order", separator="-", output_column="w"), "w", ["N-1001", "S-"]),
    ("string_manipulation", dict(column="order", operation="upper"), "order", ["1001", NA]),
    ("split_column", dict(column="order", split_by="Number of characters", char_count=2), "order.2", ["01", NA]),
    ("explode_column", dict(column="order", split_on="0"), "order", ["1", "", "1", NA]),
    ("replace_values", dict(columns="order", match="Substring", pairs="1 = 2"), "order", ["2002", NA]),
])
def test_a_whole_number_is_written_as_one(step, name, settings, column, want):
    assert cells(step(name, settings, ORDERS)[0][column]) == want


# ------------------------------------------------ headings that come twice

def test_a_heading_that_is_there_twice_elsewhere_does_no_harm(step):
    twins = pd.DataFrame([["x,y", 1, 2], [NA, NA, 4]], columns=["note", "n", "n"])
    for name, settings, want in [
            ("explode_column", dict(column="note", split_on=","), [["x", 1, 2], ["y", 1, 2], [NA, NA, 4]]),
            ("split_column", dict(column="note", split_into="Rows"), [["x", 1, 2], ["y", 1, 2], [NA, NA, 4]]),
            ("fill", {}, [["x,y", 1, 2], ["x,y", 1, 4]]),
            ("missing_values", dict(strategy="fill value", fill_value="0"), [["x,y", 1, 2], ["0", 0, 4]]),
            ("replace_values", dict(pairs="4 = 5"), [["x,y", 1, 2], [NA, NA, 5]])]:
        out, _ = step(name, settings, twins)
        assert list(out.columns) == ["note", "n", "n"], name
        assert [cells(row) for _, row in out.astype(object).iterrows()] == want, name


@pytest.mark.parametrize("strategy", ["mean", "median"])
def test_a_true_false_column_has_no_average(step, strategy):
    """The step took such a column for one of numbers, and still does."""
    whole = T(name=["a", NA], ok=[True, False])
    assert cells(step("missing_values", dict(strategy=strategy),
                      whole)[0]["ok"]) == [True, False]
    gaps = T(ok=pd.array([True, NA], "boolean"), n=[1.0, NA])
    out, ctx = step("missing_values", dict(strategy=strategy), gaps)
    assert cells(out["ok"]) == [True, NA] and cells(out["n"]) == [1.0, 1.0]
    assert ctx.logs[0] == f"No {strategy} of ok, so the blanks there stay."


# --------------------------------------- which column, by how it reads

ODD = pd.DataFrame([[1, "a-b", "N"], [1, "a-b", "S"], [2, "c-d", "N"]],
                   columns=[2025, " k ", "Net, GBP"])


@pytest.mark.parametrize("setting, rows", [
    ("2025", [0, 2]), ("k", [0, 2]), ("Net, GBP", [0, 1]), ('2025, "Net, GBP"', [0, 1, 2])])
def test_duplicates_are_judged_by_the_columns_named(step, setting, rows):
    out, ctx = step("duplicate_filter", dict(columns=setting), ODD)
    assert out["unique"].index.tolist() == rows
    assert len(out["duplicates"]) == 3 - len(rows) and not ctx.losses


@pytest.mark.parametrize("column, mode, name, want", [
    ("2025", "First characters", "2025.extract", ["1", "1", "2"]),
    ("k", "Text after delimiter", "k.extract", ["b", "b", "d"]),
    ("Net, GBP", "Length", "Net, GBP.extract", [1, 1, 1])])
def test_text_is_extracted_from_the_column_named(step, column, mode, name, want):
    out, _ = step("text_extract", dict(column=column, mode=mode, delimiter="-"), ODD)
    assert cells(out[name]) == want and list(out.columns) == [*ODD.columns, name]


@pytest.mark.parametrize("settings, want", [
    (dict(mode="Last characters", count=3), ["001", NA, "012"]),
    (dict(mode="Length"), [4, NA, 4]),
    # at a point, 1001.0 comes apart as 12.5 does
    (dict(mode="Text after delimiter", delimiter="."), ["0", NA, "0"])])
def test_text_is_extracted_from_a_whole_number_as_it_is_written(step, settings, want):
    out, _ = step("text_extract", dict(column="n", **settings), T(n=[1001.0, NA, 2012.0]))
    assert cells(out["n.extract"]) == want


@pytest.mark.parametrize("column, headings", [
    ("2025", ["1", "2", "3"]), ("k", ["x", "Column2", "y"]), ("Net, GBP", ["1001", "Column2", "1003"])])
def test_transpose_takes_its_headings_from_the_column_named(step, column, headings):
    table = pd.DataFrame([[1, "x", 1001.0], [2, "  ", NA], [3, "y", 1003.0]], columns=[2025, " k ", "Net, GBP"])
    out, _ = step("transpose", dict(header_column=column), table)
    assert list(out.columns) == ["name", *headings] and len(out) == 2


def test_transpose_never_gives_a_heading_twice(step):
    out, _ = step("transpose", dict(header_column="k", keep_headers=False), T(k=[NA, "Column1", NA], v=[1, 2, 3]))
    assert out.to_dict("list") == {"Column1_1": [1], "Column1": [2], "Column3": [3]}
    with pytest.raises(ValueError, match="'x' is there more than once"):
        step("transpose", dict(header_column="k"), T(k=["x", "x"], v=[1, 2]))
    with pytest.raises(ValueError, match="already the heading 'name'"):
        step("transpose", dict(header_column="k"), T(k=["name", "x"], v=[1, 2]))


def test_transpose_keeps_every_digit(step):
    out, _ = step("transpose", dict(header_column="k"), T(k=["a"], long=[2**53 + 1], x=[1.5]))
    assert out["a"].tolist() == [2**53 + 1, 1.5]


@pytest.mark.parametrize("setting, want", [
    ("", [["a b", "c", "d e"]]), ("k", [["a b", "c", " d  e"]]), ('"Net, GBP"', [[" a  b", "c ", "d e"]])])
def test_sanitise_cleans_the_columns_named_one_by_one(step, setting, want):
    table = pd.DataFrame([[" a  b", "c ", " d  e"]], columns=[" k ", " k ", "Net, GBP"])
    out, ctx = step("sanitise_columns", dict(columns=setting), table)
    assert out.values.tolist() == want and list(out.columns) == list(table.columns)
    assert ctx.logs == [f"sanitised {3 if not setting else 2 if setting == 'k' else 1} column(s)"]


def test_the_four_steps_on_a_table_without_rows(step):
    table = ODD.iloc[:0]
    assert list(step("duplicate_filter", dict(columns="k"), table)[0]["unique"].columns) == list(ODD.columns)
    assert list(step("text_extract", dict(column="k"), table)[0].columns) == [*ODD.columns, "k.extract"]
    assert list(step("transpose", dict(header_column="k"), table)[0]["name"]) == [2025, "Net, GBP"]
    assert list(step("sanitise_columns", {}, table)[0].columns) == list(ODD.columns)
    assert step("sanitise_columns", {}, T(n=[1]).iloc[:0])[0].empty


# ------------------------------------------------------------------ Unpivot

def test_unpivot_knows_no_forbidden_heading(step):
    table = T(id=[1], value=[5], variable=[6])
    out, _ = step("unpivot", dict(id_columns="id"), table)
    assert out.to_numpy().tolist() == [[1, "value", 5], [1, "variable", 6]]
    with pytest.raises(ValueError, match="already a column 'value' among the retained"):
        step("unpivot", dict(id_columns="id, value"), table)


def test_unpivot_names_a_year_as_the_heading_reads(step):
    years = pd.DataFrame([["N", 1, 2]], columns=["region", 2025.0, 2026.0])
    out, _ = step("unpivot", dict(id_columns="region"), years)
    assert list(map(str, out["variable"])) == ["2025", "2026"]
    mixed = years.rename(columns={2026.0: "the  plan"})
    assert list(step("unpivot", dict(id_columns="region"), mixed)[0]["variable"]) == ["2025", "the  plan"]
    _, ctx = step("unpivot", dict(id_columns="region", value_columns="2025"), mixed)
    assert "neither box: the plan" in ctx.logs[0]


# ------------------------------------------------------------ Split Column

def test_split_from_the_right_and_say_what_is_cut_off(step):
    table = T(name=["Mary Ann Smith", "Bo Li", NA])
    out, _ = step("split_column", dict(column="name", delimiter=" ", split_at="Right-most"), table)
    assert cells(out["name.1"]) == ["Mary Ann", "Bo", NA] and cells(out["name.2"]) == ["Smith", "Li", NA]
    out, ctx = step("split_column", dict(column="name", delimiter=" ", max_columns=2), table)
    assert cells(out["name.2"]) == ["Ann", "Li", NA]
    assert len(ctx.losses) == 1 and "1 of 3" in ctx.losses[0] and "Mary Ann Smith" in ctx.losses[0]
    assert not step("split_column", dict(column="name", delimiter=" ", max_columns=1), table)[1].losses


def test_a_table_without_rows_gets_the_headings(step):
    out, _ = step("split_column", dict(column="name", split_at="Left-most"), T(name=["a,b"], n=[1]).iloc[:0])
    assert list(out.columns) == ["name.1", "name.2", "n"]


# -------------------------------------------------------- Promote Headers

def test_a_promoted_row_reads_as_headings(step):
    table = pd.DataFrame([["Region", 2025.0, dt.datetime(2026, 1, 1), " "], ["N", 1.0, dt.datetime(2026, 2, 1), "x"]])
    assert list(step("promote_headers", {}, table)[0].columns) == ["Region", "2025", "2026-01-01", "Column4"]


def test_a_promoted_time_keeps_the_heading_it_had(step):
    """A workbook's time of day comes in as a time, and its moment as a date
    and time: flows were made with these headings."""
    row = ["Name", dt.time(9, 30), dt.time(0, 0), pd.Timestamp("2026-01-05 09:30")]
    out, _ = step("promote_headers", {}, pd.DataFrame([row, ["Ann", 1, 2, 3]]))
    assert list(out) == ["Name", "09:30:00", "00:00:00", "2026-01-05 09:30:00"]
    out, _ = step("select_columns", dict(columns="09:30:00"), out)
    assert out.values.tolist() == [[1]]


def test_a_numbered_heading_never_takes_a_given_name(step):
    out, _ = step("promote_headers", {}, pd.DataFrame([["a", "a", "a_1", "a"], [1, 2, 3, 4]]))
    assert list(out.columns) == ["a", "a_2", "a_1", "a_3"]


# --------------------------------------------------------- Select, Rename

def test_a_column_picked_twice_is_there_once(step):
    assert list(step("select_columns", dict(columns="b, a, b"), T(a=[1], b=[2]))[0].columns) == ["b", "a"]


@pytest.mark.parametrize("mapping, want", [
    ("2025 = last year", ["a", "b", "last year", "x=y"]),
    ("a = b\nb = a", ["b", "a", 2025.0, "x=y"]),
    ("# a note = this\na = c", ["c", "b", 2025.0, "x=y"]),
    ("`x=y` = z", ["a", "b", 2025.0, "z"]),
    ("a = b", "already a column 'b'"),
    ("a = 2025", "already a column '2025'"),
    ("a = z\nb = z", "already a column 'z'"),
    ("nope = z", "No column called 'nope'"),
    ("a", "line 1: expected"),
])
def test_rename(step, mapping, want):
    table = pd.DataFrame([[1, 2, 3, 4]], columns=["a", "b", 2025.0, "x=y"])
    if isinstance(want, str):
        with pytest.raises(ValueError, match=want):
            step("rename_columns", dict(mapping=mapping), table)
    else:
        assert list(step("rename_columns", dict(mapping=mapping), table)[0].columns) == want


# ---------------------------------------------------------- Missing Values

@pytest.mark.parametrize("held, typed, want, kind", [
    ([1.0, NA], "0", [1, 0], "float64"),
    (["a", NA], "007", ["a", "007"], "str"),
    (["a", NA], "", ["a", ""], "str"),
    (pd.array([1, NA], "Int64"), "1.5", [1, 1.5], "float64"),
    (pd.array([1, NA], "int64[pyarrow]"), "1.5", [1, 1.5], "float64"),
    ([D("1.10"), NA], "0.5", [D("1.10"), D("0.5")], "object"),
    ([1.0, NA], "£1,250", [1, 1250], "float64"),
    ([1.0, NA], "Unknown", [1, "Unknown"], "object"),
    (pd.array([True, NA], "boolean"), "false", [True, False], "boolean"),
    (pd.Categorical(["a", NA]), "none", ["a", "none"], "category"),
    (DAYS, "03/04/2026", [pd.Timestamp("2026-01-05"), pd.Timestamp("2026-04-03")], "datetime64[us]"),
    ([dt.date(2026, 1, 5), NA], "2026-04-03", [dt.date(2026, 1, 5), dt.date(2026, 4, 3)], "object"),
])
def test_a_blank_is_filled_with_one_of_its_kind(step, held, typed, want, kind):
    out, _ = step("missing_values", dict(strategy="fill value", fill_value=typed), T(x=held))
    assert cells(out["x"]) == want and out["x"].dtype == kind


def test_a_value_that_does_not_fit_is_left_out_and_said(step):
    fill = dict(strategy="fill value", fill_value="0")
    out, ctx = step("missing_values", fill, T(paid=DAYS, n=[1, NA]))
    assert cells(out["paid"]) == [pd.Timestamp("2026-01-05"), NA] and cells(out["n"]) == [1, 0]
    assert "blanks stay: paid" in ctx.logs[-1]
    with pytest.raises(ValueError, match="'paid' holds dates or times, and '0' is none of those. Type a date"):
        step("missing_values", fill, T(paid=DAYS))
    with pytest.raises(ValueError, match="'n' holds numbers, and Fill value is empty"):
        step("missing_values", dict(strategy="fill value"), T(n=[1, NA]))
    with pytest.raises(ValueError, match="'04/25/2026' is none .* with the year first"):
        step("missing_values", dict(strategy="fill value", fill_value="04/25/2026"), T(paid=DAYS))
    with dates.using("month"):
        out, _ = step("missing_values", dict(strategy="fill value", fill_value="04/25/2026"), T(paid=DAYS))
    assert out["paid"][1] == pd.Timestamp("2026-04-25")


def test_an_average_of_amounts_held_as_text_stops(step):
    mean = dict(strategy="mean", columns="n, region")
    out, ctx = step("missing_values", mean, T(n=pd.array([1, 2, NA], "Int64"), region=["a", NA, "b"]))
    assert cells(out["n"]) == [1, 2, 1.5] and "No mean of region" in ctx.logs[0]
    with pytest.raises(NotNumbers, match="Convert Types"):
        step("missing_values", mean, T(n=["£5", NA], region=["a", "b"]))
    for held in ([D("1.10"), D("2.21"), NA], pd.array([D("1.10"), D("2.21"), NA], pd.ArrowDtype(pa.decimal128(10, 2)))):
        out, _ = step("missing_values", dict(strategy="mean"), T(n=held))
        assert out["n"].sum() == D("4.965")


# ---------------------------------------------------------- Replace Values

@pytest.mark.parametrize("held, pairs, want, kind", [
    ([1, 2, 3], "1 = Open\n2 = Closed\n3 = Lost", ["Open", "Closed", "Lost"], "str"),
    ([True, False], "true = Yes\nfalse = No", ["Yes", "No"], "str"),
    ([True, False], "true = 1\nfalse = 0", [1, 0], "int64"),
    ([20, 7], "20 = 25", [25, 7], "int64"),
    ([20.0, NA], "20 = <NA>", [NA, NA], "float64"),
    ([2 ** 60, 7], "7 = <NA>", [2 ** 60, NA], "Int64"),
    ([1.5, NA], "nan = 0", [1.5, 0], "float64"),
    (np.array([20, D("7")], dtype=object), "20 = 25\n7 = 8", [25, D("8")], "object"),
    ([D("20.00"), D("7")], "20 = 25", [D("25"), D("7")], "object"),
    ([1, True, "1"], "1 = x", ["x", True, "x"], "object"),
    (pd.array([20, NA], "int64[pyarrow]"), "20 = 25\nTea = T", [25, NA], "int64[pyarrow]"),
    (pd.array([20, NA], "Int64"), "20 = none", ["none", NA], "str"),
    (pd.Categorical(["Tea", "Milk", NA]), "Tea = T", ["T", "Milk", NA], "category"),
    (pd.Categorical(["Tea", "tea", NA]), "tea = Tea", ["Tea", "Tea", NA], "category"),
    (DAYS, "05/01/2026 = 2026-02-01", [pd.Timestamp("2026-02-01"), NA], "datetime64[us]"),
    (["a", "b"], "a = b\nb = c", ["c", "c"], "str"),
])
def test_a_whole_cell_is_found_whatever_holds_it(step, held, pairs, want, kind):
    out, _ = step("replace_values", dict(pairs=pairs), T(x=held))
    assert cells(out["x"]) == want and out["x"].dtype == kind


def test_ignoring_case_leaves_blanks_and_numbers_alone(step):
    table = T(region=["north", NA, "East"], n=[1.0, NA, 20.0])
    out, _ = step("replace_values", dict(pairs="North = N\n20 = 25", case_insensitive=True), table)
    assert cells(out["region"]) == ["N", NA, "East"] and cells(out["n"]) == [1, NA, 25]
    assert out["n"].dtype == "float64"


def test_a_piece_of_text_makes_no_text_of_other_columns(step):
    table = T(name=["Ab Ltd", NA], n=[1.5, NA], path=["x", "y"])
    out, _ = step("replace_values", dict(match="Substring", pairs="Ltd = Limited\nx = C:\\new"), table)
    assert cells(out["name"]) == ["Ab Limited", NA] and out["n"].dtype == "float64"
    assert cells(out["path"]) == ["C:\\new", "y"]


def test_a_lookup_with_numbers_and_the_cells_it_does_not_know(step):
    codes = T(code=[1001.0, NA, 7.0], name=["Tea", "?", "Milk"])
    known = dict(pairs="", unmatched="use default", default="Unknown")
    for held in ([1001, 8], ["1001", "8"], [1001.0, 8.0]):
        out, ctx = step("replace_values", known, T(x=held), lookup=codes)
        assert cells(out["x"]) == ["Tea", "Unknown"] and "1 unmatched" in ctx.logs[-1]


# --------------------------------------------------------------- PII Scan

@pytest.mark.parametrize("text, want", [
    *((text, "[phone]") for text in (
        "07700 900123", "07700900123", "07700-900-123", "(07700) 900123", "+44 7700 900123", "+447700900123",
        "+44 (0)7700 900123", "0044 7700 900123", "01632 960983", "02079460958", "020 7946 0958", "01234 567 890",
        "+33 1 23 45 67 89", "555-123-4567", "(555) 123-4567", "555.123.4567", "555-1234")),
    *((text, text) for text in (
        "2026-04-25", "05-10-2026", "05.10.2026", "2026-10-05 14:30", "2025-2026", "10.50 1234.00", "1234.5678",
        "INV-2024-1001", "1234567890123456", "1234 5678 9012 3456", "00012345678", "£1,250.00")),
    ("4111 1111 1111 1111", "[credit_card]"), ("4111-1111-1111-1111", "[credit_card]"),
    ("3782 822463 10005", "[credit_card]"), ("ref 12 4111111111111111.", "ref 12 [credit_card]."),
    ("GB29NWBK60161331926819", "[iban]"), ("GB29 NWBK 6016 1331 9268 19 PAID", "[iban] PAID"),
    ("AB12 CDEF GHIJ KLMN", "AB12 CDEF GHIJ KLMN"),
    ("123-45-6789", "[ssn]"), ("at 192.168.10.25.", "at [ipv4]."),
    ("o'neil@example.com", "[email]"), ("'a@b.com'", "'[email]'"),
    ("call 07700 900123 or 555-1234 now, card 4111 1111 1111 1111 on 05/10/2026",
     "call [phone] or [phone] now, card [credit_card] on 05/10/2026"),
])
def test_what_is_personal(step, text, want):
    out, _ = step("pii_scan", dict(action="redact", placeholder="[{kind}]"), T(t=[text]))
    assert out["t"][0] == want


def test_pii_goes_by_place_and_names_what_it_did_not_look_at(step, registry):
    table = T(t=["me@x.org", "keep", "too"], card=[4111111111111111, 1, 2]).set_axis([0, 0, 1])
    out, ctx = step("pii_scan", dict(action="redact"), table)
    assert list(out["t"]) == ["[REDACTED:email]", "keep", "too"] and "numbers: card" in ctx.logs[0]
    out, _ = step("pii_scan", dict(action="redact", columns="card"), table)
    assert list(out["card"]) == ["[REDACTED:credit_card]", "1", "2"]
    run = compile_run(registry.get("flograph.transform.pii_scan").source, "pii")
    params = dict(action="flag only", columns="", kinds="", placeholder="")
    for labels, want in (([0, 0, 1], [0, 2]), ([3, 5, 9], [3, 9])):
        found = run(FakeContext(params), table=T(t=["a@b.com", "x", "a@b.com"]).set_axis(labels))["findings"]
        assert found["row"].tolist() == want


# --------------------------------------------------------------- Write CSV

@pytest.mark.parametrize("held, columns, want", [
    ("day,sales,cost\n1,100,60\n", dict(day=[2], cost=[70], sales=[200]), "2,200,70"),
    ("Day;Sales\n1;100", dict(sales=[200], day=[2]), "2;200"),
    ("day,sales\n1,100\n", dict(day=[2]), "Only in the file: sales"),
    ("day\n1\n", dict(day=[2], cost=[3]), "Only in the table: cost"),
    ("1,100\n", dict(day=[2], sales=[200]), "2,200"),
    ("day,sales,sales\n1,100,60\n", {"sales.1": [70], "day": [2], "sales": [200]}, "2,200,70"),
    ("day,sales,,\n1,100,,\n", dict(sales=[200], day=[2]), "2,200"),
    ("sales,Sales\n100,60\n", dict(Sales=[70], sales=[200]), "200,70"),
    (",day\n0,1\n", {"day": [2], "Unnamed: 0": [1]}, "1,2"),
    (",day\n0,1\n", dict(day=[2]), "Only in the file: Unnamed: 0 .it has no heading.. Add it to the table"),
    ("day,sales,sales\n1,100,60\n", dict(day=[2], sales=[200]), "Only in the file: sales.1. Add it to the table"),
    ("day,sales\n1,100\n", {"day": [2], "sales": [200], "sales.1": [70]},
     "Only in the table: sales.1. Leave it out with Select Columns"),
    ("day,area\n1,N\n", dict(day=[2], region=["S"]), "area. Only in the table: region. Give them the same names"),
])
def test_rows_are_added_under_their_headings(step, tmp_path, held, columns, want):
    path = tmp_path / "book.csv"
    path.write_text(held)
    settings = dict(path=str(path), mode="append", sep=";" if ";" in held else ",")
    if "Only" in want:
        with pytest.raises(ValueError, match=want):
            step("write_csv", settings, T(**columns))
        assert path.read_text() == held
    else:
        step("write_csv", settings, T(**columns))
        assert path.read_text().split() == [*held.split(), want]


@pytest.mark.parametrize("above, at", [
    ("Daily sales log\n", 2), ("# made by x, v2\n", 2), ("Log,\n\n", 3),
    ('Log\n"two\nlines"\n', 3), ("x\n" * 19, 20)])
def test_rows_are_added_under_headings_that_have_a_line_above(step, tmp_path, above, at):
    path = tmp_path / "book.csv"
    path.write_text(f"{above}day,sales\n1,100\n")
    _, ctx = step("write_csv", dict(path=str(path), mode="append"), T(sales=[200], day=[2]))
    assert path.read_text() == f"{above}day,sales\n1,100\n2,200\n"
    assert f"The headings of book.csv are in line {at}," in ctx.logs[0]


def test_a_title_of_one_cell_above_row_numbers(step, tmp_path):
    path = tmp_path / "book.csv"
    path.write_text("Stock\n,size,item\n0,3,pipe\n")
    settings = dict(path=str(path), mode="append", index=True)
    with pytest.raises(ValueError, match="nothing was written. Only in the file: size"):
        step("write_csv", settings, T(item=["bolt"], qty=[4]))
    for title in ("Stock", "item"):
        path.write_text(held := f"{title}\n,size,item\n0,3,pipe\n")
        step("write_csv", settings, T(item=["bolt"], size=[4]))
        assert path.read_text() == held + "0,4,bolt\n"


@pytest.mark.parametrize("held", ["1,0\n1,1\n", "0,0\n1,1\n1,0\n", "nut,1\n", "nut,blue\n", "0,1\n5,3\n"])
@pytest.mark.parametrize("columns", [[0, 1], ["0", "1"]])
def test_columns_that_have_only_their_numbers_go_in_order(step, tmp_path, held, columns):
    """A row 1,0 was taken for the headings, and the columns changed places."""
    path = tmp_path / "log.csv"
    table = pd.DataFrame([[7, 8]], columns=columns)
    for index, row in ((False, "7,8\n"), (True, "0,7,8\n")):
        held = "".join(f"9,{line}\n" for line in held.split()) if index else held
        path.write_text(held)
        step("write_csv", dict(path=str(path), mode="append", index=index), table)
        assert path.read_text() == held + row


def test_numbers_that_are_headings_are_matched(step, tmp_path):
    path = tmp_path / "log.csv"
    settings = dict(path=str(path), mode="append", index=True)
    table = pd.DataFrame([[7, 8]], columns=[0, 1], index=pd.Index(["N"], name="Region"))
    path.write_text("Region,1,0\nW,1,2\n")
    step("write_csv", settings, table)
    assert path.read_text() == "Region,1,0\nW,1,2\nN,8,7\n"
    path.write_text("W,1,2,3\n")
    with pytest.raises(ValueError, match="nothing was written. Only in the file: 1, 2, 3"):
        step("write_csv", settings, table)


def test_headings_in_other_words_are_no_data(step, tmp_path):
    """5 went under day, and the date under qty."""
    path = tmp_path / "out.csv"
    for first in ("day,qty\n2026-04-19,3\n", "bolt,red\n", "region,2023\nWest,10\n"):
        path.write_text(first)
        with pytest.raises(ValueError, match="nothing was written.*With Write header off"):
            step("write_csv", dict(path=str(path), mode="append"), T(units=[5], date=["2026-04-20"]))
        assert path.read_text() == first
    for first in ("2026-04-19,3\n", "bolt,3\n", "bolt,19/04/2026\n"):       # a file without headings
        path.write_text(first)
        step("write_csv", dict(path=str(path), mode="append"), T(name=["nut"], units=[5]))
        assert path.read_text() == first + "nut,5\n"


@pytest.mark.parametrize("held, columns, label", [
    ("Region,2026-01,2026-02\nW,1,2\n", ["2026-03", "2026-04"], "Region"),
    ("Region,20/04/2026,21/04/2026\nW,1,2\n", ["22/04/2026", "23/04/2026"], "Area"),
    ("Region,16,17\nW,1,2\n", [18, 19], "Region"), ("Region,16,17\nW,1,2\n", [18, 19], "Area"),
    ("Region,16,17\nW,1,2\n", ["Total", "Share"], "Region")])
def test_other_months_or_weeks_are_other_headings(step, tmp_path, held, columns, label):
    """April's amounts went under January."""
    path = tmp_path / "out.csv"
    path.write_text(held)
    table = pd.DataFrame([[70, 80]], columns=columns, index=pd.Index(["N"], name=label))
    for index in (True, False):
        with pytest.raises(ValueError, match=f"nothing was written.*Only in the table: .*{columns[0]}, {columns[1]}"):
            step("write_csv", dict(path=str(path), mode="append", index=index), table if index else table.reset_index())
        assert path.read_text() == held


@pytest.mark.parametrize("held", ["2024,West\n2024,East\n", "Bob,region\n", "bolt,red\n"])
def test_a_file_that_may_have_headings_says_what_works(step, tmp_path, held):
    path = tmp_path / "out.csv"
    path.write_text(held)
    settings = dict(path=str(path), mode="append")
    with pytest.raises(ValueError, match="nothing was written.*With Write header off, the rows are added"):
        step("write_csv", settings, T(year=[2025], region=["West"]))
    step("write_csv", {**settings, "header": False}, T(year=[2025], region=["West"]))
    assert path.read_text() == held + "2025,West\n"


@pytest.mark.parametrize("title", ["Exported,20/04/2026", "2026,,", "Week,12", "Exported,today"])
def test_a_title_with_a_date_above_other_headings(step, tmp_path, title):
    """The title looked like a row, so nut went under quantity."""
    path = tmp_path / "out.csv"
    path.write_text(held := f"{title}\nquantity,item\n3,bolt\n")
    with pytest.raises(ValueError, match="Only in the file: quantity. Only in the table: qty"):
        step("write_csv", dict(path=str(path), mode="append"), T(item=["nut"], qty=[5]))
    assert path.read_text() == held


@pytest.mark.parametrize("held, settings", [
    ("name,qty\nCafé,3\n".encode("cp1252") + "Álvaro,4\n".encode(), {}),
    ("name,qty\nfür,3\n".encode("cp850"), {}), ("name,qty\nÁlvaro,3\n".encode(), {"encoding": "cp1252"})])
def test_letters_that_the_encoding_lacks(step, tmp_path, held, settings):
    """They stopped it with "maximum recursion depth exceeded"."""
    path = tmp_path / "out.csv"
    path.write_bytes(held)
    step("write_csv", dict(path=str(path), mode="append", **settings), T(qty=[5], name=["nut"]))
    assert path.read_bytes().replace(b"\r", b"") == held + b"nut,5\n"


@pytest.mark.parametrize("ending", ["", ".gz"])
def test_a_letter_that_can_not_be_written_leaves_the_file_alone(step, tmp_path, ending):
    """nut stayed in the file, and the next run added it again."""
    table = T(name=["nut", "Łódź"], qty=[5, 6])
    settings = dict(path=str(tmp_path / f"out.csv{ending}"), mode="append", encoding="cp1252")
    stop = "cp1252 has no 'Ł', 'ź', so nothing was written. Change that with Replace Values, or choose another file"
    with pytest.raises(ValueError, match=stop):
        step("write_csv", settings, table)
    assert not list(tmp_path.iterdir())
    step("write_csv", settings, T(name=["bolt"], qty=[3]))
    held = (tmp_path / f"out.csv{ending}").read_bytes()
    with pytest.raises(ValueError, match=stop):
        step("write_csv", settings, table)
    assert (tmp_path / f"out.csv{ending}").read_bytes() == held
    step("write_csv", settings, table.replace("Łódź", "Lódz"))
    assert pd.read_csv(settings["path"], encoding="cp1252")["name"].tolist() == ["bolt", "nut", "Lódz"]


@pytest.mark.parametrize("ending", ["", ".gz", ".bz2", ".xz"])
@pytest.mark.parametrize("encoding, mark", [("utf-8-sig", "utf-8-sig"), ("utf-16", "utf-16"), ("utf-16", "utf-16-be")])
def test_a_file_has_one_byte_order_mark(step, tmp_path, ending, encoding, mark):
    """The first cell added got a second one, and so did the last old one."""
    path = tmp_path / f"out.csv{ending}"
    for end in ("", "\n"):
        text = "name,qty\nbolt,3" + end
        with pd.io.common.get_handle(path, "wb", compression="infer", is_text=False) as file:
            file.handle.write(("\ufeff" * (mark == "utf-16-be") + text).encode(mark))
        for _ in range(2):
            step("write_csv", dict(path=str(path), mode="append", encoding=encoding), T(name=["nut"], qty=[5]))
        assert pd.read_csv(path, encoding=encoding).values.tolist() == [["bolt", 3], ["nut", 5], ["nut", 5]]


@pytest.mark.parametrize("ending", ["gz", "bz2", "xz"])
def test_a_packed_file_without_a_line_end(step, tmp_path, ending):
    import importlib
    pack = importlib.import_module({"gz": "gzip", "xz": "lzma"}.get(ending, ending))
    path = tmp_path / f"out.csv.{ending}"
    for held in (b"name,qty\nbolt,3", b"name,qty\nbolt,3\n"):
        path.write_bytes(pack.compress(held))
        step("write_csv", dict(path=str(path), mode="append"), T(name=["nut"], qty=[5]))
        assert pack.decompress(path.read_bytes()).split() == [b"name,qty", b"bolt,3", b"nut,5"]


@pytest.mark.parametrize("ending", ["zip", "tar", "tar.gz"])
def test_an_archive_takes_no_more_rows(step, tmp_path, ending):
    path = tmp_path / f"out.csv.{ending}"
    settings = dict(path=str(path), mode="append")
    step("write_csv", settings, T(name=["nut"]))
    held = path.read_bytes()
    with pytest.raises(ValueError, match=r"can't be added to out\.csv.*nothing was written.*\.csv\.gz"):
        step("write_csv", settings, T(name=["bolt"]))
    assert path.read_bytes() == held


@pytest.mark.parametrize("held", [
    "Log\nday,area\n1,N\n", "Log\nday,sales,cost\n1,100,60\n", "x\n" * 20 + "day,sales\n1,100\n",
    '"Log\nday,area\n1,N\n', 'day,area\n1,"N\n', 'day,"area\n1,N\n', 'Log\n"by Ann\nday,sales\n1,100\n'])
def test_headings_that_are_not_found_say_what_works(step, tmp_path, held):
    path = tmp_path / "book.csv"
    path.write_text(held)
    settings = dict(path=str(path), mode="append")
    with pytest.raises(ValueError, match="nothing was written.*With Write header off, the rows are added"):
        step("write_csv", settings, T(sales=[200], day=[2]))
    assert path.read_text() == held
    step("write_csv", {**settings, "header": False}, T(sales=[200], day=[2]))
    assert path.read_text() == held + "200,2\n"


ONE = pd.Timestamp("2026-01-05")


@pytest.mark.parametrize("names, settings", [
    (["a", NA], {}), ([NA, NA], {}), (["a", ""], {}), (["a", "a", "a.1"], {}),
    (["a", " a", "A"], {}), ([2025, "2025"], {}), ([ONE, dt.time(9, 30)], {}),
    ([ONE, "x"], dict(date_format="%d/%m/%Y")), (["a,b", 'say "x"', "c\nd"], {}),
    (["a", 2025], dict(quoting="nonnumeric")), (["a", "b"], dict(quoting="none")),
    (["a", NA], dict(index=True)), (["a;b", "c"], dict(sep=";")),
    (["a,b", "c"], dict(sep="\\t")), (["Größe", "é"], dict(encoding="cp1252")),
    (["Größe", "é"], dict(encoding="utf-8-sig")), (["a", "b"], dict(encoding="utf-16")),
])
def test_a_file_of_its_own_always_takes_more(step, tmp_path, names, settings):
    path = tmp_path / "book.csv"
    settings = dict(path=str(path), mode="append", **settings)
    table = pd.DataFrame([[n + 1 for n in range(len(names))]],
                         columns=pd.Index(names, dtype=object))
    step("write_csv", settings, table)
    once = path.read_bytes()
    step("write_csv", settings, table)
    twice = path.read_bytes()
    assert twice.startswith(once)
    text = twice.decode(settings.get("encoding", "utf-8")).replace("\ufeff", "")
    row = text.splitlines()[-1]
    assert row and text.splitlines().count(row) == 2


@pytest.mark.parametrize("columns, held, added", [
    ([1, 2], "5,4\n2,1\n", True), ([1, 2], "2,1\n5,4\n", True), ([0, 2], "9,9\n2,0\n", True),
    ([1, 2, 3], "3,1,2\n", True), ([1, 2], "1,2\n5,4\n", True), ([5, 6], "4,5\n7,8\n", False),
    ([2025, 2026], "2026,2025\n7,8\n", False), ([2025, 2026], "Sales\n2026,2025\n7,8\n", False)])
def test_columns_with_numbers_for_headings(step, tmp_path, columns, held, added):
    """Of an answer without headings, some of its columns: a row 2,1 in the
    file is no heading for them. Weeks and years are."""
    path = tmp_path / "book.csv"
    path.write_text(held)
    table = pd.DataFrame([[10 * n for n in range(1, len(columns) + 1)]], columns=columns)
    if added:
        step("write_csv", dict(path=str(path), mode="append"), table)
        assert path.read_text() == held + ",".join(map(str, table.iloc[0])) + "\n"
    elif columns[0] > 1900:
        step("write_csv", dict(path=str(path), mode="append"), table)
        assert path.read_text() == held + "20,10\n"
    else:
        with pytest.raises(ValueError, match="nothing was written"):
            step("write_csv", dict(path=str(path), mode="append"), table)
        assert path.read_text() == held


def test_a_file_with_another_separator(step, tmp_path):
    path = tmp_path / "book.csv"
    path.write_text("item;qty\nnut;3\n")
    settings = dict(path=str(path), mode="append")
    with pytest.raises(ValueError, match="another separator.*nothing was written. Set Separator to ;$"):
        step("write_csv", settings, T(qty=[4], item=["bolt"]))
    step("write_csv", settings | {"sep": ";"}, T(qty=[4], item=["bolt"]))
    assert path.read_text() == "item;qty\nnut;3\nbolt;4\n"


@pytest.mark.parametrize("names, heading, fits", [
    ("Shop", "Customer", False), (None, "Date", False), ("Shop", "shop", True), ("Shop", "", True), (None, "", True)])
def test_the_heading_over_the_row_names(step, tmp_path, names, heading, fits):
    path = tmp_path / "book.csv"
    path.write_text(held := f"{heading},sales\nx,5\n")
    table = pd.DataFrame({"sales": [7]}, index=pd.Index(["S1"], name=names))
    settings = dict(path=str(path), mode="append", index=True)
    if fits:
        step("write_csv", settings, table)
        assert path.read_text() == held + "S1,7\n"
    else:
        with pytest.raises(ValueError, match=f"'{heading}' over the column.*nothing was written"):
            step("write_csv", settings, table)
        assert path.read_text() == held


@pytest.mark.parametrize("held, index, fits", [
    ("Nr,shop,sales\n0,N,5\n", None, True), ("Sales of 2026\nNr,shop,sales\n0,N,5\n1,S,6\n", None, True),
    ("Nr,shop,sales\n1,N,5\n\n2,S,6\n", None, True), ("Discount,shop,sales\n0,N,5\n0,S,6\n", None, False),
    ("Amount,shop,sales\n250,N,5\n120,S,6\n", None, False), ("Year,shop,sales\n2025,N,5\n", None, False),
    ("Customer,shop,sales\n1001,N,5\n", ["North"], False), ("Nr,shop,sales\n0,N,5\n", ["North"], False),
    ("Nr,shop,sales\n0,N,5\n", [2.5], False)])
def test_row_numbers_go_under_the_heading_that_the_file_has(step, tmp_path, held, index, fits):
    path = tmp_path / "book.csv"
    path.write_text(held)
    table = pd.DataFrame({"shop": ["S"], "sales": [7]}, index=index)
    settings = dict(path=str(path), mode="append", index=True)
    if fits:
        step("write_csv", settings, table)
        assert path.read_text() == held + "0,S,7\n"
    else:
        with pytest.raises(ValueError, match="over the column where the row names go.*nothing was written"):
            step("write_csv", settings, table)
        assert path.read_text() == held


def test_weeks_in_another_order(step, tmp_path):
    path = tmp_path / "book.csv"
    path.write_text(held := "7,6,5\n70,60,50\n")
    step("write_csv", dict(path=str(path), mode="append"), pd.DataFrame([[1, 2, 3]], columns=[5, 6, 7]))
    assert path.read_text() == held + "3,2,1\n"


def test_row_numbers_need_a_column_of_their_own(step, tmp_path):
    path = tmp_path / "book.csv"
    path.write_text("day,sales\n1,100\n")
    settings = dict(path=str(path), mode="append", index=True)
    with pytest.raises(ValueError, match="no column for the row numbers.*Turn off Write index"):
        step("write_csv", settings, T(day=[2], sales=[200]))
    path.write_text(",day,sales\n0,1,100\n")
    step("write_csv", settings, T(sales=[200], day=[2]))
    assert path.read_text().split() == [",day,sales", "0,1,100", "0,2,200"]
