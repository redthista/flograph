"""The charts draw the numbers and dates that are in the table: amounts held as
text are read or refused, never drawn as equal steps or left out quietly.

The answers are worked out by hand.
"""
from __future__ import annotations

import decimal
import json

import numpy as np
import pandas as pd
import pytest

from flograph.core import dates
from flograph.core.amounts import NotNumbers
from flograph.core.dates import DateOrderError, NotDates
from flograph.core.script import compile_run
from tests.conftest import FakeContext

SHOW, PER_VALUE = "flograph.viz.show_plotly", "flograph.viz.chart_per_value_plotly"
TABLE, STYLE = "flograph.viz.plotly_table", "flograph.viz.plotly_style"
PLOT, PLOTS = "flograph.viz.show_plot", "flograph.viz.chart_per_value"

REGIONS = ["North", "North", "South", "South"]


@pytest.fixture
def run(registry):
    def go(step, params, **inputs):
        pytest.importorskip("matplotlib" if step in (PLOT, PLOTS) else "plotly")
        spec = registry.get(step)
        ctx = FakeContext(params=spec.default_params() | params)
        return compile_run(spec.source, step)(ctx, **inputs), ctx
    return go


def sales(*amounts, **more) -> pd.DataFrame:
    return pd.DataFrame({"region": REGIONS, "amount": list(amounts), **more})


def heights(figure) -> list:
    """What each bar stands for, in any of the two libraries."""
    if hasattr(figure, "axes"):
        return [float(bar.get_height()) for bar in figure.axes[0].patches]
    return [float(value) for value in figure.data[0].y]


# ------------------------------------------------------------------- amounts

TOTAL = {"kind": "bar", "x": "region", "y": "amount", "summarise": "sum"}


@pytest.mark.parametrize("amounts, how, totals", [
    (["320", "280", "190", "95"], "sum", [600, 285]),
    ([320, 280, 190, 95], "sum", [600, 285]),
    ([decimal.Decimal("0.1"), decimal.Decimal("0.2"), 1, 2], "sum", [0.3, 3]),
    ([True, True, False, True], "sum", [2, 1]),
    (["320", "280", "190", "95"], "average", [300, 142.5]),
    (["9", "100", "7", "8"], "max", [100, 8]),
    (["£5", "TBC", "x", None], "count", [2, 1]),
])
def test_group_and_total(run, amounts, how, totals):
    out, ctx = run(SHOW, TOTAL | {"summarise": how}, table=sales(*amounts))
    assert heights(out["figure"]) == pytest.approx(totals)
    assert not ctx.losses


@pytest.mark.parametrize("step, params", [
    (SHOW, TOTAL),
    (SHOW, TOTAL | {"summarise": "none"}),
    (SHOW, {"kind": "line", "x": "region", "y": "amount"}),
    (SHOW, {"kind": "scatter", "x": "amount", "y": "qty"}),
    (SHOW, {"kind": "histogram", "x": "amount"}),
    (SHOW, {"kind": "box", "x": "region", "y": "amount"}),
    (SHOW, {"kind": "pie", "names": "region", "values": "amount"}),
    (SHOW, {"kind": "treemap", "path": "region", "values": "amount"}),
    (SHOW, {"kind": "scatter", "x": "qty", "y": "qty", "error_y": "amount"}),
    (SHOW, {"kind": "bar", "x": "region", "y": "qty", "chart_rules": "series amount line"}),
    (PER_VALUE, {"split_by": "region", "kind": "bar", "x": "qty", "y": "amount"}),
    (PLOT, {"kind": "bar", "x": "region", "y": "amount"}),
    (PLOT, {"kind": "hist", "y": "amount"}),
    (PLOTS, {"split_by": "region", "kind": "bar", "x": "qty", "y": "amount"}),
])
@pytest.mark.parametrize("cell", ["1,234.50", "1.234,56", "£1,200", "(45)", "12%"])
def test_marks_stop_the_chart_and_the_fix_draws_it(run, registry, step, params, cell):
    table = sales(cell, "280", "190", "95", qty=[1, 2, 3, 4])
    with pytest.raises(NotNumbers, match="'amount' is text") as stop:
        run(step, params, table=table)
    fix = stop.value.fix
    assert fix["port"] == "table"
    convert = registry.get(fix["type_id"])
    ctx = FakeContext(params=convert.default_params() | fix["params"])
    fixed = compile_run(convert.source, "fix")(ctx, table=table)
    out, ctx = run(step, params, table=fixed)
    assert not ctx.losses


