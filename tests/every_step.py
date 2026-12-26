"""Every built-in step that takes a table, with settings that make sense for
one table, and that same table written down in other ways.

The rule: the same data gives the same answer however it is held (as text, as
a category, with other row numbers, with other headings beside it), or the
step stops, says why, and what it offers to put in front gives the answer.
Nobody works out an answer for that, so it covers every step and every one of
its choices: test_every_step.py. What is right on the plain table is worked
out by hand, in step_answers.py.
"""
from __future__ import annotations

import datetime as dt
import decimal
import math
import re
import traceback
from dataclasses import dataclass, field
from functools import cache
from typing import Callable, NamedTuple
from unittest.mock import patch

import numpy as np
import pandas as pd

from flograph.core import NodeRegistry, dates
from flograph.core.managed_folder import ManagedFolder
from flograph.core.script import compile_run
from flograph.engine.context import CancellationToken, RunContext
from flograph.engine.scheduler import _read_only_view
from flograph.engine.worker import guard_tables


# ------------------------------------------------------------- the one table

def plain() -> pd.DataFrame:
    """Small enough to add up by hand. Its traps: 9 before 100 but not as
    text, days that can be months, a row order that is no order."""
    return _plain().copy()


@cache
def _plain():
    return pd.DataFrame({
        "id": [1, 2, 3, 4, 5, 6, 7, 8],
        "region": ["North", "South", "North", "East", "South", "North", "East", "South"],
        "product": ["Tea", "Tea", "Coffee", "Tea", "Coffee", "Tea", "Coffee", "Tea"],
        "day": pd.to_datetime(["2026-03-04", "2026-04-03", "2026-04-25", "2026-05-07",
                               "2026-05-31", "2026-06-12", "2026-07-01", "2026-12-11"]),
        "amount": [9.5, 100.0, 1250.25, 20.0, 9.0, 300.0, 75.75, 1000.0],
        "qty": [3, 10, 2, 7, 1, 30, 4, 12],
        "cost": [4.0, 60.5, 900.0, 12.25, 2.0, 150.0, 50.0, 640.0],
        "note": ["ab, 1", "cd, 2", "ef, 3", "gh, 4", "ij, 5", "kl, 6", "mn, 7", "op, 8"],
    })


def with_blanks() -> pd.DataFrame:
    """The same with one blank in each column a step may group by, add up or
    go by the date of, each in a row of its own."""
    table = plain()
    table["qty"] = table["qty"].astype(float)
    for row, column in enumerate(("region", "amount", None, "day", "qty", "product"), 1):
        if column:
            table[column] = table[column].mask(table.index == row)
    return table


def small() -> pd.DataFrame:
    return pd.DataFrame({"region": ["North", "South", "East"],
                         "manager": ["Ann", "Bob", "Cy"], "target": [100, 200, 300]})


def rates() -> pd.DataFrame:
    return pd.DataFrame({"day": pd.to_datetime(["2026-01-01", "2026-05-01", "2026-09-01"]),
                         "rate": [1.0, 1.1, 1.2]})


def lookups() -> ManagedFolder:
    """What Lookup Chooser finds the managers in: one file for the odd rows
    and one for the even ones."""
    return ManagedFolder(tuple((name, "\n".join(["area,number,manager", *rows]).encode()) for name, rows in {
        "odd.csv": ("North,3,Ann", "South,1,Bob", "East,4,Cy"),
        "even.csv": ("North,30,Dee", "South,10,Eve", "East,7,Flo")}.items()))


def with_files(table) -> pd.DataFrame:
    return table.assign(file=table["id"].map(lambda number: "odd.csv" if number % 2 else "even.csv"))


@cache
def model(target: str, algorithm: str):
    """Taught on the plain table."""
    return run("flograph.ml.train_model", {"table": plain()}, dict(
        target_column=target, feature_columns="qty, cost", algorithm=algorithm))[0]["model"]


# ------------------------------------------------- settings that make sense

@dataclass
class Step:
    type_id: str
    settings: dict = field(default_factory=dict)
    #: the input the awkward table goes into, and what the others get
    port: str = "table"
    others: dict = field(default_factory=dict)
    #: puts in a column that only this step needs
    also: Callable = lambda table: table
    #: what else to set for a choice that needs it: {(name, option): {...}}
    needs: dict = field(default_factory=dict)
    #: settings of no interest here, or (setting, option); "*" for all of them
    skip: tuple = ()
    #: each row by itself ("rows"), rows in their order ("order"), or the
    #: table as a whole ("whole")
    goes_by: str = "rows"
    #: with nothing chosen it works on every column there is
    all_columns: bool = False
    #: further settings worth trying
    more: tuple = ()
    #: its headings do not come from what is in the rows
    keeps_headings: bool = True
    #: what it says is about the columns: their kind, or every one of them
    tells_kinds: bool = False
    #: where another answer is right, or a stop: {what was tried: why}
    may_differ: dict = field(default_factory=dict)


