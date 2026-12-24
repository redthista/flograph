"""What stands along a chart's axis is what the cells say. Only a column of
whole days goes on a scale of dates; months, quarters, times of day and a
Total beside them are names, each with a place and a bar of its own. Days stay
names as well in a histogram, and where a setting goes by places.
"""
from __future__ import annotations

import datetime as dt
import itertools
import json

import pandas as pd
import pytest

from flograph.core import chart_rules, dates
from flograph.core.script import compile_run
from tests.conftest import FakeContext

SHOW, PER_VALUE = "flograph.viz.show_plotly", "flograph.viz.chart_per_value_plotly"
PLOT, PLOTS = "flograph.viz.show_plot", "flograph.viz.chart_per_value"

TEXTS = [object, "string", "category", *(["str"] if pd.__version__ >= "3" else [])]
DAYS = ["21/04/2026", "20/04/2026", "22/04/2026", "21/04/2026"]
BAR = {"kind": "bar", "x": "x", "y": "n"}


@pytest.fixture
def run(registry):
    def go(step, params, table, **more):
        pytest.importorskip("matplotlib" if step in (PLOT, PLOTS) else "plotly")
        spec = registry.get(step)
        ctx = FakeContext(params=spec.default_params() | params)
        return compile_run(spec.source, step)(ctx, table=table, **more), ctx
    return go


def rows(labels, dtype=object, **more) -> pd.DataFrame:
    return pd.DataFrame({"x": pd.Series(labels, dtype=object).astype(dtype),
                         "n": range(1, len(labels) + 1), **more})


def bars(figure, name="x", length="y") -> dict:
    """{name: length} of every bar, in the order they stand."""
    return {str(label): float(size) for trace in figure.data
            for label, size in zip(trace[name], trace[length])}


def drawn(figure) -> list:
    return [str(label)[:10] for trace in figure.data for label in trace.x]


# --------------------------------------------------------- labels as written

@pytest.mark.parametrize("dtype", TEXTS)
@pytest.mark.parametrize("kind, how", [("bar", "none"), ("bar", "sum"), ("line", "sum")])
@pytest.mark.parametrize("labels", [
    ["Jan 2026", "Feb 2026", "Mar 2026", "Q1 2026", "Apr 2026"],
    ["Q1 2026", "Q2 2026", "Q3 2026", "Total"],
    ["2026-01", "2026-02", "2026-03", "YTD"],
    ["20/04/2026", "21/04/2026", "TBC"],
    ["2026-04-20", "2026-04-21", "TBC"],
    ["9:00", "10:30", "12:15"],
    ["01.2026", "02.2026", "03.2026"],
    ["10-12", "13-15", "16-18"],
])
def test_each_label_has_a_place_of_its_own(run, labels, kind, how, dtype):
    out, ctx = run(SHOW, BAR | {"kind": kind, "summarise": how}, rows(labels, dtype))
    assert bars(out["figure"]) == dict(zip(labels, range(1, len(labels) + 1)))
    assert list(bars(out["figure"])) == labels
    assert not ctx.losses


@pytest.mark.parametrize("dtype", TEXTS)
def test_lying_down_as_well(run, dtype):
    labels = ["Mar 2026", "Total", "Jan 2026", "Q1 2026", "Feb 2026"]
    out, _ = run(SHOW, BAR | {"orientation": "horizontal", "x": "n", "y": "x", "summarise": "sum"},
                 rows(labels, dtype))
    assert bars(out["figure"], "y", "x") == {
        "Jan 2026": 3, "Feb 2026": 5, "Mar 2026": 1, "Q1 2026": 4, "Total": 2}
    assert list(bars(out["figure"], "y", "x")) == [
        "Jan 2026", "Feb 2026", "Mar 2026", "Q1 2026", "Total"]


@pytest.mark.parametrize("labels, kind", [
    (["2026-04-20", "2026-04-21", "TBC"], "category"),      # Plotly would leave TBC out
    (["2026-01", "2026-02", "YTD"], "category"),
    (["10-12", "13-15", "16-18"], "category"),
    (["2009-10", "2010-11", "2011-12"], "category"),        # years, not October 2009
    (["2026-04-20", "2026-04-21"], None),
    (["2026-01", "2026-02"], None),
    (["North", "South"], None),
    ([], None), ([None, None], None),
])
def test_plotly_takes_no_name_for_a_date(run, labels, kind):
    out, _ = run(SHOW, BAR, rows(labels))
    assert out["figure"].layout.xaxis.type == kind
    if labels and labels[0]:
        out, _ = run(PER_VALUE, BAR | {"split_by": "n"}, rows(labels))
        assert {figure.layout.xaxis.type for figure in out["figures"]} == {kind}


def test_a_sheet_with_real_dates_among_the_words(run):
    cells = [pd.Timestamp("2026-04-21"), "TBC", dt.datetime(2026, 4, 20), dt.date(2026, 4, 22)]
    out, _ = run(SHOW, BAR | {"summarise": "sum"}, rows(cells))
    assert list(bars(out["figure"])) == ["2026-04-20", "2026-04-21", "2026-04-22", "TBC"]
    out, _ = run(SHOW, BAR, rows([dt.time(9), dt.time(10, 30)]))
    assert list(bars(out["figure"])) == ["09:00:00", "10:30:00"]


@pytest.mark.parametrize("dtype", TEXTS)
@pytest.mark.parametrize("labels", [DAYS, [*DAYS, None], [*DAYS, "n/a"], DAYS[:1]])
def test_whole_days_are_drawn_to_scale(run, labels, dtype):
    out, ctx = run(SHOW, BAR, rows(labels, dtype))
    assert drawn(out["figure"])[:4] == ["2026-04-21", "2026-04-20", "2026-04-22", "2026-04-21"][:len(labels)]
    assert len(ctx.losses) == ("n/a" in labels)


@pytest.mark.parametrize("kind", ["line", "scatter"])
@pytest.mark.parametrize("cells", [["007", "012", "100"], [True, False, True]])
def test_names_up_the_side_stay_names(run, kind, cells):
    table = pd.DataFrame({"n": [5.5, 1.5, 9], "side": cells})
    out, _ = run(SHOW, {"kind": kind, "x": "n", "y": "side"}, table)
    assert [str(cell) for cell in out["figure"].data[0].y] == [str(cell) for cell in cells]


# ------------------------------------------------------------- order of time

@pytest.mark.parametrize("labels, wanted", [
    (["Q2 2026", "Total", "Q4 2025", "Q1 2026"], ["Q4 2025", "Q1 2026", "Q2 2026", "Total"]),
    (["Apr 2026", "Aug 2026", "Jan 2026"], ["Jan 2026", "Apr 2026", "Aug 2026"]),
    (["10:30", "9:00", "TBC", "12:15"], ["9:00", "10:30", "12:15", "TBC"]),
    (["TBC", "02/05/2026", "30/04/2026"], ["30/04/2026", "02/05/2026", "TBC"]),
    (["Q1 2026", "Jan 2026", "Mar 2026", "Feb 2026"], ["Jan 2026", "Feb 2026", "Mar 2026", "Q1 2026"]),
    # in order as they stand
    (["Q1 2026", "Jan 2026", "Feb 2026"], ["Q1 2026", "Jan 2026", "Feb 2026"]),
    (["2026", "Jan 2026", "Feb 2026"], ["2026", "Jan 2026", "Feb 2026"]),
    (["Jan 2026"], ["Jan 2026"]),
])
def test_order_of_time(labels, wanted):
    assert [labels[at] for at in chart_rules.time_order(labels, "x")] == wanted