@pytest.mark.parametrize("amounts, totals", [
    ([1234.5, 280, 190, 95], [1514.5, 285]), ([-45, 280, 190, 95], [235, 285])])
def test_the_totals_after_the_fix(run, amounts, totals):
    assert heights(run(SHOW, TOTAL, table=sales(*amounts))[0]["figure"]) == totals


@pytest.mark.parametrize("step, params", [
    (SHOW, TOTAL | {"summarise": "none"}),
    (PLOT, {"kind": "bar", "x": "row", "y": "amount"}),
    (PLOTS, {"split_by": "all", "kind": "bar", "x": "row", "y": "amount"}),
    (PER_VALUE, {"split_by": "all", "kind": "bar", "x": "row", "y": "amount"}),
])
def test_plain_digits_have_their_real_height(run, step, params):
    table = sales("320", "280", "190", "95", row=list("abcd"), all="x")
    out, _ = run(step, params, table=table)
    figure = out["figure"] if "figure" in out else out["figures"][0]
    assert heights(figure) == [320, 280, 190, 95]


def test_a_word_among_the_digits_is_left_out_and_said(run):
    out, ctx = run(SHOW, TOTAL, table=sales("320", "n/a", "190", "95"))
    assert heights(out["figure"]) == [320, 285]
    (said,) = ctx.losses
    assert "1 of 4" in said and "'amount'" in said and "'n/a'" in said


def test_words_cannot_be_added_up(run):
    with pytest.raises(NotNumbers, match="added up") as stop:
        run(SHOW, TOTAL, table=sales(*"abcd"))
    assert stop.value.fix is None


@pytest.mark.parametrize("params, axis, wanted", [
    # stages and shop numbers are names, whatever they look like
    ({"kind": "bar", "x": "qty", "y": "stage"}, "y", ["Won", "Lost", "Open", "New"]),
    ({"kind": "bar", "x": "shop", "y": "qty"}, "x", ["001", "010", "007", "120"]),
    ({"kind": "bar", "x": "qty", "y": "shop"}, "y", ["001", "010", "007", "120"]),
    ({"kind": "bar", "x": "tier", "y": "qty"}, "x", ["10%", "20%", "5%", "40%"]),
    ({"kind": "bar", "x": "sold", "y": "tier"}, "y", ["10%", "20%", "5%", "40%"]),
    ({"kind": "bar", "x": "qty", "y": "tier", "orientation": "horizontal"}, "y", ["10%", "20%", "5%", "40%"]),
    ({"kind": "ecdf", "x": "shop", "y": "qty"}, "x", ["001", "007", "010", "120"]),
    ({"kind": "scatter", "x": "shop", "y": "qty"}, "x", ["001", "010", "007", "120"]),
    ({"kind": "scatter", "x": "year", "y": "qty"}, "x", ["2024", "2025", "2026", "2027"]),
    ({"kind": "histogram", "x": "year"}, "x", ["2024", "2025", "2026", "2027"]),
    ({"kind": "line", "x": "qty", "y": "stage"}, "y", ["Won", "Lost", "Open", "New"]),
    # and quantities are a scale
    ({"kind": "scatter", "x": "size", "y": "qty"}, "x", [9, 100, 20, 3]),
    ({"kind": "bar", "x": "size", "y": "stage"}, "x", [9, 100, 20, 3]),
    ({"kind": "ecdf", "x": "size"}, "x", [3, 9, 20, 100]),
    # so are the amounts of each year, and a year is no length
    ({"kind": "bar", "x": "in_year", "y": "size"}, "y", [9, 100, 20, 3]),
    ({"kind": "bar", "x": "in_year", "y": "shop"}, "y", [1, 10, 7, 120]),
])
def test_names_along_an_axis_stay_names(run, params, axis, wanted):
    table = pd.DataFrame({
        "qty": [4, 3, 2, 1], "sold": [41, 3, 170, 12], "in_year": [2023, 2024, 2025, 2026], "stage": ["Won", "Lost", "Open", "New"],
        "shop": ["001", "010", "007", "120"], "tier": ["10%", "20%", "5%", "40%"],
        "year": ["2024", "2025", "2026", "2027"], "size": ["9", "100", "20", "3"]})
    out, ctx = run(SHOW, params, table=table)
    assert list(out["figure"].data[0][axis]) == wanted
    assert not ctx.losses