def _step(name, port="table", **given):
    known = {key: given.pop(key) for key in list(given)
             if key in Step.__dataclass_fields__ and key != "settings"}
    return Step("flograph." + name, given, port, **known)


_AS_WRITTEN = dict.fromkeys(
    ("numbers as text", "numbers as 1,250.25", "numbers as 1.250,25", "numbers as Decimal",
     "Arrow numbers", "dates in London", "dates as 25/04/2026", "dates as 04/25/2026",
     "dates as 04/25/2026, month first", "dates as 25/04/2026, month first"),
    "it works on the text, as it is written")
#: what the learning steps tell apart: amounts are no classes
_CLASSES = {("task", "classification"): {"target_column": "region"},
            ("algorithm", "logistic"): {"target_column": "region"}}
_NOTHING_TO_LEARN = {"no rows": "there is no model to hand on"}

STEPS = [
    _step("transform.apply_filters", others={"filters": [
        {"field": "region", "column": "region", "op": "in", "value": ["North"], "kind": "text"},
        {"field": "amount", "column": "amount", "op": "between", "value": [5, 1000], "kind": "number"}]}),
    _step("transform.asof_join", "left", left_on="day", others={"right": rates}, goes_by="whole"),
    _step("transform.cohort_analysis", user_id="region", date_column="day", goes_by="whole", keeps_headings=False),
    _step("transform.complete_date_range", date_column="day", step="day", goes_by="whole", skip=("step",),
          needs={("span", "explicit"): {"start": "2026-01-01", "end": "2026-12-31"}},
          more=({"group_by": "region, product"}, {"dayfirst": True})),
    _step("transform.concatenate", "top", others={"bottom": plain}, goes_by="whole", all_columns=True),
    _step("transform.conditional_column", rules="amount > 50 and region = North => big\n=> small",
          more=({"rules": "day > 2026-04-30 => late\n=> early"},
                {"rules": "amount = 20 => twenty\nqty >= 10 => many\n=> @region"},
                {"rules": "region = North => 1\nregion = South => 2\n=> 3"})),
    _step("transform.convert_types", columns="qty", to="float", skip=("date_format",),
          needs={("to", "datetime"): {"columns": "day"}, ("dayfirst", True): {"columns": "day"},
                 ("to", "category"): {"columns": "region"}, ("to", "bool"): {"on_error": "set missing"}},
          more=({"to": "category", "categories": "1, 2, 3, 4, 7, 10, 12, 30"},
                {"columns": "day", "to": "datetime"}, {"columns": "day", "to": "datetime", "dayfirst": True})),
    _step("transform.crosstab", rows="region", cols="product", goes_by="whole", keeps_headings=False,
          skip=("agg",), may_differ={"rows in another order": "the first goes by the order"},
          more=tuple({"values": "amount", "agg": how} for how in ("sum", "mean", "max", "first"))
          + ({"values": "amount", "margins": True}, {"keep_missing": True}, {"cols": "qty"})),
    _step("transform.data_profile", goes_by="whole", all_columns=True, tells_kinds=True),
    _step("transform.data_quality_gate", goes_by="whole", skip=("on_fail",),
          rules="id not_null\nid unique\namount between 5 and 500\nregion in North | South",
          may_differ=dict.fromkeys(("numbers as Decimal", "numbers as text", "numbers as 1,250.25"),
                                   "its examples are as written")),
    _step("transform.date_arithmetic", start_column="day", end_date="2027-01-01",
          more=({"dayfirst": True},) + tuple({"mode": "shift", "amount": 1, "unit": unit} for unit in
                                             ("days", "weeks", "months", "years", "business days"))),
    _step("transform.date_part", column="day", part="month name",
          more=({"label_format": "%d %b %Y"}, {"dayfirst": True})),
    _step("transform.diff_tables", "old", keys="id", goes_by="whole", others={"new": lambda: plain().assign(
        amount=lambda t: t.amount.where(t.id != 4, 21.0))}),
    _step("transform.duplicate_filter", columns="region", goes_by="order"),
    _step("transform.explode_column", column="note", split_on=","),
    _step("transform.expression", expressions="margin = amount - cost\nbig = amount > 50",
          more=({"expressions": "w = round(amount, 1)\nbig = if(amount > 50, 1, 0)"},
                {"expressions": "w = max(amount, 50)\nlabel = left(region, 2) & \"-\" & year(day)"})),
    _step("transform.fill", goes_by="order", all_columns=True),
    _step("transform.filter_rows", column="amount", match="> greater than", value="50",
          needs={("match", "between"): {"value_to": "500"}} | {
              ("match", how): {"column": "region", "value": "No"} for how in (
                  "contains", "does not contain", "starts with", "ends with", "matches pattern (regex)")},
          more=({"column": "day", "match": "> greater than", "value": "2026-04-30"},
                {"column": "region", "match": "equals", "value": "North"},
                {"column": "amount", "match": "equals", "value": "20"},
                {"column": "qty", "match": "< less than", "value": "5"})),
    _step("transform.fuzzy_join", "left", left_on="region", right_on="region", others={"right": small}),
    _step("transform.group_by", by="region", goes_by="whole",
          more=({"by": "region, product"}, {"values": "amount"}, {"values": "amount", "agg": "max"},
                {"values": "amount", "agg": "min"}, {"values": "region", "agg": "count"},
                {"values": "day", "agg": "min"}, {"by": "day", "values": "amount"},
                {"by": "qty", "values": "amount"})),
    _step("transform.group_by", by="region", goes_by="whole", skip=("*",),
          results="Total = sum of amount\nOrders = rows\nProducts = distinct count of product\n"
                  "First = min of day\nLast = max of day",
          more=({"results": "sum of qty\nmean of cost\nmedian of amount\nstd of amount\ncount of note\n"
                            "first of note\nlast of note"},
                {"results": "Least = min of amount\nMost = max of amount\nA = min of note\nZ = max of product"},
                {"by": "region, product"}, {"by": "day"}, {"by": "id", "results": "min of amount\nmax of amount"}),
          may_differ={"rows in another order": "first and last go by the order of the rows"}),
    _step("transform.index_column", goes_by="order"),
    _step("transform.join", "left", on="region", others={"right": small}, goes_by="whole", skip=("validate",)),
    _step("transform.join", "left", on="qty", others={"right": lambda: plain()[["qty", "cost"]]},
          goes_by="whole", skip=("*",)),
    _step("transform.lookup_chooser", filename_column="file", left_on="region", right_on="area",
          also=with_files, others={"folder": lookups},
          keeps_headings=False),            # with no row that names a file nobody knows them
    # what finds no match is listed by its row
    _step("transform.lookup_chooser", filename_column="file", left_on="qty", right_on="number", goes_by="order",
          also=with_files, others={"folder": lookups}, keeps_headings=False,
          more=({"left_on": "region, qty", "right_on": "area, number"},)),
    _step("transform.lookup_chooser", source_column="file", also=with_files, goes_by="order", others={
        "folder": lookups, "rules": lambda: pd.DataFrame([
            ("odd.csv", "odd.csv", "region", "area"), ("even.csv", "even.csv", "qty", "number")],
            columns=["source_file", "lookup_file", "left_on", "right_on"])}),
    _step("transform.merge_columns", columns="region, product", may_differ=_AS_WRITTEN,
          more=({"columns": "region, amount, qty"}, {"columns": "region, day"}, {"skip_blanks": True})),
    _step("transform.missing_values", columns="amount, qty", goes_by="order", all_columns=True),
    _step("transform.numeric_binning", column="amount", goes_by="whole",
          needs={("method", "custom edges"): {"edges": "0, 50, 500, 2000"}},
          more=({"right": False}, {"method": "quantile", "right": False},
                {"method": "custom edges", "edges": "0, 9, 100, 1250.25"},
                {"method": "custom edges", "edges": "0, 9, 100, 1250.25", "right": False})),
    _step("transform.period_comparison", date_column="day", measure="amount", goes_by="whole",
          more=({"group_by": "region"}, {"group_by": "region, product"})),
    _step("transform.pii_scan", action="redact", all_columns=True),
    _step("transform.pivot", index="region", columns="product", values="amount",
          goes_by="whole", keeps_headings=False,
          more=({"index": "region, product", "columns": "qty"}, {"columns": "day"}, {"columns": "qty"},
                {"agg": "max"}, {"values": "amount, qty"}, {"values": ""})),
    _step("transform.promote_headers", mode="Demote headers to first row", goes_by="order",
          all_columns=True, tells_kinds=True),
    _step("transform.rename_columns", mapping="amount = revenue"),
    _step("transform.replace_values", pairs="North = N",
          more=({"columns": "amount", "pairs": "20 = 25"}, {"columns": "qty", "pairs": "7 = 8"}),
          may_differ={"numbers as 1,250.25": "20 is not the text 20.00",
                      "numbers as 1.250,25": "20 is not the text 20,00"}),
    _step("transform.row_sampling", mode="random", rows=5, seed=1, goes_by="order"),
    _step("transform.sanitise_columns", columns="region, note", all_columns=True),
    _step("transform.select_columns", columns="region, amount"),
    _step("transform.sort", by="amount", goes_by="order", skip=(("text_numbers", "sort as text"),),
          more=({"by": "region, amount"}, {"by": "day"}, {"by": "region"})),
    _step("transform.split_column", column="note", max_columns=2,
          needs={("split_by", "Number of characters"): {"char_count": 2},
                 ("split_by", "Positions"): {"positions": "2"}}),
    _step("transform.statistics", goes_by="whole", all_columns=True, skip=(("include", "all"),),
          may_differ={"dates in London": "the mean is of real moments, and the clocks change between them"}),
    # says of text that it is text, however much it looks like numbers
    _step("transform.statistics", include="all", goes_by="order", all_columns=True, tells_kinds=True, skip=("*",)),
    _step("transform.string_manipulation", column="region", operation="upper",
          needs={("operation", "replace"): {"find": "o"}}, more=({"column": "amount"}, {"column": "qty"})),
    _step("transform.text_extract", column="note", needs={("mode", f"Text {where} delimiter"): {"delimiter": ","}
                                                          for where in ("before", "after", "between")}),
    _step("transform.transpose", header_column="id", goes_by="order", all_columns=True, keeps_headings=False),
    _step("transform.unpivot", id_columns="id, region", value_columns="amount, cost"),
    _step("transform.window_function", function="cumsum", partition_by="region", order_by="day",
          value_column="amount", param_n=2, goes_by="whole",
          more=tuple({"function": name, "partition_by": by} for by in ("", "region", "region, product")
                     for name in ("rank", "lag", "rolling_mean"))
          + tuple({"function": name, "order_by": "amount"} for name in ("row_number", "rank", "cumsum"))),
    _step("ml.correlation_matrix", columns="amount, qty, cost", goes_by="whole", skip=("*",)),
    _step("ml.cross_validation", target_column="amount", feature_columns="qty, cost", folds=2, trees=5,
          goes_by="order", more=({"target_column": "region"},), may_differ=_NOTHING_TO_LEARN, needs=_CLASSES | {
              ("scoring", how): {"target_column": "region"} for how in ("accuracy", "precision", "recall", "F1")}),
    _step("ml.feature_scaler", columns="amount, qty", goes_by="whole"),
    _step("ml.kmeans_clustering", columns="amount, cost", k=2, goes_by="order", skip=("*",)),
    _step("ml.label_encode", columns="region", goes_by="whole", skip=("direction",)),
    _step("ml.model_evaluation", actual_column="amount", predicted_column="cost", goes_by="whole", skip=("*",),
          may_differ={"rows in another order": "a dot for each row, in their order"} | dict.fromkeys(
              ("numbers as text", "numbers as 1,250.25", "numbers as 1.250,25"),
              "text against text is labels, and the log says so")),
    _step("ml.one_hot_encode", columns="region", goes_by="whole", keeps_headings=False),
    _step("ml.outlier_detection", columns="amount", goes_by="whole", skip=("method",),
          more=({"method": "z-score"},)),
    _step("ml.predict", others={"model": lambda: model("amount", "linear")}, more=({"round": 1},)),
    _step("ml.predict", probability=True, others={"model": lambda: model("region", "logistic")}),
    _step("ml.train_model", target_column="amount", feature_columns="qty, cost", trees=5, goes_by="order",
          needs=_CLASSES, more=({"target_column": "region"},), may_differ=_NOTHING_TO_LEARN),
    _step("ml.train_model", target_column="amount", trees=5, goes_by="order", all_columns=True, skip=("*",),
          may_differ=_NOTHING_TO_LEARN | dict.fromkeys(
              ("numbers as text", "numbers as 1,250.25", "numbers as 1.250,25"),
              "it learns without the text, and says so")),
    _step("ml.train_test_split", seed=1, goes_by="order", more=({"stratify": "region"},)),
    _step("viz.alert_list", title="late", message="{region}: {amount:,.2f}", goes_by="order"),
    _step("viz.bump_chart", label_column="region", period_column="product", value_column="amount", goes_by="order"),
    _step("viz.calendar_heatmap", date="day", value="amount", goes_by="whole"),
    _step("viz.card", column="amount", goes_by="whole",
          more=({"column": "day", "aggregation": "Max"}, {"column": "region", "aggregation": "Count"},
                {"column": "region", "aggregation": "Distinct count"},
                {"column": "qty", "aggregation": "Max"})),
    # the first two charts are enough to see the order they come in
    _step("viz.chart_per_value", split_by="product", x="day", y="amount", max_charts=2, goes_by="order", skip=("*",),
          more=({"kind": "bar", "x": "region", "y": "amount, qty"}, {"kind": "bar", "x": "region", "barmode": "stack"},
                {"kind": "scatter"}, {"split_by": "region", "max_charts": 3}, {"split_by": "qty"},
                {"split_by": "day"}),
          may_differ={"dates in London": "a day over a chart is written with its time zone"}),
    _step("viz.chart_per_value_plotly", split_by="product", x="day", y="amount", max_charts=2, goes_by="order",
          skip=("*",), more=({"kind": "bar", "x": "region"}, {"split_by": "qty"},
                             {"kind": "pie", "names": "region", "values": "amount", "x": "", "y": ""})),
    _step("viz.circle_pack", group_by="region, product", size_by="amount", goes_by="whole"),
    _step("viz.filter_page", goes_by="order", all_columns=True, tells_kinds=True),
    _step("viz.gantt", task="note", start="day", duration="qty", goes_by="order", skip=("*",)),
    _step("viz.html_template", "data", label_column="region", value_column="amount", goes_by="order"),
    _step("viz.plotly_table", goes_by="order", all_columns=True, tells_kinds=True, skip=("*",)),
    _step("viz.report_card", "a", text="# hi\n![[a]]", goes_by="order", all_columns=True),
    _step("viz.sankey_flow", source="region", target="product", value="amount", goes_by="whole"),
    _step("viz.show_plot", x="day", y="amount", goes_by="order", skip=("*",),
          more=({"kind": "scatter"}, {"kind": "bar", "x": "region"}, {"kind": "bar", "x": "region", "y": "amount, qty"},
                {"kind": "hist", "x": ""})),
    _step("viz.show_plotly", x="region", y="amount", kind="bar", summarise="sum", goes_by="order", skip=("*",),
          more=({"x": "day", "kind": "line", "summarise": "none"},)),
    _step("viz.show_table", goes_by="order", all_columns=True, skip=("*",)),
    _step("viz.show_table", mode="matrix", matrix_rows="region", matrix_columns="product", matrix_values="amount",
          goes_by="order", keeps_headings=False, skip=("*",),
          more=tuple({"matrix_agg": how} for how in ("mean", "max", "count"))),
    _step("viz.slicer", column="region", goes_by="order"),
    _step("viz.slope_chart", label_column="region", period_column="product", value_column="amount", goes_by="order"),
    _step("viz.sparkline_card", column="amount", goes_by="order",
          skip=(("aggregation", "First"), ("aggregation", "Last"))),
    _step("viz.sparkline_card", column="amount", aggregation="First", goes_by="order", skip=("*",),
          more=({"aggregation": "Last"},), may_differ=dict.fromkeys(
              ("numbers as Decimal", "numbers as text"), "it shows the cell as it is written, 9.50")),
    _step("viz.story", "steps", text_column="note", goes_by="order"),
    _step("viz.table_spec", goes_by="whole", all_columns=True, tells_kinds=True),
    _step("viz.tile_map", region_column="region", value_column="amount", grid="", goes_by="whole", skip=("grid",)),
    _step("viz.waffle", label_column="region", value_column="amount", goes_by="whole"),
    _step("input.choice", "options", column="region", goes_by="order"),
    _step("input.checklist", "options", column="region", goes_by="order"),
    _step("input.multi_choice", "options", column="region", goes_by="order"),
]

