"""Dates written as text: one reader (core/dates.py), one order for a flow,
and the Table, whose grid, formulas and result read a Date column alike."""
import datetime as dt
import json
from decimal import Decimal

import pandas as pd
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QUndoStack

from flograph.core import Graph, dates
from flograph.core.dates import (DAY, MONTH, DateOrderError, NotDates,
                                 as_time)
from flograph.core.gantt import schedule
from flograph.core.script import compile_run
from flograph.core.sheet import (evaluate_sheet, normalize_date, parse_sheet,
                                 set_extra_date_formats, validate_cell)
from flograph.core.sheet.schema import typed_date
from flograph.core.table_sort import pandas_sort_key
from flograph.ui.canvas import NodeGraphScene
from flograph.ui.spreadsheet import SheetModel, SpreadsheetView
from flograph.ui.spreadsheet.binding import NodeSheetHost
from flograph.ui.spreadsheet.dialog import SheetEditorDialog

from tests.conftest import FakeContext


def shown(days):
    """A column of dates as text, the time only where there is one."""
    return ["" if pd.isna(d) else str(d).removesuffix(" 00:00:00")
            for d in days]


def read(cells, order=DAY, own="", ctx=None, **made):
    with dates.using(order):
        return shown(dates.to_dates(pd.Series(cells, **made), "sold", ctx,
                                    own))


# ------------------------------------------------------------ one text

@pytest.mark.parametrize("text, day, month", [
    ("03/04/2026", "2026-04-03", "2026-03-04"),
    ("3-4-2026", "2026-04-03", "2026-03-04"),
    ("03.04.26", "2026-04-03", "2026-03-04"),
    ("03/04/2026 14:30", "2026-04-03 14:30:00", "2026-03-04 14:30:00"),
    ("03/04/2026, 2:30 pm", "2026-04-03 14:30:00", "2026-03-04 14:30:00"),
    ("25/04/2026", "2026-04-25", ""),
    ("04/25/2026", "", "2026-04-25"),
    # two digits turn at 69
    ("12/05/69", "1969-05-12", "1969-12-05"),
    ("12/05/68", "2068-05-12", "2068-12-05"),
    # nothing in doubt: the same in both
    *((text, answer, answer) for text, answer in (
        ("2026-10-05", "2026-10-05"), ("2026/10/05", "2026-10-05"),
        ("2026-10-05T09:15:00", "2026-10-05 09:15:00"),
        ("20261005", "2026-10-05"), ("2026-04", "2026-04-01"),
        ("9999-12-31", "9999-12-31"), (" 2026-10-05 ", "2026-10-05"),
        ("3 Apr 2026", "2026-04-03"), ("3rd April 2026", "2026-04-03"),
        ("3 Sept 2026", "2026-09-03"), ("April 3, 2026", "2026-04-03"),
        ("3-Apr-26", "2026-04-03"), ("Fri 3 Apr 2026", "2026-04-03"),
        ("Apr  3 2026 10:00AM", "2026-04-03 10:00:00"),
        ("Fri Apr  3 10:00:00 2026", "2026-04-03 10:00:00"),
        # no date, whichever way it is read
        ("TBC", ""), ("31/02/2026", ""), ("25-Apr", ""), ("April", ""),
        ("46115", ""), ("12", ""), ("today", ""), ("3/4", ""),
        ("2026-04-03 25:00", ""), ("00/00/0000", ""))),
])
def test_one_text_and_a_column_of_it_read_the_same(text, day, month):
    for order, answer in ((DAY, day), (MONTH, month)):
        with dates.using(order):
            alone = dates.one(text)
            grid = dates.moment(text)
        assert shown([alone]) == [answer]
        assert shown([pd.Timestamp(grid) if grid else None]) == [answer]
        if answer or not (day or month):
            assert read([text], order) == [answer]
        else:
            with pytest.raises(DateOrderError):
                read([text], order)


