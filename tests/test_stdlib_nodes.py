"""Every shipped node executed headless through the contract, including error
paths."""
import json
import re

import pandas as pd
import pytest

from flograph.core import compile_run, dates
from flograph.core.datatypes import PortType, can_connect
from tests.conftest import FakeContext


@pytest.fixture
def table():
    return pd.DataFrame({
        "region": ["north", "south", "north", "south"],
        "units": [10, 20, 30, 40],
        "revenue": [100.0, 150.0, 300.0, 320.0],
    })


def run_node(registry, type_id, params=None, **inputs):
    spec = registry.get(type_id)
    defaults = spec.default_params()
    defaults.update(params or {})
    run = compile_run(spec.source, f"test-{type_id}")
    return run(FakeContext(params=defaults), **inputs)


class TestTransformNodes:
    def test_select_columns_keep(self, registry, table):
        out = run_node(registry, "flograph.transform.select_columns",
                       {"columns": "region, units"}, table=table)
        assert list(out.columns) == ["region", "units"]

    def test_select_columns_drop(self, registry, table):
        out = run_node(registry, "flograph.transform.select_columns",
                       {"columns": "revenue", "mode": "drop"}, table=table)
        assert "revenue" not in out.columns

    def test_select_columns_missing(self, registry, table):
        with pytest.raises(ValueError, match="No column called"):
            run_node(registry, "flograph.transform.select_columns",
                     {"columns": "nope"}, table=table)

    def test_sort(self, registry, table):
        out = run_node(registry, "flograph.transform.sort",
                       {"by": "units", "descending": True}, table=table)
        assert list(out["units"]) == [40, 30, 20, 10]

    def test_sort_requires_columns(self, registry, table):
        with pytest.raises(ValueError, match="no sort columns"):
            run_node(registry, "flograph.transform.sort", {"by": " "}, table=table)

    def test_join(self, registry, table):
        prices = pd.DataFrame({"region": ["north", "south"],
                               "price": [12.5, 9.75]})
        out = run_node(registry, "flograph.transform.join",
                       {"on": "region"}, left=table, right=prices)
        assert "price" in out.columns and len(out) == 4

    def test_join_missing_key(self, registry, table):
        with pytest.raises(ValueError, match="No column called 'nope'"):
            run_node(registry, "flograph.transform.join", {"on": "nope"},
                     left=table, right=table)

    def test_asof_join_backward_sorts_and_matches(self, registry):
        # unsorted string timestamps: the node sorts and converts them, and
        # each event takes the latest rate at or before its own time
        events = pd.DataFrame({
            "t": ["2026-01-01 11:30", "2026-01-01 10:05"],
            "qty": [2, 1],
        })
        rates = pd.DataFrame({
            "t": ["2026-01-01 10:00", "2026-01-01 11:00"],
            "rate": [1.0, 2.0],
        })
        out = run_node(registry, "flograph.transform.asof_join",
                       {"left_on": "t"}, left=events, right=rates)
        # After sorting by t, the rows are [10:05, 11:30] → [rate=1.0, rate=2.0]
        assert list(out["rate"]) == [1.0, 2.0]
        # Check that the t column is sorted and converted to datetime
        expected_t = pd.to_datetime(["2026-01-01 10:05", "2026-01-01 11:30"])
        assert list(out["t"]) == expected_t.tolist()

    def test_asof_join_by_and_tolerance(self, registry):
        events = pd.DataFrame({
            "t": ["2026-01-01 10:00", "2026-01-01 10:00"],
            "sym": ["a", "b"],
        })
        rates = pd.DataFrame({
            "t": ["2026-01-01 09:59", "2026-01-01 09:30"],
            "sym": ["a", "b"],
            "rate": [1.0, 2.0],
        })
        out = run_node(registry, "flograph.transform.asof_join",
                       {"left_on": "t", "by": "sym", "tolerance": "5m"},
                       left=events, right=rates)
        assert out["rate"].iloc[0] == 1.0   # 1 min old: inside tolerance
        assert pd.isna(out["rate"].iloc[1])  # 30 min old: out of range

    def test_asof_join_missing_on(self, registry):
        events = pd.DataFrame({"t": ["2026-01-01"], "x": [1]})
        with pytest.raises(ValueError, match="no left timestamp column"):
            run_node(registry, "flograph.transform.asof_join", {},
                     left=events, right=events)

    def test_asof_join_missing_column(self, registry):
        events = pd.DataFrame({"t": ["2026-01-01"], "x": [1]})
        with pytest.raises(ValueError, match="No column called 'nope'"):
            run_node(registry, "flograph.transform.asof_join",
                     {"left_on": "nope"}, left=events, right=events)

    def test_group_by(self, registry, table):
        out = run_node(registry, "flograph.transform.group_by",
                       {"by": "region", "agg": "sum"}, table=table)
        north = out[out["region"] == "north"]
        assert north["units"].iloc[0] == 40
        assert north["revenue"].iloc[0] == 400.0

    def test_group_by_explicit_values(self, registry, table):
        out = run_node(registry, "flograph.transform.group_by",
                       {"by": "region", "agg": "mean", "values": "units"},
                       table=table)
        assert list(out.columns) == ["region", "units"]

    def test_expression(self, registry, table):
        out = run_node(registry, "flograph.transform.expression",
                       {"expressions": "margin = revenue - units\n"
                                       "# comment line\n"
                                       "double = units * 2"},
                       table=table)
        assert list(out["margin"]) == [90.0, 130.0, 270.0, 280.0]
        assert list(out["double"]) == [20, 40, 60, 80]
        assert "margin" not in table.columns  # input untouched

    def test_expression_empty(self, registry, table):
        with pytest.raises(ValueError, match="no expressions"):
            run_node(registry, "flograph.transform.expression",
                     {"expressions": "  "}, table=table)

    def test_filter_empty_result(self, registry, table):
        out = run_node(registry, "flograph.transform.filter_rows",
                       {"query": "units > 1000"}, table=table)
        assert len(out["filtered"]) == 0
        assert len(out["rejected"]) == 4