#: A step that takes a table and is not above, because it draws a page of its
#: own.
NOT_YET = {"flograph.viz." + name for name in ("show_web", "mermaid", "network_graph", "svg_template")}


# ------------------------------------------------------------- the same data

NUMBERS, _KEYS = ("amount", "qty", "cost"), ("region", "product", "note")


def _on(columns, change):
    def make(table):
        return table.assign(**{name: change(table[name]) for name in columns})
    return make


def _each(form, dtype="str"):
    """Each cell written by `form`; blanks stay blank."""
    return lambda cells: pd.Series([None if pd.isna(v) else form(v) for v in cells],
                                   index=cells.index, dtype=dtype)


def _number(value):
    return f"{value:g}" if value == int(value) else f"{value:.2f}"


def _european(value):
    return f"{value:,.2f}".translate(str.maketrans(",.", ".,"))


def _dated(form):
    return _on(("day",), _each(lambda day: day.strftime(form)))


def _two_extra(table):
    extra = pd.DataFrame([[1, 2]] * len(table), columns=["extra", "extra"], index=table.index)
    return pd.concat([table, extra], axis=1)


class Way(NamedTuple):
    make: Callable
    #: "same": what flograph's own readers hand out, so there is an answer.
    #: "stops": a step may also refuse
    rule: str = "same"
    order: str = "day"      # what the flow reads 03/04/2026 as