def test_a_year_is_a_date_in_a_column_and_a_number_by_itself():
    assert dates.one("2026") is None and dates.moment("2026") is None
    assert read(["2026", "2025"], DAY) == ["2026-01-01", "2025-01-01"]
    assert read(["2026", "95"], DAY) == ["", ""]


@pytest.mark.parametrize("text, start, end", [
    ("2026", "2026-01-01", "2027-01-01"),
    ("2026-04", "2026-04-01", "2026-05-01"),
    ("April 2026", "2026-04-01", "2026-05-01"),
    ("Apr-26", "2026-04-01", "2026-05-01"),
    ("2026 Apr", "2026-04-01", "2026-05-01"),
    ("04/2026", "2026-04-01", "2026-05-01"),
    ("03/04/2026", "2026-04-03", "2026-04-04"),
    ("2026-04-03", "2026-04-03", "2026-04-04"),
    (dt.date(2026, 4, 3), "2026-04-03", "2026-04-04"),
    ("03/04/2026 14:30", "2026-04-03 14:30:00", ""),
    ("2026-04-03 00:00", "2026-04-03", ""),
])
def test_a_typed_value_covers_a_day_a_month_or_a_year(text, start, end):
    assert shown(dates.span(text)) == [start, end]


def test_a_typed_value_goes_by_the_order_and_may_be_no_date():
    with dates.using(MONTH):
        assert shown(dates.span("03/04/2026")) == ["2026-03-04", "2026-03-05"]
        assert shown(dates.span("03/04/2026", DAY)) == ["2026-04-03",
                                                        "2026-04-04"]
        assert dates.span("25/04/2026") is None
    for text in ("", "North", "100", "12.5", "today", "13/2026"):
        assert dates.span(text) is None


# ------------------------------------------------------------ a column

MIXED = ["2026-04-03", "03/04/2026", "3 Apr 2026", "25 April 2026",
         "25/04/2026 09:00"]


@pytest.mark.parametrize("cells, order, answer", [
    # the first row decides nothing
    (["03/04/2026", "05/04/2026", "25/04/2026"], DAY,
     ["2026-04-03", "2026-04-05", "2026-04-25"]),
    (["25/04/2026", "05/04/2026", "03/04/2026"], DAY,
     ["2026-04-25", "2026-04-05", "2026-04-03"]),
    (["04/03/2026", "04/10/2026", "04/25/2026"], MONTH,
     ["2026-04-03", "2026-04-10", "2026-04-25"]),
    # each in its own way of writing
    (MIXED, DAY, ["2026-04-03", "2026-04-03", "2026-04-03", "2026-04-25",
                  "2026-04-25 09:00:00"]),
    (["20260403", "2026-04-05 10:00"], MONTH, ["2026-04-03",
                                               "2026-04-05 10:00:00"]),
])
def test_a_column_is_read_in_one_order(cells, order, answer):
    assert read(cells, order) == answer


def test_a_steps_own_day_first_never_turns_iso_round():
    assert read(["2026-10-05", "03/04/2026"], MONTH, own=DAY) == [
        "2026-10-05", "2026-04-03"]


def test_a_date_that_cant_be_in_the_order_stops_and_offers_convert_types():
    with pytest.raises(DateOrderError) as stop:
        read(["04/03/2026", "04/25/2026"], DAY)
    assert str(stop.value) == (
        "'sold' has '04/25/2026', which can't be day first, the order this "
        "flow reads dates in. Change the flow's date order, or convert this "
        "column with Convert Types, Date format month/day/year (03/15/2024).")
    assert stop.value.column == "sold"
    assert stop.value.fix == {
        "port": None, "type_id": "flograph.transform.convert_types",
        "params": {"columns": "sold", "to": "datetime",
                   "date_format": "month/day/year (03/15/2024)"},
        "label": "Put Convert Types in front"}
    with pytest.raises(DateOrderError, match="this step is set to"):
        read(["04/25/2026"], MONTH, own=DAY)
    # neither order would do: nothing to offer
    with pytest.raises(DateOrderError, match="both '04/25/2026'") as stop:
        read(["25/04/2026", "04/25/2026"], DAY)
    assert stop.value.fix is None