class TestEtlNodes:
    def test_concatenate_union(self, registry, table):
        other = pd.DataFrame({"region": ["west"], "extra": [1]})
        out = run_node(registry, "flograph.transform.concatenate", {},
                       top=table, bottom=other)
        assert len(out) == 5
        assert "extra" in out.columns and out["extra"].isna().sum() == 4
        assert list(out.index) == list(range(5))  # reset by default

    def test_concatenate_intersection(self, registry, table):
        other = pd.DataFrame({"region": ["west"], "extra": [1]})
        out = run_node(registry, "flograph.transform.concatenate",
                       {"columns": "intersection"}, top=table, bottom=other)
        assert list(out.columns) == ["region"]

    def test_concatenate_stacks_every_grown_port_in_order(self, registry,
                                                          table):
        parts = [table] + [pd.DataFrame({"region": [f"r{i}"], "units": [i]})
                           for i in range(4)]
        out = run_node(registry, "flograph.transform.concatenate", {},
                       top=parts[0], bottom=parts[1], in3=parts[2],
                       in4=parts[3], in5=parts[4])
        assert len(out) == 8
        assert list(out["units"].dropna().astype(int).tail(4)) == [0, 1, 2, 3]
        assert out["revenue"].isna().sum() == 4   # grown tables carry none

    def test_concatenate_intersection_means_all_connected_tables(self,
                                                                 registry,
                                                                 table):
        out = run_node(registry, "flograph.transform.concatenate",
                       {"columns": "intersection"},
                       top=table, bottom=table,
                       in3=pd.DataFrame({"extra": [1]}))
        assert list(out.columns) == []

    def test_concatenate_single_table_comes_back_intact(self, registry, table):
        out = run_node(registry, "flograph.transform.concatenate", {},
                       top=table)
        assert len(out) == len(table)
        assert list(out.columns) == list(table.columns)

    def test_concatenate_with_nothing_connected_is_a_clear_error(self,
                                                                 registry):
        with pytest.raises(ValueError, match="at least one table"):
            run_node(registry, "flograph.transform.concatenate", {})

    def test_missing_values_drop(self, registry):
        t = pd.DataFrame({"a": [1.0, None, 3.0], "b": ["x", "y", None]})
        out = run_node(registry, "flograph.transform.missing_values", {}, table=t)
        assert len(out) == 1

    def test_missing_values_fill_value_parses_numbers(self, registry):
        t = pd.DataFrame({"a": [1.0, None]})
        out = run_node(registry, "flograph.transform.missing_values",
                       {"strategy": "fill value", "fill_value": "0"}, table=t)
        assert out["a"].iloc[1] == 0

    def test_missing_values_mean_subset(self, registry):
        t = pd.DataFrame({"a": [1.0, None, 3.0], "b": [None, "y", "z"]})
        out = run_node(registry, "flograph.transform.missing_values",
                       {"strategy": "mean", "columns": "a"}, table=t)
        assert out["a"].iloc[1] == 2.0
        assert out["b"].isna().iloc[0]  # untouched

    def test_missing_values_blank_text_counts_when_ticked(self, registry):
        t = pd.DataFrame({"a": ["x", "", "  ", None, "y"], "n": [1, 2, 3, 4, 5]})
        off = run_node(registry, "flograph.transform.missing_values",
                       {"strategy": "fill value", "fill_value": "?"}, table=t)
        assert list(off["a"]) == ["x", "", "  ", "?", "y"]
        on = run_node(registry, "flograph.transform.missing_values",
                      {"strategy": "fill value", "fill_value": "?",
                       "blank_as_missing": True}, table=t)
        assert list(on["a"]) == ["x", "?", "?", "?", "y"]
        dropped = run_node(registry, "flograph.transform.missing_values",
                           {"blank_as_missing": True}, table=t)
        assert list(dropped["n"]) == [1, 5]
        assert list(t["a"].fillna("NA")) == ["x", "", "  ", "NA", "y"]  # input untouched

    def test_missing_values_mean_needs_numeric(self, registry):
        with pytest.raises(ValueError, match="numeric"):
            run_node(registry, "flograph.transform.missing_values",
                     {"strategy": "mean", "columns": "s"},
                     table=pd.DataFrame({"s": ["a", None]}))

    def test_duplicate_filter(self, registry, table):
        doubled = pd.concat([table, table], ignore_index=True)
        out = run_node(registry, "flograph.transform.duplicate_filter", {},
                       table=doubled)
        assert len(out["unique"]) == 4 and len(out["duplicates"]) == 4

    def test_duplicate_filter_keep_none(self, registry, table):
        doubled = pd.concat([table, table], ignore_index=True)
        out = run_node(registry, "flograph.transform.duplicate_filter",
                       {"keep": "none"}, table=doubled)
        assert len(out["unique"]) == 0 and len(out["duplicates"]) == 8

    def test_duplicate_filter_subset(self, registry, table):
        out = run_node(registry, "flograph.transform.duplicate_filter",
                       {"columns": "region"}, table=table)
        assert len(out["unique"]) == 2

    def test_rename_columns(self, registry, table):
        out = run_node(registry, "flograph.transform.rename_columns",
                       {"mapping": "units = qty\n# note\nrevenue = usd"},
                       table=table)
        assert "qty" in out.columns and "usd" in out.columns
        assert "units" in table.columns  # input untouched

    def test_rename_columns_bad_line(self, registry, table):
        with pytest.raises(ValueError, match="line 1"):
            run_node(registry, "flograph.transform.rename_columns",
                     {"mapping": "just-a-word"}, table=table)

    def test_rename_columns_missing(self, registry, table):
        with pytest.raises(ValueError, match="No column called"):
            run_node(registry, "flograph.transform.rename_columns",
                     {"mapping": "nope = x"}, table=table)

    def test_pivot(self, registry, table):
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "units",
                        "values": "revenue"}, table=table)
        assert len(out) == 2 and "region" in out.columns
        # one value column -> bare pivot values, no "revenue_" prefix
        assert list(out.columns) == ["region", "10", "20", "30", "40"]

    def test_pivot_multi_value_keeps_prefix(self, registry, table):
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "units",
                        "values": "revenue, units"}, table=table)
        assert "revenue_10" in out.columns and "units_10" in out.columns

    def test_pivot_requires_index(self, registry, table):
        with pytest.raises(ValueError, match="no index columns"):
            run_node(registry, "flograph.transform.pivot",
                     {"columns": "units"}, table=table)

    #: Months, deliberately not in alphabetical order and not in calendar
    #: order either — so "kept" and "sorted" cannot be confused with each
    #: other or with luck.
    MONTHS = pd.DataFrame({
        "region": ["south", "north", "south", "north"],
        "month": ["Mar", "Mar", "Jan", "Feb"],
        "revenue": [1.0, 2.0, 3.0, 4.0],
    })

    def test_pivot_keeps_the_tables_own_order(self, registry):
        """The default. Alphabetical would be Feb, Jan, Mar — which is the
        classic wrong answer a pivot gives a month column."""
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "month",
                        "values": "revenue"}, table=self.MONTHS)
        assert list(out.columns) == ["region", "Mar", "Jan", "Feb"]
        assert list(out["region"]) == ["south", "north"]

    def test_pivot_can_still_be_asked_to_sort(self, registry):
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "month",
                        "values": "revenue", "order": "sorted"},
                       table=self.MONTHS)
        assert list(out.columns) == ["region", "Feb", "Jan", "Mar"]
        assert list(out["region"]) == ["north", "south"]

    def test_pivot_keeps_the_order_inside_each_value_column(self, registry):
        """Two value columns nest the pivot values under each one; the
        order has to hold in both groups, not just the first."""
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "month",
                        "values": "revenue, units"}, table=self.MONTHS.assign(
                            units=[10, 20, 30, 40]))
        assert list(out.columns) == ["region", "revenue_Mar", "revenue_Jan",
                                     "revenue_Feb", "units_Mar", "units_Jan",
                                     "units_Feb"]

    def test_a_pivot_saved_before_order_existed_still_runs(self, registry):
        """Version 1.0 wrote no `order` param. Reading one back must not
        raise — it takes the new default like everything else."""
        spec = registry.get("flograph.transform.pivot")
        params = spec.default_params()
        params.update({"index": "region", "columns": "month",
                       "values": "revenue"})
        del params["order"]
        run = compile_run(spec.source, "test-pivot-1.0")
        out = run(FakeContext(params=params), table=self.MONTHS)
        assert list(out.columns) == ["region", "Mar", "Jan", "Feb"]

    def test_a_pivot_saved_before_the_naming_params_still_runs(self, registry):
        """Version 1.1 wrote no headers/separator/fill/totals params. It
        must pivot exactly the way it used to: prefixed multi-value names
        with "_", no fill, no totals."""
        spec = registry.get("flograph.transform.pivot")
        params = spec.default_params()
        params.update({"index": "region", "columns": "month",
                       "values": "revenue, units"})
        for name in ("headers", "separator", "fill", "totals",
                     "total_label"):
            del params[name]
        run = compile_run(spec.source, "test-pivot-1.1")
        out = run(FakeContext(params=params),
                  table=self.MONTHS.assign(units=[10, 20, 30, 40]))
        assert list(out.columns) == ["region", "revenue_Mar", "revenue_Jan",
                                     "revenue_Feb", "units_Mar", "units_Jan",
                                     "units_Feb"]

    def test_pivot_values_only_drops_the_prefix(self, registry, table):
        """The Power-Query-style ask: several value columns, bare pivot
        values, collisions deduped rather than erroring."""
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "units",
                        "values": "revenue, units", "headers": "values only"},
                       table=table)
        assert list(out.columns) == ["region", "10", "20", "30", "40",
                                     "10 (2)", "20 (2)", "30 (2)", "40 (2)"]

    def test_pivot_pivot_first_and_separator(self, registry, table):
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "units",
                        "values": "revenue, units", "headers": "pivot first",
                        "separator": ":"}, table=table)
        assert "10:revenue" in out.columns and "10:units" in out.columns

    def test_pivot_fill_writes_zero_into_empty_cells(self, registry):
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "month",
                        "values": "revenue", "fill": "0"},
                       table=self.MONTHS)
        south = out.set_index("region").loc["south"]
        assert south["Feb"] == 0.0
        assert out["Feb"].dtype.kind == "f", "0 fills as a number, not '0'"

    def test_pivot_keeps_an_all_empty_pivot_value(self, registry):
        """A pivot value whose cells are all blank stays a column instead
        of being dropped — filling it then works."""
        sparse = pd.DataFrame({
            "region": ["south", "north"],
            "month": ["Jan", "Feb"],
            "revenue": [1.0, float("nan")],
        })
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "month",
                        "values": "revenue", "agg": "mean", "fill": "0"},
                       table=sparse)
        assert list(out.columns) == ["region", "Jan", "Feb"]
        assert out.set_index("region").loc["north", "Feb"] == 0.0

    def test_pivot_totals_aggregate_the_rows_not_the_cells(self, registry):
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "month",
                        "values": "revenue", "agg": "mean",
                        "totals": "rows + columns"}, table=self.MONTHS)
        assert list(out.columns) == ["region", "Mar", "Jan", "Feb", "Total"]
        rows = out.set_index("region")
        # south saw 1.0 and 3.0: the mean of the rows, not of Mar/Jan/Feb
        assert rows.loc["south", "Total"] == 2.0
        assert rows.loc["Total", "Mar"] == 1.5
        assert rows.loc["Total", "Total"] == 2.5
        assert list(out["region"])[-1] == "Total", "the total row goes last"

    def test_pivot_distinct_count(self, registry):
        dupes = pd.DataFrame({
            "region": ["south", "south", "north"],
            "month": ["Jan", "Jan", "Jan"],
            "revenue": [5.0, 5.0, 7.0],
        })
        out = run_node(registry, "flograph.transform.pivot",
                       {"index": "region", "columns": "month",
                        "values": "revenue", "agg": "distinct count"},
                       table=dupes)
        assert out.set_index("region").loc["south", "Jan"] == 1

    def test_unpivot_roundtrip_shape(self, registry, table):
        out = run_node(registry, "flograph.transform.unpivot",
                       {"id_columns": "region"}, table=table)
        assert list(out.columns) == ["region", "variable", "value"]
        assert len(out) == 8  # 4 rows x 2 value columns

    def test_row_sampling_first(self, registry, table):
        out = run_node(registry, "flograph.transform.row_sampling",
                       {"rows": 2}, table=table)
        assert list(out["units"]) == [10, 20]

    def test_row_sampling_fraction_random_is_seeded(self, registry, table):
        a = run_node(registry, "flograph.transform.row_sampling",
                     {"mode": "random", "fraction": 0.5, "seed": 7},
                     table=table)
        b = run_node(registry, "flograph.transform.row_sampling",
                     {"mode": "random", "fraction": 0.5, "seed": 7},
                     table=table)
        assert len(a) == 2 and a.equals(b)

    def test_convert_types(self, registry):
        t = pd.DataFrame({"n": ["1", "2"], "d": ["2024-01-01", "2024-06-01"]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "n", "to": "int"}, table=t)
        assert str(out["n"].dtype) == "Int64"
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "d", "to": "datetime"}, table=t)
        assert out["d"].dt.year.iloc[0] == 2024

    def test_convert_types_coerce(self, registry):
        t = pd.DataFrame({"n": ["1", "oops"]})
        with pytest.raises(Exception):
            run_node(registry, "flograph.transform.convert_types",
                     {"columns": "n", "to": "float"}, table=t)
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "n", "to": "float",
                        "on_error": "set missing"}, table=t)
        assert out["n"].isna().iloc[1]

    def test_convert_types_european_numbers(self, registry):
        t = pd.DataFrame({"n": ["1.234,56", "7"]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "n", "to": "float",
                        "decimal": ",", "thousands": "."}, table=t)
        assert out["n"].tolist() == [1234.56, 7.0]

    def test_convert_types_currency_percent(self, registry):
        t = pd.DataFrame({"n": ["$1,234.56", "45%"]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "n", "to": "float", "thousands": ",",
                        "strip_symbols": "$", "percent": True}, table=t)
        assert out["n"].tolist() == [1234.56, 0.45]

    def test_convert_types_brackets_int(self, registry):
        t = pd.DataFrame({"n": ["(123)", "45"]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "n", "to": "int",
                        "accounting": True}, table=t)
        assert out["n"].tolist() == [-123, 45]

    def test_convert_types_date_presets(self, registry):
        t = pd.DataFrame({"d": ["15/03/2024"]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "d", "to": "datetime",
                        "date_format": "day/month/year (15/03/2024)"},
                       table=t)
        assert out["d"].iloc[0] == pd.Timestamp("2024-03-15")
        t = pd.DataFrame({"d": ["15.03.2024 14:30"]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "d", "to": "datetime",
                        "date_format": "custom...",
                        "custom_format": "%d.%m.%Y %H:%M"}, table=t)
        assert out["d"].iloc[0] == pd.Timestamp("2024-03-15 14:30")
        t = pd.DataFrame({"d": [0, 44927]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "d", "to": "datetime",
                        "date_format": "Excel serial days"}, table=t)
        assert out["d"].iloc[1] == pd.Timestamp("2023-01-01")

    def test_convert_types_date_dayfirst(self, registry):
        t = pd.DataFrame({"d": ["03/04/2024"]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "d", "to": "datetime",
                        "dayfirst": True}, table=t)
        assert out["d"].iloc[0] == pd.Timestamp("2024-04-03")
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "d", "to": "datetime"}, table=t)
        # not ticked: the flow's own order, which is day first if none is set
        assert out["d"].iloc[0] == pd.Timestamp("2024-04-03")
        with dates.using("month"):
            out = run_node(registry, "flograph.transform.convert_types",
                           {"columns": "d", "to": "datetime"}, table=t)
        assert out["d"].iloc[0] == pd.Timestamp("2024-03-04")

    def test_convert_types_bool_words(self, registry):
        t = pd.DataFrame({"b": ["Yes", "no", "1", "0", None]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "b", "to": "bool"}, table=t)
        assert out["b"].tolist() == [True, False, True, False, pd.NA]
        assert str(out["b"].dtype) == "boolean"
        with pytest.raises(Exception):
            run_node(registry, "flograph.transform.convert_types",
                     {"columns": "b", "to": "bool",
                      "true_values": "oui", "false_values": "non"},
                     table=pd.DataFrame({"b": ["yes"]}))
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "b", "to": "bool",
                        "true_values": "oui", "false_values": "non"},
                       table=pd.DataFrame({"b": ["oui", "non"]}))
        assert out["b"].tolist() == [True, False]

    def test_convert_types_string_options(self, registry):
        t = pd.DataFrame({"s": ["  Hi ", None]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "s", "to": "string", "trim": True,
                        "case": "upper", "on_missing": "empty text"},
                       table=t)
        assert out["s"].tolist() == ["HI", ""]
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "s", "to": "string"}, table=t)
        assert out["s"].isna().iloc[1]  # no literal "nan" strings

    def test_convert_types_category_order(self, registry):
        t = pd.DataFrame({"c": ["b", "a", "b"]})
        out = run_node(registry, "flograph.transform.convert_types",
                       {"columns": "c", "to": "category", "ordered": True,
                        "categories": "a, b"}, table=t)
        assert list(out["c"].cat.categories) == ["a", "b"]
        assert out["c"].cat.ordered
        with pytest.raises(Exception):
            run_node(registry, "flograph.transform.convert_types",
                     {"columns": "c", "to": "category", "ordered": True,
                      "categories": "a, b"},
                     table=pd.DataFrame({"c": ["z"]}))

    def test_string_manipulation_case(self, registry, table):
        out = run_node(registry, "flograph.transform.string_manipulation",
                       {"column": "region", "operation": "upper"}, table=table)
        assert out["region"].iloc[0] == "NORTH"
        assert table["region"].iloc[0] == "north"  # input untouched

    def test_string_manipulation_replace_new_column(self, registry, table):
        out = run_node(registry, "flograph.transform.string_manipulation",
                       {"column": "region", "operation": "replace",
                        "find": "north", "replace_with": "N",
                        "output_column": "code"}, table=table)
        assert out["code"].iloc[0] == "N" and out["region"].iloc[0] == "north"

    def test_string_manipulation_replace_needs_find(self, registry, table):
        with pytest.raises(ValueError, match="Find"):
            run_node(registry, "flograph.transform.string_manipulation",
                     {"column": "region", "operation": "replace"}, table=table)

    def test_split_column_delimiter(self, registry):
        df = pd.DataFrame({"name": ["Ada Lovelace", "Alan Turing"], "id": [1, 2]})
        out = run_node(registry, "flograph.transform.split_column",
                       {"column": "name", "delimiter": " "}, table=df)
        assert list(out.columns) == ["name.1", "name.2", "id"]
        assert out["name.1"].tolist() == ["Ada", "Alan"]
        assert out["name.2"].tolist() == ["Lovelace", "Turing"]
        assert df["name"].iloc[0] == "Ada Lovelace"  # input untouched

    def test_split_column_leftmost_keeps_original(self, registry):
        df = pd.DataFrame({"path": ["a/b/c", "x/y"]})
        out = run_node(registry, "flograph.transform.split_column",
                       {"column": "path", "delimiter": "/",
                        "split_at": "Left-most", "keep_original": True}, table=df)
        assert list(out.columns) == ["path", "path.1", "path.2"]
        assert out["path.2"].tolist() == ["b/c", "y"]

    def test_split_column_into_rows(self, registry):
        df = pd.DataFrame({"tags": ["red;green;blue", "solo"], "n": [1, 2]})
        out = run_node(registry, "flograph.transform.split_column",
                       {"column": "tags", "delimiter": ";",
                        "split_into": "Rows"}, table=df)
        assert list(out.columns) == ["tags", "n"]
        assert out["tags"].tolist() == ["red", "green", "blue", "solo"]
        assert out["n"].tolist() == [1, 1, 1, 2]

    def test_split_column_by_positions(self, registry):
        df = pd.DataFrame({"code": ["ABCDEFG"]})
        out = run_node(registry, "flograph.transform.split_column",
                       {"column": "code", "split_by": "Positions",
                        "positions": "1, 4"}, table=df)
        assert out.iloc[0].tolist() == ["A", "BCD", "EFG"]

    @pytest.mark.parametrize("split_at, expected", [
        ("Each occurrence", [["AB", "CD", "E"], ["FG", None, None]]),
        ("Left-most", [["AB", "CDE"], ["FG", ""]]),
        ("Right-most", [["ABC", "DE"], ["", "FG"]]),
    ])
    def test_split_column_by_number_of_characters(self, registry, split_at,
                                                  expected):
        df = pd.DataFrame({"code": ["ABCDE", "FG", None]})
        out = run_node(registry, "flograph.transform.split_column",
                       {"column": "code", "split_by": "Number of characters",
                        "char_count": 2, "split_at": split_at}, table=df)
        cells = out.astype(object).where(out.notna(), None).values.tolist()
        assert cells[:2] == expected
        assert out.iloc[2].isna().all()

    def test_split_column_fixed_width_pads_and_truncates(self, registry):
        df = pd.DataFrame({"p": ["a/b/c/d", "x", "m/n"]})
        out = run_node(registry, "flograph.transform.split_column",
                       {"column": "p", "delimiter": "/", "max_columns": 3}, table=df)
        assert list(out.columns) == ["p.1", "p.2", "p.3"]
        assert out["p.1"].tolist() == ["a", "x", "m"]
        assert out["p.3"].iloc[0] == "c"  # "d" dropped
        assert out["p.3"].iloc[1:].isna().all()  # short rows padded

    def test_split_column_missing_column(self, registry, table):
        with pytest.raises(ValueError, match="No column called"):
            run_node(registry, "flograph.transform.split_column",
                     {"column": "nope"}, table=table)

    def test_split_column_empty_delimiter(self, registry, table):
        with pytest.raises(ValueError, match="Delimiter"):
            run_node(registry, "flograph.transform.split_column",
                     {"column": "region", "delimiter": ""}, table=table)

    def test_statistics(self, registry, table):
        out = run_node(registry, "flograph.transform.statistics", {}, table=table)
        assert "statistic" in out.columns
        mean_row = out[out["statistic"] == "mean"]
        assert mean_row["units"].iloc[0] == 25.0

    # ---- Power Query parity batch ----

    def test_fill_down(self, registry):
        df = pd.DataFrame({"region": ["N", None, None, "S", None],
                           "v": [1, 2, 3, 4, 5]})
        out = run_node(registry, "flograph.transform.fill",
                       {"direction": "Down", "columns": "region"}, table=df)
        assert out["region"].tolist() == ["N", "N", "N", "S", "S"]
        assert df["region"].isna().sum() == 3  # input untouched

    def test_fill_up_and_blank_strings(self, registry):
        df = pd.DataFrame({"x": ["a", "  ", "b", ""]})
        out = run_node(registry, "flograph.transform.fill",
                       {"direction": "Up"}, table=df)
        vals = out["x"].tolist()
        assert vals[:3] == ["a", "b", "b"]
        assert pd.isna(vals[3])  # nothing below to fill from

    def test_fill_missing_column(self, registry, table):
        with pytest.raises(ValueError, match="No column called"):
            run_node(registry, "flograph.transform.fill",
                     {"columns": "nope"}, table=table)

    def test_promote_headers(self, registry):
        df = pd.DataFrame({"a": ["name", "Ada", "Bob"], "b": ["age", "30", "40"]})
        out = run_node(registry, "flograph.transform.promote_headers",
                       {"mode": "Promote first row"}, table=df)
        assert list(out.columns) == ["name", "age"]
        assert out["name"].tolist() == ["Ada", "Bob"]

    def test_promote_headers_skip_rows(self, registry):
        df = pd.DataFrame({"a": ["title", "name", "Ada"],
                           "b": ["junk", "age", "30"]})
        out = run_node(registry, "flograph.transform.promote_headers",
                       {"mode": "Promote first row", "skip_rows": 1}, table=df)
        assert list(out.columns) == ["name", "age"]
        assert out.iloc[0].tolist() == ["Ada", "30"]

    def test_demote_headers_round_trips(self, registry):
        df = pd.DataFrame({"name": ["Ada"], "age": [30]})
        out = run_node(registry, "flograph.transform.promote_headers",
                       {"mode": "Demote to first row"}, table=df)
        assert list(out.columns) == ["Column1", "Column2"]
        assert out.iloc[0].tolist() == ["name", "age"]

    def test_promote_headers_empty(self, registry):
        with pytest.raises(ValueError, match="nothing left to promote"):
            run_node(registry, "flograph.transform.promote_headers",
                     {"skip_rows": 5}, table=pd.DataFrame({"a": [1, 2]}))

    def test_index_column(self, registry, table):
        out = run_node(registry, "flograph.transform.index_column",
                       {"name": "row", "start": 1, "step": 1}, table=table)
        assert list(out.columns)[0] == "row"
        assert out["row"].tolist() == [1, 2, 3, 4]

    def test_index_column_last_and_step(self, registry, table):
        out = run_node(registry, "flograph.transform.index_column",
                       {"name": "id", "start": 0, "step": 10,
                        "position": "Last"}, table=table)
        assert list(out.columns)[-1] == "id"
        assert out["id"].tolist() == [0, 10, 20, 30]

    def test_index_column_name_clash(self, registry, table):
        with pytest.raises(ValueError, match="already exists"):
            run_node(registry, "flograph.transform.index_column",
                     {"name": "units"}, table=table)

    def test_date_part_extract(self, registry):
        df = pd.DataFrame({"d": pd.to_datetime(["2026-01-15", "2026-11-02"])})
        out = run_node(registry, "flograph.transform.date_part",
                       {"column": "d", "part": "quarter",
                        "label_format": "%Y-Q%q"}, table=df)
        assert out["d.quarter"].tolist() == [1, 4]
        assert out["d.quarter.label"].tolist() == ["2026-Q1", "2026-Q4"]

    def test_date_part_start_of_month(self, registry):
        df = pd.DataFrame({"d": pd.to_datetime(["2026-08-31", "2026-02-14"])})
        out = run_node(registry, "flograph.transform.date_part",
                       {"column": "d", "part": "start of month",
                        "output_column": "month"}, table=df)
        assert list(out["month"].dt.day) == [1, 1]
        assert list(out["month"].dt.month) == [8, 2]

    def test_date_part_unparseable(self, registry):
        df = pd.DataFrame({"d": ["not", "a", "date"]})
        with pytest.raises(ValueError, match="parse as dates"):
            run_node(registry, "flograph.transform.date_part",
                     {"column": "d", "part": "year"}, table=df)

    def test_date_part_multi_columns_multi_parts(self, registry):
        df = pd.DataFrame({
            "d": pd.to_datetime(["2024-04-15", "2025-01-05"]),
            "e": pd.to_datetime(["2023-12-31", "2024-06-01"]),
        })
        out = run_node(registry, "flograph.transform.date_part",
                       {"column": "d, e", "part": "year",
                        "extra_parts": "month\nday name"}, table=df)
        assert out["d.year"].tolist() == [2024, 2025]
        assert out["e.month"].tolist() == [12, 6]
        assert out["d.day_name"].tolist() == ["Monday", "Sunday"]
        assert str(out["d.year"].dtype) == "Int64"

    def test_date_part_extra_parts_bad_name(self, registry):
        df = pd.DataFrame({"d": pd.to_datetime(["2024-04-15"])})
        with pytest.raises(ValueError, match="unknown part 'furlong'"):
            run_node(registry, "flograph.transform.date_part",
                     {"column": "d", "part": "year",
                      "extra_parts": "furlong"}, table=df)

    def test_date_part_output_column_needs_single(self, registry):
        df = pd.DataFrame({"d": pd.to_datetime(["2024-04-15"])})
        with pytest.raises(ValueError, match="clear it for automatic names"):
            run_node(registry, "flograph.transform.date_part",
                     {"column": "d", "part": "year",
                      "extra_parts": "month",
                      "output_column": "y"}, table=df)

    def test_date_part_new_parts(self, registry):
        df = pd.DataFrame({"d": pd.to_datetime(["2024-04-15", "2025-01-05"])})
        out = run_node(registry, "flograph.transform.date_part",
                       {"column": "d", "part": "end of week",
                        "extra_parts": "is weekend\ndays in month\n"
                                       "fiscal year\nfiscal quarter",
                        "fiscal_start": 4}, table=df)
        assert out["d.end_of_week"].tolist() == [
            pd.Timestamp("2024-04-21"), pd.Timestamp("2025-01-05")]
        assert out["d.is_weekend"].tolist() == [False, True]
        assert out["d.days_in_month"].tolist() == [30, 31]
        assert out["d.fiscal_year"].tolist() == [2025, 2025]
        assert out["d.fiscal_quarter"].tolist() == [1, 4]

    def test_date_part_unix_and_ages(self, registry):
        df = pd.DataFrame({"d": pd.to_datetime(["2024-04-15"])})
        out = run_node(registry, "flograph.transform.date_part",
                       {"column": "d", "part": "unix seconds",
                        "extra_parts": "age in days\nage in months\n"
                                       "age in years"}, table=df)
        assert out["d.unix_seconds"].iloc[0] == 1713139200
        today = pd.Timestamp.now().normalize()
        assert out["d.age_in_days"].iloc[0] == (today - pd.Timestamp("2024-04-15")).days
        assert out["d.age_in_years"].iloc[0] == (
            today.year - 2024 - ((today.month, today.day) < (4, 15)))

    def test_date_part_dayfirst(self, registry):
        df = pd.DataFrame({"d": ["03/04/2024"]})
        out = run_node(registry, "flograph.transform.date_part",
                       {"column": "d", "part": "month",
                        "dayfirst": True}, table=df)
        assert out["d.month"].tolist() == [4]

    def test_conditional_column(self, registry):
        df = pd.DataFrame({"score": [95, 82, 71, 40]})
        out = run_node(registry, "flograph.transform.conditional_column",
                       {"output_column": "grade",
                        "rules": "score >= 90 => A\nscore >= 80 => B\n"
                                 "score >= 70 => C\n=> F"}, table=df)
        assert out["grade"].tolist() == ["A", "B", "C", "F"]

    def test_conditional_column_contains_and_ref(self, registry):
        df = pd.DataFrame({"email": ["a@corp.com", "b@gmail.com"],
                           "name": ["A", "B"]})
        out = run_node(registry, "flograph.transform.conditional_column",
                       {"output_column": "who",
                        "rules": "email contains @corp => @name\n=> external"},
                       table=df)
        assert out["who"].tolist() == ["A", "external"]

    def test_conditional_column_no_operator(self, registry, table):
        with pytest.raises(ValueError, match="no operator"):
            run_node(registry, "flograph.transform.conditional_column",
                     {"rules": "region north => x"}, table=table)

    def test_merge_columns(self, registry):
        df = pd.DataFrame({"first": ["Ada", "Alan"], "last": ["Lovelace", None]})
        out = run_node(registry, "flograph.transform.merge_columns",
                       {"columns": "first, last", "separator": " ",
                        "output_column": "full"}, table=df)
        assert list(out.columns) == ["full"]
        assert out["full"].tolist() == ["Ada Lovelace", "Alan "]

    def test_merge_columns_skip_blanks_keep_source(self, registry):
        df = pd.DataFrame({"a": ["x", ""], "b": ["y", "z"]})
        out = run_node(registry, "flograph.transform.merge_columns",
                       {"columns": "a, b", "separator": "-", "skip_blanks": True,
                        "keep_source": True, "output_column": "k"}, table=df)
        assert out["k"].tolist() == ["x-y", "z"]
        assert "a" in out.columns and "b" in out.columns

    def test_merge_columns_needs_two(self, registry, table):
        with pytest.raises(ValueError, match="at least two"):
            run_node(registry, "flograph.transform.merge_columns",
                     {"columns": "region"}, table=table)

    def test_text_extract_after_delimiter(self, registry):
        df = pd.DataFrame({"email": ["ada@x.com", "no-at-sign"]})
        out = run_node(registry, "flograph.transform.text_extract",
                       {"column": "email", "mode": "Text after delimiter",
                        "delimiter": "@"}, table=df)
        assert out["email.extract"].tolist()[0] == "x.com"
        assert pd.isna(out["email.extract"].tolist()[1])

    def test_text_extract_between_and_last(self, registry):
        df = pd.DataFrame({"s": ["file.tar.gz"]})
        out = run_node(registry, "flograph.transform.text_extract",
                       {"column": "s", "mode": "Text after delimiter",
                        "delimiter": ".", "from_end": True}, table=df)
        assert out["s.extract"].iloc[0] == "gz"

    def test_text_extract_first_chars(self, registry):
        df = pd.DataFrame({"s": ["abcdef", "gh"]})
        out = run_node(registry, "flograph.transform.text_extract",
                       {"column": "s", "mode": "First characters", "count": 3},
                       table=df)
        assert out["s.extract"].tolist() == ["abc", "gh"]

    def test_text_extract_empty_delimiter(self, registry):
        df = pd.DataFrame({"s": ["abc"]})
        with pytest.raises(ValueError, match="Delimiter"):
            run_node(registry, "flograph.transform.text_extract",
                     {"column": "s", "mode": "Text before delimiter",
                      "delimiter": ""}, table=df)

    def test_transpose_with_header_column(self, registry):
        df = pd.DataFrame({"metric": ["rev", "cost"], "q1": [10, 5],
                           "q2": [20, 8]})
        out = run_node(registry, "flograph.transform.transpose",
                       {"header_column": "metric"}, table=df)
        assert list(out.columns) == ["name", "rev", "cost"]
        assert out["name"].tolist() == ["q1", "q2"]
        assert out["rev"].tolist() == [10, 20]

    def test_transpose_positional(self, registry):
        df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
        out = run_node(registry, "flograph.transform.transpose",
                       {"keep_headers": False}, table=df)
        assert list(out.columns) == ["Column1", "Column2"]
        assert out.iloc[0].tolist() == [1, 2]

    def test_transpose_non_unique_headers(self, registry):
        df = pd.DataFrame({"k": ["x", "x"], "v": [1, 2]})
        with pytest.raises(ValueError, match="not unique"):
            run_node(registry, "flograph.transform.transpose",
                     {"header_column": "k"}, table=df)

    def test_sanitise_columns_checklist(self, registry):
        import pandas as pd
        df = pd.DataFrame({"note": ["  Hello   WORLD \t", "see http://x.io now", "", None],
                           "n": [1, 2, 3, 4]})
        out = run_node(registry, "flograph.transform.sanitise_columns",
                       {"case": "lower", "urls": True}, table=df)
        assert out["note"].tolist()[:2] == ["hello world", "see now"]
        assert out["note"].isna().tolist() == [False, False, True, True]
        assert out["n"].tolist() == [1, 2, 3, 4]
        assert df["note"][0] == "  Hello   WORLD \t"  # input untouched

    def test_sanitise_columns_fill_and_emails(self, registry):
        import pandas as pd
        df = pd.DataFrame({"a": ["mail bob@x.com ok", " "]})
        out = run_node(registry, "flograph.transform.sanitise_columns",
                       {"columns": "a", "emails": True, "replace_na": "n/a"},
                       table=df)
        assert out["a"].tolist() == ["mail ok", "n/a"]

    @pytest.mark.parametrize("storage", ["python", "pyarrow"])
    def test_sanitise_columns_with_and_without_pyarrow(self, registry, storage):
        """Which of the two searches the text depends on what is installed,
        and they do not write an unprintable character the same way."""
        if storage == "pyarrow":
            pytest.importorskip("pyarrow")
        df = pd.DataFrame({"a": ["x\x00\u200b\ufeff y", "\x7fz"]})
        with pd.option_context("mode.string_storage", storage):
            out = run_node(registry, "flograph.transform.sanitise_columns",
                           {}, table=df)
        assert out["a"].tolist() == ["x y", "z"]

    def test_sanitise_columns_errors(self, registry):
        import pandas as pd
        df = pd.DataFrame({"a": ["x"], "n": [1]})
        with pytest.raises(ValueError, match="No column called 'zzz'"):
            run_node(registry, "flograph.transform.sanitise_columns",
                     {"columns": "zzz"}, table=df)
        with pytest.raises(ValueError, match="not text"):
            run_node(registry, "flograph.transform.sanitise_columns",
                     {"columns": "n"}, table=df)

    def test_date_arithmetic_difference(self, registry):
        import pandas as pd
        df = pd.DataFrame({"a": ["2026-01-30", "2026-03-06", None],
                           "b": ["2026-03-02", "2026-03-13", "2026-03-13"]})
        t = "flograph.transform.date_arithmetic"
        d = run_node(registry, t, {"start_column": "a", "end_column": "b"}, table=df)
        assert d.iloc[:, -1].tolist()[:2] == [31, 7] and pd.isna(d.iloc[2, -1])
        bd = run_node(registry, t, {"start_column": "a", "end_column": "b",
                                    "unit": "business days"}, table=df)
        assert bd.iloc[:, -1].tolist()[:2] == [21, 5]
        m = run_node(registry, t, {"start_column": "a", "end_column": "b",
                                   "unit": "months"}, table=df)
        assert m.iloc[:, -1].tolist()[:2] == [1, 0]
        fixed = run_node(registry, t, {"start_column": "a", "end_date": "2026-02-01",
                                       "output_column": "age"}, table=df)
        assert fixed["age"].iloc[0] == 2 and fixed["age"].iloc[1] == -33

    def test_date_arithmetic_shift_and_errors(self, registry):
        import pandas as pd
        df = pd.DataFrame({"a": ["2026-01-31", "2026-03-06"]})
        t = "flograph.transform.date_arithmetic"
        out = run_node(registry, t, {"mode": "shift", "start_column": "a",
                                     "unit": "months", "amount": 1,
                                     "output_column": "n"}, table=df)
        assert out["n"].dt.strftime("%Y-%m-%d").tolist() == ["2026-02-28", "2026-04-06"]
        bd = run_node(registry, t, {"mode": "shift", "start_column": "a",
                                    "unit": "business days", "amount": 2,
                                    "output_column": "n"}, table=df)
        assert bd["n"].dt.strftime("%Y-%m-%d").tolist() == ["2026-02-04", "2026-03-10"]
        with pytest.raises(ValueError, match="No column called 'zzz'"):
            run_node(registry, t, {"start_column": "zzz"}, table=df)
        with pytest.raises(ValueError, match="not a date"):
            run_node(registry, t, {"start_column": "a", "end_date": "nope"}, table=df)

    def test_complete_date_range(self, registry):
        import pandas as pd
        df = pd.DataFrame({"d": ["2026-01-01", "2026-01-04", "2026-01-02"],
                           "g": ["x", "x", "y"], "n": [5, 7, 9]})
        t = "flograph.transform.complete_date_range"
        out = run_node(registry, t, {"date_column": "d", "group_by": "g"}, table=df)
        assert out.groupby("g").size().to_dict() == {"x": 4, "y": 1}
        assert out["n"].isna().sum() == 2
        z = run_node(registry, t, {"date_column": "d", "group_by": "g",
                                   "span": "whole table", "fill": "zero"}, table=df)
        assert z.groupby("g").size().to_dict() == {"x": 4, "y": 4}
        assert z["n"].tolist().count(0) == 5
        f = run_node(registry, t, {"date_column": "d", "group_by": "g",
                                   "fill": "forward fill"}, table=df)
        assert f[f.g == "x"]["n"].tolist() == [5, 5, 5, 7]

    def test_complete_date_range_errors(self, registry):
        import pandas as pd
        df = pd.DataFrame({"d": ["2026-01-01", "2026-01-01"], "n": [1, 2]})
        t = "flograph.transform.complete_date_range"
        with pytest.raises(ValueError, match="repeated dates"):
            run_node(registry, t, {"date_column": "d"}, table=df)
        with pytest.raises(ValueError, match="No column called 'q'"):
            run_node(registry, t, {"date_column": "q"}, table=df)

    def test_replace_values_whole_cell(self, registry):
        df = pd.DataFrame({"country": ["USA", "U.S.A.", "United States"]})
        out = run_node(registry, "flograph.transform.replace_values",
                       {"match": "Whole cell",
                        "pairs": "U.S.A. = USA\nUnited States = USA"}, table=df)
        assert out["country"].tolist() == ["USA", "USA", "USA"]

    def test_replace_values_numeric_keeps_dtype(self, registry):
        df = pd.DataFrame({"n": [1, 2, 3]})
        out = run_node(registry, "flograph.transform.replace_values",
                       {"match": "Whole cell", "columns": "n", "pairs": "2 = 99"},
                       table=df)
        assert out["n"].tolist() == [1, 99, 3]
        assert str(out["n"].dtype).startswith("int")

    def test_replace_values_substring_to_na(self, registry):
        df = pd.DataFrame({"x": ["N/A", "ok", "N/A tail"]})
        out = run_node(registry, "flograph.transform.replace_values",
                       {"match": "Substring", "pairs": "N/A = <NA>"}, table=df)
        assert out["x"].tolist()[1] == "ok"
        assert pd.isna(out["x"].tolist()[0])

    def test_replace_values_no_pairs(self, registry, table):
        with pytest.raises(ValueError, match="no replacements"):
            run_node(registry, "flograph.transform.replace_values",
                     {"pairs": "   "}, table=table)

    def test_explode_list_column(self, registry):
        df = pd.DataFrame({"id": [1, 2], "tags": [["a", "b", "c"], ["d"]]})
        out = run_node(registry, "flograph.transform.explode_column",
                       {"column": "tags"}, table=df)
        assert out["tags"].tolist() == ["a", "b", "c", "d"]
        assert out["id"].tolist() == [1, 1, 1, 2]

    def test_explode_splits_strings(self, registry):
        df = pd.DataFrame({"id": [1, 2], "tags": ["a;b", "c"]})
        out = run_node(registry, "flograph.transform.explode_column",
                       {"column": "tags", "split_on": ";"}, table=df)
        assert out["tags"].tolist() == ["a", "b", "c"]

    def test_explode_missing_column(self, registry, table):
        with pytest.raises(ValueError, match="No column called"):
            run_node(registry, "flograph.transform.explode_column",
                     {"column": "nope"}, table=table)

    def test_numeric_binning_fixed_width_labels(self, registry, table):
        out = run_node(registry, "flograph.transform.numeric_binning",
                       {"column": "units", "method": "fixed width", "bins": 2,
                        "labels": "low, high"}, table=table)
        assert out["units.bin"].tolist() == ["low", "low", "high", "high"]
        assert str(out["units.bin"].dtype) == "category"

    def test_numeric_binning_quantile(self, registry, table):
        out = run_node(registry, "flograph.transform.numeric_binning",
                       {"column": "units", "method": "quantile", "bins": 4,
                        "labels": "q1, q2, q3, q4"}, table=table)
        assert out["units.bin"].tolist() == ["q1", "q2", "q3", "q4"]

    def test_numeric_binning_custom_edges(self, registry, table):
        out = run_node(registry, "flograph.transform.numeric_binning",
                       {"column": "revenue", "method": "custom edges",
                        "edges": "0, 200, 400", "labels": "small, big"},
                       table=table)
        assert out["revenue.bin"].tolist() == ["small", "small", "big", "big"]

    def test_numeric_binning_missing_label_and_drop_source(self, registry):
        df = pd.DataFrame({"v": [1.0, None, 5.0]})
        out = run_node(registry, "flograph.transform.numeric_binning",
                       {"column": "v", "bins": 2, "missing_label": "unknown",
                        "output_column": "tier", "drop_source": True},
                       table=df)
        assert list(out.columns) == ["tier"]
        assert out["tier"].iloc[1] == "unknown"
        assert out["tier"].iloc[0] != "unknown"
        assert out["tier"].iloc[2] != "unknown"

    def test_numeric_binning_missing_column(self, registry, table):
        with pytest.raises(ValueError, match="No column called 'nope'"):
            run_node(registry, "flograph.transform.numeric_binning",
                     {"column": "nope"}, table=table)

    def test_numeric_binning_non_numeric_column(self, registry, table):
        with pytest.raises(ValueError, match="numbers"):
            run_node(registry, "flograph.transform.numeric_binning",
                     {"column": "region"}, table=table)

    def test_numeric_binning_label_count_mismatch(self, registry, table):
        with pytest.raises(ValueError, match="one label per bin"):
            run_node(registry, "flograph.transform.numeric_binning",
                     {"column": "units", "method": "fixed width", "bins": 3,
                      "labels": "low, high"}, table=table)

    def test_numeric_binning_edges_out_of_range(self, registry, table):
        with pytest.raises(ValueError, match="outside the edges"):
            run_node(registry, "flograph.transform.numeric_binning",
                     {"column": "units", "method": "custom edges",
                      "edges": "0, 25"}, table=table)

    def test_crosstab_counts_and_as_seen_order(self, registry):
        df = pd.DataFrame({"device": ["desktop", "mobile", "desktop"],
                           "browser": ["chrome", "safari", "edge"]})
        out = run_node(registry, "flograph.transform.crosstab",
                       {"rows": "device", "cols": "browser"}, table=df)
        assert list(out.index) == ["desktop", "mobile"]
        assert list(out.columns) == ["device", "chrome", "safari", "edge"]
        assert out.loc["desktop", "edge"] == 1
        assert out.loc["mobile", "safari"] == 1
        assert out.loc["mobile", "chrome"] == 0

    def test_crosstab_sorted_order(self, registry):
        df = pd.DataFrame({"device": ["desktop", "mobile", "desktop"],
                           "browser": ["chrome", "safari", "edge"]})
        out = run_node(registry, "flograph.transform.crosstab",
                       {"rows": "device", "cols": "browser",
                        "order": "sorted"}, table=df)
        assert list(out.index) == ["desktop", "mobile"]

    def test_crosstab_values_agg(self, registry):
        df = pd.DataFrame({
            "device": ["mobile", "mobile", "desktop", "desktop"],
            "browser": ["chrome", "safari", "chrome", "edge"],
            "revenue": [1.0, 2.0, 3.0, 4.0]})
        out = run_node(registry, "flograph.transform.crosstab",
                       {"rows": "device", "cols": "browser",
                        "values": "revenue", "agg": "sum"}, table=df)
        assert out.loc["mobile", "chrome"] == 1.0
        assert out.loc["mobile", "safari"] == 2.0
        assert out.loc["desktop", "chrome"] == 3.0
        assert out.loc["desktop", "edge"] == 4.0

    def test_crosstab_normalise_rows(self, registry):
        df = pd.DataFrame({"a": ["x", "x", "x", "y"],
                           "b": ["p", "p", "q", "q"]})
        out = run_node(registry, "flograph.transform.crosstab",
                       {"rows": "a", "cols": "b", "normalize": "rows"},
                       table=df)
        assert out.loc["x", "p"] == pytest.approx(2 / 3)
        assert out.loc["x", "q"] == pytest.approx(1 / 3)
        assert out.loc["y", "q"] == pytest.approx(1)

    def test_crosstab_margins_keep_totals_after_reorder(self, registry):
        df = pd.DataFrame({"a": ["x", "x", "y"], "b": ["p", "q", "q"]})
        out = run_node(registry, "flograph.transform.crosstab",
                       {"rows": "a", "cols": "b", "margins": True},
                       table=df)
        assert list(out.index)[-1] == "Total"
        assert "Total" in out.columns
        assert out.loc["Total", "p"] == 1
        assert out.loc["Total", "Total"] == 3

    def test_crosstab_requires_columns(self, registry, table):
        with pytest.raises(ValueError, match="no row column"):
            run_node(registry, "flograph.transform.crosstab", {}, table=table)
        with pytest.raises(ValueError, match="no column column"):
            run_node(registry, "flograph.transform.crosstab",
                     {"rows": "region"}, table=table)

    def test_crosstab_missing_column(self, registry, table):
        with pytest.raises(ValueError, match="No column called 'nope'"):
            run_node(registry, "flograph.transform.crosstab",
                     {"rows": "nope", "cols": "region"}, table=table)

    def test_period_comparison_previous_month(self, registry):
        df = pd.DataFrame({
            "date": ["2026-01-01", "2026-02-01", "2026-03-01"],
            "revenue": [100.0, 120.0, 90.0]})
        out = run_node(registry, "flograph.transform.period_comparison",
                       {"date_column": "date", "measure": "revenue",
                        "period": "month", "basis": "previous period"},
                       table=df)
        assert pd.isna(out["revenue_previous"].iloc[0])
        assert out["revenue_previous"].iloc[1] == 100.0
        assert out["revenue_previous"].iloc[2] == 120.0
        assert out["revenue_delta"].iloc[1] == 20.0
        assert out["revenue_delta"].iloc[2] == -30.0
        assert out["revenue_pct"].iloc[1] == pytest.approx(0.2)
        assert out["revenue_pct"].iloc[2] == pytest.approx(-0.25)

    def test_period_comparison_same_period_last_year(self, registry):
        df = pd.DataFrame({
            "date": ["2024-07-01", "2025-07-01", "2026-07-01"],
            "revenue": [50.0, 60.0, 78.0]})
        out = run_node(registry, "flograph.transform.period_comparison",
                       {"date_column": "date", "measure": "revenue",
                        "period": "month",
                        "basis": "same period last year"}, table=df)
        assert pd.isna(out["revenue_previous"].iloc[0])
        assert out["revenue_previous"].iloc[1] == 50.0
        assert out["revenue_previous"].iloc[2] == 60.0
        assert out["revenue_pct"].iloc[2] == pytest.approx(0.3)

    def test_period_comparison_grouped_compares_own_history(self, registry):
        df = pd.DataFrame({
            "region": ["north", "north", "north", "south", "south", "south"],
            "date": ["2026-01-01", "2026-02-01", "2026-03-01",
                     "2026-01-01", "2026-02-01", "2026-03-01"],
            "revenue": [10.0, 20.0, 15.0, 100.0, 120.0, 90.0]})
        out = run_node(registry, "flograph.transform.period_comparison",
                       {"date_column": "date", "measure": "revenue",
                        "group_by": "region", "period": "month"}, table=df)
        assert out["revenue_previous"].tolist()[1] == 10.0
        assert out["revenue_previous"].tolist()[4] == 100.0
        assert out["revenue_delta"].tolist()[4] == 20.0

    def test_period_comparison_aggregates_multiple_rows(self, registry):
        df = pd.DataFrame({
            "date": ["2026-01-01", "2026-01-15", "2026-02-01", "2026-02-10"],
            "revenue": [10.0, 20.0, 5.0, 7.0]})
        out = run_node(registry, "flograph.transform.period_comparison",
                       {"date_column": "date", "measure": "revenue",
                        "period": "month", "agg": "sum"}, table=df)
        assert len(out) == 4  # every original row comes back
        assert pd.isna(out["revenue_previous"].iloc[0])
        assert out["revenue_previous"].tolist()[2:] == [30.0, 30.0]
        assert out["revenue_delta"].tolist()[2] == -18.0

    def test_period_comparison_zero_prior_gives_no_pct(self, registry):
        df = pd.DataFrame({"date": ["2026-01-01", "2026-02-01"],
                           "revenue": [0.0, 10.0]})
        out = run_node(registry, "flograph.transform.period_comparison",
                       {"date_column": "date", "measure": "revenue",
                        "period": "month"}, table=df)
        assert out["revenue_delta"].iloc[1] == 10.0
        assert pd.isna(out["revenue_pct"].iloc[1])

    def test_period_comparison_bad_dates(self, registry):
        df = pd.DataFrame({"date": ["not a date", "2026-01-01"],
                           "revenue": [1, 2]})
        with pytest.raises(ValueError, match="parse as dates"):
            run_node(registry, "flograph.transform.period_comparison",
                     {"date_column": "date", "measure": "revenue",
                      "period": "month"}, table=df)

    def test_period_comparison_missing_measure(self, registry, table):
        with pytest.raises(ValueError, match="No column called 'nope'"):
            run_node(registry, "flograph.transform.period_comparison",
                     {"date_column": "region", "measure": "nope",
                      "period": "month"}, table=table)

    def test_period_comparison_non_numeric_measure(self, registry):
        df = pd.DataFrame({"date": ["2026-01-01", "2026-02-01"],
                           "m": ["a", "b"]})
        with pytest.raises(ValueError, match="numeric"):
            run_node(registry, "flograph.transform.period_comparison",
                     {"date_column": "date", "measure": "m",
                      "period": "month"}, table=df)