@pytest.mark.parametrize("step, params", [
    (PLOT, {"kind": "line"}), (PLOT, {"kind": "scatter"}),
    (PLOTS, {"kind": "line", "split_by": "all"}), (PLOTS, {"kind": "scatter", "split_by": "all"})])
@pytest.mark.parametrize("cells", [
    ["2026-04-25", "2026-05-03", "2026-12-01"], ["25/04/2026", "03/05/2026", "01/12/2026"],
    pd.to_datetime(["2026-04-25", "2026-05-03", "2026-12-01"]).tz_localize("Europe/London")])
def test_days_have_their_real_distance(run, step, params, cells):
    """matplotlib has text for a name, and a summer's day in London for the evening before."""
    table = pd.DataFrame({"day": cells, "n": [1, 2, 3], "all": "x"})
    out, _ = run(step, params | {"x": "day", "y": "n"}, table=table)
    axes = (out["figure"] if step == PLOT else out["figures"][0]).axes[0]
    at = axes.lines[0].get_xdata() if params["kind"] == "line" else axes.collections[0].get_offsets()[:, 0]
    if params["kind"] == "line":
        at = [axes.xaxis.convert_units(one) for one in at]
    first = axes.xaxis.convert_units(pd.Timestamp("2026-04-25"))
    assert [float(one) - first for one in at] == [0, 8, 220]


def test_bars_of_text_dates_stand_side_by_side(run):
    table = pd.DataFrame({"day": ["2026-04-25", None, "2026-12-01"], "n": [1, 2, 3]})
    out, _ = run(PLOT, {"kind": "bar", "x": "day", "y": "n"}, table=table)
    axes = out["figure"].axes[0]
    assert [bar.get_x() + bar.get_width() / 2 for bar in axes.patches] == pytest.approx([0, 1, 2])
    assert [text.get_text() for text in axes.get_xticklabels()] == ["2026-04-25", "(blank)", "2026-12-01"]


@pytest.mark.parametrize("step", [PLOTS, PER_VALUE])
@pytest.mark.parametrize("cells", [["b", "a", None], ["03/05/2026", "25/04/2026", None], ["2026-05-03", "2026-04-25", None]])
def test_a_chart_per_value_of_its_own_x(run, step, cells):
    table = pd.DataFrame({"x": cells, "n": [1, 2, 3]}, index=[4, 4, 5])
    out, ctx = run(step, {"kind": "line", "x": "x", "y": "n", "split_by": "x"}, table=table)
    titles = [one.axes[0].get_title() if step == PLOTS else one.layout.title.text for one in out["figures"]]
    assert titles == [f"x: {cells[1]}", f"x: {cells[0]}"]
    assert sum("1 of 3 rows are on no chart" in line for line in ctx.losses) == 1