@pytest.mark.parametrize("labels", [["North", "East"], ["A1", "10-12"], [], [1, 2]])
def test_no_order_of_time(labels):
    assert chart_rules.time_order(labels, "x") is None


def test_totals_go_by_time_and_other_names_come_last(run):
    labels = ["TBC", "22/04/2026", "TBC", "20/04/2026", "Mon", "22/04/2026"]
    for kind in ("bar", "line", "funnel"):
        out, ctx = run(SHOW, BAR | {"kind": kind, "summarise": "sum"}, rows(labels))
        assert drawn(out["figure"]) == ["20/04/2026", "22/04/2026", *(
            ["TBC", "Mon"] if kind != "line" else ["Mon", "TBC"])]
        assert not ctx.losses


def test_a_category_keeps_the_order_it_was_given(run):
    labels = ["Q2 2026", "Q1 2026", "Total"]
    table = rows(labels).assign(x=pd.Categorical(labels, labels, ordered=True))
    out, _ = run(SHOW, BAR | {"kind": "line", "summarise": "sum"}, table)
    assert drawn(out["figure"]) == labels


def test_months_first(run):
    labels = ["05/02/2026", "TBC", "04/30/2026"]
    with dates.using("month"):
        out, ctx = run(SHOW, BAR | {"summarise": "sum"}, rows(labels))
        assert drawn(out["figure"]) == ["04/30/2026", "05/02/2026", "TBC"]
        assert not ctx.losses
    # names in the wrong order are still names: drawn, and said
    out, ctx = run(SHOW, BAR | {"summarise": "sum"}, rows(labels))
    assert bars(out["figure"]) == {"05/02/2026": 1, "TBC": 2, "04/30/2026": 3}
    (said,) = ctx.losses
    assert "'04/30/2026'" in said and "date order" in said


# ---------------------------------------------------------- names of the marks

@pytest.mark.parametrize("dtype", TEXTS)
@pytest.mark.parametrize("how", ["none", "sum"])
def test_colours_go_by_the_cells(run, dtype, how):
    table = rows(DAYS, dtype, paint=["#111111", "#222222", "#333333", "#111111"])
    out, _ = run(SHOW, BAR | {"color": "x", "summarise": how} | (
        {"color_map_column": "paint"} if how == "none" else {}), table)
    traces = out["figure"].data
    assert [trace.name for trace in traces] == ["21/04/2026", "20/04/2026", "22/04/2026"]
    if how == "none":
        assert [trace.marker.color for trace in traces] == ["#111111", "#222222", "#333333"]
    assert out["figure"].layout.legend.title.text == "x"
    out, _ = run(PER_VALUE, BAR | {"color": "x", "split_by": "paint"}, table)
    assert [figure.data[0].name for figure in out["figures"]] == ["21/04/2026", "20/04/2026", "22/04/2026"]


def test_text_facets_and_hover_go_by_the_cells(run):
    table = rows(DAYS[:3])
    out, _ = run(SHOW, BAR | {"text": "x"}, table)
    assert list(out["figure"].data[0].text) == DAYS[:3]
    out, _ = run(SHOW, BAR | {"facet_col": "x"}, table)
    assert [note.text for note in out["figure"].layout.annotations] == [f"x={day}" for day in DAYS[:3]]
    out, _ = run(SHOW, BAR | {"kind": "scatter", "hover_name": "x", "symbol": "x"}, table)
    assert [trace.hovertext[0] for trace in out["figure"].data] == DAYS[:3]
    assert list(out["table"].columns) == ["x", "n"]


def test_a_blank_among_the_colours(run):
    """Plotly itself stops at the <NA> that the newer kinds of text have."""
    out, _ = run(SHOW, BAR | {"color": "x"}, rows([*DAYS[:2], None], "string"))
    assert [trace.name for trace in out["figure"].data] == DAYS[:2]


def test_a_heading_like_the_copys(run):
    out, _ = run(SHOW, BAR | {"color": "x"}, rows(DAYS[:2], **{"x ": 7}))
    assert [trace.name for trace in out["figure"].data] == DAYS[:2]


# ------------------------------------------------------------------- lengths

NUMBERS = ["float64", "Float64", "Int64", "int64[pyarrow]"]


@pytest.mark.parametrize("how", ["none", "average"])
@pytest.mark.parametrize("one", NUMBERS)
@pytest.mark.parametrize("other", NUMBERS)
def test_two_columns_of_any_kind_of_number(run, one, other, how):
    if "pyarrow" in one + other:
        pytest.importorskip("pyarrow")
    table = pd.DataFrame({"x": ["N", "S"], "a": pd.Series([10, 20]).astype(one),
                          "b": pd.Series([1, 2]).astype(other)})
    out, _ = run(SHOW, {"kind": "bar", "x": "x", "y": "a, b", "summarise": how}, table)
    assert [(trace.name, list(trace.x), list(trace.y)) for trace in out["figure"].data] == [
        ("a", ["N", "S"], [10, 20]), ("b", ["N", "S"], [1, 2])]


@pytest.mark.parametrize("step", [PLOT, PLOTS])
@pytest.mark.parametrize("kind", ["bar", "line", "scatter"])
@pytest.mark.parametrize("dtype", ["Int64", "Float64", "int64[pyarrow]"])
def test_a_blank_in_any_kind_of_number(run, step, kind, dtype):
    if "pyarrow" in dtype:
        pytest.importorskip("pyarrow")
    table = pd.DataFrame({"x": list("abc"), "n": pd.array([3, None, 5], dtype=dtype), "all": "x"})
    out, _ = run(step, {"kind": kind, "x": "x", "y": "n"} | ({"split_by": "all"} if step == PLOTS else {}), table)
    axes = (out["figure"] if step == PLOT else out["figures"][0]).axes[0]
    if kind == "bar":
        assert [bar.get_height() for bar in axes.patches][::2] == [3, 5]


MONTHLY = ["1200.5", "1350", "980.25", "1410.75", "1100", "1275.4"]


@pytest.mark.parametrize("last, lost", [("1275.4", 0), ("n/a", 1), (None, 0)])
def test_amounts_held_as_text_per_month_stand_up(run, last, lost):
    table = pd.DataFrame({"month": range(1, 7), "revenue": [*MONTHLY[:5], last]})
    out, ctx = run(SHOW, {"kind": "bar", "x": "month", "y": "revenue"}, table)
    (trace,) = out["figure"].data
    assert list(trace.x) == [1, 2, 3, 4, 5, 6]
    assert list(trace.y)[:5] == [1200.5, 1350, 980.25, 1410.75, 1100]
    assert len(ctx.losses) == lost
    assert any("set Orientation to horizontal" in line for line in ctx.logs)

    out, _ = run(SHOW, {"kind": "bar", "x": "month", "y": "revenue", "orientation": "horizontal"}, table)
    assert list(out["figure"].data[0].y)[:2] == MONTHLY[:2]


def test_two_amounts_of_which_one_is_text(run):
    table = pd.DataFrame({"month": [1, 2, 3], "revenue": MONTHLY[:3], "cost": [1, 2, 3]})
    out, _ = run(SHOW, {"kind": "bar", "x": "month", "y": "revenue, cost"}, table)
    assert [list(trace.y) for trace in out["figure"].data] == [[1200.5, 1350, 980.25], [1, 2, 3]]
    with pytest.raises(ValueError, match="'revenue'"):
        run(SHOW, {"kind": "bar", "x": "month", "y": "revenue, cost"}, table.assign(revenue=list("abc")))