def test_the_fix_reads_the_column(registry):
    table = pd.DataFrame({"sold": ["04/03/2026", "04/25/2026", None]})
    with pytest.raises(DateOrderError) as stop:
        dates.to_dates(table["sold"], "sold")
    spec = registry.get(stop.value.fix["type_id"])
    ctx = FakeContext({**spec.default_params(), **stop.value.fix["params"]})
    out = compile_run(spec.source, "fix")(ctx, table=table)
    assert shown(out["sold"]) == ["2026-04-03", "2026-04-25", ""]


@pytest.mark.parametrize("cells, out, said", [
    (["04/25/2026", "TBC", None, "04/02/2026", "n/a"],
     ["2026-04-25", "", "", "2026-04-02", ""], "leaves 'TBC', 'n/a' blank."),
    (["04/25/2026", "a", "b", "c", "d"], ["2026-04-25", "", "", "", ""],
     "leaves 'a', 'b', 'c' and others blank."),
    (["04/25/2026", " ", "2026-04-03", "3 May 2026 10:00"],
     ["2026-04-25", "", "2026-04-03", "2026-05-03 10:00:00"], None),
    # dates that Convert Types would lose: change the order instead
    (["04/25/2026 10:00Z", "04/02/2026 10:00Z"], None, None),
    (["04/25/2026", 20260403], None, None)])
def test_the_fix_goes_on_where_the_step_would_and_loses_no_date(
        registry, cells, out, said):
    # 'Date, booked' is one heading; the other two are not to be touched
    table = pd.DataFrame({"Date": 1, "booked": 2,
                          "Date, booked": pd.Series(cells, dtype=object)})
    with pytest.raises(DateOrderError) as stop:
        dates.to_dates(table["Date, booked"], "Date, booked")
    fix, words = stop.value.fix, str(stop.value)
    if out is None:
        assert fix is None and "Convert Types" not in words
        assert words.endswith("Change the flow's date order.")
        return
    assert words.endswith(said or "Date format month/day/year (03/15/2024).")
    spec = registry.get(fix["type_id"])
    ctx = FakeContext({**spec.default_params(), **fix["params"]})
    done = compile_run(spec.source, "fix")(ctx, table=table)
    assert shown(done["Date, booked"]) == out
    assert done["Date"].tolist() == [1] * len(cells)
    assert bool(ctx.losses) == bool(said)


def test_what_is_no_date_is_left_blank_and_said():
    ctx = FakeContext()
    assert read(["TBC", "03/04/2026", "", "  ", None, "31/02/2026"],
                ctx=ctx) == ["", "2026-04-03", "", "", "", ""]
    assert len(ctx.losses) == 1
    assert ctx.losses[0].startswith(
        "2 of 6 values in 'sold' can't be read as dates and were left blank, "
        "such as 'TBC', '31/02/2026'.")
    quiet = FakeContext()
    read(["03/04/2026", None, ""], ctx=quiet)
    assert quiet.losses == []


@pytest.mark.parametrize("numbers, answer", [
    ([20260403, 20260405], ["2026-04-03", "2026-04-05"]),
    ([20260403.0, None], ["2026-04-03", ""]),
    ([None, None], ["", ""]),
    ([], []),
])
def test_whole_numbers_that_spell_days_are_read(numbers, answer):
    assert read(numbers, dtype="float64") == answer
    assert read(numbers, dtype="Int64") == answer
    assert read(numbers, dtype=object) == answer
    assert read([n if n is None else Decimal(n) for n in numbers],
                dtype=object) == answer
    pytest.importorskip("pyarrow")
    assert read(numbers, dtype="int64[pyarrow]") == answer