def test_a_mark_without_a_size_is_said(run):
    out, ctx = run(SHOW, {"kind": "scatter", "x": "qty", "y": "qty", "size": "amount"},
                   table=sales("5", "n/a", "9", "7", qty=[1, 2, 3, 4]))
    assert list(out["figure"].data[0].marker.size) == [5, 0, 9, 7]
    assert any("1 of 4 rows are not drawn" in line for line in ctx.losses)


def test_a_date_left_out_is_said(run):
    table = pd.DataFrame({"day": ["25/04/2026", "n/a", "03/05/2026"], "n": [1, 2, 3]})
    for step, params in ((SHOW, {"kind": "line"}), (PLOT, {"kind": "line"})):
        _, ctx = run(step, params | {"x": "day", "y": "n"}, table=table)
        assert [line for line in ctx.losses if "'day'" in line and "'n/a'" in line], step


def test_a_zoom_on_whole_numbers_with_a_blank(run):
    table = pd.DataFrame({"n": pd.array([5, 40, None, 20], dtype="Int64"), "amount": [1, 2, 3, 4]})
    out, _ = run(SHOW, {"kind": "scatter", "x": "n", "y": "amount", "on_click": "select one",
                        "view_range": '{"x": {"range": [1, 30]}}'}, table=table)
    assert list(out["table"]["amount"]) == [1, 4]


def test_settings_that_are_no_columns_do_no_harm(run):
    table = sales("5", "6", "9", "7")
    assert run(SHOW, {"kind": "pie", "names": "region", "values": "amount", "hole": 0.4}, table=table)
    assert run(SHOW, {"kind": "histogram", "x": "amount", "nbins": 3}, table=table)


def test_a_line_of_totals_goes_by_the_number(run):
    """By the alphabet, week 10 comes before week 9."""
    table = pd.DataFrame({"week": ["10", "9", None, "1", "10", "2"], "who": list("ababab"), "n": [1, 2, 3, 4, 5, 6]})
    for params in ({}, {"color": "who"}, {"orientation": "horizontal", "x": "n", "y": "week"}):
        out, _ = run(SHOW, {"kind": "line", "x": "week", "y": "n", "summarise": "sum"} | params, table=table)
        for trace in out["figure"].data:
            weeks = trace.y if "y" in params else trace.x
            order = [week for week in ("1", "2", "9", "10") if week in weeks]
            assert [week for week in weeks if isinstance(week, str)] == order
    assert dict(zip(trace.y, trace.x))["10"] == 6


@pytest.mark.parametrize("cells, said", [
    (["2024", "2025", "2026"], False), (["10", "20", "100"], True), (["a", "b", "c"], False)])
def test_digits_along_a_line_are_names(run, cells, said):
    table = pd.DataFrame({"x": cells, "n": [1, 2, 3]})
    for step in (SHOW, PLOT):
        _, ctx = run(step, {"kind": "line", "x": "x", "y": "n"}, table=table)
        assert any("equally far apart" in line for line in ctx.logs) == said


def test_no_column_named(run):
    """Every kind of number is drawn, true and false only by Show Plot as
    ever, and amounts held as text are named."""
    table = pd.DataFrame({"n": [1, 2], "d": [decimal.Decimal("1.5"), decimal.Decimal("2")],
                          "yes": [True, False], "text": ["3", "10"], "word": ["a", "b"]})
    for step in (SHOW, PLOT):
        out, ctx = run(step, {"kind": "line"}, table=table)
        figure = out["figure"]
        lines = ({line.get_label(): list(line.get_ydata()) for line in figure.axes[0].lines}
                 if step == PLOT else {line.name: list(line.y) for line in figure.data})
        assert lines == {"n": [1, 2], "d": [1.5, 2]} | ({"yes": [1, 0]} if step == PLOT else {})
        assert any("'text' (such as '3')" in line for line in ctx.logs)