class TestIONodes:
    def test_write_then_read_round_trip(self, registry, table, tmp_path):
        path = tmp_path / "out.csv"
        passed = run_node(registry, "flograph.io.write_csv",
                          {"path": str(path)}, table=table)
        assert passed is table  # pass-through
        back = run_node(registry, "flograph.io.read_csv", {"path": str(path)})
        assert list(back.columns) == list(table.columns)
        assert len(back) == len(table)

    def test_write_requires_path(self, registry, table):
        with pytest.raises(ValueError, match="no output file"):
            run_node(registry, "flograph.io.write_csv", {}, table=table)

    def test_write_then_read_excel_round_trip(self, registry, table, tmp_path):
        pytest.importorskip("openpyxl")
        path = tmp_path / "out.xlsx"
        passed = run_node(registry, "flograph.io.write_excel",
                          {"path": str(path)}, table=table)
        assert passed is table  # pass-through
        back = run_node(registry, "flograph.io.read_excel", {"path": str(path)})
        assert list(back.columns) == list(table.columns)
        assert len(back) == len(table)

    def test_write_excel_requires_path(self, registry, table):
        pytest.importorskip("openpyxl")
        with pytest.raises(ValueError, match="no output file"):
            run_node(registry, "flograph.io.write_excel", {}, table=table)

    def test_read_excel_requires_path(self, registry):
        pytest.importorskip("openpyxl")
        with pytest.raises(ValueError, match="no file selected"):
            run_node(registry, "flograph.io.read_excel", {})

    def test_write_then_read_parquet_round_trip(self, registry, table, tmp_path):
        pytest.importorskip("pyarrow")
        path = tmp_path / "out.parquet"
        passed = run_node(registry, "flograph.io.write_parquet",
                          {"path": str(path)}, table=table)
        assert passed is table
        back = run_node(registry, "flograph.io.read_parquet", {"path": str(path)})
        assert back.equals(table)
        subset = run_node(registry, "flograph.io.read_parquet",
                          {"path": str(path), "columns": "region"})
        assert list(subset.columns) == ["region"]

    def test_write_then_read_json_round_trip(self, registry, table, tmp_path):
        path = tmp_path / "out.json"
        run_node(registry, "flograph.io.write_json", {"path": str(path)},
                 table=table)
        back = run_node(registry, "flograph.io.read_json", {"path": str(path)})
        assert list(back.columns) == list(table.columns)
        assert len(back) == len(table)

    def test_write_then_read_jsonl_round_trip(self, registry, table, tmp_path):
        path = tmp_path / "out.jsonl"
        run_node(registry, "flograph.io.write_json",
                 {"path": str(path), "layout": "lines"}, table=table)
        assert len(path.read_text().strip().splitlines()) == len(table)
        back = run_node(registry, "flograph.io.read_json",
                        {"path": str(path), "layout": "lines"})
        assert len(back) == len(table)

    def test_write_then_read_sqlite_round_trip(self, registry, table, tmp_path):
        path = tmp_path / "out.db"
        passed = run_node(registry, "flograph.io.write_sqlite",
                          {"path": str(path), "table_name": "sales"},
                          table=table)
        assert passed is table
        back = run_node(registry, "flograph.io.read_sqlite",
                        {"path": str(path), "query": "SELECT * FROM sales"})
        assert list(back.columns) == list(table.columns)
        assert len(back) == len(table)
        top = run_node(registry, "flograph.io.read_sqlite",
                       {"path": str(path),
                        "query": "SELECT region, units FROM sales "
                                 "WHERE units > 15"})
        assert len(top) == 3

    def test_read_sqlite_requires_query(self, registry, tmp_path):
        with pytest.raises(ValueError, match="no SQL query"):
            run_node(registry, "flograph.io.read_sqlite",
                     {"path": str(tmp_path / "x.db")})

    def test_read_csv_tab_separator_and_row_window(self, registry, tmp_path):
        path = tmp_path / "in.tsv"
        path.write_text("junk line\na\tb\n1\t2\n3\t4\n5\t6\n")
        out = run_node(registry, "flograph.io.read_csv",
                       {"path": str(path), "sep": "\\t", "skiprows": 1,
                        "nrows": 2})
        assert list(out.columns) == ["a", "b"]
        assert out["a"].tolist() == [1, 3]

    def test_read_csv_sniffs_separator(self, registry, tmp_path):
        path = tmp_path / "in.txt"
        path.write_text("a;b\n1;2\n")
        out = run_node(registry, "flograph.io.read_csv",
                       {"path": str(path), "sep": "auto"})
        assert list(out.columns) == ["a", "b"]

    def test_read_csv_columns_dtypes_and_na(self, registry, tmp_path):
        path = tmp_path / "in.csv"
        path.write_text("# a comment\nid,name,score\n1,ann,-\n2,bob,7\n")
        out = run_node(registry, "flograph.io.read_csv",
                       {"path": str(path), "columns": "id, score",
                        "comment": "#", "na_values": "-",
                        "dtypes": "id = string"})
        assert list(out.columns) == ["id", "score"]
        assert out["id"].tolist() == ["1", "2"]
        assert out["score"].isna().tolist() == [True, False]

    def test_read_csv_index_decimal_thousands_parse_dates(self, registry,
                                                          tmp_path):
        path = tmp_path / "in.csv"
        path.write_text("day;amount;price\n2024-01-02;1.234;9,5\n")
        out = run_node(registry, "flograph.io.read_csv",
                       {"path": str(path), "sep": ";", "index_col": "day",
                        "decimal": ",", "thousands": ".",
                        "parse_dates": "day"})
        assert out.index.name == "day"
        assert str(out.index[0])[:10] == "2024-01-02"
        assert out["amount"].tolist() == [1234]
        assert out["price"].tolist() == [9.5]

    def test_read_csv_skips_bad_lines(self, registry, tmp_path):
        path = tmp_path / "in.csv"
        path.write_text("a,b\n1,2\n3,4,5\n6,7\n")
        out = run_node(registry, "flograph.io.read_csv",
                       {"path": str(path), "on_bad_lines": "skip"})
        assert out["a"].tolist() == [1, 6]

    def test_read_csv_rejects_bad_dtype_line(self, registry, tmp_path):
        path = tmp_path / "in.csv"
        path.write_text("a\n1\n")
        with pytest.raises(ValueError, match="column = dtype"):
            run_node(registry, "flograph.io.read_csv",
                     {"path": str(path), "dtypes": "just-a-word"})

    def test_read_excel_sheet_by_name_and_options(self, registry, table,
                                                  tmp_path):
        pytest.importorskip("openpyxl")
        path = tmp_path / "out.xlsx"
        table.to_excel(path, sheet_name="sales", index=False)
        out = run_node(registry, "flograph.io.read_excel",
                       {"path": str(path), "sheet_name": "sales",
                        "columns": "region, units", "nrows": 2,
                        "dtypes": "units = float"})
        assert list(out.columns) == ["region", "units"]
        assert len(out) == 2
        assert out["units"].dtype == float

    def test_read_excel_all_sheets_stacked(self, registry, table, tmp_path):
        pytest.importorskip("openpyxl")
        path = tmp_path / "out.xlsx"
        with pd.ExcelWriter(path) as writer:
            table.to_excel(writer, sheet_name="first", index=False)
            table.to_excel(writer, sheet_name="second", index=False)
        out = run_node(registry, "flograph.io.read_excel",
                       {"path": str(path), "sheet_name": "*"})
        assert list(out.columns)[0] == "sheet"
        assert len(out) == 2 * len(table)
        assert set(out["sheet"]) == {"first", "second"}

    def test_read_excel_letter_range_columns(self, registry, table, tmp_path):
        pytest.importorskip("openpyxl")
        path = tmp_path / "out.xlsx"
        table.to_excel(path, index=False)
        out = run_node(registry, "flograph.io.read_excel",
                       {"path": str(path), "columns": "A:B"})
        assert list(out.columns) == ["region", "units"]

    def test_read_json_flatten_nested(self, registry, tmp_path):
        path = tmp_path / "in.json"
        path.write_text('[{"id": 1, "who": {"name": "ann", "age": 3}},'
                        ' {"id": 2, "who": {"name": "bob", "age": 4}}]')
        out = run_node(registry, "flograph.io.read_json",
                       {"path": str(path), "flatten": True})
        assert list(out.columns) == ["id", "who.name", "who.age"]
        assert out["who.name"].tolist() == ["ann", "bob"]

    def test_read_json_lines_nrows_and_flatten(self, registry, tmp_path):
        path = tmp_path / "in.jsonl"
        path.write_text('{"id": 1, "who": {"name": "ann"}}\n'
                        '{"id": 2, "who": {"name": "bob"}}\n'
                        '{"id": 3, "who": {"name": "cat"}}\n')
        out = run_node(registry, "flograph.io.read_json",
                       {"path": str(path), "layout": "lines",
                        "flatten": True, "nrows": 2})
        assert out["id"].tolist() == [1, 2]
        assert "who.name" in out.columns

    def test_read_json_flatten_needs_record_layout(self, registry, tmp_path):
        path = tmp_path / "in.json"
        path.write_text("{}")
        with pytest.raises(ValueError, match="records or lines"):
            run_node(registry, "flograph.io.read_json",
                     {"path": str(path), "layout": "columns",
                      "flatten": True})

    def test_read_parquet_row_filters(self, registry, table, tmp_path):
        pytest.importorskip("pyarrow")
        path = tmp_path / "out.parquet"
        table.to_parquet(path)
        out = run_node(registry, "flograph.io.read_parquet",
                       {"path": str(path),
                        "filters": "region == north\nunits >= 20"})
        assert out["units"].tolist() == [30]
        both = run_node(registry, "flograph.io.read_parquet",
                        {"path": str(path),
                         "filters": "region in north, south\nunits < 25"})
        assert len(both) == 2

    def test_read_parquet_rejects_bad_filter(self, registry, table, tmp_path):
        pytest.importorskip("pyarrow")
        path = tmp_path / "out.parquet"
        table.to_parquet(path)
        with pytest.raises(ValueError, match="column op value"):
            run_node(registry, "flograph.io.read_parquet",
                     {"path": str(path), "filters": "region"})

    def test_read_parquet_nullable_backend(self, registry, table, tmp_path):
        pytest.importorskip("pyarrow")
        path = tmp_path / "out.parquet"
        table.to_parquet(path)
        out = run_node(registry, "flograph.io.read_parquet",
                       {"path": str(path), "dtype_backend": "numpy_nullable"})
        assert out["units"].dtype == "Int64"

    def test_read_sqlite_table_mode(self, registry, table, tmp_path):
        path = tmp_path / "out.db"
        run_node(registry, "flograph.io.write_sqlite",
                 {"path": str(path), "table_name": "sales"}, table=table)
        out = run_node(registry, "flograph.io.read_sqlite",
                       {"path": str(path), "source": "table",
                        "table": "sales", "index_col": "region",
                        "dtypes": "units = float"})
        assert out.index.name == "region"
        assert out["units"].dtype == float
        assert len(out) == len(table)

    def test_read_sqlite_table_mode_lists_tables(self, registry, table,
                                                 tmp_path):
        path = tmp_path / "out.db"
        run_node(registry, "flograph.io.write_sqlite",
                 {"path": str(path), "table_name": "sales"}, table=table)
        with pytest.raises(ValueError, match="tables in this database: sales"):
            run_node(registry, "flograph.io.read_sqlite",
                     {"path": str(path), "source": "table"})

    def test_write_csv_append_skips_header(self, registry, table, tmp_path):
        path = tmp_path / "out.csv"
        run_node(registry, "flograph.io.write_csv", {"path": str(path)},
                 table=table)
        run_node(registry, "flograph.io.write_csv",
                 {"path": str(path), "mode": "append"}, table=table)
        back = run_node(registry, "flograph.io.read_csv", {"path": str(path)})
        assert len(back) == 2 * len(table)
        assert path.read_text().count("region,units") == 1

    def test_write_csv_formatting_options(self, registry, tmp_path):
        path = tmp_path / "out.tsv"
        frame = pd.DataFrame({"a": [1.234, None], "b": ["x", "y"]})
        run_node(registry, "flograph.io.write_csv",
                 {"path": str(path), "sep": "\\t", "na_rep": "NULL",
                  "float_format": "%.1f"}, table=frame)
        assert path.read_text() == "a\tb\n1.2\tx\nNULL\ty\n"

    def test_write_csv_column_subset_and_quoting(self, registry, table,
                                                 tmp_path):
        path = tmp_path / "out.csv"
        run_node(registry, "flograph.io.write_csv",
                 {"path": str(path), "columns": "region, units",
                  "quoting": "all"}, table=table)
        assert path.read_text().splitlines()[0] == '"region","units"'
        with pytest.raises(ValueError, match="No column called"):
            run_node(registry, "flograph.io.write_csv",
                     {"path": str(path), "columns": "nope"}, table=table)

    def test_write_excel_add_sheet_to_existing(self, registry, table,
                                               tmp_path):
        pytest.importorskip("openpyxl")
        path = tmp_path / "out.xlsx"
        run_node(registry, "flograph.io.write_excel",
                 {"path": str(path), "sheet_name": "first"}, table=table)
        run_node(registry, "flograph.io.write_excel",
                 {"path": str(path), "sheet_name": "second",
                  "mode": "add sheet"}, table=table)
        both = run_node(registry, "flograph.io.read_excel",
                        {"path": str(path), "sheet_name": "*"})
        assert set(both["sheet"]) == {"first", "second"}
        # replacing an existing sheet keeps the others intact
        run_node(registry, "flograph.io.write_excel",
                 {"path": str(path), "sheet_name": "second",
                  "mode": "add sheet", "if_sheet_exists": "replace"},
                 table=table.head(1))
        both = run_node(registry, "flograph.io.read_excel",
                        {"path": str(path), "sheet_name": "*"})
        assert len(both) == len(table) + 1

    def test_write_excel_offset_and_freeze(self, registry, table, tmp_path):
        openpyxl = pytest.importorskip("openpyxl")
        path = tmp_path / "out.xlsx"
        run_node(registry, "flograph.io.write_excel",
                 {"path": str(path), "startrow": 2, "freeze_header": True},
                 table=table)
        back = run_node(registry, "flograph.io.read_excel",
                        {"path": str(path), "skiprows": 2})
        assert list(back.columns) == list(table.columns)
        assert len(back) == len(table)
        sheet = openpyxl.load_workbook(path).active
        assert sheet.freeze_panes == "A4"  # row after the offset header

    def test_write_json_iso_dates_and_unicode(self, registry, tmp_path):
        path = tmp_path / "out.json"
        frame = pd.DataFrame({"day": pd.to_datetime(["2024-01-02"]),
                              "name": ["café"]})
        run_node(registry, "flograph.io.write_json",
                 {"path": str(path), "date_format": "iso",
                  "force_ascii": False, "indent": 0}, table=frame)
        raw = path.read_text(encoding="utf-8")
        assert "2024-01-02" in raw
        assert "café" in raw

    def test_write_parquet_compression_and_partitions(self, registry, table,
                                                      tmp_path):
        pytest.importorskip("pyarrow")
        path = tmp_path / "out.parquet"
        run_node(registry, "flograph.io.write_parquet",
                 {"path": str(path), "compression": "gzip"}, table=table)
        assert run_node(registry, "flograph.io.read_parquet",
                        {"path": str(path)}).equals(table)

        folder = tmp_path / "partitioned"
        run_node(registry, "flograph.io.write_parquet",
                 {"path": str(folder), "partition_cols": "region"},
                 table=table)
        assert (folder / "region=north").is_dir()
        back = run_node(registry, "flograph.io.read_parquet",
                        {"path": str(folder)})
        assert len(back) == len(table)
        with pytest.raises(ValueError, match="partition columns not in table"):
            run_node(registry, "flograph.io.write_parquet",
                     {"path": str(folder), "partition_cols": "nope"},
                     table=table)

    def test_write_sqlite_sql_types_and_index_label(self, registry, table,
                                                    tmp_path):
        import sqlite3
        path = tmp_path / "out.db"
        run_node(registry, "flograph.io.write_sqlite",
                 {"path": str(path), "table_name": "sales",
                  "dtypes": "units = TEXT", "index": True,
                  "index_label": "row_id", "chunksize": 2}, table=table)
        with sqlite3.connect(path) as conn:
            types = {row[1]: row[2] for row in
                     conn.execute("PRAGMA table_info(sales)")}
        assert types["units"] == "TEXT"
        assert "row_id" in types
        back = run_node(registry, "flograph.io.read_sqlite",
                        {"path": str(path), "source": "table",
                         "table": "sales"})
        assert len(back) == len(table)

    @pytest.mark.parametrize("writer", ["write_text", "write_sqlite"])
    def test_write_under_home(self, registry, table, tmp_path, monkeypatch,
                              writer):
        home = tmp_path / "home"
        home.mkdir()
        for name in ("HOME", "USERPROFILE"):
            monkeypatch.setenv(name, str(home))
        monkeypatch.chdir(tmp_path)

        if writer == "write_text":
            run_node(registry, "flograph.io.write_text",
                     {"path": "~/out/notes.txt", "create_dirs": True}, text="hi")
            assert (home / "out" / "notes.txt").read_text() == "hi"
        else:
            run_node(registry, "flograph.io.write_sqlite",
                     {"path": "~/sales.db", "table_name": "sales"}, table=table)
            back = run_node(registry, "flograph.io.read_sqlite",
                            {"path": str(home / "sales.db"), "source": "table",
                             "table": "sales"})
            assert len(back) == len(table)
        assert not (tmp_path / "~").exists()

    def test_write_text_writes_and_passes_through(self, registry, tmp_path):
        path = tmp_path / "page.html"
        out = run_node(registry, "flograph.io.write_text",
                       {"path": str(path)}, text="<html>hi</html>")
        assert path.read_text(encoding="utf-8") == "<html>hi</html>"
        assert out == "<html>hi</html>"

    def test_write_text_append_and_trailing_newline(self, registry, tmp_path):
        path = tmp_path / "log.txt"
        params = {"path": str(path), "newline_at_end": True}
        run_node(registry, "flograph.io.write_text", params, text="one")
        run_node(registry, "flograph.io.write_text",
                 {**params, "mode": "append"}, text="two")
        assert path.read_text(encoding="utf-8") == "one\ntwo\n"

    def test_write_text_can_make_the_folder(self, registry, tmp_path):
        path = tmp_path / "reports" / "2026" / "page.html"
        run_node(registry, "flograph.io.write_text",
                 {"path": str(path), "create_dirs": True}, text="x")
        assert path.read_text(encoding="utf-8") == "x"

    def test_write_text_without_a_path_says_so(self, registry):
        with pytest.raises(ValueError, match="no output file set"):
            run_node(registry, "flograph.io.write_text", {}, text="x")

    def test_write_text_refuses_a_table_and_points_at_write_csv(
            self, registry, table, tmp_path):
        with pytest.raises(ValueError, match="takes text.*Write CSV"):
            run_node(registry, "flograph.io.write_text",
                     {"path": str(tmp_path / "x.txt")}, text=table)

    def test_write_text_takes_html_off_an_object_port(self, registry,
                                                      tmp_path):
        # Show Web View emits HTML on an "object" port, which will not flow
        # into a "string" input — hence this node's input being "any".
        spec = registry.get("flograph.io.write_text")
        assert spec.inputs[0].type == PortType.ANY
        assert can_connect(PortType.OBJECT, spec.inputs[0].type)
        path = tmp_path / "view.html"
        run_node(registry, "flograph.io.write_text", {"path": str(path)},
                 text="<html><body>view</body></html>")
        assert "view" in path.read_text(encoding="utf-8")