ANOTHER_WAY = {
    # row numbers say nothing
    "repeated row numbers": Way(lambda t: t.set_axis([0, 1] * 4, axis=0)),
    "row numbers with a name": Way(lambda t: t.set_axis(pd.RangeIndex(8, name="region"), axis=0)),
    "row numbers mixed up": Way(lambda t: t.set_axis([5, 2, 7, 0, 3, 6, 1, 4], axis=0)),
    # columns nothing asks about
    "a repeated heading": Way(_two_extra, "stops"),
    "a year as a heading, an empty column": Way(lambda t: t.assign(empty=None, y=1).rename(columns={"y": 2024})),
    "headings like the names a step uses": Way(lambda t: t.assign(**dict.fromkeys(
        ("table", "index", "level_0", "value", "variable", "count", "size", "cohort", "period",
         "__pos", "__key", "key", "0", "left", "joined"), "x")), "stops"),
    # text
    "text as object": Way(_on(_KEYS, lambda s: s.astype(object))),
    "text as string": Way(_on(_KEYS, lambda s: s.astype("string"))),
    "text as category": Way(_on(_KEYS[:2], lambda s: s.astype(
        pd.CategoricalDtype(["West", "South", "North", "East", "Tea", "Coffee"])))),
    # numbers
    "numbers that can be blank": Way(_on(NUMBERS + ("id",), lambda s: s.convert_dtypes())),
    "Arrow numbers": Way(lambda t: t.convert_dtypes(dtype_backend="pyarrow")),
    "numbers as object": Way(_on(NUMBERS, lambda s: s.astype(object))),
    "numbers as Decimal": Way(_on(("amount", "cost"), _each(lambda v: decimal.Decimal(_number(v)), object))),
    "numbers as text": Way(_on(NUMBERS, _each(_number)), "stops"),
    "numbers as 1,250.25": Way(_on(NUMBERS, _each("{:,.2f}".format)), "stops"),
    "numbers as 1.250,25": Way(_on(NUMBERS, _each(_european)), "stops"),
    # dates
    "dates to the second": Way(_on(("day",), lambda s: s.astype("datetime64[s]"))),
    "dates to the nanosecond": Way(_on(("day",), lambda s: s.astype("datetime64[ns]"))),
    "dates as date": Way(_on(("day",), _each(lambda v: v.date(), object))),
    "dates in London": Way(_on(("day",), lambda s: s.dt.tz_localize("Europe/London")), "stops"),
    "dates as 2026-04-25": Way(_dated("%Y-%m-%d"), "stops"),
    "dates as 25/04/2026": Way(_dated("%d/%m/%Y"), "stops"),
    "dates as 04/25/2026": Way(_dated("%m/%d/%Y"), "stops"),
    "dates as 25/04/2026, month first": Way(_dated("%d/%m/%Y"), "stops", "month"),
    "dates as 04/25/2026, month first": Way(_dated("%m/%d/%Y"), "stops", "month"),
}

