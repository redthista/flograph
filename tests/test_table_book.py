"""A table saved as Excel is the table on the page (core/table_book.py,
PandasModel.on_show): the same rows, columns, order, groups, totals, formats
and colours, with the real values in the cells, and no trace of what the page
hides."""
import datetime as dt
import glob
import io
import math
import os
import re
import tempfile
import zipfile
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest
from PySide6.QtCore import Qt

from flograph.core import table_book
from flograph.core.table_book import NotWritten, OnShow, TooBig, book
from flograph.core.table_format import paper_tint, style_payload
from flograph.ui.inspector.pandas_model import styled_model
from tests.test_excel_cells import HOLDS, account_numbers

openpyxl = pytest.importorskip("openpyxl")
pytestmark = pytest.mark.usefixtures("qapp")

HIDDEN = "KEEP-THIS-TO-YOURSELF"


def sales(rows: int = 60) -> pd.DataFrame:
    chance = np.random.default_rng(1)
    frame = pd.DataFrame({
        "region": chance.choice(["North", "South", "West"], rows),
        "city": chance.choice(["Ayr", "Bath"], rows),
        "code": [f"{i:03d}" for i in range(rows)],
        "note": [["=1+1", "@cmd", "#N/A", "-5 kg"][i % 4]
                 for i in range(rows)],
        "day": pd.date_range("2026-01-01", periods=rows),
        "revenue": chance.normal(1000, 400, rows).round(3),
        "cost": chance.normal(800, 100, rows),
        "share": chance.random(rows),
        "units": chance.integers(1, 99, rows),
        "id": [12345678901234567 + i for i in range(rows)],
        "margin": [f"{HIDDEN}-{i}" for i in range(rows)]})
    frame.loc[3, "revenue"] = np.nan
    return frame


def shown(frame, rules: str = "", **settings):
    """The model behind a Show Table with these settings."""
    return styled_model(frame, style_payload(
        {"format_rules": rules, "row_index": False, **settings}))


def opened(*models, about=(), **how):
    """(the workbook read back, the Book), of tables called T1, T2, …"""
    made = book([m if isinstance(m, OnShow) else m.on_show(f"T{i}", **how)
                 for i, m in enumerate(models, 1)], about)
    return openpyxl.load_workbook(io.BytesIO(made.content)), made


def saved(model, **how):
    return opened(model, **how)[0].worksheets[0]


def column(sheet, heading, row=1):
    at = [c.value for c in sheet[row]].index(heading)
    return [r[at] for r in sheet.iter_rows(min_row=row + 1)]


def assert_same(model, sheet):
    """Every cell the reader sees is in the file as what it is, and no more
    of them than that are in sight there."""
    while model.canFetchMore():
        model.fetchMore()
    first = int(re.sub(r"\D", "", sheet.freeze_panes))
    above, rows = ([r for r in some if not sheet.row_dimensions[r].hidden]
                   for some in (range(1, first - 1),
                                range(first, sheet.max_row + 1)))
    assert len(above) == (model.headings().depth if model.has_headings()
                          else 0)
    folded = set()
    for letter, size in sheet.column_dimensions.items():
        if size.hidden:         # one entry may stand for several columns
            folded.update(range(size.min, size.max + 1))
    across = [c for c in range(1, sheet.max_column + 1) if c not in folded]
    assert (len(rows), len(across)) == (model.rowCount(), model.columnCount())
    for i, c in enumerate(across):
        assert sheet.cell(first - 1, c).value == model.headerData(
            i, Qt.Horizontal)
    for r, row in enumerate(rows):
        for i, c in enumerate(across):
            index = model.index(r, i)
            seen, cell = index.data(Qt.EditRole), sheet.cell(row, c)
            if i < model.lead_columns():
                text = (index.data() or "").strip(" ▾▸").rpartition("  (")
                assert (cell.value or "").strip() == (text[0] or text[2])
            elif seen in (None, "") or cell.value is None:
                assert cell.value is None and seen in (None, "", "nan", "NaN")
            elif isinstance(cell.value, (int, float)):
                assert math.isclose(cell.value, float(seen), rel_tol=1e-12)
            else:
                assert str(cell.value) == str(seen)
            ground = index.data(Qt.BackgroundRole)
            assert (cell.fill.fill_type and cell.fill.start_color.rgb[2:]) \
                == (ground and paper_tint(ground.name())[1:].upper())


