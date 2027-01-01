"""One value as a cell of an Excel file, and what is said of the values that
can't go in as they are (core/excel_cells.py)."""
import datetime as dt
import decimal
import io
import random
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from flograph.core.excel_cells import (
    MAX_TEXT, Notes, cell, excel_format, has_long_numbers, missing,
    plain_numbers, put, ready, sheet_name)


def of(value, **how):
    return cell(value, Notes(), "x", **how)


@pytest.mark.parametrize("value, written", [
    (None, None), (float("nan"), None), (pd.NA, None), (pd.NaT, None),
    (decimal.Decimal("NaN"), None),
    (True, True), (np.bool_(False), False),
    (7, 7), (np.int64(7), 7), (np.uint8(7), 7), (1.5, 1.5),
    (np.float32(0.5), 0.5), (decimal.Decimal("12.30"), 12.3),
    (np.float32(1.1), 1.1), (np.datetime64("NaT"), None),
])
def test_numbers_and_ticks_stay_what_they_are(value, written):
    got, _, text = of(value)
    assert got == written and type(got) is type(written)
    assert not text


@pytest.mark.parametrize("value", [
    "=1+1", "+1", "-1", "@name", "#N/A", "007", "1,234.50", "", "two\nlines"])
def test_text_stays_text(value):
    assert of(value) == (value, None, True)


@pytest.mark.parametrize("value, written", [
    (float("inf"), "inf"), (["a", 1], "['a', 1]"),
    (pd.Period("2026-01"), "2026-01"),
    (dt.date(1899, 12, 31), "1899-12-31"),
    (pd.Timestamp("1850-06-01 10:30"), "1850-06-01 10:30:00"),
    (dt.timedelta(seconds=-5), "-1 day, 23:59:55")])
def test_what_excel_has_no_kind_for_goes_as_text(value, written):
    got, _, text = of(value)
    assert text and got == written


@pytest.mark.parametrize("value, form", [
    (pd.Timestamp("2026-12-26"), "yyyy-mm-dd"),
    (dt.date(2026, 12, 26), "yyyy-mm-dd"),
    (pd.Timestamp("2026-12-26 07:02"), "yyyy-mm-dd hh:mm:ss"),
    (dt.time(7, 2), "hh:mm:ss"),
    (pd.Timedelta("30:15:00"), "[h]:mm:ss")])
def test_dates_and_times_are_dates_and_times(value, form):
    got, given, text = of(value)
    assert given == form and not text
    assert pd.Timedelta(got) == value if isinstance(value, pd.Timedelta) \
        else got == value


def test_a_long_number_keeps_every_digit_and_is_named():
    notes = Notes()
    assert cell(1234567890123456789, notes, "id")[0] == "1234567890123456789"
    assert notes.lines() == [
        'Long numbers in "id" went as text: Excel keeps only 15 digits.']
    # these have no more digits than it keeps
    assert cell(10 ** 18, Notes(), "id") == (10 ** 18, None, False)
    assert cell(123456789012345, Notes(), "id")[2] is False


def test_the_short_numbers_beside_long_ones_go_as_text_too():
    """Or a lookup in Excel finds half of the column."""
    ids = pd.Series([12, 1234567890123456789])
    assert has_long_numbers(ids)
    assert not has_long_numbers(pd.Series([12, 10 ** 18]))
    assert has_long_numbers(pd.Series([None, 1234567890123456789], dtype="Int64"))
    assert has_long_numbers(pd.Series(["a", 1234567890123456789], dtype=object))
    assert not has_long_numbers(pd.Series(["1234567890123456789"]))
    assert not has_long_numbers(pd.Series([1.5, 2e300]))
    assert not has_long_numbers(pd.Series([], dtype="int64"))
    assert of(12, whole_as_text=True) == ("12", "@", True)
    assert of(1.5, whole_as_text=True)[0] == 1.5