def test_a_series_from_the_rules(run):
    table = pd.DataFrame({"month": ["Jan", "Jan", "Feb"], "amount": [1234.5, 190, 95],
                          "goal": ["100", "200", "n/a"], "note": list("abc")})
    params = {"kind": "bar", "x": "month", "y": "amount"}
    out, ctx = run(SHOW, params | {"chart_rules": "series total line\nseries goal line\nseries note line"},
                   table=table)
    lines = {line.name: list(line.y) for line in out["figure"].data[1:]}
    assert lines["Total"] == [1424.5, 95]
    assert lines["goal"][0] == 300 and np.isnan(lines["goal"][1])
    assert len(ctx.losses) == 1 and "note" not in lines
    assert any("line 3" in line and "'note' is text" in line for line in ctx.logs)

    last_year = pd.DataFrame({" month ": ["Jan", "Feb"], "amount": ["£5", "£6"]})
    with pytest.raises(NotNumbers) as stop:
        run(SHOW, params | {"chart_rules": "series total from compare"}, table=table, compare=last_year)
    assert stop.value.fix["port"] == "compare"
    out, _ = run(SHOW, params | {"chart_rules": "series total from compare"}, table=table,
                 compare=last_year.assign(amount=[5, 6]))
    assert list(out["figure"].data[1].y) == [5, 6]


# --------------------------------------------------------------------- dates

DAYS = ["25/04/2026", "03/05/2026", "03/05/2026", "01/12/2026"]
READ = ["2026-04-25", "2026-05-03", "2026-05-03", "2026-12-01"]


def days(values) -> list:
    return [str(pd.Timestamp(value).date()) for value in values]


def test_text_dates_are_put_in_order_on_the_axis(run):
    table = pd.DataFrame({"day": DAYS[::-1], "amount": [1, 2, 3, 4]})
    params = {"kind": "line", "x": "day", "y": "amount", "summarise": "sum"}
    line = run(SHOW, params, table=table)[0]["figure"].data[0]
    assert days(line.x) == ["2026-04-25", "2026-05-03", "2026-12-01"]
    assert list(line.y) == [4, 5, 1]
    with dates.using("month"), pytest.raises(DateOrderError) as stop:
        run(SHOW, params, table=table)
    assert stop.value.fix["port"] == "table"

    out, _ = run(PLOT, {"kind": "line", "x": "day", "y": "amount"}, table=table)
    assert days(out["figure"].axes[0].lines[0].get_xdata()) == READ[::-1]
    out, _ = run(PLOTS, {"kind": "bar", "x": "day", "y": "amount", "split_by": "day"}, table=table)
    assert [figure.axes[0].get_title() for figure in out["figures"]] == [
        "day: 25/04/2026", "day: 03/05/2026", "day: 01/12/2026"]


def test_a_timeline_reads_the_flows_order(run):
    table = pd.DataFrame({"start": ["03/04/2026"], "end": ["05/04/2026"], "task": ["a"], "n": [1]})
    params = {"kind": "timeline", "x_start": "start", "x_end": "end", "y": "task"}
    for order, day in (("day", "2026-04-03"), ("month", "2026-03-04")):
        with dates.using(order):
            assert days(run(SHOW, params, table=table)[0]["figure"].data[0].base) == [day]
    with pytest.raises(NotDates):
        run(SHOW, params | {"x_start": "n"}, table=table)


def test_a_compare_table_with_text_dates_meets_the_axis(run):
    table = pd.DataFrame({"day": pd.to_datetime(READ[:2]), "amount": [1, 2]})
    out, _ = run(SHOW, {"kind": "line", "x": "day", "y": "amount",
                        "chart_rules": "series total from compare"}, table=table,
                 compare=pd.DataFrame({"day": DAYS[:2], "amount": [5, 6]}))
    assert days(out["figure"].data[1].x) == READ[:2]


# ------------------------------------------------------------------ headings

def odd() -> pd.DataFrame:
    """A heading with a space, a number for one, one twice, and row numbers
    called like a column."""
    table = pd.DataFrame([["N", 1, 7, 8, 5], ["S", 2, 7, 8, 6]],
                         columns=[" region ", 2025, "extra", "extra", "Net, GBP"])
    return table.rename_axis("region")