GROUPED = dict(mode="grouped", group_by="region, city", totals="sum",
               subtotals="on the group row", groups_start="outer level open")
RULES = """revenue format $,.2f
share format .1%
revenue < 700 => bg red, bold
units bar blue
cost scale green
region = North => row amber
hide margin
"""


@pytest.mark.parametrize("rules, settings", [
    ("", {}),
    (RULES, {}),
    (RULES, {"sort": "revenue", "sort_dir": "descending"}),
    (RULES, {"totals": "sum"}),
    (RULES, {**GROUPED}),
    (RULES, {**GROUPED, "groups_start": "folded", "sort": "units"}),
    (RULES, {**GROUPED, "subtotals": "under the group"}),
    (RULES, {**GROUPED, "subtotals": "both", "groups_start": "open"}),
    ("revenue, cost heading \"Money\" sum\nhide margin", {}),
    ("revenue, cost heading \"Money\" folded sum\nhide margin", {}),
    ("revenue heading \"All › In\"\ncost heading \"All › Out\"\n"
     "heading \"All\" folded average\nhide margin", {"totals": "sum"}),
    ("revenue, cost heading \"Money\" folded", {"hide": "margin"}),
    ("revenue, cost heading \"Money\" folded keep cost", {"hide": "margin"}),
    ("", {"show": "units, region"}),
])
def test_the_file_is_the_table_on_the_page(rules, settings):
    model = shown(sales(), rules, **settings)
    sheet = saved(model)
    assert_same(model, sheet)
    if "margin" in rules or "margin" in str(settings.get("hide")):
        assert HIDDEN not in str(list(sheet.values))


def test_what_the_reader_folded_and_sorted_goes_along():
    model = shown(sales(), RULES + 'revenue, cost heading "Money" sum',
                  **GROUPED)
    west = next(r for r in range(model.rowCount())
                if (s := model.special_at(r)) and s.label == "West")
    assert model.toggle_group(west)
    model.toggle_heading(("Money",))
    model.sort(model.columnCount() - 1, Qt.DescendingOrder)
    sheet = saved(model)
    assert_same(model, sheet)
    # there, and folded away
    rows = [r for r in sheet.row_dimensions.values() if r.hidden]
    assert rows and all(r.outlineLevel for r in rows)
    assert any(c.hidden and c.outlineLevel
               for c in sheet.column_dimensions.values())
    assert sheet.sheet_properties.outlinePr.summaryBelow is False


def test_a_matrix_keeps_its_headings():
    from flograph.core.matrix import build_matrix
    made = build_matrix(sales(), ["region"], ["city"], ["revenue", "cost"],
                        style=style_payload({"row_index": False}),
                        totals=True)
    model = styled_model(made.frame, made.style)
    sheet = saved(model)
    assert_same(model, sheet)
    assert model.has_headings() and sheet.merged_cells.ranges


def test_a_hidden_column_is_nowhere_in_the_file():
    for hide in ({"hide": "margin"}, {"show": "region, revenue"}):
        for more in ({}, GROUPED):
            _, made = opened(shown(sales(), 'cost if margin = "x" => bold',
                                   **hide, **more))
            with zipfile.ZipFile(io.BytesIO(made.content)) as parts:
                for name in parts.namelist():
                    text = parts.read(name).decode("utf-8", "replace")
                    assert HIDDEN not in text and "margin" not in text, name


def test_nothing_in_a_cell_is_a_formula_or_an_error():
    frame = pd.DataFrame({"=1+1": ["=1+1", "+1", "-1", "@x", "#N/A", "#REF!",
                                   '=HYPERLINK("http://example.org")']})
    _, made = opened(shown(frame, totals="count"))
    with zipfile.ZipFile(io.BytesIO(made.content)) as parts:
        cells = b"".join(parts.read(n) for n in parts.namelist()
                         if "worksheets" in n)
    assert b"<f>" not in cells and b't="e"' not in cells
    assert cells.count(b"HYPERLINK") == 1