def test_what_does_not_fit_is_named():
    notes = Notes()
    long, _, _ = cell("x" * (MAX_TEXT + 5), notes, "remarks")
    assert len(long) == MAX_TEXT
    assert cell("a\x07b", notes, "remarks")[0] == "ab"
    when, _, _ = cell(pd.Timestamp("2026-07-01 09:00", tz="Europe/London"),
                      notes, "when")
    assert when == dt.datetime(2026, 7, 1, 9)           # as it read there
    cell(dt.date(1850, 1, 1), notes, "born")
    assert notes.lines() == [
        'Text in "remarks" was cut to 32,767 characters, the most a cell of '
        'Excel holds.',
        'Characters that Excel can\'t hold were left out of "remarks".',
        'Times in "when" went without their time zone, which Excel has no '
        'place for.',
        'Dates before March 1900 in "born" went as text, which is all Excel '
        'can do with them.']


def test_many_columns_are_named_in_one_line():
    notes = Notes()
    for name in "abcdef":
        cell(1234567890123456789, notes, name)
    assert notes.lines() == ['Long numbers in "a", "b", "c" and 3 other '
                             'columns went as text: Excel keeps only 15 '
                             'digits.']


@pytest.mark.parametrize("spec, form", [
    ("$,.2f", '"$"#,##0.00'), ("£,.0f", '"£"#,##0'), (",.1f", "#,##0.0"),
    (".2f", "0.00"), (".1%", "0.0%"), ("+.1f", "+0.0;-0.0;+0.0"),
    (".2e", "0.00E+00"), ("", None), ("g", None), ("d", None),
    (".3", None), ("nonsense", None), ("08.2f", None)])
def test_a_rules_number_format_is_excels(spec, form):
    assert excel_format(spec) == form


def test_only_commas_is_excels_for_whole_numbers():
    """Excel would leave the point standing behind 1,234. for the others."""
    assert excel_format(",") is None
    assert excel_format(",", whole=True) == "#,##0"


@pytest.mark.parametrize("values, are", [
    (["1", "2.5", None, " 3 "], True), (["1,200", "15"], True),
    (["007", "1"], False), (["1", "north"], False), ([None, None], False),
    ([1, 2], False), ([], False)])
def test_a_column_of_numbers_held_as_text_is_known(values, are):
    assert plain_numbers(pd.Series(values, dtype=object)) is are


# ------------------------------------------------------- in an openpyxl cell

def saved(*values):
    """What `put` leaves in a file, as (kind, value) of each cell in it."""
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    for i, value in enumerate(values, 1):
        put(book.active.cell(1, i), value, Notes())
    file = io.BytesIO()
    book.save(file)
    file.seek(0)
    return list(openpyxl.load_workbook(file).active[1])


def test_no_text_becomes_a_formula_or_an_error():
    texts = ["=1+1", "+1", "-1", "@x", "#N/A", "#REF!", "007"]
    cells = saved(*texts)
    assert [c.value for c in cells] == texts
    assert {c.data_type for c in cells} == {"s"}
    # or going into the cell and out of it again would make it one
    assert [bool(c.quotePrefix) for c in cells] == [
        True, True, True, True, True, True, False]


def test_a_number_format_goes_on_numbers_only():
    openpyxl = pytest.importorskip("openpyxl")
    sheet = openpyxl.Workbook().active
    for i, value in enumerate([1.5, "n/a", True, dt.date(2026, 1, 2)], 1):
        put(sheet.cell(1, i), value, Notes(), number_format="0.00")
    assert [c.number_format for c in sheet[1]] == [
        "0.00", "General", "General", "yyyy-mm-dd"]


# ---------------------------------------- account numbers, whatever holds them

#: name: what holds a whole number there
HOLDS = {
    "Int64": lambda ids: pd.array(ids, "Int64"),
    "object": lambda ids: np.array(ids, dtype=object),
    "category": lambda ids: pd.Categorical(ids),
    "Decimal": lambda ids: np.array(
        [i and decimal.Decimal(i) for i in ids], dtype=object),
    "float64": lambda ids: np.array(ids, dtype=float),
    "Float64": lambda ids: pd.array(np.array(ids, dtype=float), "Float64"),
    "float in object": lambda ids: np.array(
        [i and float(i) for i in ids], dtype=object),
    "int64 in pyarrow": lambda ids: _in_arrow(ids, "int64"),
    "decimal in pyarrow": lambda ids: _in_arrow(
        [i and decimal.Decimal(i) for i in ids], "decimal128", 20, 0),
    "float64 in pyarrow": lambda ids: _in_arrow(
        [i and float(i) for i in ids], "float64"),
}