class TestScaleIsPresentation:
    """"Scale %" zooms a card's contents. No node's run() reads it, so a
    change to it cannot alter what the node produced — and dirtying on it
    would re-run the node, and everything downstream, to arrive at exactly
    the figure/table/picture already cached.

    Swept across the registry rather than listed node by node, so a node
    that grows a Scale % later has to make the same decision deliberately.
    """

    def scaled_nodes(self, registry):
        return [spec for spec in registry.all()
                if spec.param("scale") is not None]

    def test_there_are_some_to_check(self, registry):
        # a rename of the param would otherwise turn this file green by
        # checking nothing at all
        assert len(self.scaled_nodes(registry)) >= 8

    def test_every_scale_param_is_cosmetic(self, registry):
        for spec in self.scaled_nodes(registry):
            assert spec.param("scale").cosmetic, spec.type_id

    def test_no_node_run_reads_it(self, registry):
        # the justification for the flag, asserted rather than assumed: the
        # param is declared in PARAMS and never consulted in the body
        for spec in self.scaled_nodes(registry):
            body = spec.source.split("def run(", 1)[-1]
            assert '"scale"' not in body, spec.type_id
            assert "'scale'" not in body, spec.type_id


class TestCardSizeIsPresentation:
    """"Width" / "Height" set a widget card's size on the canvas — the
    Slicer, the Notes, the Show * cards, the Input controls. No node's
    run() reads either, so dragging a card's edge cannot change what the
    node produced; dirtying on it would re-filter/re-plot the node and
    everything downstream to land on exactly the cached output.

    Swept across the registry like "Scale %", so a card node added later
    has to make the same decision deliberately.
    """

    def sized_nodes(self, registry):
        return [spec for spec in registry.all()
                if spec.param("width") is not None]

    def test_there_are_some_to_check(self, registry):
        assert len(self.sized_nodes(registry)) >= 20

    def test_every_card_size_param_is_cosmetic(self, registry):
        for spec in self.sized_nodes(registry):
            assert spec.param("width").cosmetic, spec.type_id
            assert spec.param("height").cosmetic, spec.type_id

    def test_no_node_run_reads_them(self, registry):
        # "width"/"height" show up in plotly styling dicts (line={"width": 0}),
        # so check for the param being *consulted*, not merely the word
        pat = re.compile(r"""params(?:\.get\(|\[)\s*['"](?:width|height)['"]""")
        for spec in self.sized_nodes(registry):
            body = spec.source.split("def run(", 1)[-1]
            assert not pat.search(body), spec.type_id