def test_a_length_that_names_nothing_in_a_row(run):
    """Counts per shop: the amounts jump about, so the text names the bars."""
    table = pd.DataFrame({"sold": [41, 3, 170], "shop": ["3", "7", "20"]})
    out, _ = run(SHOW, {"kind": "bar", "x": "sold", "y": "shop"}, table)
    assert list(out["figure"].data[0].y) == ["3", "7", "20"]


# ---------------------------------------------------- saved clicks and zooms

@pytest.mark.parametrize("labels, picked, kept", [
    (["20/04/2026", "TBC", "21/04/2026", "TBC"], ["TBC"], [2, 4]),
    (["9:00", "10:30", "9:00"], ["9:00"], [1, 3]),
    (["Jan 2026", "Total", "Feb 2026"], ["Total", "Feb 2026"], [2, 3]),
    (["Q1 2026", "Q2 2026"], ["Q2 2026"], [2]),
    (["2026-01", "2026-02", "2026-01"], ["2026-01-01"], [1, 3]),        # as Plotly sends it
    (["2026-01", "2026-02", "2026-01"], ["2026-01"], [1, 3]),
    (["2026-04-20 10:30:00", "2026-04-21 09:00:00"], ["2026-04-20 10:30"], [1]),
    (["20/04/2026", "21/04/2026"], ["21/04/2026"], [2]),
    (["20/04/2026", "21/04/2026"], ["2026-04-21"], [2]),
])
@pytest.mark.parametrize("dtype", TEXTS)
def test_a_saved_click_finds_its_rows(run, labels, picked, kept, dtype):
    out, ctx = run(SHOW, BAR | {"on_click": "select many", "selected": json.dumps(picked)},
                   rows(labels, dtype))
    assert list(out["table"].n) == kept
    assert set(out["selected"]) == {labels[at - 1] for at in kept}


WEEK = ["20/04/2026", "21/04/2026", "22/04/2026", "23/04/2026", "24/04/2026"]
ISO = ["2026-04-20", "2026-04-21", "2026-04-22", "2026-04-23", "2026-04-24"]
PLACES, SPAN = [0.5, 2.5], ["2026-04-20 12:00:00", "2026-04-22 12:00:00"]


@pytest.mark.parametrize("labels, zoom, view", [
    (WEEK, {"range": PLACES, "values": WEEK[1:3]}, SPAN),       # saved when they were names
    (ISO, {"range": PLACES, "values": ISO[1:3]}, SPAN),
    (WEEK, {"range": SPAN}, SPAN),
    (ISO, {"range": SPAN}, SPAN),
    ([*WEEK, "TBC"], {"range": SPAN}, PLACES),                  # and the other way round
    ([*ISO, "TBC"], {"range": SPAN}, PLACES),
    ([*WEEK, "TBC"], {"range": PLACES, "values": WEEK[1:3]}, PLACES),
    ([None, *WEEK], {"range": PLACES, "values": WEEK[1:3]}, SPAN),
])
@pytest.mark.parametrize("dtype", TEXTS)
def test_a_saved_zoom_shows_the_same_bars(run, labels, zoom, view, dtype):
    out, _ = run(SHOW, BAR | {"on_click": "select one", "view_range": json.dumps({"x": zoom})},
                 rows(labels, dtype))
    assert list(out["figure"].layout.xaxis.range) == view
    assert list(out["table"].x) == (WEEK if WEEK[0] in labels else ISO)[1:3]


def test_a_saved_zoom_on_days_that_are_gone(run):
    out, ctx = run(SHOW, BAR | {"on_click": "select one", "view_range": json.dumps(
        {"x": {"range": PLACES, "values": ["01/01/2020"]}})}, rows(WEEK))
    assert out["figure"].layout.xaxis.range is None
    assert len(out["table"]) == 5
    assert any("fits nothing" in line for line in ctx.logs)


@pytest.mark.parametrize("kind, labels, was, now, kept", [
    # was: the places and the names that the last version saved
    ("line", ["1", "2", "9", "10", "11", "12"], ["10", "11", "12"], [2.5, 5.5], ["10", "11", "12"]),
    ("line", ["8:00", "9:00", "10:00", "11:00", "12:00"], ["11:00", "12:00", "8:00"], None, None),
    ("bar", ["Jun 2026", "May 2026", "Apr 2026", "Mar 2026", "Feb 2026", "Jan 2026"], ["May 2026", "Apr 2026", "Mar 2026"],
     [1.5, 4.5], ["May 2026", "Apr 2026", "Mar 2026"]),
    ("bar", ["TBC", "20/04/2026", "21/04/2026", "22/04/2026"], ["20/04/2026", "21/04/2026", "22/04/2026"],
     [-0.5, 2.5], ["20/04/2026", "21/04/2026", "22/04/2026"]),
    ("bar", ["Jan 2026", "Feb 2026", "Mar 2026", "Apr 2026"], ["Feb 2026", "Mar 2026", "Apr 2026"],
     [0.6, 3.4], ["Feb 2026", "Mar 2026", "Apr 2026"]),              # where they were: as it was saved
    ("bar", ["Jan 2026", "Mar 2026", "Q1 2026", "Feb 2026"], ["Mar 2026", "Q1 2026"], [1.5, 3.5], ["Mar 2026", "Q1 2026"]),
    ("bar", ["N", "S", "E"], ["S", "Gone"], [0.5, 1.5], ["S"]),
    ("bar", ["N", "S", "E"], ["Gone"], None, None),
])
def test_a_saved_zoom_goes_by_its_names(run, kind, labels, was, now, kept):
    zoom = {"x": {"range": [0.6, 3.4], "values": was}}
    out, ctx = run(SHOW, BAR | {"kind": kind, "summarise": "sum", "on_click": "select one",
                                "view_range": json.dumps(zoom)}, rows(labels))
    span = out["figure"].layout.xaxis.range
    assert (list(span) if span else None) == now
    assert list(out["table"].x) == (kept or labels)
    assert any("fits nothing" in line for line in ctx.logs) == (now is None)
    if now:         # the chart shows what the table hands on
        names = out["figure"].layout.xaxis.categoryarray
        assert {name for at, name in enumerate(names) if now[0] < at < now[1]} == set(kept)


def test_a_saved_zoom_up_the_side_and_as_plotted(run):
    labels = ["Mar 2026", "Feb 2026", "Jan 2026", "Q1 2026"]        # the last at the bottom
    lying = BAR | {"orientation": "horizontal", "x": "n", "y": "x", "summarise": "sum", "on_click": "select one"}
    out, _ = run(SHOW, lying | {"view_range": '{"y": {"range": [1.4, 0.6], "values": ["Jan 2026"]}}'}, rows(labels))
    assert list(out["figure"].layout.yaxis.categoryarray) == ["Q1 2026", "Mar 2026", "Feb 2026", "Jan 2026"]
    assert list(out["figure"].layout.yaxis.range) == [3.5, 2.5]
    assert list(out["table"].x) == ["Jan 2026"]
    out, _ = run(SHOW, BAR | {"category_order": "as plotted", "summarise": "sum", "on_click": "select one",
                              "view_range": '{"x": {"range": [-0.5, 0.5], "values": ["Mar 2026"]}}'}, rows(labels))
    assert list(out["figure"].layout.xaxis.range) == [1.5, 2.5]