@pytest.mark.parametrize("numbers", [
    [46115, 46116], [20260403, 20261399], [2026, 2025], [True, False],
    [20260403.5], [20260403, float("inf")]])
def test_other_numbers_are_no_dates(numbers):
    for made in ({}, {"dtype": object}):
        with pytest.raises(NotDates, match="'sold' holds numbers, not dates"):
            read(numbers, **made)
    # the button for Excel's day numbers, and the one for years
    form = {46115: "Excel serial days", 2026: "custom..."}.get(numbers[0])
    with pytest.raises(NotDates) as stop:
        read(numbers)
    assert (stop.value.fix or {}).get("params", {}).get("date_format") == form


def test_real_dates_are_not_touched():
    for days in (pd.Series(pd.to_datetime(["2026-04-03", None])),
                 pd.Series(pd.to_datetime(["2026-04-03T10:00Z"]))):
        assert dates.to_dates(days, "d") is days
    mixed = [dt.date(2026, 4, 3), pd.Timestamp("2026-04-05 10:00"), None,
             "03/04/2026", 20260407, 12.5]
    assert read(mixed, dtype=object) == [
        "2026-04-03", "2026-04-05 10:00:00", "", "2026-04-03", "2026-04-07",
        ""]


@pytest.mark.parametrize("dtype", ["str", "string", "category", object])
def test_the_rows_keep_their_places(dtype):
    cells = pd.Series(["03/04/2026", None, "2026-04-05"], index=[7, 7, 1],
                      name=2025, dtype=dtype)
    with dates.using(DAY):
        out = dates.to_dates(cells, 2025)
    assert shown(out) == ["2026-04-03", "", "2026-04-05"]
    assert list(out.index) == [7, 7, 1] and out.name == 2025


def test_times_with_a_zone():
    assert read(["2026-04-01T10:00+01:00", None, "2026-04-02T10:00+01:00"]) \
        == ["2026-04-01 10:00:00+01:00", "", "2026-04-02 10:00:00+01:00"]
    for zones in (["2026-03-01T10:00+00:00", "2026-04-01T10:00+01:00"],
                  ["2026-03-01T10:00Z", "03/04/2026"]):
        with pytest.raises(ValueError, match="more than one time zone"):
            read(zones)


@pytest.mark.parametrize("cells, went", [
    (["03/04/2026"], {MONTH}), (["2026-04-03", "3 Apr 2026", "TBC"], set()),
    ([20260403], set())])
def test_it_is_noted_when_an_answer_went_by_the_order(cells, went):
    used = set()
    dates.listen(MONTH, used)
    try:
        assert dates.order() == MONTH
        dates.to_dates(pd.Series(cells), "d")
        assert used == went
        dates.to_dates(pd.Series(cells), "d", own=DAY)
        assert used == went
        for cell in cells:
            dates.moment(cell)      # asked twice: remembered, still noted
        assert used == went
    finally:
        dates.listen(None, None)
    assert dates.order() == DAY


def test_another_thread_reads_as_this_one_does():
    from concurrent.futures import ThreadPoolExecutor
    used = set()
    dates.listen(MONTH, used)
    try:
        with ThreadPoolExecutor(1, initializer=dates.carry()) as pool:
            assert pool.submit(dates.one, "03/04/2026").result().month == 3
    finally:
        dates.listen(None, None)
    assert used == {MONTH}