@pytest.mark.parametrize("y, wanted", [("2025", [1, 2]), ('"Net, GBP"', [5, 6]), ("Net, GBP", [5, 6])])
@pytest.mark.parametrize("step", [SHOW, PLOT, PER_VALUE, PLOTS])
def test_headings(run, step, y, wanted):
    params = {"kind": "bar", "x": "region", "y": y, "summarise": "sum", "split_by": "region"}
    out, _ = run(step, {name: value for name, value in params.items() if not (
        name == "split_by" and step in (SHOW, PLOT) or name == "summarise" and step != SHOW)}, table=odd())
    figures = out.get("figures") or [out["figure"]]
    assert [height for figure in figures for height in heights(figure)] == wanted


def test_the_table_that_goes_on_is_the_one_that_came(run):
    table = odd()
    for step in (SHOW, TABLE):
        out, _ = run(step, {"x": "region", "y": "2025", "on_click": "select one"} if step == SHOW
                     else {"on_click": "select one"}, table=table)
        assert out["table"] is table


def test_one_heading_twice(run):
    with pytest.raises(ValueError, match="2 columns are called 'extra'"):
        run(SHOW, {"kind": "bar", "x": "region", "y": "extra"}, table=odd())
    out, _ = run(SHOW, {"kind": "line", "x": "region"}, table=odd())
    assert len(out["figure"].data) == 4         # 2025, both of them, Net
    shown = run(TABLE, {}, table=odd())[0]["figure"].data[0]
    assert list(shown.header["values"]) == [
        "<b> region </b>", "<b>2025</b>", "<b>extra</b>", "<b>extra</b>", "<b>Net, GBP</b>"]
    assert [list(column) for column in shown.cells["values"]] == [
        ["N", "S"], [1, 2], [7, 7], [8, 8], [5, 6]]


# -------------------------------------------------------------------- clicks

@pytest.mark.parametrize("cells, picked, rows", [
    ([2025, 2026, 2026, None], ["2026"], [1, 2]),
    ([2025, 2026, 2026, 2027], ["2026.0"], [1, 2]),
    (pd.to_datetime(READ), ["2026-05-03"], [1, 2]),
    ([*map(pd.Timestamp, READ[:3]), pd.Timestamp("2026-12-01 10:30")], ["2026-05-03"], [1, 2]),
    (DAYS, ["2026-05-03"], [1, 2]),
    (DAYS, ["03/05/2026"], [1, 2]),
    (["007", "7", "7.0", "x"], ["7"], [1]),
    ([True, False, True, True], ["False"], [1]),
    (["a", None, "b", None], ["nan"], None),
])
def test_a_click_goes_by_value(run, cells, picked, rows):
    table = pd.DataFrame({"when": cells, "amount": [1, 2, 3, 4]}, index=[5, 5, 6, 7])
    if rows is None:
        rows = [1, 3]
        picked = [str(table["when"].iloc[1])]
    chosen = {"on_click": "select many", "selected": json.dumps(picked)}
    steps = [(SHOW, {"kind": "bar", "x": "when", "y": "amount"}),
             (SHOW, {"kind": "bar", "x": "when", "y": "amount", "summarise": "sum"})]
    if not (cells is DAYS and picked == ["2026-05-03"]):    # a table's page sends 03/05/2026
        steps.append((TABLE, {}))
    for step, params in steps:
        out, _ = run(step, params | chosen, table=table)
        assert list(out["table"]["amount"]) == [row + 1 for row in rows], (step, params)
        assert list(out["table"].columns) == ["when", "amount"]
        assert out["table"]["when"].dtype == table["when"].dtype