# ------------------------------------------------------ days that stay names

SHUFFLED = ["02/05/2026", "20/04/2026", "02/05/2026", "21/04/2026"]
IN_TIME = ["20/04/2026", "21/04/2026", "02/05/2026"]


def places(figure, axis="x") -> list:
    return list(figure.layout[f"{axis}axis"].categoryarray or ())


@pytest.mark.parametrize("dtype", TEXTS)
@pytest.mark.parametrize("kind", ["histogram", "density_heatmap", "density_contour"])
def test_a_histogram_has_a_bar_for_each_day(run, kind, dtype):
    params = {"kind": kind, "x": "x"} | ({"y": "n"} if kind != "histogram" else {})
    out, ctx = run(SHOW, params, rows(SHUFFLED, dtype))
    assert list(out["figure"].data[0].x) == SHUFFLED
    assert places(out["figure"]) == IN_TIME
    assert not ctx.losses

    words = ["2 May 2026", "20 Apr 2026", "2 May 2026"]
    assert places(run(SHOW, params, rows(words, dtype))[0]["figure"]) == ["20 Apr 2026", "2 May 2026"]
    # Plotly's own dates, and a number of bins that somebody asked for
    for cells in (ISO, pd.to_datetime(ISO)):
        figure = run(SHOW, params, rows(cells))[0]["figure"]
        assert places(figure) == [] and drawn(figure) == ISO
    bins = {"nbins": 2} if kind == "histogram" else {"nbinsx": 2}
    figure = run(SHOW, params | bins, rows(SHUFFLED, dtype))[0]["figure"]
    assert places(figure) == [] and drawn(figure)[:2] == ["2026-05-02", "2026-04-20"]


def test_a_histogram_per_value_has_its_own_days(run):
    table = rows(SHUFFLED, shop=["b", "b", "b", "a"])
    out, _ = run(PER_VALUE, {"kind": "histogram", "x": "x", "split_by": "shop"}, table)
    assert [places(figure) for figure in out["figures"]] == [["21/04/2026"], ["20/04/2026", "02/05/2026"]]


def test_the_days_are_put_in_order_once_for_all_charts(run, monkeypatch):
    seen, look = [], chart_rules._in_time
    monkeypatch.setattr(chart_rules, "_in_time", lambda cells, column: seen.append(column) or look(cells, column))
    out, _ = run(PER_VALUE, {"kind": "histogram", "x": "x", "split_by": "n"}, rows(SHUFFLED * 5))
    assert len(out["figures"]) == 20 and len(seen) == 2


def test_days_up_the_side_of_a_heatmap_go_up(run):
    out, _ = run(SHOW, {"kind": "density_heatmap", "x": "n", "y": "x"}, rows(SHUFFLED))
    assert places(out["figure"], "y") == IN_TIME


def test_a_day_with_two_spellings_has_one_bar(run):
    labels = ["2/4/2026", "01/04/2026", "02/04/2026", "1 Apr 2026"]
    out, _ = run(SHOW, {"kind": "histogram", "x": "x", "on_click": "select one",
                        "selected": '["2/4/2026"]'}, rows(labels))
    assert list(out["figure"].data[0].x) == ["2/4/2026", "01/04/2026", "2/4/2026", "01/04/2026"]
    assert places(out["figure"]) == ["01/04/2026", "2/4/2026"]
    assert list(out["table"].x) == ["2/4/2026", "02/04/2026"]


def test_names_need_no_date_order(run):
    labels = ["05/02/2026", "04/30/2026"]
    out, ctx = run(SHOW, {"kind": "histogram", "x": "x"}, rows(labels))
    assert list(out["figure"].data[0].x) == labels and not places(out["figure"])
    (said,) = ctx.losses
    assert "'04/30/2026'" in said and "date order" in said
    _, ctx = run(SHOW, BAR | {"category_order": "total descending"}, rows(labels))
    assert not ctx.losses                       # an order that needs no time
    with pytest.raises(dates.DateOrderError):
        run(SHOW, BAR, rows(labels))


BY_PLACE = [
    ({"category_order": "total descending"}, "total descending"),
    ({"chart_rules": "axis x order total descending"}, "total descending"),
    ({"min_x": "-0.5", "max_x": "2.5"}, "array"),
    ({"chart_rules": "axis x range -0.5 2.5"}, "array"),
    ({"line_at": "2", "line_axis": "x"}, "array"),
    ({"chart_rules": 'line at 2 on x red label "Start"'}, "array"),
    ({"layout_json": '{"shapes": [{"type": "rect", "x0": 0.5, "x1": 2, "y0": 0, "y1": 9}]}'}, "array"),
    ({"layout_json": '{"xaxis_range": [-0.5, 2.5]}'}, "array"),
    ({"layout_json": '{"xaxis": {"type": "category"}}'}, "array"),
]


@pytest.mark.parametrize("how", ["none", "sum"])
@pytest.mark.parametrize("params, order", BY_PLACE)
def test_days_are_names_where_a_setting_goes_by_places(run, params, order, how):
    out, ctx = run(SHOW, BAR | {"summarise": how} | params, rows(SHUFFLED))
    figure = out["figure"]
    assert drawn(figure) == (SHUFFLED if how == "none" else IN_TIME)
    assert figure.layout.xaxis.categoryorder == order and places(figure) == IN_TIME
    assert not ctx.losses
    if how == "none":
        out, _ = run(PER_VALUE, BAR | {"split_by": "all"} | params, rows(SHUFFLED, all=1))
        assert drawn(out["figures"][0]) == SHUFFLED
        assert out["figures"][0].layout.xaxis.categoryorder == order


@pytest.mark.parametrize("params, order", BY_PLACE)
def test_or_in_the_style_that_is_wired_in(run, params, order):
    style = {"kind": "flograph.plotly_style", "layers": [params]}
    for step, more in ((SHOW, {}), (PER_VALUE, {"split_by": "all"})):
        out, _ = run(step, BAR | more, rows(SHUFFLED, all=1), style=style)
        figure = out["figure"] if step == SHOW else out["figures"][0]
        assert drawn(figure) == SHUFFLED and figure.layout.xaxis.categoryorder == order


@pytest.mark.parametrize("params", [
    {"layout_json": '{"xaxis": {"range": ["2026-04-20", "2026-04-22"]}}'},
    {"layout_json": '{"shapes": [{"type": "line", "x0": "2026-04-21", "x1": "2026-04-21", "y0": 0, "y1": 9}]}'},
    {"layout_json": '{"shapes": [{"type": "line", "xref": "paper", "x0": 0, "x1": 1, "y0": 3, "y1": 3}]}'},
    {"layout_json": '{"xaxis": {"range": [1776643200000, 1776816000000]}}'},
    {"chart_rules": "line at 3 red\naxis y range 0 9\naxis x angle -45"},
    {"min_y": "0", "max_y": "9", "min_x": "-0.5"}, {"line_at": "3"},
])
def test_other_settings_leave_days_on_their_scale(run, params):
    out, _ = run(SHOW, BAR | params, rows(SHUFFLED))
    assert drawn(out["figure"]) == ["2026-05-02", "2026-04-20", "2026-05-02", "2026-04-21"]


