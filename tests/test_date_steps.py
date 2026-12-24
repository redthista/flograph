"""The steps that go by a date: Date Part, Date Arithmetic, Complete Date
Range, Period Comparison, Cohort Analysis, Calendar Heatmap, Gantt and Filter
Page. The answers are worked out by hand. At the end: Filter Page, Input Panel
and Slicer say it when a saved filter is not used."""
import json
from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from flograph.core import compile_run, dates
from flograph.core.amounts import NotNumbers

from tests.conftest import FakeContext, install_fake_weblib

D = pd.to_datetime


@pytest.fixture
def step(registry, monkeypatch, tmp_path):
    """step(name, table, order="day", **settings) -> (what it gives, ctx)"""
    install_fake_weblib(monkeypatch, tmp_path, "echarts")

    def run(name, table, order="day", **settings):
        spec = registry.get(f"flograph.{name}")
        ctx = FakeContext(spec.default_params() | settings)
        before = table.copy(deep=True)
        with dates.using(order):
            out = compile_run(spec.source, name)(
                ctx, **{spec.inputs[0].name: table})
        pd.testing.assert_frame_equal(table, before)
        return out, ctx
    return run


def plain(cells) -> list:
    """Cells to compare: None for a blank, a date as its text."""
    return [None if pd.isna(cell) else str(cell.date()) if isinstance(
        cell, pd.Timestamp) else cell for cell in cells]


# --------------------------------------------------- every step reads alike

BY_DATE = {
    "transform.date_part": dict(column="d", part="month"),
    "transform.date_arithmetic": dict(start_column="d", end_date="2026-12-31"),
    "transform.complete_date_range": dict(date_column="d"),
    "transform.period_comparison": dict(date_column="d", measure="v"),
    "transform.cohort_analysis": dict(user_id="who", date_column="d"),
    "viz.calendar_heatmap": dict(date="d", value="v"),
    "viz.gantt": dict(task="who", start="d", duration="v", show_today=False),
}


def _figures(out) -> str:
    """All a step gives, but for the column its dates came in."""
    out = out if isinstance(out, dict) else {"table": out}
    return "\n".join(
        value.drop(columns="d", errors="ignore").to_csv()
        if isinstance(value, pd.DataFrame) else
        value.to_json() if hasattr(value, "to_json") else str(value)
        for value in out.values())


@pytest.mark.parametrize("name", BY_DATE)
def test_text_is_read_in_the_flows_order(step, name):
    def table(*days):
        return pd.DataFrame({"who": ["a", "b"], "d": days, "v": [3, 4]})

    right = _figures(step(name, table(*D(["2026-04-03", "2026-04-25"])),
                          **BY_DATE[name])[0])
    for order, days in (("day", ("03/04/2026", "25/04/2026")),
                        ("month", ("04/03/2026", "04/25/2026")),
                        ("month", ("2026-04-03", "25 Apr 2026"))):
        got, ctx = step(name, table(*days), order, **BY_DATE[name])
        assert _figures(got) == right and not ctx.losses
    with pytest.raises(dates.DateOrderError, match="'d' has '04/25/2026'"):
        step(name, table("04/03/2026", "04/25/2026"), **BY_DATE[name])
    with pytest.raises(dates.NotDates, match="'d' holds numbers"):
        step(name, table(46115, 7), **BY_DATE[name])


@pytest.mark.parametrize("name", BY_DATE)
def test_no_rows_go_through(step, name):
    empty = pd.DataFrame({"who": ["a"], "d": D(["2026-04-03"]), "v": [3]})[:0]
    for table in (empty, empty.astype(object)):
        out, _ctx = step(name, table, **BY_DATE[name])
        out = out if isinstance(out, dict) else {"table": out}
        for value in out.values():
            if isinstance(value, pd.DataFrame):
                assert not len(value) and len(value.columns)
        if name == "viz.calendar_heatmap":
            assert "No rows to show" in out["html"]
        if name == "viz.gantt":
            assert "No rows" in out["figure"].layout.annotations[0].text


@pytest.mark.parametrize("name", [name for name in BY_DATE if name not in (
    "transform.period_comparison", "viz.gantt")])     # these two stop
def test_what_is_no_date_is_said(step, name):
    table = pd.DataFrame({"who": ["a", "b", "c"], "v": [3, 4, 5],
                          "d": ["2026-04-03", "TBC", None]})
    _out, ctx = step(name, table, **BY_DATE[name])
    assert len(ctx.losses) == 1 and "'TBC'" in ctx.losses[0]


@pytest.mark.parametrize("name", ["date_part", "date_arithmetic",
                                  "complete_date_range"])