#: Only for the table with blanks: the ways a blank is held.
BLANK_AS = {
    "blanks as None": _on(_KEYS, lambda s: s.astype(object).where(s.notna(), None)),
    "blanks as NaN": _on(_KEYS, lambda s: s.astype(object).where(s.notna(), np.nan)),
    "blanks as NA": _on(_KEYS, lambda s: s.astype("string")),
    "a blank category": _on(_KEYS[:2], lambda s: s.astype("category")),
}


@cache
def held(way: str) -> pd.DataFrame:
    """The plain table in that way, made once: `run` hands out views of it."""
    return ANOTHER_WAY[way].make(plain())


# --------------------------------------------------------------- running one

_registry = None
_compiled: dict = {}


def registry() -> NodeRegistry:
    global _registry
    if _registry is None:
        _registry = NodeRegistry()
        _registry.load_builtins()
    return _registry


#: what somebody who knows spreadsheets and not Python can do nothing with
_PYTHON = re.compile(r"'',? |''\.|dtype|DataFrame|Series\b|NoneType|NaT\b|unhashable|could not convert|invalid literal"
                     r"|has no attribute|not supported between|unexpected keyword|reindex|ndarray|\bstr\b")


class Stopped(Exception):
    def __init__(self, error: Exception):
        super().__init__(f"{type(error).__name__}: {error}")
        self.error = error
        self.fix = getattr(error, "fix", None)
        last = traceback.extract_tb(error.__traceback__)[-1].filename.replace("\\", "/")
        #: the step said so itself, and pandas did not
        self.own = (isinstance(error, (ValueError, TypeError)) and not isinstance(error, UnicodeError)
                    and (last.startswith("<node:") or "/flograph/" in last and "site-packages" not in last)
                    and not _PYTHON.search(str(error)))