def test_lying_bars_by_place(run):
    table = rows(SHUFFLED, all=1)
    lying = {"kind": "bar", "orientation": "horizontal", "x": "n", "y": "x"}
    out, _ = run(SHOW, lying | {"chart_rules": "axis y range -0.5 1.5"}, table)
    assert places(out["figure"], "y") == IN_TIME[::-1]          # the first at the top, as other names
    for more in ({"chart_rules": "axis y range -0.5 1.5"}, {"min_y": "-0.5", "max_y": "1.5"}):
        out, _ = run(PER_VALUE, lying | {"split_by": "all"} | more, table)
        assert places(out["figures"][0], "y") == IN_TIME        # and there at the bottom


# ---------------------------------------------------- the days of a compare table

GOALS = pd.DataFrame({"x": pd.to_datetime(["2026-04-20", "2026-04-21", "2026-04-22"]), "goal": [12, 25, 28]})


@pytest.mark.parametrize("compare", [
    GOALS, GOALS.assign(x=["20/04/2026", "21/04/2026", "22/04/2026"]),
    GOALS.assign(x=["2026-04-20", "2026-04-21", "2026-04-22"]), GOALS.assign(x=GOALS.x.dt.date)])
@pytest.mark.parametrize("labels", [
    ["2026-04-20", "2026-04-21", "Total"], ["20/04/2026", "21/04/2026", "Total"],
    [dt.datetime(2026, 4, 20), dt.datetime(2026, 4, 21), "TBC"], ["20 Apr 2026", "21 Apr 2026", "Total"]])
@pytest.mark.parametrize("how", ["none", "sum"])
def test_a_goal_stands_over_its_day(run, labels, compare, how):
    out, _ = run(SHOW, BAR | {"summarise": how, "chart_rules": "series goal from compare"},
                 rows(labels), compare=compare)
    names, goals = (list(trace.x) for trace in out["figure"].data)
    assert goals[:2] == names[:2] and len(goals) == 3
    assert isinstance(goals[2], str) and "T00" not in goals[2]      # a day that the chart hasn't got
    assert list(out["figure"].data[1].y) == [12, 25, 28]


@pytest.mark.parametrize("labels", [["2026-04-20T00:00:00Z", "2026-04-21T00:00:00Z", "Total"],
                                    ["2026-04-20T00:00:00+01:00", "2026-04-21T00:00:00+01:00", "Total"]])
@pytest.mark.parametrize("zone", [None, "UTC", "Europe/London"])
def test_a_goal_over_a_day_with_a_time_zone(run, labels, zone):
    goals = pd.DataFrame({"x": pd.to_datetime(["2026-04-20", "2026-04-21"]).tz_localize(zone), "goal": [12, 25]})
    out, _ = run(SHOW, BAR | LINE, rows(labels), compare=goals)
    assert list(out["figure"].data[1].x) == labels[:2]


@pytest.mark.parametrize("labels", [["2024-01-01", "2025-01-01", "Total"], ["01/01/2024", "01/01/2025", "Total"]])
@pytest.mark.parametrize("years", [[2024, 2025], ["2024", "2025"], [2024.0, 2025.0]])
def test_a_goal_for_a_year_beside_a_total(run, labels, years):
    out, _ = run(SHOW, BAR | LINE, rows(labels), compare=pd.DataFrame({"x": years, "goal": [12, 25]}))
    assert list(out["figure"].data[1].x) == labels[:2]


def test_a_goal_where_days_stay_names(run):
    out, _ = run(SHOW, {"kind": "histogram", "x": "x", "y": "n", "chart_rules": "series goal from compare"},
                 rows(["20/04/2026", "21/04/2026", "22/04/2026"]), compare=GOALS)
    assert list(out["figure"].data[1].x) == ["20/04/2026", "21/04/2026", "22/04/2026"]


@pytest.mark.parametrize("compare", [
    ["2026/04/20", "2026/04/21", "2026/04/22"], ["20260420", "20260421", "20260422"], [20260420, 20260421, 20260422]])
@pytest.mark.parametrize("labels", [
    ["20/04/2026", "21/04/2026", "22/04/2026"], ["2026-04-20", "2026-04-21", "2026-04-22"],
    [dt.datetime(2026, 4, 20), dt.datetime(2026, 4, 21), dt.datetime(2026, 4, 22)]])
def test_a_goal_on_a_scale_of_days(run, labels, compare):
    out, _ = run(SHOW, BAR | {"chart_rules": "series goal from compare"}, rows(labels), compare=GOALS.assign(x=compare))
    assert [str(day)[:10] for day in out["figure"].data[1].x] == ["2026-04-20", "2026-04-21", "2026-04-22"]


def test_plain_numbers_are_no_days(run):
    out, ctx = run(SHOW, BAR | {"chart_rules": "series goal from compare"}, rows(DAYS), compare=GOALS.assign(x=[1, 2, 3]))
    assert len(out["figure"].data) == 1 and any("holds numbers, not dates" in line for line in ctx.logs)


def test_goals_in_the_other_date_order_stop(run):
    """05/04/2026 stood over 5 April, and 04/20/2026 beside the chart."""
    goals = GOALS.assign(x=["04/20/2026", "04/27/2026", "05/04/2026"])
    for labels in (["2026-04-05", "2026-04-20", "Total"], ["05/04/2026", "20/04/2026", "Total"]):
        with pytest.raises(dates.DateOrderError):
            run(SHOW, BAR | {"chart_rules": "series goal from compare"}, rows(labels), compare=goals)
    labels = ["04/20/2026", "05/04/2026", "Total"]              # the very same texts
    out, _ = run(SHOW, BAR | {"chart_rules": "series goal from compare"}, rows(labels),
                 compare=GOALS[:2].assign(x=labels[:2]))
    assert list(out["figure"].data[1].x) == labels[:2]


@pytest.mark.parametrize("kind, how", [("bar", "sum"), ("histogram", "none"), ("line", "sum")])
@pytest.mark.parametrize("labels", [["Mar 2026", "Jan 2026", "Feb 2026"], ["22/04/2026", "20/04/2026", "21/04/2026"]])
def test_a_line_over_bars_runs_from_left_to_right(run, labels, kind, how):
    out, _ = run(SHOW, {"kind": kind, "x": "x", "y": "n", "summarise": how, "chart_rules": "series n line red"},
                 rows(labels))
    # Only a histogram has months in the order of the rows.
    in_rows = kind == "histogram" and labels[0] == "Mar 2026"
    assert list(out["figure"].data[-1].y) == ([1, 2, 3] if in_rows else [2, 3, 1])


# --------------------------------------------------------- saved clicks and zooms

@pytest.mark.parametrize("more", [
    {"category_order": "total descending"}, {"min_x": "-0.5", "max_x": "2.5"}, {"kind": "histogram", "summarise": "none"},
    {"chart_rules": "line at 2 on x"}, {}])
@pytest.mark.parametrize("picked", ["2026-04-21", "21/04/2026"])
def test_a_clicked_day_is_found_when_the_axis_changes(run, more, picked):
    out, _ = run(SHOW, BAR | {"summarise": "sum", "on_click": "select many", "selected": json.dumps([picked])} | more,
                 rows(DAYS))
    assert list(out["table"].n) == [1, 4]
    marked = '["21/04/2026"]' if more else '["2026-04-21"]'     # as the page sends it, to take the mark away
    assert f"picked = {marked}" in out["figure"]._flograph_post_script


