"""Answers worked out by hand. Nothing here was copied from a run.

Each is a `Case`. What it expects (`want`) is one of
    Stops()                         it has to stop, in its own words, and has
                                    no step to put in front of it
    Stops(answer), Stops(a, b)      it has to stop and offer one, or two: what
                                    comes out once each is put in front
    a value                         of the step's first output
    (output, value)                 of that output; for a page, words in it
    (output, column, [values])      that column, from top to bottom
    (output, keys, column, {key: value})   the row with that key says value,
                                    and there are no other rows
with None for the first output. `says` is what its log has to have in it, and
"lost: ..." is a line that says something was lost. Where it stops, `says` is
in its message or on a button.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import NamedTuple

import pandas as pd

from tests.every_step import held, plain, with_blanks


class Stops:
    def __init__(self, *answers):
        self.answers = answers


class Case(NamedTuple):
    step: str
    settings: dict
    want: object
    #: the table, or {input: table} where a step has several
    table: object = plain
    #: what it is about, where the settings alone don't say it
    about: str = ""
    says: str = ""
    order: str = "day"


N, S, E, _ = "North", "South", "East", None
_AMOUNTS = (9.5, 100, 1250.25, 20, 9, 300, 75.75, 1000)
_LETTERS = ("ab", "cd", "ef", "gh", "ij", "kl", "mn", "op")


def table(**columns) -> pd.DataFrame:
    return pd.DataFrame(columns)


def by_id(column, *answers, output=None):
    """An answer for each of the eight rows, by its id."""
    return output, ("id",), column, dict(zip(((number,) for number in range(1, 9)), answers))


def only(*ids):
    return None, ("id",), "id", {(number,): number for number in ids}


def by_region(column, north, south, east, **more):
    return None, ("region",), column, {(N,): north, (S,): south, (E,): east} | {
        (None if key == "blank" else key,): value for key, value in more.items()}


RESULTS = """Total = sum of amount
Orders = rows
With an amount = count of amount
Products = distinct count of product
mean of amount
Most = max of amount"""


# ----------------------------------------------------------- the plain table

ANSWERS = [Case("transform." + step if "." not in step else step, *rest) for step, *rest in [
    # 9.5 + 1250.25 + 300, 100 + 9 + 1000, 20 + 75.75
    ("group_by", dict(by="region", values="amount", agg="sum"), by_region("amount", 1559.75, 1109, 95.75)),
    ("group_by", dict(by="region", values="amount", agg="mean"), by_region("amount", 1559.75/3, 1109/3, 47.875)),
    ("group_by", dict(by="region", values="amount", agg="median"), by_region("amount", 300, 100, 47.875)),
    ("group_by", dict(by="region", values="amount", agg="max"), by_region("amount", 1250.25, 1000, 75.75)),
    ("group_by", dict(by="region, product", values="qty", agg="sum"), (_, ("region", "product"), "qty", {
        (N, "Tea"): 33, (N, "Coffee"): 2, (S, "Tea"): 22, (S, "Coffee"): 1, (E, "Tea"): 7, (E, "Coffee"): 4})),
    *[("group_by", dict(by="region", results=RESULTS), by_region(*column)) for column in [
        ("Total", 1559.75, 1109, 95.75), ("Orders", 3, 3, 2), ("Products", 2, 2, 2),
        ("mean of amount", 1559.75/3, 1109/3, 47.875), ("Most", 1250.25, 1000, 75.75)]],
    ("pivot", dict(index="region", columns="product", values="amount"), by_region("Tea", 309.5, 1100, 20)),
    ("pivot", dict(index="region", columns="product", values="amount"), by_region("Coffee", 1250.25, 9, 75.75)),
    ("pivot", dict(index="region", columns="product", values="amount", totals="rows + columns"),
     by_region("Total", 1559.75, 1109, 95.75, Total=2764.5)),
    ("pivot", dict(index="region", columns="product"), by_region("qty_Tea", 33, 22, 7)),
    # only the eight pairs there are
    ("pivot", dict(index="region, id", columns="product", values="amount"), (_, ("region", "id"), "Tea", {
        (N, 1): 9.5, (S, 2): 100, (N, 3): _, (E, 4): 20, (S, 5): _, (N, 6): 300, (E, 7): _, (S, 8): 1000})),
    ("crosstab", dict(rows="region", cols="product"), by_region("Tea", 2, 2, 1)),
    ("crosstab", dict(rows="region", cols="product", values="amount"), by_region("Tea", 309.5, 1100, 20)),
    ("crosstab", dict(rows="region", cols="product", values="amount", margins=True),
     by_region("Total", 1559.75, 1109, 95.75, Total=2764.5)),
    ("crosstab", dict(rows="region", cols="id", values="amount", fill_value="0"), by_region("1", 9.5, 0, 0)),
    # each region in the order of its days: N 9.5, 1250.25, 300; S 100, 9, 1000; E 20, 75.75
    *(("window_function", dict(function=name, partition_by=by, order_by="day", value_column="amount",
                               param_n=2, output_column="w"), by_id("w", *answers))
      for name, by, answers in [
        ("row_number", "region", (1, 1, 2, 1, 2, 3, 2, 3)),
        ("cumsum", "region", (9.5, 100, 1259.75, 20, 109, 1559.75, 95.75, 1109)),
        ("cummax", "region", (9.5, 100, 1250.25, 20, 100, 1250.25, 75.75, 1000)),
        ("lag", "region", (_, _, _, _, _, 9.5, _, 100)),
        ("lead", "region", (300, 1000, _, _, _, _, _, _)),
        ("rolling_sum", "region", (9.5, 100, 1259.75, 20, 109, 1550.25, 95.75, 1009)),
        ("rolling_mean", "region", (9.5, 100, 629.875, 20, 54.5, 775.125, 47.875, 504.5)),
        ("running_avg", "region", (9.5, 100, 629.875, 20, 54.5, 1559.75/3, 47.875, 1109/3)),
        ("pct_of_partition", "region", (9.5/1559.75, 100/1109, 1250.25/1559.75, 20/95.75,
                                        9/1109, 300/1559.75, 75.75/95.75, 1000/1109)),
        ("ntile", "region", (1, 1, 1, 1, 1, 2, 2, 2)),
        # the place among the region's days, from 0 to 1, as SQL has it
        ("percent_rank", "region", (0, 0, .5, 0, .5, 1, 1, 1)),
        # N Tea 9.5, 300; N Coffee 1250.25; S Tea 100, 1000; S Coffee 9; E one each
        ("cumsum", "region, product", (9.5, 100, 1250.25, 20, 9, 309.5, 75.75, 1100)),
        ("rolling_sum", "region, product", (9.5, 100, 1250.25, 20, 9, 309.5, 75.75, 1100)),
        ("running_avg", "region, product", (9.5, 100, 1250.25, 20, 9, 154.75, 75.75, 550)),
        ("cumsum", "", (9.5, 109.5, 1359.75, 1379.75, 1388.75, 1688.75, 1764.5, 2764.5)),
    ]),
    ("window_function", dict(function="rank", partition_by="region", order_by="amount", output_column="w"),
     by_id("w", 1, 2, 3, 1, 1, 2, 2, 3)),
    # Coffee 9, 75.75, 1250.25, then Tea 9.5, 20, 100, 300, 1000
    ("window_function", dict(function="rank", order_by="product, amount", output_column="w"),
     by_id("w", 4, 6, 3, 5, 1, 7, 2, 8)),
    ("date_part", dict(column="day", part="month", output_column="w"), by_id("w", 3, 4, 4, 5, 5, 6, 7, 12)),
    ("date_part", dict(column="day", part="end of quarter", output_column="w"), by_id(
        "w", "2026-03-31", *["2026-06-30"] * 5, "2026-09-30", "2026-12-31")),
    ("date_part", dict(column="day", part="fiscal quarter", fiscal_start=4, output_column="w"),
     by_id("w", 4, 1, 1, 1, 1, 1, 2, 3)),
    ("date_arithmetic", dict(start_column="day", end_date="2027-01-01", output_column="w"),
     by_id("w", 303, 273, 251, 239, 215, 203, 184, 21)),
    ("date_arithmetic", dict(start_column="day", mode="shift", amount=1, unit="months", output_column="w"), by_id(
        "w", "2026-04-04", "2026-05-03", "2026-05-25", "2026-06-07", "2026-06-30", "2026-07-12", "2026-08-01",
        "2027-01-11")),
    # March 9.5, April 1350.25, May 29, June 300, July 75.75, and nothing in November
    ("period_comparison", dict(date_column="day", measure="amount"),
     by_id("amount_previous", _, 9.5, 9.5, 1350.25, 1350.25, 29, 300, _)),
    ("cohort_analysis", dict(user_id="region", date_column="day"),
     ("retention", ("cohort",), "1", {("2026-03",): 1, ("2026-04",): 1, ("2026-05",): _})),
    ("asof_join", dict(left_on="day"), by_id("rate", 1, 1, 1, 1.1, 1.1, 1.1, 1.1, 1.2)),
    ("join", dict(on="region"), by_id("target", 100, 200, 100, 300, 200, 100, 300, 200)),
    ("fuzzy_join", dict(left_on="region", right_on="region"), by_id("target", 100, 200, 100, 300, 200, 100, 300, 200)),
    ("conditional_column", dict(rules="amount > 50 and region = North => big\n=> small", output_column="w"),
     by_id("w", "small", "small", "big", "small", "small", "big", "small", "small")),
    ("conditional_column", dict(rules="day > 2026-04-30 => late\n=> early", output_column="w"),
     by_id("w", *["early"] * 3, *["late"] * 5)),
    ("expression", dict(expressions="w = amount - cost"), by_id("w", 5.5, 39.5, 350.25, 7.75, 7, 150, 25.75, 360)),
    ("expression", dict(expressions="w = if(amount > 50, round(amount - cost), 0)"),
     by_id("w", 0, 40, 350, 0, 0, 150, 26, 360)),
    ("expression", dict(expressions='w = left(region, 2) & "-" & month(day)'),
     by_id("w", "No-3", "So-4", "No-4", "Ea-5", "So-5", "No-6", "Ea-7", "So-12")),
    ("filter_rows", dict(column="amount", match="> greater than", value="50"), only(2, 3, 6, 7, 8)),
    ("filter_rows", dict(column="day", match="> greater than", value="2026-04-30"), only(4, 5, 6, 7, 8)),
    ("duplicate_filter", dict(columns="region"), ("unique", *only(1, 2, 4)[1:])),
    ("merge_columns", dict(columns="region, qty", output_column="w"), by_id(
        "w", "North 3", "South 10", "North 2", "East 7", "South 1", "North 30", "East 4", "South 12")),
    ("split_column", dict(column="note", delimiter=",", split_at="Left-most", name_prefix="p"),
     by_id("p1", *_LETTERS)),
    ("text_extract", dict(column="note", mode="Text before delimiter", delimiter=",", output_column="w"),
     by_id("w", *_LETTERS)),
    ("convert_types", dict(columns="qty", to="category", ordered=True, categories="1, 2, 3, 4, 7, 10, 12, 30"),
     by_id("qty", 3, 10, 2, 7, 1, 30, 4, 12)),
    ("numeric_binning", dict(column="amount", method="custom edges", edges="0, 9, 100, 1250.25", labels="a,b,c",
                             output_column="w"), by_id("w", *"bbcbacbc")),
    # from 0 up to 9, from 9 up to 100, and the last one with its end
    ("numeric_binning", dict(column="amount", method="custom edges", edges="0, 9, 100, 1250.25", labels="a,b,c",
                             right=False, output_column="w"), by_id("w", *"bccbbcbc")),
    ("numeric_binning", dict(column="amount", method="quantile", bins=2, labels="low,high", right=False,
                             output_column="w"),
     by_id("w", "low", "high", "high", "low", "low", "high", "low", "high")),
    ("unpivot", dict(id_columns="id", value_columns="amount, cost"), (_, ("id", "variable"), "value", {
        (number, name): value for name, values in {
            "amount": _AMOUNTS, "cost": (4, 60.5, 900, 12.25, 2, 150, 50, 640)}.items()
        for number, value in enumerate(values, 1)})),
    ("statistics", {}, (_, ("statistic",), "amount", {
        ("count",): 8, ("mean",): 345.5625, ("min",): 9, ("max",): 1250.25, ("50%",): 87.875, "...": 1})),
    ("statistics", dict(include="all"), (_, ("statistic",), "product", {
        ("unique",): 2, ("top",): "Tea", ("freq",): 5, "...": 1})),
    # 9, 9.5, 20, 75.75, 100, 300, 1000, 1250.25: numbers are no text, whatever is said of text
    *(("sort", dict(by="amount", text_numbers=how), (_, "id", [5, 1, 4, 7, 2, 6, 8, 3]))
      for how in ("stop and say so", "sort as text")),
    ("lookup_chooser", dict(filename_column="file", left_on="region", right_on="area"),
     by_id("manager", "Ann", "Eve", "Ann", "Flo", "Bob", "Dee", "Cy", "Eve")),
    ("lookup_chooser", dict(filename_column="file", left_on="qty", right_on="number"),
     by_id("manager", "Ann", "Eve", _, "Flo", "Bob", "Dee", "Cy", _)),
    ("ml.train_test_split", dict(shuffle=False, test_size=.25), ("test", "id", [7, 8])),
    ("diff_tables", dict(keys="id"), ("changed", ("id",), "amount__new", {(4,): 21})),
    ("ml.label_encode", dict(columns="region"), by_id("region", 1, 2, 1, 0, 2, 1, 0, 2, output="encoded")),
    ("ml.feature_scaler", dict(columns="amount", method="min-max"),
     by_id("amount", *[(value - 9) / 1241.25 for value in _AMOUNTS], output="scaled")),
    # a quarter of the way 17.375, three quarters 475: above 475 + 1.5 x 457.625 = 1161.4375
    ("ml.outlier_detection", dict(columns="amount", action="flag only"),
     by_id("outlier", *[number == 3 for number in range(1, 9)], output="cleaned")),
    ("viz.card", dict(column="amount"), 2764.5),
    ("viz.card", dict(column="amount", aggregation="Median"), 87.875),
    ("viz.card", dict(column="amount", aggregation="Max"), 1250.25),
    ("viz.sparkline_card", dict(column="amount"), ("value", 2764.5)),
    ("viz.show_table", dict(mode="matrix", matrix_rows="region", matrix_columns="product", matrix_values="amount"),
     by_region("Tea", 309.5, 1100, 20)),
    # North has two Tea sales, 9.5 and 300, and South 100 and 1,000
    ("viz.slope_chart", dict(label_column="region", period_column="product", value_column="amount",
                             value_format=",.2f"), ("html", ("309.50", "1,100.00"))),
    ("viz.sankey_flow", dict(source="region", target="product", value="amount"), ("html", ("309.5", "1100.0"))),
    ("viz.circle_pack", dict(group_by="region", size_by="amount"), ("html", ("1559.75", "1109.0", "95.75"))),
]]

# 3 April in a flow that is day first, and 4 March in one that is month first
ANSWERS += [Case("transform." + step, settings, want, about=f"{order} first", order=order)
            for order, answers in (("day", [3, 4, 5, 6, 7, 8]), ("month", [2, 3, 4, 5, 6, 7, 8]))
            for step, settings, want in (
    ("filter_rows", dict(column="day", match="> greater than", value="03/04/2026"), only(*answers)),
    ("conditional_column", dict(rules="day > 03/04/2026 => late\n=> early", output_column="w"),
     by_id("w", *["late" if number in answers else "early" for number in range(1, 9)])),
)]

# region, amount, day, quantity and product are blank in rows 2, 3, 5, 6, 7
ANSWERS += [Case("transform." + step if "." not in step else step, settings, want, with_blanks, "blanks", *says)
            for step, settings, want, *says in [
    ("group_by", dict(by="region", values="amount", agg="sum"),
     by_region("amount", 309.5, 1009, 95.75, blank=100)),
    *[("group_by", dict(by="region", results=RESULTS), by_region(*column, blank=blank)) for *column, blank in [
        ("Total", 309.5, 1009, 95.75, 100), ("Orders", 3, 2, 2, 1), ("With an amount", 2, 2, 2, 1)]],
    ("pivot", dict(index="region", columns="product", values="amount", totals="rows + columns"),
     by_region("Total", 309.5, 1009, 95.75, blank=100, Total=1514.25)),
    ("pivot", dict(index="region", columns="qty", values="amount"), by_region("10", _, _, _, blank=100)),
    ("viz.show_table", dict(mode="matrix", matrix_rows="region", matrix_columns="product", matrix_values="amount"),
     by_region("Tea", 309.5, 1000, 20, blank=100)),
    ("crosstab", dict(rows="region", cols="product", values="amount", margins=True, keep_missing=True),
     by_region("Total", 309.5, 1009, 95.75, blank=100, Total=1514.25)),
    # left out unless asked for, and that is said
    ("crosstab", dict(rows="region", cols="product", values="amount", margins=True),
     by_region("Total", 309.5, 1009, 20, Total=1338.5), "2"),
    ("window_function", dict(function="cumsum", partition_by="region", order_by="day", value_column="amount",
                             output_column="w"), by_id("w", 9.5, 100, _, 20, 1009, 309.5, 95.75, 1000)),
    ("join", dict(on="region"), by_id("target", 100, _, 100, 300, 200, 100, 300, 200)),
    ("asof_join", dict(left_on="day"), by_id("rate", 1, 1, 1, 1.1, _, 1.1, 1.1, 1.2)),
    ("lookup_chooser", dict(filename_column="file", left_on="region", right_on="area"),
     by_id("manager", "Ann", _, "Ann", "Flo", "Bob", "Dee", "Cy", "Eve")),
    ("fill", dict(columns="region, amount"), by_id("region", N, N, N, E, S, N, E, S)),
    ("fill", dict(columns="region, amount"), by_id("amount", 9.5, 100, 100, 20, 9, 300, 75.75, 1000)),
    ("missing_values", dict(columns="amount", strategy="mean"),
     by_id("amount", 9.5, 100, 1514.25/7, 20, 9, 300, 75.75, 1000)),
    ("conditional_column", dict(rules="amount > 50 => big\n=> small", output_column="w"),
     by_id("w", "small", "big", "small", "small", "small", "big", "big", "big")),
    ("filter_rows", dict(column="region", match="does not equal", value="North"), only(2, 4, 5, 7, 8)),
    ("merge_columns", dict(columns="region, qty", output_column="w"),
     by_id("w", "North 3", " 10", "North 2", "East 7", "South 1", "North ", "East 4", "South 12")),
    ("convert_types", dict(columns="qty", to="string"), by_id("qty", "3", "10", "2", "7", "1", _, "4", "12")),
    ("string_manipulation", dict(column="qty", operation="upper", output_column="w"),
     by_id("w", "3", "10", "2", "7", "1", _, "4", "12")),
    ("date_part", dict(column="day", part="month", output_column="w"), by_id("w", 3, 4, 4, 5, _, 6, 7, 12)),
    ("date_part", dict(column="day", part="fiscal year", fiscal_start=4, output_column="w"),
     by_id("w", 2026, 2027, 2027, 2027, _, 2027, 2027, 2027)),
    ("sort", dict(by="amount"), (_, "id", [5, 1, 4, 7, 2, 6, 8, 3])),
    ("ml.label_encode", dict(columns="region"), by_id("region", 1, -1, 1, 0, 2, 1, 0, 2, output="encoded")),
    ("viz.card", dict(column="amount"), 1514.25),
    ("viz.card", dict(column="amount", aggregation="Average"), 1514.25/7),
    ("viz.card", dict(column="region", aggregation="Count"), 7),
    ("viz.card", dict(column="region", aggregation="Distinct count"), 3),
    # East's 75.75 has no product, and South's 100 no region
    ("viz.sankey_flow", dict(source="region", target="product", value="amount"), ("html", ("309.5", "1000.0")), "3"),
]]


# --------------------------------------------------- the rules of the release

_ADDS = {"sum", "mean", "median", "min", "max", "std", "var"}
_DRAWS = dict.fromkeys(("viz.bump_chart", "viz.calendar_heatmap", "viz.circle_pack", "viz.sankey_flow",
                        "viz.slope_chart", "viz.tile_map", "viz.waffle", "viz.show_plot", "viz.chart_per_value",
                        "viz.chart_per_value_plotly", "transform.numeric_binning", "ml.correlation_matrix"),
                       lambda s: True)

#: Where a step adds up the amounts, averages, ranks or takes the largest, it
#: stops on any held as text and names the column. The Convert Types it offers
#: gives the answer. (Not where each cell has one row: nothing is added up.)
NEEDS_NUMBERS = {
    "transform.crosstab": lambda s: s["values"] and s["agg"] in _ADDS,
    "transform.group_by": lambda s: "of amount" in s["results"] and s["by"] != "id"
    or s["values"] == "amount" and "region" in s["by"] and s["agg"] in _ADDS,
    "transform.period_comparison": lambda s: s["agg"] in _ADDS,
    "transform.pivot": lambda s: s["values"] and s["columns"] == "product" and s["agg"] in _ADDS,
    "transform.sort": lambda s: "amount" in s["by"],
    "transform.window_function": lambda s: s["function"] in {"cumsum", "cummax", "cummin", "pct_of_partition"}
    or "amount" in s["order_by"],
    "ml.train_model": lambda s: True,
    "ml.cross_validation": lambda s: True,
    "viz.card": lambda s: s["aggregation"] in {"Sum", "Average", "Median", "Min", "Max"} and s["column"] != "day",
}
#: Reads plain digits rightly already and goes on doing so, and stops on marks.
READS_DIGITS = _DRAWS | {
    "transform.conditional_column": lambda s: "amount >" in s["rules"],
    "transform.filter_rows": lambda s: s["column"] == "amount" and s["match"][0] in "<>",
    "transform.window_function": lambda s: s["function"] in {"rolling_sum", "rolling_mean", "running_avg"},
    "viz.show_plotly": lambda s: s["summarise"] == "sum",
    "viz.sparkline_card": lambda s: s["aggregation"] not in ("First", "Last"),
}
#: Goes by dates: reads text in the flow's order, and stops on 04/25/2026 in a
#: flow that is day first, with a Convert Types to offer.
READS_DATES = dict.fromkeys(
    ("transform.asof_join", "transform.cohort_analysis", "transform.complete_date_range", "transform.date_arithmetic",
     "transform.date_part", "transform.period_comparison", "viz.calendar_heatmap", "viz.gantt"), lambda s: True) | {
    **dict.fromkeys(("viz.show_plot", "viz.chart_per_value", "viz.chart_per_value_plotly", "viz.show_plotly"),
                    lambda s: s["x"] == "day" and s["kind"] in ("line", "scatter")),
    "transform.group_by": lambda s: "of day" in s["results"]
    or s["values"] == "day" and s["agg"] in ("min", "max"),
    "transform.sort": lambda s: "day" in s["by"],
    "transform.window_function": lambda s: "day" in s["order_by"],
    "viz.card": lambda s: s["column"] == "day" and s["aggregation"] in ("Min", "Max"),
    "transform.conditional_column": lambda s: "day" in s["rules"],
    "transform.convert_types": lambda s: s["to"] == "datetime",
    "transform.filter_rows": lambda s: s["column"] == "day" and s["match"][0] in "<>",
}


#: Goes on without what it can't use, and says so.
LEAVES_OUT = {
    "transform.complete_date_range": lambda s: s["fill"] == "zero",         # 0 is no text
    "transform.lookup_chooser": lambda s: not s["filename_column"],         # and lists it in diagnostics
    "viz.sparkline_card": lambda s: s["aggregation"] in ("First", "Last"),  # the line
}


#: Has to know which of two columns with one name is which.
PAIRS_COLUMNS = dict.fromkeys(("transform.concatenate", "transform.diff_tables"), lambda s: True) | {
    "transform.lookup_chooser": lambda s: not s["filename_column"]}


def wanted(name: str, settings: dict, way: str) -> tuple:
    """What may come of amounts or dates held this way: see `outcome`."""
    def among(steps):
        return name in steps and steps[name](settings)

    if way == "a repeated heading":
        return ("same", "stops") if among(PAIRS_COLUMNS) else ("same",)
    if way.startswith("numbers as ") and way[11:12] in "t1":        # text, 1,250.25 and 1.250,25
        if among(NEEDS_NUMBERS):
            return ("offers",)
        if among(READS_DIGITS):
            return ("same",) if way == "numbers as text" else ("offers",)
    if way.startswith("dates as ") and "/" in way and among(READS_DATES):
        day_first = "month first" not in way or bool(settings.get("dayfirst"))
        if day_first == ("25/04" in way):
            return ("same",)
        # Convert Types is what the others offer, and names the setting itself
        return ("stops",) if name == "transform.convert_types" else ("offers",)
    return ("same", "stops", "offers") + ("says",) * among(LEAVES_OUT)


# --------------------------------------------------------- tables of their own

def _pair(**ports):
    return {name: table(**columns) for name, columns in ports.items()}


_BLANK_KEYS = dict(left=dict(k=["A", _, " "], amount=[100, 20, 5]), right=dict(k=["A", _, " "], rate=[1, 2, 3]))
_GRID = dict(a=["x", "x", "y"], b=["p", _, "p"])

ANSWERS += [Case("transform." + step if "." not in step else step, settings, want, given, about, *says)
            for about, step, given, settings, want, *says in [
    # -- a blank key matches nothing
    ("a blank key", "join", _pair(**_BLANK_KEYS), dict(on="k"),
     ("joined", ("amount",), "rate", {(100,): 1, (20,): _, (5,): _}), "2"),
    ("a blank key, asked for", "join", _pair(left=dict(k=["A", _]), right=dict(k=["A", _], rate=[1, 2])),
     dict(on="k", match_blanks=True), ("joined", "rate", [1, 2])),
    ("a key with one part blank", "join", _pair(left=dict(_GRID, v=[1, 2, 3]), right=dict(_GRID, rate=[1, 2, 3])),
     dict(on="a, b"), ("joined", ("v",), "rate", {(1,): 1, (2,): _, (3,): 3})),
    ("a blank key", "asof_join", _pair(left=dict(t=[2, 2], k=["A", _]), right=dict(t=[1, 1], k=["A", _], rate=[1, 2])),
     dict(left_on="t", by="k"), ("joined", ("k",), "rate", {("A",): 1, (_,): _})),
    ("a blank key", "fuzzy_join", _pair(**_BLANK_KEYS), dict(left_on="k", right_on="k"),
     ("joined", ("amount",), "rate", {(100,): 1, (20,): _, (5,): _})),
    # -- keys nobody set
    ("one column in common", "join", _pair(left=dict(k=["A"], v=[1]), right=dict(k=["A"], rate=[5])), {},
     ("joined", "rate", [5]), "k"),
    ("two columns in common", "join", _pair(left=dict(k=["A"], d=[1]), right=dict(k=["A"], d=[2], rate=[5])), {},
     Stops()),
    ("no column in common", "join", _pair(left=dict(k=["A"]), right=dict(rate=[5])), {}, Stops()),
    # -- the last digits of a long number survive a blank beside them
    ("a 16-digit number", "join", _pair(left=dict(k=["A", "B"]), right=dict(k=["A"], acct=[2 ** 53 + 1])),
     dict(on="k"), ("joined", "acct", [2 ** 53 + 1, _])),
    # -- headings that read the same are one column
    ("a space round a heading", "concatenate", {"top": table(Amount=[10]), "bottom": table(**{" Amount": [20]})}, {},
     ("combined", "Amount", [10, 20])),
    ("2025 as a number and as text", "concatenate", {"top": table(**{"2025": [10]}), "bottom": pd.DataFrame({2025: [20]})},
     {}, ("combined", "2025", [10, 20])),
    ("a date and its text as a heading", "concatenate", {"top": table(**{"2026-01-01": [10]}), "bottom": pd.DataFrame(
        {dt.datetime(2026, 1, 1): [20]})}, {}, ("combined", "2026-01-01", [10, 20])),
    ("capitals stay apart", "concatenate", _pair(top=dict(amount=[10]), bottom=dict(Amount=[20])), {},
     ("combined", "Amount", [_, 20]), "Amount"),
    ("a code written 007 in one table", "concatenate", _pair(top=dict(code=[7]), bottom=dict(code=["007"])), {},
     ("combined", "code", ["7", "007"])),
    # -- dates
    ("Day first and a year in front", "date_part", table(d=["2026-03-04", "2026-04-25"]),
     dict(column="d", part="month", dayfirst=True, output_column="w"), (_, "w", [3, 4])),
    ("Day first and a typed date", "date_arithmetic", table(d=pd.to_datetime(["2026-03-01"])),
     dict(start_column="d", end_date="2026-03-04", dayfirst=True, output_column="w"), (_, "w", [3])),
    ("Day first and a typed span", "complete_date_range", table(d=["2026-10-01", "2026-10-03"], v=[1, 2]),
     dict(date_column="d", span="explicit", start="2026-10-01", end="2026-10-05", dayfirst=True),
     (_, "v", [1, _, 2, _, _])),
    ("one word among dates", "date_part", table(d=["03/04/2026", "TBC", _]),
     dict(column="d", part="month", output_column="w"), (_, "w", [4, _, _]), "lost: 1 of 3"),
    ("a month without a day", "date_part", table(d=["03/04/2026", "Apr-26"]),
     dict(column="d", part="month", output_column="w"), (_, "w", [4, 4])),
    ("days without a year", "date_part", table(d=["25-Apr", "3 May"]),
     dict(column="d", part="month", output_column="w"), (_, "w", [4, 5])),
    ("two-digit years", "date_part", table(d=["25/12/69", "25/12/68"]),
     dict(column="d", part="year", output_column="w"), (_, "w", [1969, 2068])),
    ("whole numbers that are days", "date_part", table(d=[20260403, 20261225]),
     dict(column="d", part="month", output_column="w"), (_, "w", [4, 12])),
    ("numbers that are no dates", "date_part", table(d=[46115, 7]), dict(column="d", part="month"), Stops()),
    # -- the amounts held as text are left out, and named
    ("no value columns", "group_by", table(r=[N, N], n=[1, 2], fee=["3", "4"]), dict(by="r"), (_, "n", [3]), "fee"),
    ("no value columns", "pivot", table(r=[N, N], c=["a", "a"], n=[1, 2], fee=["3", "4"]),
     dict(index="r", columns="c"), (_, "n_a", [3]), "fee"),
    # -- found one by one
    ("a figure on the last edge", "numeric_binning", table(score=[0, 4, 5, 10]),
     dict(column="score", method="custom edges", edges="0, 5, 10", labels="low, high", right=False, output_column="w"),
     (_, "w", ["low", "low", "high", "high"])),
    ("from the right", "split_column", table(p=["a/b/c.txt"]),
     dict(column="p", delimiter="/", split_at="Right-most", name_prefix="p"), (_, "p1", ["a/b"])),
    ("ten rows in four", "window_function", table(v=range(10)),
     dict(function="ntile", order_by="v", param_n=4, output_column="w"), (_, "w", [1, 1, 1, 2, 2, 2, 3, 3, 4, 4])),
    ("one row alone", "window_function", table(v=[7]),
     dict(function="percent_rank", order_by="v", output_column="w"), (_, "w", [0])),
    ("a column called period", "cohort_analysis", table(who=["a"], d=pd.to_datetime(["2026-01-05"]), period=["Q4"]),
     dict(user_id="who", date_column="d"), Stops()),
    ("nothing to fill with", "missing_values", table(n=[1, _]), dict(columns="n", strategy="fill value"), Stops()),
    ("0 beside dates", "missing_values", table(paid=pd.to_datetime(["2026-01-05", _]), n=[1, _]),
     dict(strategy="fill value", fill_value="0"), (_, "paid", ["2026-01-05", _]), "paid"),
    ("rows 0, 0 and 1", "pii_scan", table(t=["me@x.org", "keep", "too"]).set_axis([0, 0, 1]), dict(action="redact"),
     (_, "t", ["[REDACTED:email]", "keep", "too"])),
    ("a whole number beside a blank", "merge_columns", table(r=[N, S, E], order=[1001, _, 1003]),
     dict(columns="r, order", separator="-", output_column="w"), (_, "w", ["North-1001", "South-", "East-1003"])),
    ("a year taken from a row", "promote_headers", pd.DataFrame({0: ["Region", N], 1: [2025.0, 10]}), {},
     (_, "2025", [10])),
    ("exact decimals", "ml.model_evaluation", table(a=[Decimal(10), Decimal(20)], p=[Decimal(11), Decimal(22)]),
     dict(actual_column="a", predicted_column="p"), ("metrics", ("metric",), "value", {("MAE",): 1.5, "...": 1})),
    ("a column called value", "unpivot", table(id=[1, 2], Jan=[5, 6], value=[0, 0]),
     dict(id_columns="id", value_columns="Jan"), (_, "value", [5, 6])),
    ("a new name of a kept column", "unpivot", table(region=[N, S], Jan=[1, 2]),
     dict(id_columns="region", value_columns="Jan", var_name="region"), Stops()),
    # N has 60 + 50 = 110 against 70 in January, and 30 against 20
    ("two rows for one place", "viz.bump_chart", table(r=[N, N, S, N, S], m=["Jan"] * 3 + ["Feb"] * 2, v=[60, 50, 70, 30, 20]),
     dict(label_column="r", period_column="m", value_column="v"), ("html", "nobody changed place")),
    ("figures below nothing", "viz.circle_pack", table(g=["x", "y", _, "z"], v=[1, 2, 4, -3]),
     dict(group_by="g", size_by="v"), ("html", ('"x"', '"y"')), "1"),
]]


# ----------------------------------------------- numbers and dates held as text

#: Card, Sum: stops, and with what it offers the total is this.
ANSWERS += [Case("viz.card", dict(column="v"), Stops(total), table(v=cells), f"the sum of {' and '.join(cells)}")
            for cells, total in [
    (["320", "280", "190", "95"], 885),
    (["1,234.50", "1,250"], 2484.5),
    (["1.234,56", "9,50"], 1244.06),
    (["9,50", "0,50"], 10),
    (["£5", "£1,200.50"], 1205.5),
    (["(45)", "100"], 55),
    (["12%", "50%"], .62),
    ([" 20 ", "1 250"], 1270),
    (["320", "n/a", "190", "95"], 605),
]]


def _every(how):
    """Each step that adds up a column v or takes its largest, over one group
    of rows, and where its answer stands."""
    given = dict(values="v", agg=how)
    return [
        ("viz.card", dict(column="v", aggregation=how.title()), lambda v: v),
        ("transform.group_by", dict(by="r", **given), lambda v: (_, "v", [v])),
        ("transform.pivot", dict(index="r", columns="c", **given), lambda v: (_, "a", [v])),
        ("transform.crosstab", dict(rows="r", cols="c", **given), lambda v: (_, "a", [v])),
        ("viz.show_table", dict(mode="matrix", matrix_rows="r", matrix_columns="c", matrix_values="v", matrix_agg=how),
         lambda v: (_, "a", [v])),
        # the last row has them all behind it
        ("transform.window_function", dict(function=f"cum{how}", order_by="n", value_column="v", output_column="w"),
         lambda v: (_, ("n",), "w", {(3,): v, "...": 1}))]


#: What the alphabet gets right goes through as the text it is, and what it
#: gets wrong stops: v in rows 1, 2 and 3, then the sum, the largest, the
#: smallest, the rows in order, and what is said with it.
_AS_TEXT = {
    "years": (["2025", "2023", "2024"], Stops(6072), "2025", "2023", [2, 3, 1], ""),
    "prices of one width": (["9.50", "9.75", "8.25"], Stops(27.5), "9.75", "8.25", [3, 1, 2], ""),
    "codes with zeros in front": (["012", "101", "007"], Stops(), "101", "007", [3, 1, 2], ""),
    "95 beside 320": (["95", "320", "190"], Stops(605), Stops(320), Stops(95), Stops([1, 3, 2]), ""),
    # 19910 or 19.91: only a person can tell, so there is a button for each
    "19,910 beside 978": (["978", "19,910", "1,000"], Stops(21888, 998.91), Stops(19910, 978), Stops(978, 1),
                          Stops([1, 3, 2], [3, 2, 1]), "Read 19,910 as 19.91"),
    # 25 January and 3 April
    "dates and TBC": (["03/04/2026", "TBC", "25/01/2026"], Stops(), "03/04/2026", "25/01/2026", [3, 1, 2], "lost: 1 of 3"),
    "months": (["Apr 2026", "Dec 2025", "Feb 2026"], Stops(), "Apr 2026", "Dec 2025", [2, 3, 1], ""),
    "quarters": (["Q2 2026", "Q4 2025", "Q1 2026"], Stops(), "Q2 2026", "Q4 2025", [2, 3, 1], ""),
    "times of day": (["9:30", "10:15", "8:05"], Stops(), "10:15", "8:05", [3, 1, 2], ""),
}


def _held_as_text(about, cells, *wants, in_order, says):
    given = table(n=[1, 2, 3], r=[N] * 3, c=["a"] * 3, v=cells)

    def case(step, settings, want, where, what):
        want = Stops(*map(where, want.answers)) if isinstance(want, Stops) else where(want)
        said = "" if isinstance(want, Stops) and not want.answers else says
        return Case(step, settings, want, given, f"{what} of {about}", said)

    for how, want in zip(("sum", "max", "min"), wants):
        for step, settings, where in _every(how):
            yield case(step, settings, want, where, how)
    yield case("transform.sort", dict(by="v"), in_order, lambda rows: (_, "n", rows), "the order")
    yield case("transform.window_function", dict(function="row_number", order_by="v", output_column="w"), in_order,
               lambda rows: (_, "w", [rows.index(row) + 1 for row in (1, 2, 3)]), "the order")


ANSWERS += [case for about, (*row, in_order, says) in _AS_TEXT.items()
            for case in _held_as_text(about, *row, in_order=in_order, says=says)]


# ------------------------------------------------------------- the others


def _line():
    """Two points on 2x + 1, learned, and what to say of two others."""
    from sklearn.linear_model import LinearRegression
    return {"model": LinearRegression().fit(table(x=[1, 2]), [3, 5]), "table": table(x=[10, 0])}


_ON_A_LINE = table(x=[1, 2, 3, 4], y=[3, 5, 7, 9])
ANSWERS += [Case(step, settings, want, given, about, *says) for about, step, given, settings, want, *says in [
    ("a line", "ml.train_model", _ON_A_LINE, dict(target_column="y", algorithm="linear"),
     ("importances", ("feature",), "importance", {("x",): 2})),
    ("a line and text", "ml.train_model", _ON_A_LINE.assign(w=["5", "1", "9", "2"]),
     dict(target_column="y", algorithm="linear"), ("importances", ("feature",), "importance", {("x",): 2}), "'w'"),
    ("a line", "ml.cross_validation", _ON_A_LINE, dict(target_column="y", algorithm="linear", folds=2),
     ("summary", ("metric",), "mean", {("R2",): 1, "...": 1})),
    ("a line", "ml.predict", _line, {}, ("table", "prediction", [21, 1])),
    ("dates in London", "transform.statistics", lambda: held("dates in London"), {},
     (_, ("statistic",), "day", {("mean",): "2026-06-03T21:15:00", "...": 1})),
    ("a word beside real numbers", "viz.card", table(v=[5, "TBC", 7]), dict(column="v"), Stops(12), "'TBC'"),
    ("a category in an order of its own", "transform.sort", table(v=pd.Categorical(
        ["10", "100", "9"], ["9", "10", "100"])), dict(by="v"), (_, "v", ["9", "10", "100"])),
    ("codes, sorted as text", "transform.sort", table(v=["320", "280", "190", "95"]),
     dict(by="v", text_numbers="sort as text"), (_, "v", ["190", "280", "320", "95"])),
    ("text beside numbers", "ml.model_evaluation", table(a=[10, 20], p=["11", "22"]),
     dict(actual_column="a", predicted_column="p"), Stops(("metrics", ("metric",), "value", {("MAE",): 1.5, "...": 1})),
     "p"),
    ("text beside text", "ml.model_evaluation", table(a=["10", "20"], p=["10", "21"]),
     dict(actual_column="a", predicted_column="p"), ("metrics", ("metric",), "value", {("accuracy",): .5, "...": 1}),
     "text"),
    ("no 0 among text", "transform.complete_date_range", table(d=["2026-10-01", "2026-10-03"], v=["1", "2"]),
     dict(date_column="d", fill="zero"), (_, "v", ["1", _, "2"]), "lost: "),
    ("the first as it is written", "viz.sparkline_card", table(v=["9.50", "20"]),
     dict(column="v", aggregation="First"), ("value", "9.50")),
    ("a year picked as 2026.0", "input.choice", table(y=[2025, 2026, _]), dict(column="y", value="2026.0"), "2026"),
]]