def _in_arrow(cells, kind, *args):
    pa = pytest.importorskip("pyarrow")
    return pd.array(cells, pd.ArrowDtype(getattr(pa, kind)(*args)))


def account_numbers(held: str) -> tuple[pd.DataFrame, list]:
    """A column of some hundred with a gap, as a join leaves them, and what
    has to be in the file. A float has an even one for the longest of them."""
    draw = random.Random(16)
    ids = [draw.randrange(10 ** 15, 10 ** 16) for _ in range(300)]
    ids[7], ids[8] = None, 12
    return pd.DataFrame({"account": HOLDS[held](ids)}), [
        i and str(int(float(i)) if "loat" in held else i) for i in ids]


@pytest.mark.parametrize("held", HOLDS)
def test_account_numbers_beside_a_gap_keep_their_digits(held):
    frame, written = account_numbers(held)
    notes, ids = Notes(), frame["account"]
    assert has_long_numbers(ids)
    assert [cell(value, notes, "account", True)[0] for value in ids] \
        == written
    assert notes.lines("long")
    assert bool(notes.lines("worn")) == ("loat" in held)
    assert [None if missing(value) else value
            for value in ready(frame, Notes())["account"]] == written


# ------------------------------------------- a table for pandas to write out

@pytest.mark.parametrize("value", [
    ["a", None], [], (1, 2), {"a": 1}, {1}, np.array([1, 2]), np.array([]),
    np.array([[1.0, np.nan]]), pd.Series([1, None]), "", 0, False])
def test_a_cell_with_several_values_in_it_is_not_empty(value):
    assert missing(value) is False
    assert of(value)[0] is not None


@pytest.mark.parametrize("values", [
    [1234567890123456.5, 1.0], [1234567890123456.0, 0.5], [7.0, None],
    [2e20, 1.0], [1234567890123456.0, float("inf")], [None, float("nan")],
    [5.972168494074286e24, 1.0]])
def test_amounts_are_no_account_numbers(values):
    assert not has_long_numbers(pd.Series(values, dtype=float))
    assert not has_long_numbers(pd.Series(values, dtype=object))


def test_a_number_that_never_had_so_many_digits_is_none_either():
    short = pd.Series([1234567890123456, 1], dtype="float32")
    assert not has_long_numbers(short)
    pa = pytest.importorskip("pyarrow")
    assert not has_long_numbers(short.astype(pd.ArrowDtype(pa.float32())))
    # what pyarrow has for "no number" is no gap to pandas
    odd = pd.arrays.ArrowExtensionArray(
        pa.array([1234567890123456.0, float("nan")], from_pandas=False))
    assert has_long_numbers(pd.Series(odd))


def test_an_amount_with_more_digits_than_excel_keeps_is_named():
    notes = Notes()
    long = decimal.Decimal("1234567890123456.78")
    assert cell(long, notes, "paid") == (float(long), None, False)
    assert cell(decimal.Decimal("1234567890.12"), notes, "small")[0] \
        == 1234567890.12
    assert notes.lines() == [
        'Large numbers in "paid" are rounded: Excel keeps only 15 digits.']


@pytest.mark.parametrize("value", [
    pd.Timestamp("2026-01-31 23:59:59.999999999"),
    dt.datetime(2026, 1, 31, 23, 59, 59, 999999), dt.time(23, 59, 59, 999999)])
def test_the_last_moment_of_a_day_stays_in_that_day(value):
    import openpyxl
    book = openpyxl.Workbook()
    put(book.active["A1"], value, Notes())
    file = io.BytesIO()
    book.save(file)
    back = openpyxl.load_workbook(file).active["A1"].value
    assert back == value.replace(**{
        "microsecond": 0, **({"nanosecond": 0} if hasattr(
            value, "nanosecond") else {})})


def test_what_the_file_format_has_no_place_for_is_left_out():
    notes = Notes()
    odd = "a\x00b\ufffec\uffffd\ud800e"
    assert cell(odd, notes, "x")[0] == "abcde"
    assert notes.lines("odd")
    assert sheet_name(odd, set()) == "abcde"