@pytest.mark.parametrize("cells, order, latest", [
    (["25/04/2026", "03/05/2026", None], DAY, "03/05/2026"),
    (["04/25/2026", "05/03/2026"], MONTH, "05/03/2026"),
    (["25 Apr 2026", "3 May 2026"], MONTH, "3 May 2026"),
    (["25/04/26", "3/5/26"], DAY, "3/5/26"),
    (["2026-05-03", "25/04/2026"], DAY, "2026-05-03"),
    (["2026-10-03", "2026-4-25"], DAY, "2026-10-03"),
    (["25/04/2026 09:00", "25/04/2026 14:30"], DAY, "25/04/2026 14:30"),
    ([dt.date(2026, 5, 3), "25/04/2026"], DAY, dt.date(2026, 5, 3)),
    # a cell that says there is nothing there is no word among the dates
    (["25/04/2026", "n/a", " ", "03/05/2026"], DAY, "03/05/2026"),
    # an hour later on the clock, half an hour earlier in fact
    (["Fri, 03 Apr 2026 10:00 +0100", "Fri, 03 Apr 2026 09:30 +0000"], DAY,
     "Fri, 03 Apr 2026 09:30 +0000"),
])
def test_text_dates_are_put_in_order_by_time(cells, order, latest):
    for dtype in (object, "category"):
        column = pd.Series(cells, index=[3] * len(cells), dtype=dtype)
        with dates.using(order):
            times = as_time(column, "due")
        assert cells[times.reset_index(drop=True).idxmax()] == latest
        assert list(times.index) == list(column.index)


@pytest.mark.parametrize("cells", [
    ["2026-04-25", "2026-05-03", None], ["2026/04/25"], ["20260425"],
    ["2026-04-25", ""], ["2026-03-01T10:00Z", "2026-04-01T10:00+01:00"],
    ["Ann", "Bob"], ["Ann", "Bob", "25/04/2026"], ["TBC", "n/a"],
    ["late", "TBC", "04/25/2026"], ["20260425", "95", "320"],
    ["April", "May"], ["2026", "2025"], ["320", "95"], [320, 95], [],
    [None], [dt.date(2026, 4, 25)], [["25/04/2026"]],
    # a sort code, a shelf, a version: right by alphabet
    ["11-05-21", "20-10-53"], ["1.10.12", "1.11.10"], ["01 02 03"]])
def test_other_columns_keep_their_own_order(cells):
    assert as_time(pd.Series(cells, dtype=object), "due") is None


@pytest.mark.parametrize("cells, gone, said", [
    (["25/04/2026", "TBC", "03/05/2026", None, "n/a"], [1], "'TBC'"),
    (["25/04/2026", "TBC", "TBC", "TBC"], [1, 2, 3], "'TBC'"),
    (["2026-04-25", "late", "TBC", "2026-05-03"], [1, 2], "'late', 'TBC'"),
    (["25/04/2026", 5], [1], "'5'"),
    (["2026-04-25", "n/a", "-"], [], None)])
def test_a_few_words_among_the_dates_have_no_time(cells, gone, said):
    ctx = FakeContext()
    times = as_time(pd.Series(cells, dtype=object), "due", ctx)
    days = [at for at, cell in enumerate(cells) if str(cell)[:1] == "2"
            or str(cell)[:2] == "03"]
    assert times.notna().to_numpy().nonzero()[0].tolist() == days
    if said is None:
        assert ctx.losses == []
        return
    [line] = ctx.losses
    assert line.startswith(f"{len(gone)} of {len(cells)} values in 'due' "
                           f"can't be read as ")
    assert f"such as {said}, so the dates are compared without" in line


def test_order_stops_at_a_date_that_cant_be_in_it():
    for cells in (["04/25/2026", "05/03/2026"], ["2026-05-03", "04/25/2026"],
                  ["04/25/2026", "TBC"]):
        with pytest.raises(DateOrderError, match="'due' has '04/25/2026'"):
            as_time(pd.Series(cells), "due")
    assert DateOrderError.plain and NotDates.plain
    ordered = pd.Categorical(["25/04/2026"], ordered=True)
    assert as_time(pd.Series(ordered), "due") is None