def test_values_are_the_real_ones_under_the_formats_shown():
    model = shown(sales(), "revenue format $,.2f\nshare format .1%\n"
                  "units format ,", totals="sum")
    sheet = saved(model)
    money = column(sheet, "revenue")
    assert {c.number_format for c in money[:3] + money[-1:]} == {
        '"$"#,##0.00'}
    assert money[0].value == sales()["revenue"][0]
    assert money[-1].value == pytest.approx(sales()["revenue"].sum())
    assert column(sheet, "share")[0].number_format == "0.0%"
    assert column(sheet, "units")[0].number_format == "#,##0"
    day = column(sheet, "day")[0]
    assert day.is_date and day.number_format == "yyyy-mm-dd"
    assert column(sheet, "code")[7].value == "007"


def test_a_column_with_a_time_anywhere_shows_it_everywhere():
    frame = pd.DataFrame({"at": pd.to_datetime(
        ["2026-01-01 00:00", "2026-01-01 09:30"])})
    assert {c.number_format for c in column(saved(shown(frame)), "at")} == {
        "yyyy-mm-dd hh:mm:ss"}


def test_a_chart_in_a_cell_becomes_the_latest_number():
    frame = pd.DataFrame({"shop": ["a", "b"], "jan": [1, 2], "feb": [3, 4]})
    model = shown(frame, "trend spark from jan, feb hide")
    book_, made = opened(model)
    sheet = book_.worksheets[0]
    assert [c.value for c in sheet[1]] == ["shop", "trend (latest)"]
    assert [c.value for c in column(sheet, "trend (latest)")] == [3, 4]
    said = " ".join(str(v) for row in book_["About"].values for v in row)
    assert 'charts in "trend" are left out' in said


def test_a_label_and_the_row_labels_are_what_the_header_says():
    frame = pd.DataFrame({"n": [1, 2]}, index=pd.Index([2025, 2026],
                                                       name="year"))
    model = shown(frame, 'n label "Orders"', row_index=True, totals="sum")
    sheet = saved(model, labels=True)
    assert [c.value for c in sheet[1]] == ["year", "Orders"]
    assert [list(r) for r in sheet.iter_rows(min_row=2, values_only=True)] \
        == [[2025, 1], [2026, 2], ["Total", 3]]
    assert [c.value for c in saved(model)[1]] == ["Orders"]


def test_two_columns_of_one_name_and_names_that_are_numbers():
    frame = pd.DataFrame([[1, 2, "x"], [3, 4, "y"]], columns=["a", "a", 5])
    model = shown(frame, "a scale green\n5 = x => bg red")
    sheet = saved(model)
    assert_same(model, sheet)
    assert [c.value for c in sheet[1]] == ["a", "a", "5"]
    assert sheet["A3"].fill.fill_type and sheet["C2"].fill.fill_type


def test_a_table_without_rows_has_its_headings():
    model = shown(sales().head(0), RULES, **GROUPED)
    sheet = saved(model)
    assert sheet.max_row <= 2 and sheet["B1"].value == "code"


def test_rows_still_being_sorted_come_out_sorted(monkeypatch):
    """The page goes on in the old order until a thread has the new one."""
    from flograph.ui.inspector import pandas_model
    monkeypatch.setattr(pandas_model, "SORT_AT_ONCE_ROWS", 5)
    monkeypatch.setattr(pandas_model.PandasModel, "_work_aside",
                        lambda self: None, raising=True)
    model = shown(sales())
    model.sort(5, Qt.DescendingOrder)
    assert model.is_sorting()
    money = [c.value for c in column(saved(model), "revenue")]
    assert money[-1] is None
    assert money[:-1] == sorted(money[:-1], reverse=True)


def test_dates_as_text_are_read_as_the_flow_reads_them():
    frame = pd.DataFrame({"on": ["03/04/2026", "01/12/2026"]})
    on = shown(frame, "on total max").on_show("T")
    totals = []
    for order in ("day", "month"):
        on.date_order = order
        totals.append(saved(on)["A4"].value)
    assert totals == ["01/12/2026", "03/04/2026"]


# ------------------------------------------------- every kind of column

def _days(*days, **how):
    return [pd.Timestamp(year=2026, month=1, day=day, **how) for day in days]


def _arrow(kind, *args):
    """A column that pyarrow holds, as Read Parquet and a query give them."""
    pa = pytest.importorskip("pyarrow")
    return pd.ArrowDtype(getattr(pa, kind)(*args))


IDS = [1234567890123456, 1234567890123457, 12, 12]
MONEY = [Decimal("1.10"), Decimal("2.20"), Decimal("3.30"), Decimal("2.20")]
DATES = [dt.date(2026, 1, day) for day in (1, 2, 3, 2)]
TIMES = [dt.time(1, 2, second) for second in (1, 2, 3, 2)]
LASTS = [dt.timedelta(hours=hours) for hours in (1, 2, 30, 2)]
WORDS = ["a", "=b", "007", "#N/A"]