def run(type_id: str, inputs: dict, settings: dict, order: str = "day") -> tuple[dict, list[str]]:
    """What the step gives, by output, and what it wrote in the log. What it
    said was lost begins with "lost: "."""
    guard_tables()
    spec = registry().get(type_id)
    if type_id not in _compiled:
        _compiled[type_id] = compile_run(spec.source, "step")
    unknown = settings.keys() - {param.name for param in spec.params}
    assert not unknown, f"{type_id} has no setting {unknown}"
    log: list[str] = []
    ctx = RunContext("step", spec.default_params() | settings, CancellationToken(),
                     lambda _node, line, stream: log.append("lost: " * (stream == "lost") + line))
    wired = {name: _read_only_view(inputs.get(name)) for name in [p.name for p in spec.inputs] + list(inputs)}
    try:
        # the drawings that need a web library do all their work without it
        with dates.using(order), patch("flograph.weblibs.markup", lambda *_, **__: ""):
            result = _compiled[type_id](ctx, **wired)
    except Exception as error:
        raise Stopped(error) from error
    names = [port.name for port in spec.outputs]
    if len(names) == 1 and not (isinstance(result, dict) and set(result) == set(names)):
        result = {names[0]: result}
    return result, log


def offers(stop: Stopped) -> list[dict]:
    """The steps it offers to put in front: a second one where a column can
    be read two ways."""
    return [fix | {"port": stop.fix["port"]} for fix in (stop.fix, stop.fix.get("or")) if fix] if stop.fix else []