@pytest.mark.parametrize("values, rows_kept, range_kept", [
    (["28/04/2026", "29/04/2026"], [1, 2], True), (["04/05/2026", "05/05/2026", "28/04/2026"], [1, 2, 3, 4, 5], False)])
def test_a_zoom_on_names_that_are_days_now(run, values, rows_kept, range_kept):
    zoom = json.dumps({"x": {"range": [-0.5, 1.5], "values": values}})
    out, ctx = run(SHOW, BAR | {"on_click": "select one", "view_range": zoom},
                   rows(["28/04/2026", "29/04/2026", "03/05/2026", "04/05/2026", "05/05/2026"]))
    assert list(out["table"].n) == rows_kept
    assert bool(out["figure"].layout.xaxis.range) == range_kept
    assert any("fits nothing on it any more" in line for line in ctx.logs) != range_kept


def click(script: str, sent: str, bars=(), slices=()) -> list:
    """What the chart's own page script saves after a click on `sent`. `bars`
    and `slices` are the names on the chart, where Plotly keeps them."""
    from PySide6.QtQml import QJSEngine
    engine = QJSEngine()
    point = json.dumps({"x": sent, "xaxis": {"_categories": list(bars)}})
    marks = json.dumps([[{"label": name} for name in slices]])
    done = engine.evaluate(
        "var on = {}, saved = null, document = {getElementById: function () {"
        f"  return {{calcdata: {marks}, on: function (name, call) {{ on[name] = call; }}}}; }}}},"
        "flograph = {select: function (all) { saved = all; }, set: function () {}};"
        + script + f";on.plotly_click({{points: [{point}]}}); JSON.stringify(saved)")
    assert not done.isError(), done.toString()
    return json.loads(done.toString())


CLOCK = pd.to_datetime(["2026-04-20 09:30", "2026-04-20 14:00", "2026-04-21 10:00"])
FINE = CLOCK + pd.Timedelta("15.654321s")
PIE = {"kind": "pie", "names": "x", "values": "n"}


@pytest.mark.parametrize("params, cells, sent", [
    (BAR, CLOCK, "2026-04-20 14:00"), (BAR, CLOCK.strftime("%d/%m/%Y %H:%M"), "2026-04-20 14:00"),
    (BAR, CLOCK.strftime("%Y-%m-%d %H:%M:%S"), "2026-04-20 14:00"),
    (BAR, CLOCK.tz_localize("Europe/London"), "2026-04-20 14:00"),
    (BAR, CLOCK.strftime("%Y-%m-%dT%H:%M:%SZ"), "2026-04-20 14:00"),
    (PIE, CLOCK.strftime("%Y-%m-%d %H:%M:%S"), "2026-04-20 14:00:00"),
    (PIE, CLOCK, "2026-04-20T14:00:00.000000"),
    (PIE, CLOCK.tz_localize("Europe/London"), "2026-04-20T14:00:00+01:00"),
    (BAR, FINE, "2026-04-20 14:00:15.6543"), (BAR, FINE.strftime("%Y-%m-%d %H:%M:%S.%f"), "2026-04-20 14:00:15.6543"),
    (PIE, [2024.0, 2025.0, 2026.0], "2025.0"), (BAR, [2024, 2025, 2026], "2025")])
@pytest.mark.parametrize("dtype", [None, object])
def test_a_second_click_takes_the_mark_away(run, qapp, params, cells, sent, dtype):
    """Whichever way the chart writes the moment; the last version saved some of them in another."""
    table = pd.DataFrame({"x": pd.Series(cells, dtype=dtype), "n": [1, 2, 3]})
    out, _ = run(SHOW, params | {"on_click": "select many"}, table)
    assert click(out["figure"]._flograph_post_script, sent) == [sent]
    before = ["2026-04-20 14:00:00", "20/04/2026 14:00"] if cells is CLOCK else []
    for mode, picked in itertools.product(("select many", "select one"), [sent, *before]):
        out, _ = run(SHOW, params | {"on_click": mode, "selected": json.dumps([picked])}, table)
        assert list(out["table"].n) == [2]
        assert click(out["figure"]._flograph_post_script, sent) == []
        assert len(click(out["figure"]._flograph_post_script, "2026-04-21 10:00")) == (2 if "many" in mode else 1)


@pytest.mark.parametrize("names", [
    ["10", "10.0"], ["2026-04-20", "2026-04-20 00:00"],
    ["2026-04-20T09:00:00+01:00", "2026-04-20T09:00:00+02:00"]])
@pytest.mark.parametrize("params, where", [(BAR, "bars"), (PIE, "slices")])
def test_two_names_that_say_the_same_are_two_marks(run, qapp, names, params, where):
    params = params | {"layout_json": '{"xaxis": {"type": "category"}}'}
    for mode, both in (("select one", names[1:]), ("select many", names)):
        out, _ = run(SHOW, params | {"on_click": mode, "selected": json.dumps(names[:1])}, rows(names))
        assert list(out["table"].n) == [1]
        script = out["figure"]._flograph_post_script
        assert click(script, names[1], **{where: names}) == both
        assert click(script, names[0], **{where: names}) == []


@pytest.mark.parametrize("params", [PIE, BAR, BAR | {"layout_json": '{"xaxis": {"type": "category"}}'}])
@pytest.mark.parametrize("as_text", [False, True])
def test_a_click_on_a_moment_with_millionths_of_a_second(run, params, as_text):
    cells = pd.to_datetime([f"2026-04-20 09:30:{second}" for second in ("15.654371", "15.123456", "59.999970")])
    texts = cells.strftime("%Y-%m-%d %H:%M:%S.%f")
    sent = [[text, text.replace(" ", "T")] for text in texts]
    # A date axis gives four decimals.
    for one, short in zip(sent, ["2026-04-20 09:30:15.6544", "2026-04-20 09:30:15.1235", "2026-04-20 09:31"]):
        one.append(short)
    for at, picked in enumerate(sent, 1):
        for text in picked:
            out, _ = run(SHOW, params | {"on_click": "select one", "selected": json.dumps([text])},
                         pd.DataFrame({"x": texts if as_text else cells, "n": [1, 2, 3]}))
            assert list(out["table"].n) == [at], text


@pytest.mark.parametrize("params", [BAR, PIE, BAR | {"layout_json": '{"xaxis": {"type": "category"}}'}])
def test_a_click_and_a_zoom_on_the_dates_of_a_parquet_file(run, params):
    pa = pytest.importorskip("pyarrow")
    table = rows([dt.date(2026, 4, day) for day in (20, 21, 22)], pd.ArrowDtype(pa.date32()))
    zoom = {"x": {"range": [0.6, 1.4], "values": ["2026-04-21"]}}
    for saved in [{"selected": '["2026-04-21"]'}, *([] if params is PIE else [{"view_range": json.dumps(zoom)}])]:
        out, _ = run(SHOW, params | {"on_click": "select one"} | saved, table)
        assert list(out["table"].n) == [2]


SPRING = pd.date_range("2026-03-28 22:00", periods=6, freq="h", tz="UTC").tz_convert("Europe/London")
AUTUMN = pd.date_range("2026-10-24 22:00", periods=6, freq="h", tz="UTC").tz_convert("Europe/London")
OFFSETS = ["2026-06-01T09:00:00+01:00", "2026-06-01T10:00:00+02:00", "2026-06-01T11:00:00+01:00"]