@pytest.mark.parametrize("written, order", [
    ("dd/MM/yyyy", DAY), ("M/d/yy", MONTH), ("d. M. yyyy", DAY),
    ("yyyy-MM-dd", DAY), ("'M'd/M/yy", DAY), ("", DAY)])
def test_the_order_of_a_region(written, order):
    assert dates.region_order(written) == order


# ------------------------------------------------------------ the Table

SALES = {"version": 2, "columns": [
    {"name": "Due", "type": "date"}, {"name": "Amt", "type": "number"},
    {"name": "Plus7"}, {"name": "Month"}]}


def _sales(*days):
    return {**SALES, "rows": [
        [day, str(amount), "=[@Due]+7", "=MONTH([@Due])"]
        for day, amount in days]}


def _run_table(registry, data, order=DAY, table=None):
    spec = registry.get("flograph.io.table")
    ctx = FakeContext({**spec.default_params(), "data": json.dumps(data)})
    with dates.using(order):
        return compile_run(spec.source, "t")(ctx, table=table), ctx


def test_the_table_sends_out_what_its_grid_and_formulas_say(registry):
    uk = _sales(("03/04/2026", 100), ("12/04/2026", 50), ("04/05/2026", 10),
                ("25/04/2026", 7))
    out, _ctx = _run_table(registry, uk)
    assert shown(out["Due"]) == ["2026-04-03", "2026-04-12", "2026-05-04",
                                 "2026-04-25"]
    assert out["Plus7"].tolist() == ["2026-04-10", "2026-04-19",
                                     "2026-05-11", "2026-05-02"]
    assert out["Month"].tolist() == [4, 4, 5, 4]
    assert out.groupby(out["Due"].dt.month)["Amt"].sum().to_dict() == {
        4: 157, 5: 10}

    us = _sales(("04/03/2026", 1), ("04/10/2026", 2), ("04/25/2026", 4))
    out, _ctx = _run_table(registry, us, MONTH)
    assert shown(out["Due"]) == ["2026-04-03", "2026-04-10", "2026-04-25"]
    assert out["Month"].tolist() == [4, 4, 4]


def test_a_table_date_in_the_other_order_stops(registry):
    # the date is named, and not the formula it breaks
    data = _sales(("04/03/2026", 1), ("04/25/2026", 2))
    with pytest.raises(DateOrderError, match="'Due' has '04/25/2026', which "
                       "can't be day first.*shows in red") as stop:
        _run_table(registry, data)
    assert stop.value.fix is None       # no step stands in front of it
    assert validate_cell("04/25/2026", "date") is not None


def test_what_a_typed_table_column_cant_read_is_said(registry):
    data = {"version": 2, "columns": [
        {"name": "When", "type": "date"}, {"name": "Units", "type": "integer"},
        {"name": "Price", "type": "number"}, {"name": "Paid", "type": "bool"}],
        "rows": [["2026-04-03 14:30", "3", "1.5", "yes"],
                 ["soon", "2.5", "TBC", "maybe"], ["", "", "", ""]]}
    out, ctx = _run_table(registry, data)
    assert shown(out["When"]) == ["2026-04-03 14:30:00", "", ""]
    assert out["Units"].tolist() == [3, pd.NA, pd.NA]
    assert [line.split(". ")[0] for line in ctx.losses] == [
        "1 of 3 values in 'When' can't be read as dates and was left blank, "
        "such as 'soon'",
        "1 of 3 values in 'Units' can't be read as whole numbers and was "
        "left blank, such as '2.5'",
        "1 of 3 values in 'Price' can't be read as numbers and was left "
        "blank, such as 'TBC'",
        "1 of 3 values in 'Paid' can't be read as TRUE or FALSE and was left "
        "blank, such as 'maybe'"]