def test_a_long_text_is_not_cut_through_an_emoji():
    """It counts as two characters there."""
    notes = Notes()
    assert cell("🙂" * (MAX_TEXT // 2), notes, "x")[0] \
        == "🙂" * (MAX_TEXT // 2)
    assert not notes.lines()
    assert cell("x" + "🙂" * MAX_TEXT, notes, "x")[0] \
        == "x" + "🙂" * ((MAX_TEXT - 1) // 2)
    assert notes.lines("cut")


@pytest.mark.parametrize("title, name", [
    ("'Sales'", "Sales"), ("' Sales '", "Sales"), ("'", "Table"),
    ("Sales of the northern region b's rest", "Sales of the northern region b"),
    ("Sales by region and by town b's rest", "Sales by region and by town b's"),
    ("🙂" * 20, "🙂" * 15)])
def test_a_sheet_has_a_name_excel_takes(title, name):
    taken = set()
    assert sheet_name(title, taken) == name
    again = sheet_name(title, taken)
    assert again.endswith(" (2)") and again[:1] != "'"
    assert len(again.encode("utf-16-le")) <= 2 * 31


def test_ready_leaves_a_table_alone_that_can_go_as_it_is():
    frame = pd.DataFrame({"a": [1, 2], "b": ["x", None], "c": [1.5, 2.5],
                          "d": pd.to_datetime(["2026-01-01", None])})
    notes = Notes()
    assert ready(frame, notes) is frame
    assert not notes.lines()


def test_ready_changes_what_excel_would_and_never_the_table():
    frame = pd.DataFrame({
        "id": [1, 1234567890123456789], "n": [1, 2],
        "when": pd.to_datetime(["2026-07-01 09:00", None]).tz_localize(
            "Europe/London"),
        "note": ["a\x07b", "fine"], "both": ["x", 5],
        "list": [[1], np.array([1, 2])]})
    before, notes = frame.copy(), Notes()
    out = ready(frame, notes)
    pd.testing.assert_frame_equal(frame, before)
    assert out["list"].iloc[1] is frame["list"].iloc[1]
    assert list(out["id"]) == ["1", "1234567890123456789"]
    assert out["when"].iloc[0] == pd.Timestamp("2026-07-01 09:00")
    assert out["when"].isna().iloc[1]
    assert list(out["note"]) == ["ab", "fine"]
    assert list(out["both"]) == ["x", 5]
    assert out["n"].dtype == frame["n"].dtype
    assert len(notes.lines()) == 3


def test_ready_has_early_dates_written_out():
    """As a number they are below zero, which Excel shows as ########."""
    frame = pd.DataFrame({"born": pd.to_datetime(
        ["1850-06-01", "1990-06-01", None])})
    born = ready(frame, Notes())["born"]
    assert born.iloc[0] == "1850-06-01"
    assert born.iloc[1] == pd.Timestamp("1990-06-01") and pd.isna(born.iloc[2])


def test_ready_goes_over_row_labels_when_they_are_written():
    frame = pd.DataFrame({"n": [1]}, index=pd.Index(
        [1234567890123456789], name="id"))
    assert ready(frame, Notes()) is frame
    out = ready(frame, Notes(), index=True)
    assert list(out.index) == ["1234567890123456789"]
    assert out.index.name == "id" and list(frame.index) != list(out.index)
    two = frame.set_index(pd.MultiIndex.from_tuples(
        [("a", 1234567890123456789)], names=["x", "id"]))
    assert list(ready(two, Notes(), index=True).index) == [
        ("a", "1234567890123456789")]


def test_ready_takes_two_columns_of_one_name():
    frame = pd.DataFrame([[1234567890123456789, 1]], columns=["a", "a"])
    out = ready(frame, Notes())
    assert out.iloc[0].tolist() == ["1234567890123456789", 1]


def test_it_is_read_without_pandas_qt_or_openpyxl():
    said = subprocess.run(
        [sys.executable, "-c", "import sys, flograph.core.excel_cells\n"
         "print([m for m in ('pandas', 'PySide6', 'openpyxl') "
         "if m in sys.modules])"], capture_output=True, text=True)
    assert said.stdout.strip() == "[]", said.stderr