@pytest.mark.parametrize("cells, ends, kept", [
    (SPRING, ["2026-03-28 22:30", "2026-03-29 01:30"], [2, 3]),         # 01:30 is no time that day
    (AUTUMN, ["2026-10-24 23:30", "2026-10-25 01:30"], [2, 3, 4]),      # 01:00 comes twice
    (OFFSETS, ["2026-06-01 09:30", "2026-06-01 11:30"], [2, 3])])
def test_a_zoom_goes_by_the_clock_on_the_chart(run, cells, ends, kept):
    out, _ = run(SHOW, BAR | {"on_click": "select one", "view_range": json.dumps({"x": {"range": ends}})},
                 pd.DataFrame({"x": cells, "n": range(1, len(cells) + 1)}))
    assert list(out["table"].n) == kept


@pytest.mark.parametrize("how", [{"log_y": True}, {"layout_json": '{"yaxis": {"type": "log"}}'}])
def test_a_zoom_on_a_log_axis(run, how):
    """The page sends powers of ten."""
    table = pd.DataFrame({"x": range(6), "n": [2, 20, 200, 2000, 20000, 200000]})
    params = {"kind": "scatter", "x": "x", "y": "n", "on_click": "select one", **how}
    out, _ = run(SHOW, params | {"view_range": '{"y": {"range": [2, 4]}}'}, table)
    assert list(out["table"].n) == [200, 2000] and list(out["figure"].layout.yaxis.range) == [2, 4]
    out, _ = run(SHOW, params | {"view_range": '{"y": {"range": [100, 5000]}}'}, table)     # saved without the log
    assert not len(out["table"])


@pytest.mark.parametrize("node, pinned, ends", [
    (SHOW, {"min_y": "10", "max_y": "1000"}, (1, 3)), (PER_VALUE, {"min_y": "10", "max_y": "1000"}, (1, 3)),
    (PER_VALUE, {"max_y": "1000"}, (None, 3))])
def test_ends_typed_for_a_log_axis(run, node, pinned, ends):
    """In what the axis shows, not in powers of ten."""
    table = pd.DataFrame({"x": range(4), "n": [2, 20, 200, 2000], "shop": ["N", "N", "S", "S"]})
    out, _ = run(node, {"kind": "scatter", "x": "x", "y": "n", "log_y": True, "split_by": "shop"} | pinned, table)
    figures = next(iter(out.values()))
    for figure in figures if isinstance(figures, list) else [figures]:
        low, high = figure.layout.yaxis.range
        assert high == pytest.approx(ends[1]) and (low == pytest.approx(ends[0]) if ends[0] else True)


def test_one_log_scale_for_every_chart(run):
    """The lowest end lay below 0, as it does wherever a log axis helps,
    and each chart went back to a scale of its own."""
    table = pd.DataFrame({"m": list("abcd") * 2, "shop": list("NNNNSSSS"), "n": [10, 50, 300, 1000, 200, 400, 0, 900],
                          "k": [1, 2, 3, 4000, 5, 6, 7, 8]})
    params = {"kind": "bar", "x": "m", "y": "n", "log_y": True, "split_by": "shop"}
    for more, ends in (({}, (7.94, 1259)), ({"max_y": "2000"}, (7.94, 2000)), ({"min_y": "5"}, (5, 1259)),
                       ({"y": "n, k", "barmode": "stack"}, (0.65, 7672)), ({"y": "n, k"}, (0.66, 6056))):
        figures = next(iter(run(PER_VALUE, params | more, table)[0].values()))
        assert len(figures) == 2
        for figure in figures:
            assert [10 ** end for end in figure.layout.yaxis.range] == pytest.approx(ends, rel=0.01)
    with pytest.raises(ValueError, match="Min Y is 0, which a log axis has no room for"):
        run(PER_VALUE, params | {"min_y": "0", "max_y": "2000"}, table)


def test_a_zoom_along_x_of_a_chart_in_facets(run):
    """Plotly's page left the shared Y axis of the facets without a range,
    so they came out blank."""
    table = pd.DataFrame({"x": [1, 10, 100, 1000], "n": [5, 50, 500, 5000], "shop": list("NSNS")})
    params = {"kind": "scatter", "x": "x", "y": "n", "facet_col": "shop", "on_click": "select one"}
    zoom = {"view_range": '{"x": {"range": [50, 2000], "log": false}}'}
    assert run(SHOW, params | zoom, table)[0]["figure"].layout.yaxis.autorange is True
    assert run(SHOW, params | {"min_x": "50", "max_x": "2000"}, table)[0]["figure"].layout.yaxis.autorange is True
    pinned = run(SHOW, params | zoom | {"min_y": "0", "max_y": "9"}, table)[0]["figure"].layout.yaxis
    assert pinned.autorange is None and list(pinned.range) == [0, 9]


@pytest.mark.parametrize("last", [8, 30, 104, 700])
def test_a_zoom_to_the_end_of_a_log_axis(run, last):
    """The page sends the end as a power of ten, which comes back a hair
    short of it: the last row was left out."""
    from math import log10
    table = pd.DataFrame({"x": [1, 3, last], "n": [1, 2, 3]})
    zoom = json.dumps({"x": {"range": [log10(2), log10(last)], "log": True}})
    out, _ = run(SHOW, {"kind": "line", "x": "x", "y": "n", "log_x": True, "on_click": "select one", "view_range": zoom},
                 table)
    assert list(out["table"].n) == [2, 3]


def test_a_zoom_with_the_axis_upside_down_or_to_the_first_moment(run):
    ranks = pd.DataFrame({"x": range(4), "n": [1, 2, 3, 4]})
    params = {"kind": "line", "x": "x", "y": "n", "on_click": "select one"}
    out, _ = run(SHOW, params | {"layout_json": '{"yaxis": {"autorange": "reversed"}}',
                                 "view_range": '{"y": {"range": [3.5, 1.5], "log": false}}'}, ranks)
    axis = out["figure"].layout.yaxis
    assert list(out["table"].n) == [2, 3] and list(axis.range) == [3.5, 1.5] and axis.autorange is False
    times = pd.DataFrame({"x": pd.to_datetime(["2026-04-20 09:30:15.123456", "2026-04-20 16:30:00.0"]), "n": [1, 2]})
    out, _ = run(SHOW, params | {"view_range": '{"x": {"range": ["2026-04-20 09:30:15.1235", "2026-04-20 12:00"]}}'}, times)
    assert list(out["table"].n) == [1]


def test_a_zoom_on_a_log_axis_of_numbers_held_as_text(run):
    table = pd.DataFrame({"x": ["1", "4", "10", "30", "100", "400"], "n": range(6)})
    params = {"kind": "line", "x": "x", "y": "n", "log_x": True, "on_click": "select one"}
    out, _ = run(SHOW, params | {"view_range": '{"x": {"range": [0.9, 2.1], "log": true}}'}, table)
    assert list(out["table"].n) == [2, 3, 4] and list(out["figure"].layout.xaxis.range) == [0.9, 2.1]
    out, ctx = run(SHOW, params | {"view_range": '{"x": {"range": [1.8, 4.2], "values": ["10", "30", "100"]}}'}, table)
    assert len(out["table"]) == 6 and out["figure"].layout.xaxis.range is None
    assert any("fits nothing on it any more" in line for line in ctx.logs)