def test_this_pcs_own_formats_are_for_typing_only(registry):
    data = _sales(("03/04/2026", 1))
    set_extra_date_formats(["%m/%d/%Y", "%d|%m|%Y"])
    try:
        # what is stored works out the same on every PC
        out, _ctx = _run_table(registry, data)
        assert shown(out["Due"]) == ["2026-04-03"]
        assert out["Month"].tolist() == [4]
        # what is typed or pasted is stored as ISO there and then
        model = SheetModel(data)
        model.setData(model.index(0, 0), "03/04/2026")
        assert model.cell_source(0, 0) == "03/04/2026"      # as it was
        model.setData(model.index(0, 0), "05/06/2026")
        assert model.cell_source(0, 0) == "2026-05-06"
        model.set_cells((0, 0), [["23|07|2026", "23|07|2026"]])
        assert model.cell_source(0, 0) == "2026-07-23"
        assert model.cell_source(0, 1) == "23|07|2026"      # no Date column
        # a cell copied in the grid means what the grid reads in it
        model.set_cells((0, 0), [["03/04/2026"]], copied=True)
        assert model.computed_value(0, 3) == 4
        # 20260403 is a number to a formula, so it is stored as the day
        assert typed_date("20260403") == "2026-04-03"
        assert typed_date("=A1") == "=A1"
    finally:
        set_extra_date_formats([])


def test_a_month_fills_down_to_the_next_month():
    from flograph.core.sheet.fill import fill_values
    assert fill_values(["2026-04"], 2) == ["2026-05", "2026-06"]
    assert normalize_date("2026-04") is None
    assert validate_cell("2026-04", "date") is None


def test_numbers_and_codes_stay_numbers_to_a_formula():
    sheet = parse_sheet({"version": 2, "columns": [
        {"name": "Code", "type": "text"}, {"name": "Next"}],
        "rows": [["20260429", "=[@Code]+7"]]})
    assert evaluate_sheet(sheet).values[0][1] == 20260436


# ------------------------------------------------------------- the grid

def _grid(qtbot, graph, node_id, data):
    view = SpreadsheetView()
    model = SheetModel(data, view)
    view.setModel(model)
    view.set_host(NodeSheetHost(graph, lambda: None, node_id))
    qtbot.addWidget(view)
    return view, model


def test_the_grid_follows_its_flows_order(qtbot, registry):
    graph = Graph()
    node = graph.add_node(registry.instantiate("flograph.io.table"))
    view, model = _grid(qtbot, graph, node.id, _sales(
        ("03/04/2026", 1), ("04/25/2026", 2)))
    edits = []
    model.sheet_edited.connect(edits.append)

    assert model.computed_value(0, 3) == 4
    assert "can't be day first" in model.cell_problem(1, 0)
    graph.set_date_order(MONTH)
    assert model.computed_value(0, 3) == 3
    assert model.computed_value(1, 2) == "2026-05-02"
    assert model.problem_cells() == []
    assert not edits                    # how it reads, not an edit

    model.sort_by(0, ascending=False)
    assert model.cell_source(0, 0) == "04/25/2026"
    graph.set_date_order(DAY)
    assert model.cell_problem(0, 0)

    # another table in the same view: the first flow is let go of
    other = Graph()
    view.set_host(NodeSheetHost(other, lambda: None, node.id))
    graph.set_date_order(MONTH)
    assert model.cell_problem(0, 0)
    other.set_date_order(MONTH)
    assert not model.cell_problem(0, 0)


def test_a_card_on_the_canvas_follows_the_order(qtbot, registry):
    graph, stack = Graph(), QUndoStack()
    graph.set_date_order(MONTH)
    scene = NodeGraphScene(graph, stack, registry=registry)
    node = graph.add_node(registry.instantiate("flograph.io.table"))
    graph.set_param(node.id, "data", json.dumps(_sales(("03/04/2026", 1))))
    grid = scene.node_items[node.id]._table_widget
    grid.grab()                         # the first paint finds the flow
    qtbot.waitUntil(lambda: grid.model().computed_value(0, 3) == 3)
    graph.set_date_order(DAY)
    assert grid.model().computed_value(0, 3) == 4
    # and so does its editor in a window of its own
    graph.set_date_order(MONTH)
    editor = SheetEditorDialog(_sales(("03/04/2026", 1)), host=grid.host)
    qtbot.addWidget(editor)
    assert editor.model.computed_value(0, 3) == 3
    stack.clear()