def with_the_fix(step: Step, inputs: dict, settings: dict, stop: Stopped, order: str, which: int = 0):
    """What the step gives once what it offered is put in front of it, as
    often as it offers something: a click for each column."""
    for _click in range(4):
        fix, which = offers(stop)[which], 0
        port = fix["port"] or step.port
        put, _log = run(fix["type_id"], {"table": inputs[port]}, fix["params"], order)
        inputs = inputs | {port: next(iter(put.values()))}
        try:
            return run(step.type_id, inputs, settings, order)
        except Stopped as again:
            if not again.fix:
                raise
            stop = again
    raise stop


def inputs_of(step: Step, table) -> dict:
    return {step.port: step.also(table)} | {
        name: made() if callable(made) else made for name, made in step.others.items()}


def variations(step: Step) -> list[dict]:
    """The settings as given and those worth trying, then each other choice
    and tick, one at a time."""
    spec = registry().get(step.type_id)
    now = spec.default_params() | step.settings
    out = [step.settings] + [step.settings | extra for extra in step.more]
    for param in spec.params:
        if param.name in step.skip or "*" in step.skip or param.hidden or getattr(param, "cosmetic", False):
            continue
        for option in (param.options if param.type == "choice" else
                       [not now[param.name]] if param.type == "bool" else ()):
            tried = step.settings | {param.name: option}
            for other, wanted in (param.visible_when or {}).items():
                if str(now.get(other)) not in map(str, wanted):
                    tried[other] = wanted[0]
            if option != now[param.name] and (param.name, option) not in step.skip:
                out.append(tried | step.needs.get((param.name, option), {}))
    return [one for at, one in enumerate(out) if one not in out[:at]]


# ------------------------------------------------------- reading the results