class TestVizNodes:
    def test_plot_line_defaults(self, registry, table):
        out = run_node(registry, "flograph.viz.show_plot", {}, table=table)
        from matplotlib.figure import Figure
        assert isinstance(out["figure"], Figure)
        ax = out["figure"].axes[0]
        assert len(ax.lines) == 2  # units + revenue

    def test_plot_explicit_columns(self, registry, table):
        out = run_node(registry, "flograph.viz.show_plot",
                       {"x": "units", "y": "revenue", "kind": "scatter",
                        "title": "T"}, table=table)
        assert out["figure"].axes[0].get_title() == "T"

    def test_plot_bad_column(self, registry, table):
        with pytest.raises(ValueError, match="No column called 'nope'"):
            run_node(registry, "flograph.viz.show_plot", {"y": "nope"}, table=table)

    def test_plot_no_numeric(self, registry):
        with pytest.raises(ValueError, match="no numeric"):
            run_node(registry, "flograph.viz.show_plot", {},
                     table=pd.DataFrame({"s": ["a", "b"]}))

    def test_show_table_passthrough(self, registry, table):
        out = run_node(registry, "flograph.viz.show_table", {}, table=table)
        assert out["table"] is table

    def test_show_plot_line_defaults(self, registry, table):
        out = run_node(registry, "flograph.viz.show_plot", {}, table=table)
        from matplotlib.figure import Figure
        assert isinstance(out["figure"], Figure)
        ax = out["figure"].axes[0]
        assert len(ax.lines) == 2  # units + revenue

    def test_show_plot_bad_column(self, registry, table):
        with pytest.raises(ValueError, match="No column called 'nope'"):
            run_node(registry, "flograph.viz.show_plot", {"y": "nope"}, table=table)