def test_the_tick_is_day_first_whatever_the_flow_says(step, registry, name):
    param = registry.get(f"flograph.transform.{name}").param("dayfirst")
    assert param.label == "Day first, whatever the flow's order"
    name = f"transform.{name}"
    table = pd.DataFrame({"d": ["03/04/2026", "2026-04-05"]})
    asked, _ = step(name, table, "month", dayfirst=True, **BY_DATE[name])
    right, _ = step(name, table, "day", **BY_DATE[name])
    pd.testing.assert_frame_equal(asked, right)


# ---------------------------------------------------------------- one by one

@pytest.mark.parametrize("cells, part, want", [
    (D(["2026-07-01 00:30"]).tz_localize("Europe/London"), "date only",
     ["2026-07-01"]),
    (D(["1970-01-02"]).tz_localize("America/New_York"), "unix seconds",
     [104400]),
    (D(["2026-07-01 12:00:00.5"]), "unix seconds", [1782907200]),
    ([20260403, 20261225], "month", [4, 12]),
    ([date(2026, 4, 3), None], "day", [3, None]),
])
def test_date_part(step, cells, part, want):
    out, _ = step("transform.date_part", pd.DataFrame({"d": cells}),
                  column="d", part=part, output_column="w")
    assert plain(out["w"]) == want


@pytest.mark.parametrize("order, settings, want", [
    ("day", dict(end_date="04/03/2026"), [3]),
    ("month", dict(end_date="04/03/2026"), [33]),
    ("month", dict(end_date="04/03/2026", dayfirst=True), [3]),
    ("month", dict(end_date="2026-03-04", dayfirst=True), [3]),
    ("day", dict(end_date="Apr 2026"), [31]),
    ("day", dict(end_date="2026-Q2"), [31]),
    ("day", dict(end_date="03/25/2026"), "Write it as 2026-03-25"),
    ("day", dict(end_date="soon"), "'End date' 'soon' is not a date"),
])
def test_a_typed_end_date(step, order, settings, want):
    table = pd.DataFrame({"d": D(["2026-03-01"])})
    settings = dict(start_column="d", output_column="w") | settings
    if isinstance(want, str):
        with pytest.raises(ValueError, match=want):
            step("transform.date_arithmetic", table, order, **settings)
    else:
        out, _ = step("transform.date_arithmetic", table, order, **settings)
        assert plain(out["w"]) == want


GAPS = pd.DataFrame({"d": D(["2026-01-01", "2026-01-02", "2026-01-04"]),
                     "v": [5, None, 7]})


@pytest.mark.parametrize("table, settings, want", [
    # the 2nd was blank and stays so; only the 3rd is new
    (GAPS, dict(fill="forward fill"), [5, None, 5, 7]),
    (GAPS, dict(fill="zero"), [5, None, 0, 7]),
    (GAPS, dict(span="explicit", start="02/01/2026", end="2026-01-03"),
     [None, None]),
    (GAPS.assign(v=[Decimal(5), None, Decimal(7)]), dict(fill="zero"),
     [5, None, 0, 7]),
    (GAPS.assign(v=[True, None, False]), dict(fill="zero"),
     [True, None, None, False]),
    (GAPS.assign(v=[2 ** 53 + 1, 1, 1]), {}, [2 ** 53 + 1, 1, None, 1]),
    (GAPS.rename_axis("d"), {}, [5, None, None, 7]),
])
def test_complete_date_range(step, table, settings, want):
    out, ctx = step("transform.complete_date_range", table, date_column="d",
                    **settings)
    assert plain(out["v"]) == want and not ctx.losses
    said = "2 of 3 rows have a date outside" in " ".join(ctx.logs)
    assert said == ("start" in settings)


def test_complete_date_range_keeps_two_columns_of_one_name(step):
    table = GAPS.assign(w=[1, 2, 3]).set_axis(["d", "v", "v"], axis=1)
    out, _ = step("transform.complete_date_range", table, date_column="d")
    assert list(out.columns) == ["d", "v", "v"]
    assert plain(out.iloc[:, 2]) == [1, 2, None, 3]


def test_complete_date_range_says_where_it_put_no_zeros(step):
    table = GAPS.assign(v=["5", "6", "7"], word=["a", "b", "c"])
    out, ctx = step("transform.complete_date_range", table, date_column="d",
                    fill="zero")
    assert plain(out["v"]) == ["5", "6", None, "7"]
    assert len(ctx.losses) == 1 and "blank in 'v', and not 0" in ctx.losses[0]


SALES = pd.DataFrame({
    "d": D(["2026-01-05", "2026-02-05", "2026-01-06", "2026-02-06"]),
    "shop": ["a", "a", None, None], "v": [10, 20, 100, 200]})