_EUROPEAN = re.compile(r"-?\d{1,3}(\.\d{3})*,\d{2}")
_ENGLISH = re.compile(r"-?\d{1,3}(,\d{3})*(\.\d+)?|-?\d+(\.\d+)?")
_MIDNIGHT = re.compile(r"\b(\d{4}-\d\d-\d\d)[T ]00:00:00(?:\.0+)?(?![\d.+:])")
_SLASHED = re.compile(r"(\d\d)/(\d\d)/(\d{4})")


def cell(value, way=""):
    """A value as it reads. Text is read back the way it was written down."""
    if value is None or value is pd.NaT or value is pd.NA:
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)) and abs(value) >= 2 ** 53:
        return int(value)
    if isinstance(value, (int, float, np.integer, np.floating, decimal.Decimal)):
        value = float(value)
        return None if math.isnan(value) else float(f"{value:.10g}")
    if isinstance(value, np.datetime64):
        return cell(pd.Timestamp(value))
    if isinstance(value, dt.date):
        return f"{value:%Y-%m-%dT%H:%M:%S}".removesuffix("T00:00:00")
    if isinstance(value, str):
        if way.startswith("numbers as 1.250") and _EUROPEAN.fullmatch(value):
            return float(value.replace(".", "").replace(",", "."))
        if way.startswith("numbers as") and _ENGLISH.fullmatch(value):
            return float(value.replace(",", ""))
        if way.startswith("dates as") and (day := _SLASHED.fullmatch(value)):
            return f"{day[3]}-{day[2]}-{day[1]}" if "25/04" in way else f"{day[3]}-{day[1]}-{day[2]}"
        return _MIDNIGHT.sub(r"\1", value)
    if isinstance(value, dict):
        return {str(key): cell(one, way) for key, one in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return tuple(cell(one, way) for one in value)
    if isinstance(value, (set, frozenset)):
        return tuple(sorted(repr(cell(one, way)) for one in value))
    if hasattr(value, "to_plotly_json"):        # what is drawn, and not how plotly packs it
        return (_title(value.layout.title.text, way), *(
            (trace.type, trace.name, {part: cell(there, way) for part in (
                "x", "y", "z", "labels", "values", "text", "customdata")
                if part in trace and (there := trace[part]) is not None})
            for trace in value.data))
    if hasattr(value, "get_axes"):              # the same of matplotlib
        return tuple((_title(axes.get_title(), way), axes.get_xlabel(), _along(axes), *(cell(part, way) for part in (
            axes.get_legend_handles_labels()[1], [text.get_text() for text in axes.texts], axes.get_ylim(),
            [np.asarray(line.get_xydata(), float) for line in axes.lines],
            [np.ma.filled(dots.get_offsets(), np.nan) for dots in axes.collections],
            [bar.get_bbox().get_points() for bar in axes.patches]))) for axes in value.get_axes())
    return str(value)


def _title(text, way):
    """region: North, with a cell of the table behind the colon."""
    return tuple(cell(part, way) for part in str(text or "").split(": "))


def _along(axes):
    """The names on the X axis, or how numbers or days are written there."""
    form = type(axes.xaxis.get_major_formatter()).__name__
    return tuple(tick.get_text() for tick in axes.get_xticklabels()) if form in (
        "StrCategoryFormatter", "FixedFormatter") else form


def heading(label, way="") -> str:
    """2025 is the heading 2025, whichever way it is held."""
    label = cell(label, way)
    label = f"{label:.10g}" if isinstance(label, float) else str(label).strip()
    return label.replace(" ", "") if "space" in way else label      # 2025 _Tea


def read(value, way="", only=None):
    """A result as headings and rows, to be compared with ==."""
    if isinstance(value, pd.Series):
        value = value.to_frame(str(value.name))
    if not isinstance(value, pd.DataFrame):
        return cell(value, way)
    names, columns = [], []
    for label, cells in value.items():
        if only is None or heading(label, way) in only:
            names.append(heading(label, way))
            columns.append([cell(one, way) for one in cells.tolist()])
    return names, list(zip(*columns)) if columns else [()] * len(value)


def in_any_order(got):
    """The same whichever way its rows and columns are ordered, or its charts."""
    if not isinstance(got, tuple):
        return got
    if not (len(got) == 2 and isinstance(got[1], list)):
        return sorted(got, key=repr)
    names, rows = got
    order = sorted(range(len(names)), key=names.__getitem__)
    return ([names[at] for at in order], sorted((tuple(row[at] for at in order) for row in rows), key=repr))