@pytest.mark.parametrize("log, ends, kept", [
    (True, [100, 5000], [200, 2000]), (False, [2, 4], [200, 2000]), (True, [-5, 5000], None), (False, [2, 400], None)])
def test_a_zoom_from_before_the_axis_was_made_a_log_one(run, qapp, log, ends, kept):
    """The page says which it was, as 2 to 4 may be that or 100 to 10,000."""
    table = pd.DataFrame({"x": range(6), "n": [2, 20, 200, 2000, 20000, 200000]})
    params = {"kind": "scatter", "x": "x", "y": "n", "on_click": "select one"}
    out, _ = run(SHOW, params | {"log_y": not log}, table)
    from PySide6.QtQml import QJSEngine
    engine = QJSEngine()
    done = engine.evaluate(
        "var on = {}, saved = {}, document = {getElementById: function () {"
        f"  return {{_fullLayout: {{yaxis: {{type: '{'linear' if log else 'log'}'}}}},"
        "            on: function (name, call) { on[name] = call; }}; }},"
        "flograph = {select: function () {}, set: function (name, value) { saved[name] = value; }};"
        + out["figure"]._flograph_post_script
        + f";on.plotly_relayout({{'yaxis.range[0]': {ends[0]}, 'yaxis.range[1]': {ends[1]}}});"
        "JSON.stringify(saved.view_range)")
    assert not done.isError(), done.toString()
    out, ctx = run(SHOW, params | {"log_y": log, "view_range": done.toString()}, table)
    span = out["figure"].layout.yaxis.range
    assert list(out["table"].n) == (kept or list(table.n)) and (span is None) == (kept is None)
    if kept and log:
        assert 10 ** span[0] == pytest.approx(100) and 10 ** span[1] == pytest.approx(5000)
    elif kept:
        assert list(span) == [100, 10000]
    assert any("fits nothing on it any more" in line for line in ctx.logs) == (kept is None)


@pytest.mark.parametrize("how", [{}, {"orientation": "horizontal"}, {"aggregate": "sum"}])
def test_a_click_on_a_lying_bar(run, how):
    """It sends the name up the side, which was looked for along the bottom."""
    table = pd.DataFrame({"n": [3, 4, 5], "x": ["East", "West", "East"]})
    params = {"kind": "bar", "x": "n", "y": "x", "on_click": "select one", "selected": '["East"]', **how}
    out, _ = run(SHOW, params, table)
    assert {trace.orientation for trace in out["figure"].data} == {"h"}
    assert list(out["table"].n) == [3, 5]


LINE = {"chart_rules": "series goal from compare line red"}
SHUFFLED_NAMES = ["Wales", "Kent", "Essex", "Devon", "Surrey"]


@pytest.mark.parametrize("params, labels, along", [
    ({"category_order": "category ascending"}, SHUFFLED_NAMES, sorted(SHUFFLED_NAMES)),
    ({"category_order": "category descending"}, SHUFFLED_NAMES, sorted(SHUFFLED_NAMES)[::-1]),
    ({}, SHUFFLED_NAMES, SHUFFLED_NAMES),
    ({}, ["2026-03", "2026-01", "2026-02"], ["2026-01", "2026-02", "2026-03"]),
    ({"kind": "histogram"}, ["2026-03", "2026-01", "2026-02"], ["2026-01", "2026-02", "2026-03"]),
    ({"kind": "scatter"}, ["3", "1", "10", "2"], [1, 2, 3, 10]), ({"kind": "scatter"}, [3, 1, 10, 2], [1, 2, 3, 10]),
    # numbers held as text are names on bars, unless the chart says otherwise
    ({}, ["10", "9", "1"], ["10", "9", "1"]), ({"kind": "histogram"}, ["10", "9", "1"], ["10", "9", "1"]),
    ({"category_order": "category ascending"}, ["10", "9", "1"], ["1", "10", "9"]),
    ({"template": "none"}, ["10", "9", "1"], ["1", "9", "10"]),
    ({"layout_json": '{"xaxis": {"type": "linear"}}'}, ["10", "9", "1"], ["1", "9", "10"])])
@pytest.mark.parametrize("how", ["none", "sum"])
def test_a_line_from_a_rule_never_turns_back(run, params, labels, along, how):
    goals = pd.DataFrame({"x": sorted(labels), "goal": range(len(labels))})
    out, _ = run(SHOW, BAR | {"summarise": how} | params | LINE, rows(labels), compare=goals)
    line = out["figure"].data[-1]
    assert list(map(str, line.x)) == list(map(str, along))
    want = dict(zip(map(str, goals.x), goals.goal))
    assert list(line.y) == [want[str(name)] for name in along]


@pytest.mark.parametrize("step", [SHOW, PER_VALUE])
@pytest.mark.parametrize("labels, goals", [
    (["1040", "1010", None, "1050"], ["1010", "1040", "1050"]),         # a row without a name
    (["1040", "1010", "1050"], [1010, 1040, 1050]), (["10", "11", "1", "2"], [1.0, 2.0, 10.0, 11.0]),
    (["2024", "2021", "2025"], [2021, 2024, None, 2025])])
def test_a_line_over_names_that_are_numbers(run, step, labels, goals):
    rules = {"chart_rules": LINE["chart_rules"] + "\nseries n line blue"}
    out, _ = run(step, BAR | rules | ({} if step == SHOW else {"split_by": "all"}), rows(labels, all=1),
                 compare=pd.DataFrame({"x": goals, "goal": range(len(goals))}))
    figure = out["figure"] if step == SHOW else out["figures"][0]
    for line in figure.data[1:]:
        assert [f"{float(name):g}" for name in line.x if pd.notna(name)] == [name for name in labels if name]


@pytest.mark.parametrize("year", [int, float, str])
@pytest.mark.parametrize("step", [SHOW, PER_VALUE])
def test_goals_by_year_over_days(run, step, year):
    goals = pd.DataFrame({"x": [year(2024), year(2025), year(2026)] if year is not str else ["2024", "2025", "2026"],
                          "goal": [12, 25, 28]})
    for labels in (["01/01/2024", "01/01/2025", "01/01/2026"], pd.to_datetime(["2024-01-01", "2025-01-01", "2026-01-01"])):
        out, _ = run(step, BAR | LINE | ({} if step == SHOW else {"split_by": "all"}), rows(labels, all=1), compare=goals)
        line = (out["figure"] if step == SHOW else out["figures"][0]).data[-1]
        # Plotly reads 2024 as that day.
        assert [str(day)[:10].replace("-01-01", "") for day in line.x] == ["2024", "2025", "2026"]


@pytest.mark.parametrize("params, labels", [
    ({}, ["20/04/2026", "21/04/2026", "Total"]), ({"kind": "histogram"}, ["20/04/2026", "21/04/2026"]),
    ({"category_order": "total descending"}, ["20/04/2026", "21/04/2026"]), ({}, ["2026/04/20", "2026/04/21"])])
def test_goals_by_number_over_names_of_days(run, params, labels):
    for goals in ([20260420, 20260421], [20260420.0, 20260421.0], ["2026-04-20T00:00:00Z", "2026-04-21T00:00:00Z"],
                  pd.to_datetime(["2026-04-20", "2026-04-21"]).tz_localize("Europe/London")):
        out, _ = run(SHOW, BAR | params | LINE, rows(labels), compare=pd.DataFrame({"x": goals, "goal": [12, 25]}))
        assert list(out["figure"].data[-1].x) == list(out["figure"].data[0].x)[:2]