@pytest.mark.parametrize("cells, settings, want", [
    ([10, 20, 100, 200], {}, [None, 110, None, 110]),
    # the rows without a shop are a group of their own
    ([10, 20, 100, 200], dict(group_by="shop"), [None, 10, None, 100]),
    (list(map(Decimal, ("0.1", "1", "0.2", "1"))), {}, [None, .3, None, .3]),
    ([Decimal(0), Decimal(1), None, None], {}, [None, 0, None, 0]),
    ([True, False, True, True], dict(agg="max"), [None, 1, None, 1]),
    ([2 ** 53 + 1, 0, 0, 0], {}, [None, 2 ** 53 + 1, None, 2 ** 53 + 1]),
])
def test_period_comparison(step, cells, settings, want):
    out, _ = step("transform.period_comparison", SALES.assign(v=cells),
                  date_column="d", measure="v", **settings)
    assert plain(out["v_previous"]) == want


@pytest.mark.parametrize("agg", ["sum", "first", "max"])
def test_period_comparison_never_subtracts_text(step, agg):
    with pytest.raises(NotNumbers, match="'v'") as stop:
        step("transform.period_comparison", SALES.assign(v=list("1234")),
             date_column="d", measure="v", agg=agg)
    assert stop.value.fix["type_id"] == "flograph.transform.convert_types"
    for cells in (SALES["shop"], SALES["d"]):
        with pytest.raises(ValueError, match="'v' is not numeric"):
            step("transform.period_comparison", SALES.assign(v=cells),
                 date_column="d", measure="v", agg=agg)


def test_period_comparison_stops_at_a_row_without_a_date(step):
    with pytest.raises(ValueError, match="2 row.*such as 'TBC' — fix"):
        step("transform.period_comparison",
             SALES.assign(d=["2026-01-05", "TBC", None, "2026-02-06"]),
             date_column="d", measure="v")


def test_cohort_analysis(step):
    table = pd.DataFrame({"who": ["a", "a", "b", None, " "],
                          "d": ["05/01/2026", "01/02/2026", "02/02/2026",
                                "01/01/2020", "01/01/2020"]})
    settings = dict(user_id="who", date_column="d")
    out, _ = step("transform.cohort_analysis", table, **settings)
    # a came in January and again in February, b in February. Nobody in 2020.
    assert out["retention"].astype(object).where(
        out["retention"].notna(), None).values.tolist() == [
            ["2026-01", 1, 1, 1], ["2026-02", 1, 1, None]]
    for taken in ("cohort", "period"):
        with pytest.raises(ValueError, match=f"called '{taken}'"):
            step("transform.cohort_analysis", table.assign(**{taken: 1}),
                 **settings)


@pytest.mark.parametrize("cells, want", [
    (["10", "20"], 30), ([Decimal("0.1"), Decimal("0.2")], .3),
    (["10", "n/a"], 10), (["1,250.25", "5"], NotNumbers),
    (["£5", "£6"], NotNumbers), ([None, None], "No numbers in &#x27;v&#x27;"),
])
def test_calendar_heatmap(step, cells, want):
    table = pd.DataFrame({"d": ["2026-04-03"] * 2, "v": cells})
    settings = dict(date="d", value="v")
    if want is NotNumbers:
        with pytest.raises(NotNumbers, match="'v'"):
            step("viz.calendar_heatmap", table, **settings)
        return
    out, ctx = step("viz.calendar_heatmap", table, **settings)
    want = want if isinstance(want, str) else f'[["2026-04-03", {want}'
    assert want in out["html"]
    assert bool(ctx.losses) == ("n/a" in cells)


def test_gantt_marks_today_in_the_plans_own_time_zone(step):
    today = pd.Timestamp.now("Asia/Tokyo").normalize()
    table = pd.DataFrame({"task": ["a"], "days": [3],
                          "start": [today - pd.Timedelta(days=1)]})
    out, _ = step("viz.gantt", table, task="task", start="start",
                  duration="days")
    lines = [s for s in out["figure"].layout.shapes if s.type == "line"]
    assert [pd.Timestamp(line.x0) for line in lines] == [today]


def test_gantt_finds_a_column_by_how_its_heading_reads(step):
    table = pd.DataFrame({" task ": ["a", "b"], 2025: [3, 4]})
    out, _ = step("viz.gantt", table, task="task", duration="2025",
                  project_start="2026-04-03", on_click="select one",
                  selected='["b"]')
    assert plain(out["schedule"]["finish"]) == ["2026-04-06", "2026-04-07"]
    assert out["table"][2025].tolist() == [4]