#: name: (four cells, what holds them)
KINDS = {
    **{kind: ([1, 2, 3, 2], kind) for kind in (
        "int64", "int8", "uint64", "Int64", "UInt8")},
    **{kind: ([1.5, 2.25, 3.0, 2.25], kind) for kind in (
        "float64", "float32", "Float64", "Float32", "Sparse[float]")},
    **{kind: ([True, False, True, True], kind) for kind in (
        "bool", "boolean", "object")},
    **{f"account numbers as {kind}": (IDS, kind) for kind in (
        "int64", "Int64", "float64", "Float64", "object")},
    "texts": (WORDS, None), "texts as object": (WORDS, "object"),
    "texts in Python": (WORDS, "string[python]"),
    "texts in pyarrow": (WORDS, lambda: _arrow("string")),
    "decimals": (MONEY, "object"),
    "decimals in pyarrow": (MONEY, lambda: _arrow("decimal128", 12, 2)),
    "account numbers in pyarrow": (
        [Decimal(i) for i in IDS], lambda: _arrow("decimal128", 20, 0)),
    "whole numbers in pyarrow": ([1, 2, 3, 2], lambda: _arrow("int64")),
    "numbers in pyarrow": ([1.5, 2.0, 3.0, 2.0], lambda: _arrow("float64")),
    "ticks in pyarrow": ([True, False, True, True], lambda: _arrow("bool_")),
    "dates": (DATES, "object"),
    "dates in pyarrow": (DATES, lambda: _arrow("date32")),
    "times": (TIMES, "object"),
    "times in pyarrow": (TIMES, lambda: _arrow("time64", "us")),
    "moments": (_days(1, 2, 3, 2, hour=12, minute=30), None),
    "moments to the nanosecond": (_days(1, 2, 3, 2), "datetime64[ns]"),
    "moments in pyarrow": (
        _days(1, 2, 3, 2, hour=7), lambda: _arrow("timestamp", "us")),
    "moments with a zone": (_days(1, 2, 3, 2, tz="Europe/Berlin"), None),
    "moments with a zone in pyarrow": (
        _days(1, 2, 3, 2, tz="Europe/Berlin"),
        lambda: _arrow("timestamp", "us", "Europe/Berlin")),
    "early dates": ([pd.Timestamp("1850-06-01")] * 4, None),
    "durations": (LASTS, "timedelta64[ns]"),
    "durations as object": (LASTS, "object"),
    "durations in pyarrow": (LASTS, lambda: _arrow("duration", "us")),
    "months": (list(pd.period_range("2026-01", periods=4, freq="M")), None),
    "ranges": (list(pd.interval_range(0, 4)), None),
    "a few texts": (WORDS, "category"), "a few numbers": (IDS, "category"),
    "a few dates": (_days(1, 2, 3, 2), "category"),
    "lists": ([[1, None], [], ["=a"], [3]], "object"),
    "lists in pyarrow": (
        [[1, None], [], [2], [3]], lambda: _arrow("list_", _int64())),
    "arrays": ([np.array([1, 2]), np.array([]), np.array([[1], [2]]),
                np.array([3])], "object"),
    "all sorts": (["a", 2, 3.5, dt.date(2026, 1, 2)], "object"),
    "bytes": ([b"=a", b"\xff", b"", b"a"], "object"),
    "nothing": ([None] * 4, "object"),
}


def _int64():
    import pyarrow as pa
    return pa.int64()


def _in_excel(value):
    """What somebody has to find in Excel for a value of a table."""
    if value is None or value is pd.NA or value is pd.NaT \
            or isinstance(value, (float, np.floating)) and value != value:
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, float, np.number, Decimal)):
        number = float(str(value))
        # an account number is no use without its last digit
        return str(int(value)) if number in map(float, IDS[:2]) else number
    if isinstance(value, (dt.datetime, dt.date)):
        value = pd.Timestamp(value).replace(tzinfo=None)
        return value.to_pydatetime() if value.year > 1899 \
            else str(value.date())
    if isinstance(value, (dt.time, dt.timedelta)):
        return value
    return str(value) or None