def test_a_column_made_date_is_converted_only_if_all_of_it_fits(qtbot):
    data = {"version": 2, "columns": [{"name": "D"}],
            "rows": [["04/03/2026"], ["04/25/2026"], ["Jul 5, 2026"]]}
    model = SheetModel(data)
    model.set_column_type(0, "date")
    # were 04/03 made 4 March now, the flow's order could not mend it
    assert [r[0] for r in model.sheet.rows] == [r[0] for r in data["rows"]]
    model = SheetModel(data)
    model.set_date_order(MONTH)
    model.set_column_type(0, "date")
    assert [r[0] for r in model.sheet.rows] == [
        "2026-04-03", "2026-04-25", "2026-07-05"]


@pytest.mark.parametrize("cell, day", [
    ("03/04/2026", "2026-03-04"), ("3 Apr 2026", "2026-04-03"),
    ("03/04/2026 14:30", None), ("25/04/2026", None)])
def test_the_calendar_opens_on_what_the_grid_reads(qtbot, cell, day):
    from PySide6.QtWidgets import QDateEdit, QStyleOptionViewItem
    view = SpreadsheetView()
    model = SheetModel(_sales((cell, 1)), view)
    model.set_date_order(MONTH)
    view.setModel(model)
    qtbot.addWidget(view)
    index = model.index(0, 0)
    editor = view.itemDelegate().createEditor(view, QStyleOptionViewItem(),
                                              index)
    view.itemDelegate().setEditorData(editor, index)
    if day is None:                     # nothing the calendar would lose
        assert not isinstance(editor, QDateEdit) and editor.text() == cell
    else:
        assert editor.date().toString(Qt.ISODate) == day


# ------------------------------------------------- Gantt and a card's sort

def test_a_gantt_reads_its_starts_in_one_order():
    plan = pd.DataFrame({"task": ["a", "b"], "days": [1, 1],
                         "start": ["25/04/2026", "03/05/2026"]})
    out = schedule(plan, task="task", duration="days", start="start")
    assert shown(out["start"]) == ["2026-04-25", "2026-05-03"]
    with dates.using(MONTH), pytest.raises(DateOrderError):
        schedule(plan, task="task", duration="days", start="start")
    late = schedule(plan[["task", "days"]], task="task", duration="days",
                    project_start="03/04/2026")
    assert shown(late["start"]) == ["2026-04-03", "2026-04-03"]


@pytest.mark.parametrize("cells, order, first_to_last", [
    (["03/04/2026", "25/03/2026", "01/06/2026"], DAY,
     ["25/03/2026", "03/04/2026", "01/06/2026"]),
    # only the other way round fits, and a card's sort can't stop for it
    (["03/04/2026", "02/25/2026", "01/06/2026"], DAY,
     ["01/06/2026", "02/25/2026", "03/04/2026"]),
    (["02/01/2026", "01/03/2026"], MONTH, ["01/03/2026", "02/01/2026"]),
    (["Apr 2026", "Jan 2026", None, "Mar 2026"], DAY,
     ["Jan 2026", "Mar 2026", "Apr 2026", None]),
])
def test_a_card_sorts_text_dates_in_time_order(cells, order, first_to_last):
    column = pd.Series(cells, name="d")
    with dates.using(order):
        for times in (1, 70_001):       # many rows, few different days
            rows = pd.concat([column] * times, ignore_index=True)
            out = rows.sort_values(key=pandas_sort_key).unique().tolist()
            assert [None if pd.isna(v) else v for v in out] == first_to_last