# ------------------------------------------------------------ without a year

def _compare(step, months, **settings):
    table = pd.DataFrame({"d": months, "v": range(10, 10 * len(months) + 1,
                                                  10)})
    table["shop"] = [n // 3 for n in range(len(months))]
    return step("transform.period_comparison", table, date_column="d",
                measure="v", **settings)


@pytest.mark.parametrize("months, settings, want", [
    (["Jan", "Feb", "Mar"], {}, [None, 10, 20]),
    (["March", "January", "February"], {}, [30, None, 20]),
    (["Jan", "Feb", "Mar"] * 2, dict(group_by="shop"),
     [None, 10, 20, None, 40, 50]),
    (["Jan", "Apr", "May"], dict(period="quarter"), [None, 10, 10]),
])
def test_months_without_a_year_are_those_of_one(step, months, settings, want):
    out, ctx = _compare(step, months, **settings)
    assert plain(out["v_previous"]) == want and not ctx.losses
    assert "taken as those of one year" in ctx.logs[0]


@pytest.mark.parametrize("months, settings", [
    (["Jan", "Feb", "Mar"] * 2, {}),            # which January?
    (["Nov", "Dec", "Jan", "Feb"], {}),         # the next year's
    (["Jan", "Feb"], dict(period="year")),
    (["Jan", "Feb"], dict(basis="same period last year")),
    (["25-Apr", "26-Apr"], {}),
])
def test_where_the_year_is_missed_it_is_asked_for(step, months, settings):
    with pytest.raises(ValueError, match="'d' has no years, such as "
                       f"'{months[0]}'.* as in '{months[0]} 2026'"):
        _compare(step, months, **settings)
    with pytest.raises(ValueError, match="1 row.*such as 'Total' — fix"):
        _compare(step, ["Jan", "Feb", "Total"])


def test_a_gantt_of_shifts_says_the_day_it_puts_them_on(step):
    table = pd.DataFrame({"who": ["Ann", "Bob", "Cy"],
                          "in": ["9:30", "8:15", "10:00"],
                          "out": ["17:00", "16:45", "18:30"]})
    out, ctx = step("viz.gantt", table, task="who", start="in", finish="out",
                    duration_unit="hours")
    assert out["schedule"]["duration"].tolist() == [7.5, 8.5, 8.5]
    assert ["1 January 2000" in line for line in ctx.logs].count(True) == 2
    assert not ctx.losses


def _filtered(step, cells, rule, order="day", **settings):
    out, ctx = step("viz.filter_page", pd.DataFrame({"c": cells}), order,
                    filters=json.dumps({"c": rule}), **settings)
    return out["filtered"]["c"].tolist(), out["view"], ctx


@pytest.mark.parametrize("cells, rule, settings, want", [
    # a point, a bracket or a question mark is just that
    (["a.b", "axb", "a.c"], dict(kind="contains", text="A.B"),
     dict(max_values=1), ["a.b"]),
    (["50% (net", "50"], dict(kind="contains", text="(NET"),
     dict(max_values=1), ["50% (net"]),
    (["why?", "why"], dict(kind="contains", text="why?"),
     dict(max_values=1, case_sensitive=True), ["why?"]),
    # numbers in a column that has text too
    ([2026.0, 2025.0, "n/a"], dict(kind="include", values=["2026.0"]), {},
     [2026.0]),
    (["007", "7"], dict(kind="include", values=["7"]), {}, ["7"]),
    # ticks saved before the column was read as dates still count
    (["03/04/2026", "25/04/2026"], dict(kind="include",
                                        values=["25/04/2026"]), {},
     ["25/04/2026"]),
    (["03/04/2026", "25/05/2026"], dict(kind="dates", to="2026-04-30"), {},
     ["03/04/2026"]),
    (["2026-03", "2026-04"], dict(kind="dates", to="2026-03-31"), {},
     ["2026-03"]),
])
def test_filter_page(step, cells, rule, settings, want):
    if "n/a" in cells:
        cells = pd.Series(cells, dtype=object)
    got, _page, ctx = _filtered(step, cells, rule, **settings)
    assert got == want, ctx.logs


def test_filter_page_shows_an_old_tick_on_the_number_it_is_now(step):
    cells = pd.Series([2026.0, 2025.0, "n/a"], dtype=object)
    _got, page, _ = _filtered(step, cells, dict(kind="include",
                                                values=["2026.0"]))
    assert 'data-val="2026" checked' in page
    assert 'data-val="2025">' in page and "2026.0" not in page


def test_filter_page_goes_by_the_clock_of_the_time_zone(step):
    cells = D(["2026-04-30 23:30", "2026-05-01 00:30"]).tz_localize(
        "Europe/London")
    got, _page, _ = _filtered(step, cells, dict(kind="dates",
                                                to="2026-04-30"))
    assert got == [cells[0]]


def test_filter_page_and_dates_in_the_other_order(step):
    """Nobody filters by them: the table goes through, and the page says why
    there is no picker. With a filter on them it stops."""
    cells = ["04/25/2026", "04/03/2026"]
    out, ctx = step("viz.filter_page", pd.DataFrame({"c": cells}))
    assert out["filtered"]["c"].tolist() == cells
    assert "Change the flow&#x27;s date order" in out["view"] and ctx.logs
    with pytest.raises(dates.DateOrderError):
        _filtered(step, cells, dict(kind="dates", to="2026-04-10"))
    assert _filtered(step, cells, dict(kind="dates", to="2026-04-10"),
                     "month")[0] == ["04/03/2026"]


def test_filter_page_gives_each_of_two_like_columns_its_own_filter(step):
    table = pd.DataFrame([["x", "p"], ["y", "q"]], columns=["c", "c"])
    out, _ = step("viz.filter_page", table, filters=json.dumps(
        {"c.1": {"kind": "include", "values": ["q"]}}))
    assert out["filtered"].values.tolist() == [["y", "q"]]
    out, _ = step("viz.filter_page", table.set_axis(["a, b", "c"], axis=1),
                  exclude='"a, b"')
    assert 'data-filter-col="a, b"' not in out["view"]


def test_filter_page_keeps_rows_no_filter_is_on(step):
    table = pd.DataFrame({"n": [1, 2], "d": D([None, None])})
    out, _ = step("viz.filter_page", table, keep_nulls=False)
    assert len(out["filtered"]) == 2
    assert 'data-kind="none"' in out["view"]


# ----------------------------------------------- a filter that is not used

@pytest.mark.parametrize("rule, settings, why", [
    ({"gone": dict(kind="include", values=["x"])}, {},
     "'gone' is not used, so every row passes it: the table has no such"),
    ({"c": dict(kind="range", min=1, max=2)}, {},
     "it was saved as a range of numbers, and the column now shows as a list"),
    ({"n": dict(kind="contains", text="1")}, {},
     "it was saved as a text to look for, and the column now holds numbers"),
    ({"n": dict(kind="range", min=2, max=9)}, dict(exclude="n"),
     "the column is under Exclude columns"),
    # these hold nothing back, so nobody misses them
    ({"gone": dict(kind="contains", text=" ")}, {}, None),
    ({"c": dict(kind="dates")}, {}, None),
    ({"n": dict(kind="range", min=0, max=9)}, {}, None),
])
def test_filter_page_says_when_a_saved_filter_is_not_used(step, rule, settings,
                                                          why):
    table = pd.DataFrame({"c": ["x", "y"], "n": [1, 2]})
    out, ctx = step("viz.filter_page", table, filters=json.dumps(rule),
                    **settings)
    assert len(out["filtered"]) == 2
    assert [why in line for line in ctx.losses] == [True] * bool(why), \
        ctx.losses
    # without rows there is nothing to let through
    assert not step("viz.filter_page", table[:0], filters=json.dumps(rule),
                    **settings)[1].losses


@pytest.mark.parametrize("field, value, lost", [
    ("Region = choice region", "N", True),
    ("Units = slider region", 40, True),
    ("Region = choice region", None, False),
    ("Region = choice", "N", False),
    ("Region = choice area", "N", False),
])
def test_input_panel_says_when_a_field_is_not_used(step, field, value, lost):
    table = pd.DataFrame({"area": ["N", "S"]})
    name = field.split()[0].lower()
    out, ctx = step("input.input_panel", table, fields=field,
                    value=json.dumps({name: value}))
    assert len(out["filtered"]) == (1 if "area" in field else 2)
    assert len(ctx.losses) == lost
    if lost:
        assert "is not used, so every row passes it" in ctx.losses[0]
        assert "No column called 'region'. The table has: area" \
            in ctx.losses[0]


def test_slicer_says_when_a_tick_goes_deeper_than_its_columns(step):
    table = pd.DataFrame({"region": ["N", "N", "S"], "shop": ["a", "b", "a"]})
    ticks = dict(selected='[["N", "a"]]')
    out, ctx = step("viz.slicer", table, column="region, shop", **ticks)
    assert len(out["table"]) == 1 and not ctx.losses
    out, ctx = step("viz.slicer", table, column="region", **ticks)
    assert len(out["table"]) == 2 and "'N > a'" in ctx.losses[0]