def _is_there(value, cell, name):
    wanted, found = _in_excel(value), cell.value
    if (name.startswith("account numbers") or name == "a few numbers") \
            and wanted is not None and float(wanted).is_integer():
        # and the short ones beside them go the same way
        wanted, found = str(int(float(wanted))), str(found)
    if isinstance(wanted, float):
        wanted = pytest.approx(wanted, rel=1e-14)
    assert found == wanted, (value, cell.value)
    assert cell.data_type not in ("f", "e")


@pytest.mark.parametrize("gap", [False, True], ids=["", "with a gap"])
@pytest.mark.parametrize("name", KINDS)
def test_every_kind_of_column_goes_as_what_it_is(name, gap):
    """Plain, with totals, in groups and as the values of a matrix."""
    from flograph.core.matrix import build_matrix

    cells, kind = KINDS[name]
    if gap and kind in ("int64", "int8", "uint64", "bool"):
        pytest.skip("it holds no gap")
    made = pd.Series([cells[0], None, *cells[2:]] if gap else cells,
                     dtype=kind() if callable(kind) else kind)
    frame = pd.DataFrame({"g": ["x", "x", "y", "y"], "n": [1, 2, 3, 4]})
    frame["v"] = made
    values = list(made.array)
    for cell, value in zip(column(saved(shown(frame)), "v"), values):
        _is_there(value, cell, name)
    for how in ("sum", "average", "max", "count", "first"):
        for settings in ({}, dict(mode="grouped", group_by="g",
                                  subtotals="both")):
            model = shown(frame, totals=how, **settings)
            sheet, at, own = saved(model), column, 0
            while model.canFetchMore():
                model.fetchMore()
            cells = at(sheet, "v")
            assert len(cells) == model.rowCount()
            for row, cell in enumerate(cells):
                special = model.special_at(row)
                if special is None:
                    _is_there(values[own], cell, name)
                    own += 1
                elif special.kind != "total" or cell.value != "Total":
                    _is_there(special.values.get("v"), cell, name)
            assert own == len(values)
    if gap and name == "a few numbers":
        return              # which no matrix can be made of
    frame["n"] = [1, 2, 1, 2]
    matrix = build_matrix(frame, ["n"], ["g"], ["v"], agg="first")
    sheet = saved(styled_model(matrix.frame, matrix.style))
    first = int(re.sub(r"\D", "", sheet.freeze_panes))
    for row, (a, b) in enumerate(zip(values[:2], values[2:]), first):
        _is_there(a, sheet.cell(row, 2), name)
        _is_there(b, sheet.cell(row, 3), name)


@pytest.mark.parametrize("held", HOLDS)
def test_account_numbers_beside_a_gap_keep_their_digits(held):
    frame, written = account_numbers(held)
    book_, made = opened(shown(frame))
    assert [c.value for c in column(book_.worksheets[0], "account")] \
        == written
    assert made.said[0] == ('Long numbers in "account" went as text: Excel '
                            "keeps only 15 digits.")
    assert ["may have lost" in line for line in made.said[1:]] \
        == [True] * ("loat" in held)


# ----------------------------------------------------------- the Table step

def grid(**more):
    """The model behind a Table step."""
    from flograph.ui.spreadsheet.model import SheetModel
    return SheetModel({"version": 2, "columns": [
        {"name": "item", "type": "text"},
        {"name": "price", "type": "number", "total": "sum", "format": {
            "kind": "currency", "symbol": "£", "decimals": 2,
            "negative": "red_parens"}},
        {"name": "secret", "type": "text", "hidden": True},
        {"name": "due", "type": "date", "total": "max", "format": {
            "kind": "date", "pattern": "%-d %b %Y"}},
        {"name": "paid", "type": "bool", "total": "count"},
        {"name": "twice", "type": "auto"}], "rows": [
        ["=pears", "1.5", HIDDEN, "03/04/2026", "TRUE", "=B1*2"],
        ["007", "-2", HIDDEN, "2026-12-01", "", "=B2/0"],
        ["plums", "", HIDDEN, "soon", "no", "text"],
        ["figs", "4", HIDDEN, "", "", ""]], "totals": True, **more})


def rows_of(sheet, first=2):
    return [[c.value for c in row] for row in sheet.iter_rows(min_row=first)
            if not sheet.row_dimensions[row[0].row].hidden]