class TestCardNode:
    def test_sum(self, registry, table):
        out = run_node(registry, "flograph.viz.card",
                       {"column": "units"}, table=table)
        assert out["value"] == 100
        assert isinstance(out["value"], int)  # numpy scalar unwrapped

    def test_average(self, registry, table):
        out = run_node(registry, "flograph.viz.card",
                       {"column": "revenue", "aggregation": "Average"},
                       table=table)
        assert out["value"] == pytest.approx(217.5)

    def test_count_is_non_null(self, registry):
        df = pd.DataFrame({"v": [1.0, None, 3.0]})
        out = run_node(registry, "flograph.viz.card",
                       {"column": "v", "aggregation": "Count"}, table=df)
        assert out["value"] == 2

    def test_distinct_count(self, registry, table):
        out = run_node(registry, "flograph.viz.card",
                       {"column": "region", "aggregation": "Distinct count"},
                       table=table)
        assert out["value"] == 2

    def test_first_and_last(self, registry, table):
        first = run_node(registry, "flograph.viz.card",
                         {"column": "region", "aggregation": "First"},
                         table=table)
        last = run_node(registry, "flograph.viz.card",
                        {"column": "region", "aggregation": "Last"},
                        table=table)
        assert (first["value"], last["value"]) == ("north", "south")

    def test_requires_column(self, registry, table):
        with pytest.raises(ValueError, match="no column selected"):
            run_node(registry, "flograph.viz.card", {}, table=table)

    def test_bad_column(self, registry, table):
        with pytest.raises(ValueError, match="No column called 'nope'"):
            run_node(registry, "flograph.viz.card", {"column": "nope"},
                     table=table)

    def test_first_on_empty_table(self, registry):
        out = run_node(registry, "flograph.viz.card",
                       {"column": "v", "aggregation": "First"},
                       table=pd.DataFrame({"v": []}))
        assert out["value"] is None

    def test_average_of_strings_is_actionable(self, registry, table):
        with pytest.raises(ValueError, match="can't be averaged. Choose count"):
            run_node(registry, "flograph.viz.card",
                     {"column": "region", "aggregation": "Average"},
                     table=table)


class TestSlicerNode:
    def test_no_selection_passes_everything(self, registry, table):
        out = run_node(registry, "flograph.viz.slicer",
                       {"column": "region"}, table=table)
        assert out["table"] is table

    def test_json_selection_filters(self, registry, table):
        out = run_node(registry, "flograph.viz.slicer",
                       {"column": "region", "selected": '["north"]'},
                       table=table)
        assert list(out["table"]["units"]) == [10, 30]
        assert list(table["units"]) == [10, 20, 30, 40]  # input untouched

    def test_comma_list_selection_filters(self, registry, table):
        out = run_node(registry, "flograph.viz.slicer",
                       {"column": "region", "selected": "north, south"},
                       table=table)
        assert len(out["table"]) == 4

    def test_matches_values_as_strings(self, registry, table):
        out = run_node(registry, "flograph.viz.slicer",
                       {"column": "units", "selected": '["10", "40"]'},
                       table=table)
        assert list(out["table"]["units"]) == [10, 40]

    def test_requires_column(self, registry, table):
        with pytest.raises(ValueError, match="no column selected"):
            run_node(registry, "flograph.viz.slicer", {}, table=table)

    def test_bad_column(self, registry, table):
        with pytest.raises(ValueError, match="No column called 'nope'"):
            run_node(registry, "flograph.viz.slicer", {"column": "nope"},
                     table=table)

    def test_a_path_filters_on_every_level(self, registry, table):
        out = run_node(registry, "flograph.viz.slicer",
                       {"column": "region, units",
                        "selected": '[["north", "10"]]'}, table=table)
        assert list(out["table"]["units"]) == [10]

    def test_a_short_path_is_a_prefix(self, registry, table):
        """Ticking a parent keeps everything under it without its children
        having to be listed — the whole point of the tree."""
        out = run_node(registry, "flograph.viz.slicer",
                       {"column": "region, units", "selected": '[["north"]]'},
                       table=table)
        assert list(out["table"]["units"]) == [10, 30]

    def test_several_paths_are_ored_together(self, registry, table):
        out = run_node(registry, "flograph.viz.slicer",
                       {"column": "region, units",
                        "selected": '[["north", "10"], ["south", "40"]]'},
                       table=table)
        assert list(out["table"]["units"]) == [10, 40]

    def test_selected_output_is_the_deepest_value(self, registry, table):
        out = run_node(registry, "flograph.viz.slicer",
                       {"column": "region, units",
                        "selected": '[["north", "10"]]'}, table=table)
        assert out["selected"] == ["10"]

    def test_a_missing_second_column_is_named(self, registry, table):
        with pytest.raises(ValueError, match="No column called 'nope'"):
            run_node(registry, "flograph.viz.slicer",
                     {"column": "region, nope"}, table=table)

    def test_single_mode_honours_only_the_first_path(self, registry, table):
        out = run_node(registry, "flograph.viz.slicer",
                       {"column": "region, units", "mode": "single",
                        "selected": '[["north", "10"], ["south", "40"]]'},
                       table=table)
        assert list(out["table"]["units"]) == [10]


class TestTableSpecNode:
    def test_spec_shape(self, registry, table):
        out = run_node(registry, "flograph.viz.table_spec", {}, table=table)
        spec = out["spec"]
        assert list(spec.columns) == ["column", "type", "non-null",
                                      "unique", "min", "max"]
        assert list(spec["column"]) == ["region", "units", "revenue"]

    def test_spec_values(self, registry, table):
        out = run_node(registry, "flograph.viz.table_spec", {}, table=table)
        units = out["spec"].set_index("column").loc["units"]
        assert units["non-null"] == "4 / 4"
        assert (units["min"], units["max"]) == ("10", "40")

    def test_spec_survives_awkward_cells(self, registry):
        df = pd.DataFrame({"o": [{"a": 1}, {"b": 2}]})  # unhashable cells
        out = run_node(registry, "flograph.viz.table_spec", {}, table=df)
        assert out["spec"].loc[0, "unique"] == ""


class TestUtilNodes:
    def test_reroute_passthrough(self, registry):
        sentinel = object()
        assert run_node(registry, "flograph.util.reroute", {}, value=sentinel) is sentinel

    def test_action_button_runs_as_noop(self, registry):
        assert run_node(registry, "flograph.util.action_button", {}) == {}

    def test_page_links_runs_as_noop(self, registry):
        # a card of buttons drawn from the page list; nothing to compute
        assert run_node(registry, "flograph.util.page_links", {}) == {}