def test_text_dates_that_were_clicked_go_on_as_written(run):
    table = pd.DataFrame({"day": DAYS, "amount": [1, 2, 3, 4]})
    out, _ = run(SHOW, {"kind": "bar", "x": "day", "y": "amount", "on_click": "select many",
                        "selected": '["2026-05-03"]'}, table=table)
    assert out["selected"] == ["03/05/2026"]
    # the page marks and clears it under the name it has there
    out, _ = run(SHOW, {"kind": "bar", "x": "day", "y": "amount", "on_click": "select many",
                        "selected": '["03/05/2026"]'}, table=table)
    assert 'picked = ["2026-05-03"]' in out["figure"]._flograph_post_script


def test_a_zoom_on_text_dates(run):
    out, _ = run(SHOW, {"kind": "line", "x": "day", "y": "amount", "on_click": "select one",
                        "view_range": '{"x": {"range": ["2026-05-01", "2026-06-01"]}}'},
                 table=pd.DataFrame({"day": DAYS, "amount": [1, 2, 3, 4]}))
    assert list(out["table"]["amount"]) == [2, 3]


# ------------------------------------------------ one chart for every value

@pytest.mark.parametrize("step", [PER_VALUE, PLOTS])
def test_the_charts_come_in_order_and_blanks_are_said(run, step):
    table = pd.DataFrame({"size": ["10", "9", None, "2"], "x": list("abcd"), "amount": [1, 2, 3, 4]})
    out, ctx = run(step, {"split_by": "size", "x": "x", "y": "amount", "kind": "bar"}, table=table)
    assert [heights(figure) for figure in out["figures"]] == [[4], [2], [1]]
    (said,) = ctx.losses
    assert "1 of 4" in said and "'size'" in said


def test_the_compare_rows_follow_the_split_by_value(run):
    table = pd.DataFrame({"year": [2025.0, 2026.0, None], "x": ["a", "a", "a"], "amount": [1, 2, 3]})
    compare = pd.DataFrame({"year ": ["2025", "2026"], "x": ["a", "a"], "amount": [10, 20]})
    out, _ = run(PER_VALUE, {"split_by": "year", "x": "x", "y": "amount", "kind": "bar",
                             "chart_rules": "series total from compare"}, table=table, compare=compare)
    assert [list(figure.data[1].y) for figure in out["figures"]] == [[10], [20]]


# ------------------------------------------------------------------- no rows

@pytest.mark.parametrize("step, params", [
    (SHOW, {"title": "Sales", "chart_rules": "series total line"}),
    (SHOW, TOTAL | {"on_click": "select one"}),
    (SHOW, {"kind": "treemap", "path": "region"}),
    (PER_VALUE, {"split_by": "region"}), (PLOT, {}), (PLOT, {"kind": "hist"}),
    (PLOTS, {"split_by": "region"}), (TABLE, {"on_click": "select one"}),
])
@pytest.mark.parametrize("dtype", [None, object])
def test_a_table_without_rows(run, step, params, dtype):
    table = sales(1, 2, 3, 4).iloc[:0]
    out, _ = run(step, params, table=table.astype(dtype) if dtype else table)
    figure = out["figure"] if "figure" in out else out["figures"][0]
    said = (figure.axes[0].texts[0].get_text() if hasattr(figure, "axes")
            else figure.data[0].cells["values"][0][0] if step == TABLE
            else figure.layout.annotations[0].text)
    assert said.startswith("No rows")
    if "path" in params:
        return
    with pytest.raises(ValueError, match="No column called 'nope'"):
        run(step, params | {"columns" if step == TABLE else "x": "nope"}, table=table)


def test_real_numbers_are_not_touched():
    """What a chart reads rightly already comes back as the same table."""
    from flograph.core.chart_rules import headed, measured
    table = pd.DataFrame({"day": pd.to_datetime(READ), "amount": [.1, .2, .3, 1e300], "n": [1, 2, 3, 4]})
    read, _ = headed(table, {"x": ("day", False), "y": ("amount, n", True)})
    assert read is table
    assert measured(read, {"x": "day", "y": ["amount", "n"]}, "line") is table