def test_a_table_step_goes_with_its_values_and_not_its_formulas():
    import datetime as dt
    book_, made = opened(grid())
    sheet = book_.worksheets[0]
    assert [c.value for c in sheet[1]] == [
        "item", "price", "due", "paid", "twice"]
    assert rows_of(sheet) == [
        ["#ERROR!", 1.5, dt.datetime(2026, 4, 3), True, 3],
        ["007", -2, dt.datetime(2026, 12, 1), False, "#DIV/0!"],
        ["plums", None, "soon", False, "text"],
        ["figs", 4, None, False, None],
        ["Total", 3.5, dt.datetime(2026, 12, 1), 2, None]]
    assert {c.data_type for row in sheet.iter_rows() for c in row} \
        <= {"s", "n", "d", "b"}
    assert [c.number_format for c in sheet[2]][1:3] == [
        '"£"#,##0.00;[Red]("£"#,##0.00)', "d\\ mmm\\ yyyy"]
    assert sheet["D6"].number_format == "General"       # a count is no date
    with zipfile.ZipFile(io.BytesIO(made.content)) as parts:
        assert not any(HIDDEN.encode() in parts.read(name)
                       for name in parts.namelist())


def test_a_table_steps_look_and_rules_and_dates_go_along():
    model = grid(styles=[[0, 0, {"b": True, "fill": "#fde68a"}],
                         [3, 0, {"color": "#ffffff", "align": "right"}]],
                 freeze={"rows": 1, "cols": 1})
    model.set_rules("price > 2 => bg red")
    model.set_date_order("month")
    sheet = saved(model)
    assert sheet["A2"].font.b and sheet["A2"].fill.start_color.rgb[2:] \
        == "FDE68A"
    assert sheet["A5"].alignment.horizontal == "right"
    assert sheet["A5"].font.color.rgb[2:] != "FFFFFF"   # on a white sheet
    assert [sheet.cell(r, 2).fill.fill_type for r in (2, 3, 4, 5)] == [
        None, None, None, "solid"]
    assert sheet["C2"].value.month == 3
    assert sheet.freeze_panes == "B3"


def test_rows_hidden_filtered_and_folded_in_a_table_step():
    model = grid(hidden_rows=[0], groups=[[1, 2]])
    model.set_folded(model.groups, True)
    sheet = openpyxl.load_workbook(io.BytesIO(book(
        [model.on_show("T", filtered={3})]).content)).worksheets[0]
    assert sheet.max_row == 4           # headings, two rows, the total
    assert [sheet.row_dimensions[r].hidden for r in (2, 3, 4)] == [
        True, True, False]
    assert sheet.row_dimensions[2].outlineLevel == 1
    # of the rows that are left, as the grid's own total is
    assert sheet["B4"].value == -2


def test_the_file_is_the_grid_as_it_was_asked_for():
    model = grid()
    on = model.on_show("T")
    model.set_cells((0, 0), [["changed", "99"]])
    assert rows_of(saved(on))[0][1] == 1.5


@pytest.mark.parametrize("fmt, form", [
    ({"kind": "number", "decimals": 0, "thousands": True}, "#,##0"),
    ({"kind": "number", "decimals": 1, "negative": "red"},
     "0.0;[Red]-0.0"),
    ({"kind": "number", "decimals": 0, "negative": "parens"}, "0;(0)"),
    ({"kind": "percent", "decimals": 1}, "0.0%"),
    ({"kind": "scientific", "decimals": 2}, "0.00E+00"),
    ({"kind": "date", "pattern": "%Y-%m-%d %H:%M"},
     "yyyy\\-mm\\-dd\\ hh\\:mm"),
    ({"kind": "date", "pattern": "%A, %-d %B %Y"},
     "dddd\\,\\ d\\ mmmm\\ yyyy"),
    ({"kind": "date", "pattern": "%j"}, None), ({"kind": "general"}, None)])
def test_a_grids_number_format_is_excels(fmt, form):
    from flograph.core.excel_cells import grid_format
    from flograph.core.sheet.numfmt import clean
    assert grid_format(clean(fmt)) == form


# ------------------------------------------------------- what is said of it