class TestScriptingNodes:
    def test_node_template_registers_with_docs(self, registry):
        spec = registry.get("flograph.scripting.node_template")
        assert spec.category == "Scripting"
        assert "Edit Code" in spec.doc  # the doc is the how-to

    def test_node_template_computes_a_column(self, registry, table):
        out = run_node(registry, "flograph.scripting.node_template",
                       {"source": "units", "factor": 3.0}, table=table)
        assert list(out["table"]["result"]) == [30.0, 60.0, 90.0, 120.0]
        assert "result" not in table.columns  # input left untouched

    def test_node_template_defaults_to_first_numeric(self, registry, table):
        out = run_node(registry, "flograph.scripting.node_template",
                       {"operation": "add", "factor": 1.0,
                        "new_column": "bumped"}, table=table)
        assert list(out["table"]["bumped"]) == [11.0, 21.0, 31.0, 41.0]

    def test_node_template_bad_column(self, registry, table):
        with pytest.raises(ValueError, match="not in table"):
            run_node(registry, "flograph.scripting.node_template",
                     {"source": "nope"}, table=table)

    def test_node_template_declares_every_param_type(self, registry):
        # The template is the reference somebody forks to learn the param
        # vocabulary, so a type it never shows is a type nobody finds. This
        # is the test that fails the day a new one is added to PARAM_TYPES.
        from flograph.core.params import PARAM_TYPES

        spec = registry.get("flograph.scripting.node_template")
        assert PARAM_TYPES - {p.type for p in spec.params} == set()

    def test_node_template_shows_each_extra_key(self, registry):
        # Same argument for the keys that decorate a row. Each is only worth
        # pinning once — one row carrying it is the whole claim.
        spec = registry.get("flograph.scripting.node_template")
        assert any(p.placeholder for p in spec.params)
        assert any(p.unset_label for p in spec.params)
        assert any(p.minimum is not None and p.maximum is not None
                   for p in spec.params)
        assert any(p.type == "columns" and not p.multi for p in spec.params)
        assert any(p.ref_kind for p in spec.params)
        assert any(p.visible_when for p in spec.params)
        assert {"inline", "mapping"} <= {p.insert_columns for p in spec.params}
        assert any(p.hidden for p in spec.params)
        assert any(p.cosmetic for p in spec.params)
        assert any(p.folded for p in spec.params)
        assert len({p.section for p in spec.params if p.section}) >= 2

    def test_node_template_reference_rows_stay_out_of_the_way(self, registry):
        # They are a reference, not the example: the four rows the worked
        # example uses are the ones a freshly dropped node shows, and every
        # other row is tucked under a folded section (or hidden outright).
        spec = registry.get("flograph.scripting.node_template")
        top_level = [p.name for p in spec.params if not p.section
                     and not p.hidden]
        assert top_level == ["source", "operation", "factor", "new_column"]


READ_FILE = "flograph.io.read_file"


def run_with_log(registry, type_id, params=None, **inputs):
    """run_node, but keeping the context so the log can be asserted on.

    Which engine actually did the reading is invisible in the frame that
    comes back — a test that only checks the rows would pass just as well if
    the node silently fell back to something else.
    """
    spec = registry.get(type_id)
    defaults = spec.default_params()
    defaults.update(params or {})
    run = compile_run(spec.source, f"test-{type_id}")
    ctx = FakeContext(params=defaults)
    return run(ctx, **inputs), "\n".join(ctx.logs)


@pytest.fixture
def csv_file(table, tmp_path):
    path = tmp_path / "data.csv"
    table.to_csv(path, index=False)
    return path


class TestReadFileNode:
    """The one reader with a Format dropdown — flograph.io.read_file."""

    # ------------------------------------------------------------ detection
    def test_detects_csv_from_extension(self, registry, table, csv_file):
        out, log = run_with_log(registry, READ_FILE, {"path": str(csv_file)})
        assert list(out.columns) == list(table.columns)
        assert len(out) == len(table)
        assert "detected csv" in log
        assert "csv via pandas" in log

    def test_detects_parquet_from_extension(self, registry, table, tmp_path):
        pytest.importorskip("pyarrow")
        path = tmp_path / "data.parquet"
        table.to_parquet(path, index=False)
        out = run_node(registry, READ_FILE, {"path": str(path)})
        assert out.equals(table)

    def test_detects_through_a_compression_suffix(self, registry, table, tmp_path):
        path = tmp_path / "data.csv.gz"
        table.to_csv(path, index=False, compression="gzip")
        out = run_node(registry, READ_FILE, {"path": str(path)})
        assert len(out) == len(table)

    def test_jsonl_extension_overrides_the_records_default(self, registry,
                                                           table, tmp_path):
        path = tmp_path / "data.jsonl"
        table.to_json(path, orient="records", lines=True)
        out = run_node(registry, READ_FILE, {"path": str(path)})
        assert len(out) == len(table)

    def test_unknown_extension_names_the_fix(self, registry, tmp_path):
        path = tmp_path / "mystery.dat"
        path.write_text("nothing useful")
        with pytest.raises(ValueError, match="set Format explicitly"):
            run_node(registry, READ_FILE, {"path": str(path)})

    def test_explicit_format_beats_the_extension(self, registry, table, tmp_path):
        path = tmp_path / "actually_csv.dat"
        table.to_csv(path, index=False)
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "format": "csv"})
        assert len(out) == len(table)

    def test_requires_a_path(self, registry):
        with pytest.raises(ValueError, match="no file selected"):
            run_node(registry, READ_FILE, {})

    # ----------------------------------------------------------- csv options
    def test_csv_separator_and_row_window(self, registry, tmp_path):
        path = tmp_path / "t.csv"
        path.write_text("a\tb\n1\t2\n3\t4\n5\t6\n")
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "separator": "\\t", "nrows": 2})
        assert list(out.columns) == ["a", "b"]
        assert len(out) == 2

    def test_csv_dtypes_apply_while_parsing(self, registry, tmp_path):
        """Leading zeros survive only if the dtype reaches the parser."""
        path = tmp_path / "codes.csv"
        path.write_text("code,n\n01234,1\n00077,2\n")
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "dtypes": "code = string"})
        assert list(out["code"]) == ["01234", "00077"]

    def test_csv_columns_and_na_values(self, registry, tmp_path):
        path = tmp_path / "t.csv"
        path.write_text("a,b,c\n1,-,3\n4,5,6\n")
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "columns": "a, b", "na_values": "-"})
        assert list(out.columns) == ["a", "b"]
        assert out["b"].isna().iloc[0]

    # --------------------------------------------------------------- excel
    def test_excel_round_trip(self, registry, table, tmp_path):
        pytest.importorskip("openpyxl")
        path = tmp_path / "book.xlsx"
        table.to_excel(path, index=False)
        out = run_node(registry, READ_FILE, {"path": str(path)})
        assert list(out.columns) == list(table.columns)
        assert len(out) == len(table)

    def test_excel_engine_auto_prefers_calamine(self, registry, table, tmp_path):
        pytest.importorskip("python_calamine")
        path = tmp_path / "book.xlsx"
        table.to_excel(path, index=False)
        out, log = run_with_log(registry, READ_FILE, {"path": str(path)})
        assert len(out) == len(table)
        assert "calamine" in log

    def test_excel_engine_can_be_pinned_to_openpyxl(self, registry, table,
                                                    tmp_path):
        pytest.importorskip("openpyxl")
        path = tmp_path / "book.xlsx"
        table.to_excel(path, index=False)
        out, log = run_with_log(registry, READ_FILE,
                                {"path": str(path),
                                 "excel_engine": "openpyxl"})
        assert len(out) == len(table)
        assert "openpyxl" in log
        assert "calamine" not in log

    def test_excel_all_sheets_stack_with_a_sheet_column(self, registry, table,
                                                        tmp_path):
        pytest.importorskip("openpyxl")
        path = tmp_path / "book.xlsx"
        with pd.ExcelWriter(path) as writer:
            table.to_excel(writer, sheet_name="one", index=False)
            table.to_excel(writer, sheet_name="two", index=False)
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "sheet_name": "*"})
        assert list(out["sheet"].unique()) == ["one", "two"]
        assert len(out) == 2 * len(table)

    # -------------------------------------------------------------- sqlite
    def test_sqlite_table_mode(self, registry, table, tmp_path):
        import sqlite3

        path = tmp_path / "db.sqlite"
        with sqlite3.connect(path) as conn:
            table.to_sql("sales", conn, index=False)
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "source": "table", "table": "sales"})
        assert len(out) == len(table)

    def test_sqlite_blank_table_lists_what_is_there(self, registry, table,
                                                    tmp_path):
        import sqlite3

        path = tmp_path / "db.sqlite"
        with sqlite3.connect(path) as conn:
            table.to_sql("sales", conn, index=False)
        with pytest.raises(ValueError, match="sales"):
            run_node(registry, READ_FILE,
                     {"path": str(path), "source": "table"})

    def test_polars_refuses_sqlite_by_name(self, registry, tmp_path):
        pytest.importorskip("polars")
        path = tmp_path / "db.sqlite"
        path.write_bytes(b"")
        with pytest.raises(ValueError, match="Engine to pandas"):
            run_node(registry, READ_FILE,
                     {"path": str(path), "engine": "polars"})

    # -------------------------------------------------------------- polars
    def test_polars_reads_csv_to_the_same_frame(self, registry, table, csv_file):
        pytest.importorskip("polars")
        pandas_out = run_node(registry, READ_FILE, {"path": str(csv_file)})
        polars_out, log = run_with_log(registry, READ_FILE,
                                       {"path": str(csv_file),
                                        "engine": "polars"})
        assert "csv via polars" in log   # not a silent fall back to pandas
        pd.testing.assert_frame_equal(pandas_out, polars_out)

    def test_polars_reads_parquet(self, registry, table, tmp_path):
        pytest.importorskip("polars")
        path = tmp_path / "data.parquet"
        table.to_parquet(path, index=False)
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "engine": "polars"})
        assert out.equals(table)

    def test_polars_reads_excel(self, registry, table, tmp_path):
        pytest.importorskip("polars")
        pytest.importorskip("fastexcel")
        path = tmp_path / "book.xlsx"
        table.to_excel(path, index=False)
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "engine": "polars"})
        assert list(out.columns) == list(table.columns)
        assert len(out) == len(table)

    def test_polars_keeps_leading_zeros_via_schema_overrides(self, registry,
                                                             tmp_path):
        pytest.importorskip("polars")
        path = tmp_path / "codes.csv"
        path.write_text("code,n\n01234,1\n00077,2\n")
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "engine": "polars",
                        "dtypes": "code = string"})
        assert list(out["code"]) == ["01234", "00077"]

    def test_polars_refuses_an_option_it_cannot_honour(self, registry, csv_file):
        pytest.importorskip("polars")
        with pytest.raises(ValueError, match="Thousands mark"):
            run_node(registry, READ_FILE,
                     {"path": str(csv_file), "engine": "polars",
                      "thousands": ","})

    def test_polars_refuses_an_unmappable_dtype_by_name(self, registry, csv_file):
        pytest.importorskip("polars")
        with pytest.raises(ValueError, match="datetime64"):
            run_node(registry, READ_FILE,
                     {"path": str(csv_file), "engine": "polars",
                      "dtypes": "region = datetime64[ns]"})

    @pytest.mark.parametrize("engine", ["pandas", "polars"])
    # Only a spec containing ":" is read as Excel letters — "A,C" stays a
    # list of column *names*, since that is what it usually is.
    @pytest.mark.parametrize("spec,expected", [
        ("A:B", ["region", "units"]),
        ("A:A", ["region"]),          # fastexcel calls this empty; we don't
        ("A:C", ["region", "units", "revenue"]),
    ])
    def test_excel_letter_ranges_agree_across_engines(self, registry, table,
                                                      tmp_path, engine, spec,
                                                      expected):
        pytest.importorskip("polars")
        pytest.importorskip("fastexcel")
        path = tmp_path / "book.xlsx"
        table.to_excel(path, index=False)
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "engine": engine, "columns": spec})
        assert list(out.columns) == expected

    def test_polars_row_limit_and_parse_dates(self, registry, tmp_path):
        pytest.importorskip("polars")
        path = tmp_path / "t.csv"
        path.write_text("when,n\n2024-01-01,1\n2024-01-02,2\n2024-01-03,3\n")
        out = run_node(registry, READ_FILE,
                       {"path": str(path), "engine": "polars",
                        "parse_dates": "when", "nrows": 2})
        assert len(out) == 2
        assert pd.api.types.is_datetime64_any_dtype(out["when"])