def test_what_went_in_another_way_is_said():
    frame = pd.DataFrame({"id": [12345678901234567, 3],
                          "amount": ["1,200", "15"], "code": ["007", "x"]})
    book_, made = opened(shown(frame, "code format q"))
    assert made.said == [
        'Long numbers in "id" went as text: Excel keeps only 15 digits.',
        'Numbers in "amount" are text in the table and stay text, which '
        "Excel doesn't add up."]
    assert (made.rows, made.columns) == (2, 3)
    about = [row for row in book_["About"].iter_rows(values_only=True)]
    assert ("Changed", made.said[0]) in about
    assert (None, made.said[1]) in about


def test_the_sheet_about_says_what_it_is_given():
    on = shown(sales()).on_show("Sales: by/region")
    on.about = [("Filtered", "Region: North"), ("Note", "=1+1")]
    book_, _ = opened(on, about=[("Page", "Board"), ("File", "sales.flograph")])
    assert book_.sheetnames == ["Sales byregion", "About"]
    about = dict(row for row in book_["About"].values if row[0])
    assert about["Page"] == "Board" and about["File"] == "sales.flograph"
    assert about["Table"] == "Sales: by/region"
    assert about["Filtered"] == "Region: North" and about["Note"] == "=1+1"
    assert about["Saved"].year >= 2026
    assert book_["About"]["B7"].data_type != "f"


def test_several_tables_are_a_sheet_each():
    models = [shown(sales(5)), shown(sales(7), RULES, sort="units")]
    on = [m.on_show("about") for m in models]
    on.append(shown(sales(4)).on_show("ABOUT " + "x" * 40))
    on.append(shown(sales(4)).on_show("ABOUT " + "x" * 50))
    book_, made = opened(*on)
    names = book_.sheetnames
    assert names[:2] == ["about (2)", "about (3)"] and names[-1] == "About"
    assert len(set(map(str.lower, names))) == 5
    assert all(len(name) <= 31 for name in names)
    assert_same(models[1], book_.worksheets[1])
    assert made.rows == 5 + 7 + 4 + 4


# ---------------------------------------------------- limits, Stop, leftovers

def parts():
    """openpyxl's own part files, one for each sheet."""
    return set(glob.glob(os.path.join(tempfile.gettempdir(), "openpyxl.*")))


@pytest.fixture
def own_temp(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


def test_a_table_too_large_is_refused_and_never_cut(monkeypatch, own_temp):
    monkeypatch.setattr(table_book, "MAX_ROWS", 50)
    with pytest.raises(TooBig, match='"T1" has 60 rows, and a sheet of Excel '
                                     'holds 49 below the headings'):
        opened(shown(sales()))
    monkeypatch.setattr(table_book, "MAX_ROWS", 61)
    opened(shown(sales()))
    monkeypatch.setattr(table_book, "MAX_COLUMNS", 3)
    with pytest.raises(TooBig, match="has 11 columns"):
        opened(shown(sales()))
    assert not parts()


def test_the_most_rows_there_can_be(monkeypatch):
    """A row for the headings and one for each level above them, and as many
    of the table as it says there are."""
    monkeypatch.setattr(table_book, "MAX_ROWS", 10)
    assert saved(shown(sales(9))).max_row == 10
    with pytest.raises(TooBig, match="has 10 rows.* holds 9 below"):
        opened(shown(sales(10)))
    assert saved(shown(sales(8), "units total sum")).max_row == 10
    with pytest.raises(TooBig, match="has 10 rows.* holds 9 below"):
        opened(shown(sales(9), "units total sum"))
    with pytest.raises(TooBig, match="has 9 rows.* holds 8 below"):
        opened(shown(sales(9), 'revenue, cost heading "Money"'))


def test_stop_ends_it_between_two_slices_and_leaves_nothing(own_temp):
    asked = []

    def stopped():
        asked.append(len(parts()))
        return len(asked) == 4

    tables = [shown(sales(900)).on_show("a"), shown(sales(900)).on_show("b")]
    assert book(tables, stopped=stopped) is None
    # a slice is a moment: it was asked again and again while there was a file
    assert len(asked) == 4 and asked[-1] == 1
    assert not parts()
    # and one that is not stopped cleans up after itself too
    assert book(tables).rows == 1800
    assert not parts()


def test_a_failure_leaves_nothing_either(own_temp):
    on = shown(sales()).on_show("a")
    on.columns[2].at = 99
    with pytest.raises(NotWritten) as why:
        book([shown(sales()).on_show("b"), on])
    assert 'Something in the column "code" of "a" can\'t go into' \
        in str(why.value)
    assert not parts()