class TestFilterPage:
    FILTER_PAGE = "flograph.viz.filter_page"

    @pytest.fixture
    def sales(self):
        return pd.DataFrame({
            "region": ["north", "south", "north", "east"],
            "units": [10, 20, 30, 40],
            "when": pd.to_datetime(["2024-01-05", "2024-02-10",
                                    "2024-03-15", "2024-01-20"]),
            "rep": ["amy", "bob", "amy", "cid"],
        })

    def test_passthrough_when_blank(self, registry, sales):
        out = run_node(registry, self.FILTER_PAGE, {}, table=sales)
        assert list(out["filtered"]["region"]) == list(sales["region"])
        assert len(out["rejected"]) == 0
        assert out["filters"] == ""
        assert 'data-filter-col="region"' in out["view"]
        assert "flograph.set" in out["view"]

    def test_categorical_multi(self, registry, sales):
        filters = json.dumps({"region": {"kind": "include",
                                         "values": ["north", "east"]}})
        out = run_node(registry, self.FILTER_PAGE, {"filters": filters},
                       table=sales)
        assert sorted(out["filtered"]["region"]) == ["east", "north", "north"]
        assert list(out["rejected"]["region"]) == ["south"]
        assert (json.loads(out["filters"]) ==
                {"region": {"kind": "include",
                            "values": ["north", "east"]}})

    def test_categorical_empty_matches_nothing(self, registry, sales):
        filters = json.dumps({"region": {"kind": "include", "values": []}})
        out = run_node(registry, self.FILTER_PAGE, {"filters": filters},
                       table=sales)
        assert len(out["filtered"]) == 0
        assert len(out["rejected"]) == len(sales)

    def test_single_select_keeps_first(self, registry, sales):
        filters = json.dumps({"region": {"kind": "include",
                                         "values": ["south", "north"]}})
        out = run_node(registry, self.FILTER_PAGE,
                       {"filters": filters, "single": "region"}, table=sales)
        assert list(out["filtered"]["region"]) == ["south"]

    def test_numeric_range(self, registry, sales):
        filters = json.dumps({"units": {"kind": "range",
                                        "min": 15, "max": 35}})
        out = run_node(registry, self.FILTER_PAGE, {"filters": filters},
                       table=sales)
        assert list(out["filtered"]["units"]) == [20, 30]
        assert list(out["rejected"]["units"]) == [10, 40]

    def test_numeric_reversed_range_is_reordered(self, registry, sales):
        filters = json.dumps({"units": {"kind": "range",
                                        "min": 35, "max": 15}})
        out = run_node(registry, self.FILTER_PAGE, {"filters": filters},
                       table=sales)
        assert list(out["filtered"]["units"]) == [20, 30]

    def test_date_range(self, registry, sales):
        filters = json.dumps({"when": {"kind": "dates",
                                       "from": "2024-01-01",
                                       "to": "2024-01-31"}})
        out = run_node(registry, self.FILTER_PAGE, {"filters": filters},
                       table=sales)
        assert list(out["filtered"]["region"]) == ["north", "east"]

    def test_string_dates_are_detected(self, registry):
        frame = pd.DataFrame({
            "sdate": ["2024-01-05", "2024-02-10", "2024-01-25",
                      "2024-03-01", "2024-01-02", "not a date"],
            "v": [1, 2, 3, 4, 5, 6],
        })
        out = run_node(registry, self.FILTER_PAGE, {}, table=frame)
        assert 'data-filter-col="sdate"' in out["view"]
        assert out["view"].count('data-kind="date"') == 1
        filters = json.dumps({"sdate": {"kind": "dates",
                                        "from": "2024-01-01",
                                        "to": "2024-01-31"}})
        out = run_node(registry, self.FILTER_PAGE, {"filters": filters},
                       table=frame)
        # the unparseable string is a real value, not a null, so the
        # January range correctly excludes it
        assert list(out["filtered"]["v"]) == [1, 3, 5]

    def test_text_contains_case_insensitive(self, registry, sales):
        filters = json.dumps({"rep": {"kind": "contains", "text": "A"}})
        out = run_node(registry, self.FILTER_PAGE,
                       {"filters": filters, "max_values": 2}, table=sales)
        # max_values=2 pushes 3-valued columns to text search; the rep
        # filter still matches both Amys regardless of case
        assert list(out["filtered"]["rep"]) == ["amy", "amy"]

    def test_exclude_hides_section(self, registry, sales):
        out = run_node(registry, self.FILTER_PAGE, {"exclude": "units"},
                       table=sales)
        assert 'data-filter-col="units"' not in out["view"]
        assert 'data-filter-col="region"' in out["view"]
        assert len(out["filtered"]) == len(sales)

    def test_exclude_unknown_raises(self, registry, sales):
        with pytest.raises(ValueError, match="not in the table"):
            run_node(registry, self.FILTER_PAGE, {"exclude": "nope"},
                     table=sales)

    def test_broken_filters_json_raises(self, registry, sales):
        with pytest.raises(ValueError, match="not JSON"):
            run_node(registry, self.FILTER_PAGE, {"filters": "nope{"},
                     table=sales)

    def test_stale_column_filter_is_ignored(self, registry, sales):
        filters = json.dumps({"gone": {"kind": "include",
                                       "values": ["x"]}})
        out = run_node(registry, self.FILTER_PAGE, {"filters": filters},
                       table=sales)
        assert len(out["filtered"]) == len(sales)
        assert out["filters"] == ""

    def test_apply_mode_renders_buffered(self, registry, sales):
        out = run_node(registry, self.FILTER_PAGE, {"update": "apply"},
                       table=sales)
        assert 'var MODE = "apply"' in out["view"]
        assert len(out["filtered"]) == len(sales)

    def test_dual_slider_markup_and_auto_step(self, registry, sales):
        out = run_node(registry, self.FILTER_PAGE, {}, table=sales)
        assert 'class="dual"' in out["view"]
        assert 'class="dfill"' in out["view"]
        # integer column spanning 30 -> automatic step of 1
        assert 'data-step="1.0"' in out["view"]
        # trimmed span label, not float dust
        assert "10 – 40" in out["view"]

    def test_custom_slider_step_and_accent(self, registry, sales):
        out = run_node(registry, self.FILTER_PAGE,
                       {"slider_step": 5, "accent": "#ff0000",
                        "card_min_width": 300}, table=sales)
        assert 'data-step="5.0"' in out["view"]
        assert "--accent:#ff0000" in out["view"]
        assert "--cardmin:300px" in out["view"]

    def test_display_toggles_hide_chrome(self, registry, sales):
        out = run_node(registry, self.FILTER_PAGE,
                       {"show_search": False, "show_all_none": False,
                        "show_reset": False, "show_numbers": False},
                       table=sales)
        assert 'class="search"' not in out["view"]
        assert 'class="allbtn"' not in out["view"]
        assert 'class="creset"' not in out["view"]
        assert 'class="lo"' not in out["view"]
        # ...but filtering still works without the number boxes
        filters = json.dumps({"units": {"kind": "range",
                                        "min": 15, "max": 35}})
        out = run_node(registry, self.FILTER_PAGE,
                       {"filters": filters, "show_numbers": False},
                       table=sales)
        assert list(out["filtered"]["units"]) == [20, 30]


class TestLookupChooser:
    def test_per_row_files_composite_keys_and_order(self, registry):
        from flograph.core.managed_folder import ManagedFolder
        folder = ManagedFolder().with_file("v1.csv", b"sku,area,price\nA,north,10\nB,south,20\n").with_file(
            "v2.csv", b"sku,area,price\nA,north,12\nB,south,25\n")
        table = pd.DataFrame({"product": ["B", "A", "A", "X"], "region": ["south", "north", "north", "north"],
                              "lookup_file": ["v2.csv", "v1.csv", "v2.csv", "v1.csv"]}, index=[9, 2, 9, 1])
        before = table.copy(deep=True)
        out = run_node(registry, "flograph.transform.lookup_chooser",
                       {"filename_column": "lookup_file", "left_on": "product, region", "right_on": "sku, area"},
                       table=table, folder=folder)["table"]
        assert out.index.tolist() == [9, 2, 9, 1]
        assert out["price"].iloc[:3].tolist() == [25, 10, 12]
        assert pd.isna(out["price"].iloc[3])
        pd.testing.assert_frame_equal(table, before)

    @pytest.mark.parametrize("params, rows, data, error", [
        ({"left_on": "id,x"}, {"id": [1], "file": ["v.csv"]}, b"id,v\n1,2\n", "same number"),
        ({}, {"id": [1], "file": [None]}, b"id,v\n1,2\n", "non-blank"),
        ({}, {"id": [1], "file": ["v.csv"]}, b"id,v\n1,2\n1,3\n", "not unique"),
        ({"right_on": "missing"}, {"id": [1], "file": ["v.csv"]}, b"id,v\n1,2\n", "Right columns missing"),
    ])
    def test_actionable_errors(self, registry, params, rows, data, error):
        from flograph.core.managed_folder import ManagedFolder
        config = {"filename_column": "file", "left_on": "id", "right_on": "id", **params}
        with pytest.raises(ValueError, match=error):
            run_node(registry, "flograph.transform.lookup_chooser", config, table=pd.DataFrame(rows),
                     folder=ManagedFolder().with_file("v.csv", data))

    def test_missing_file(self, registry):
        from flograph.core.managed_folder import ManagedFolder
        with pytest.raises(FileNotFoundError, match="absent.csv"):
            run_node(registry, "flograph.transform.lookup_chooser",
                     {"filename_column": "file", "left_on": "id", "right_on": "id"},
                     table=pd.DataFrame({"id": [1], "file": ["absent.csv"]}), folder=ManagedFolder())


class TestLookupRules:
    def test_multiple_rules_default_all_and_optional_selection(self, registry, monkeypatch):
        from flograph.core.managed_folder import ManagedFolder
        import flograph.core.managed_folder as mf
        folder = ManagedFolder().with_file("products.csv", b"sku,description,unused\nA,Apple,other\nB,Banana,other\n").with_file(
            "prices.csv", b"sku,area,price,spare\nA,north,10,x\nB,south,20,y\n")
        data = pd.DataFrame({"filename": ["a.csv", "b.csv", "a.csv"], "product": ["A", "B", "B"],
                             "region": ["north", "south", "south"]}, index=[7, 7, 2])
        original = data.copy(deep=True)
        rules = pd.DataFrame([
            {"source_file": "a.csv", "lookup_file": "products.csv", "left_on": "product", "right_on": "sku"},
            {"source_file": "a.csv", "lookup_file": "prices.csv", "left_on": "product, region", "right_on": "sku, area", "columns": "price"},
            {"source_file": "b.csv", "lookup_file": "products.csv", "left_on": "product", "right_on": "sku"},
        ])
        reads = []
        reader = mf.read_table
        def counted(folder, name, **kwargs):
            reads.append(name)
            return reader(folder, name, **kwargs)
        monkeypatch.setattr(mf, "read_table", counted)
        out = run_node(registry, "flograph.transform.lookup_chooser", table=data, folder=folder, rules=rules)
        result = out["table"]
        assert result["description"].tolist() == ["Apple", "Banana", "Banana"]
        assert result["price"].iloc[[0, 2]].tolist() == [10, 20]
        assert pd.isna(result["price"].iloc[1])
        assert "unused" in result and "spare" not in result
        assert "sku" not in result and "area" not in result
        assert result.index.tolist() == [7, 7, 2]
        assert reads == ["products.csv", "prices.csv"]
        pd.testing.assert_frame_equal(data, original)

    def test_diagnostics_preserve_main_rows(self, registry):
        from flograph.core.managed_folder import ManagedFolder
        folder = ManagedFolder().with_file("lookup.csv", b"id,value\n1,\n9,unused\n")
        data = pd.DataFrame({"filename": ["a", "a", "unmapped"], "id": [1, 2, 3]})
        rules = pd.DataFrame([
            {"source_file": "a", "lookup_file": "lookup.csv", "left_on": "id", "right_on": "id"},
            {"source_file": "a", "lookup_file": "missing.csv", "left_on": "id", "right_on": "id"},
            {"source_file": "absent", "lookup_file": "lookup.csv", "left_on": "id", "right_on": "id"},
        ])
        out = run_node(registry, "flograph.transform.lookup_chooser", table=data, folder=folder, rules=rules)
        assert len(out["table"]) == 3
        reasons = set(out["diagnostics"]["reason"])
        assert {"key_not_found", "lookup_key_unused", "empty_lookup_value", "no_rule", "missing_lookup_file", "source_not_found"} <= reasons

    def test_existing_columns_and_conflicts_keep_first_values(self, registry):
        from flograph.core.managed_folder import ManagedFolder
        folder = ManagedFolder().with_file("one.csv", b"id,original,added\n1,overwrite,first\n").with_file("two.csv", b"id,added\n1,second\n")
        rules = pd.DataFrame([{"source_file": "a", "lookup_file": name, "left_on": "id", "right_on": "id"}
                              for name in ["one.csv", "two.csv"]])
        out = run_node(registry, "flograph.transform.lookup_chooser", table=pd.DataFrame({"filename": ["a"], "id": [1], "original": ["keep"]}), folder=folder, rules=rules)
        assert out["table"]["original"].tolist() == ["keep"]
        assert out["table"]["added"].tolist() == ["first"]
        assert {"column_already_exists", "conflicting_rules"} <= set(out["diagnostics"]["reason"])

    def test_incomplete_keys_and_incompatible_key_types_are_diagnostics(self, registry):
        from flograph.core.managed_folder import ManagedFolder
        folder = ManagedFolder().with_file("keys.csv", b"id,value\n,do not match\n1,valid\n").with_file(
            "text.csv", b"id,extra\nword,never\n")
        table = pd.DataFrame({"filename": ["a", "a"], "id": [None, 1]})
        rules = pd.DataFrame([{"source_file": "a", "lookup_file": name, "left_on": "id", "right_on": "id"}
                              for name in ["keys.csv", "text.csv"]])
        out = run_node(registry, "flograph.transform.lookup_chooser", table=table, folder=folder, rules=rules)
        assert pd.isna(out["table"]["value"].iloc[0])
        assert out["table"]["value"].iloc[1] == "valid"
        assert {"missing_main_key", "missing_lookup_key", "join_error"} <= set(out["diagnostics"]["reason"])

    def test_mixed_formats_encodings_and_sheets(self, registry):
        import io
        from flograph.core.managed_folder import ManagedFolder
        pytest.importorskip("openpyxl")
        pytest.importorskip("pyarrow")
        excel = io.BytesIO()
        with pd.ExcelWriter(excel, engine="openpyxl") as writer:
            pd.DataFrame({"key": [1], "excel_value": ["café"]}).to_excel(writer, sheet_name="Data", index=False)
        parquet = io.BytesIO()
        pd.DataFrame({"key": [1], "parquet_value": [99]}).to_parquet(parquet, index=False)
        folder = ManagedFolder().with_file("latin.csv", "key;latin_value\n1;café\n".encode("latin-1")).with_file(
            "utf.csv", "key,utf_value\n1,日本語\n".encode("utf-8-sig")).with_file("book.xlsx", excel.getvalue()).with_file("data.parquet", parquet.getvalue())
        rules = pd.DataFrame([
            {"source_file": "a", "lookup_file": "latin.csv", "left_on": "id", "right_on": "key", "encoding": "latin-1", "separator": ";"},
            {"source_file": "a", "lookup_file": "utf.csv", "left_on": "id", "right_on": "key", "encoding": "utf-8-sig"},
            {"source_file": "a", "lookup_file": "book.xlsx", "left_on": "id", "right_on": "key", "sheet": "Data"},
            {"source_file": "a", "lookup_file": "data.parquet", "left_on": "id", "right_on": "key"},
        ])
        out = run_node(registry, "flograph.transform.lookup_chooser", table=pd.DataFrame({"filename": ["a"], "id": [1]}), folder=folder, rules=rules)
        assert out["diagnostics"].empty
        assert out["table"].iloc[0][["latin_value", "utf_value", "excel_value", "parquet_value"]].tolist() == ["café", "日本語", "café", 99]

    def test_same_excel_file_different_sheets(self, registry):
        import io
        from flograph.core.managed_folder import ManagedFolder
        pytest.importorskip("openpyxl")
        data = io.BytesIO()
        with pd.ExcelWriter(data, engine="openpyxl") as writer:
            pd.DataFrame({"id": [1], "value": [10]}).to_excel(writer, sheet_name="First", index=False)
            pd.DataFrame({"id": [1], "value": [20]}).to_excel(writer, sheet_name="Second", index=False)
        rules = pd.DataFrame([{"source_file": name, "lookup_file": "book.xlsx", "left_on": "id", "right_on": "id", "sheet": sheet}
                              for name, sheet in [("a", "0"), ("b", "Second")]])
        out = run_node(registry, "flograph.transform.lookup_chooser", table=pd.DataFrame({"filename": ["a", "b"], "id": [1, 1]}), folder=ManagedFolder().with_file("book.xlsx", data.getvalue()), rules=rules)
        assert out["table"]["value"].tolist() == [10, 20]

    def test_text_variants_compression_and_bad_encoding(self, registry):
        import gzip
        from flograph.core.managed_folder import ManagedFolder, read_table
        folder = ManagedFolder().with_file("data.csv.gz", gzip.compress("id,name\n1,café\n".encode("cp1252"))).with_file(
            "data.ndjson", '{"id":1,"name":"café"}\n'.encode("latin-1"))
        assert read_table(folder, "data.csv.gz", encoding="cp1252")["name"].tolist() == ["café"]
        assert read_table(folder, "data.ndjson", encoding="latin-1")["name"].tolist() == ["café"]
        with pytest.raises(ValueError, match="Clear Encoding"):
            read_table(folder, "data.csv.gz", encoding="utf-8")
