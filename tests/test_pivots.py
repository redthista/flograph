"""Pivot, Crosstab and Show Table's matrix (core/matrix.py): the figures,
worked out by hand. How they look is in test_matrix.py."""
from decimal import Decimal as D

import numpy as np
import pandas as pd
import pytest

from flograph.core.amounts import NotNumbers
from flograph.core.dates import DateOrderError, using
from flograph.core.matrix import build_matrix, pivot
from flograph.core.script import compile_run
from flograph.core.table_format import style_payload

from tests.conftest import FakeContext

NA, NAN = None, float("nan")
BIG = 9007199254740993          # 2 ** 53 + 1: as a decimal it reads ...992


def T(**columns):
    return pd.DataFrame(columns)


def cells(column) -> list:
    return [None if pd.isna(v) else v for v in column.tolist()]


def rows(table) -> list:
    """Every row as a tuple, None for a blank."""
    return list(zip(*(cells(table[c]) for c in table.columns)))


@pytest.fixture
def step(registry):
    """step("pivot", table, index=..., ...) -> (result, context)"""
    def go(name, table, **settings):
        spec = registry.get(f"flograph.transform.{name}")
        ctx = FakeContext({**spec.default_params(), **settings})
        return compile_run(spec.source, f"test-{name}")(ctx, table=table), ctx
    return go


def matrix(table, down, across, values=(), **more):
    return build_matrix(table, down, across, values, totals=True,
                        style=style_payload({}), **more)


#: 320 + 190 = 510 and 280 + 95 = 375: 885
SALES = T(region=["North", "North", "South", "South"], month=["Jan"] * 4,
          name=["Bo", "Al", "Cy", "Di"], amount=[320, 190, 280, 95])
TEXT = SALES.astype({"amount": "str"})


# ------------------------------------------------------------------ Pivot

def test_only_the_rows_there_are(step):
    orders = T(customer=["Ann", "Ann", "Bob"], order=[1, 2, 3], month=["Jan", "Feb", "Jan"],
               amount=[10, 20, 30])
    out, _ = step("pivot", orders, index="customer, order", columns="month", values="amount")
    assert rows(out) == [("Ann", 1, 10, None), ("Ann", 2, None, 20), ("Bob", 3, 30, None)]


@pytest.mark.parametrize("order", ["as they appear", "sorted"])
def test_only_the_columns_there_are(step, order):
    table = T(r=["N", "N", "S"], year=[2025, 2025, 2026], q=["Q1", "Q1", "Q2"], v=[1, 2, 3])
    out, _ = step("pivot", table, index="r", columns="year, q", values="v", order=order,
                  totals="rows + columns")
    assert list(out.columns) == ["r", "2025_Q1", "2026_Q2", "Total"]
    assert rows(out) == [("N", 3, None, 3), ("S", None, 3, 3), ("Total", 3, 3, 6)]


#: Tea is sold in the North before Ink is, and 2026 is in the table before Q2
YEARS = T(region=["N", "S", "N", "S", "S"], product=["Tea", "Tea", "Ink", "Ink", "Tea"],
          year=[2025, 2026, 2025, 2026, 2025], q=["Q1", "Q1", "Q2", "Q1", "Q2"], v=[1, 2, 4, 8, 16])


def test_several_fields_are_kept_together(step):
    """Each field's labels as they are first seen, the first field slowest."""
    down = dict(index="region, product", columns="q", values="v", totals="columns only")
    out, _ = step("pivot", YEARS, **down)
    assert rows(out) == [("N", "Tea", 1, None), ("N", "Ink", None, 4), ("S", "Tea", 2, 16),
                         ("S", "Ink", 8, None), ("Total", "", 11, 20)]
    out, _ = step("pivot", YEARS, index="region", columns="year, q", values="v", totals="columns only")
    assert list(out.columns) == ["region", "2025_Q1", "2025_Q2", "2026_Q1"]
    assert rows(out) == [("N", 1, 4, None), ("S", None, 16, 10), ("Total", 1, 20, 10)]
    built = matrix(YEARS, ["region", "product"], ["year", "q"], ["v"])
    assert rows(built.frame[["region", "product"]]) == [("N", "Tea"), ("N", "Ink"), ("S", "Tea"), ("S", "Ink")]
    # across the top of a matrix the pairs stand as they are first seen
    assert list(built.frame.columns[2:]) == ["2025_Q1", "2026_Q1", "2025_Q2"]


def test_a_total_without_a_value_leaves_the_column_numbers(step):
    """A Table step sends numbers that may be blank, as Float64 and Int64."""
    for dtype in ("Float64", "Int64"):
        table = T(r=["a", "a", "b"], c=["x", "y", "y"], v=pd.array([1, NA, NA], dtype=dtype))
        for agg in ("max", "first"):
            out, _ = step("pivot", table, index="r", columns="c", values="v", agg=agg, totals="rows + columns")
            assert rows(out) == [("a", 1, None, 1), ("b", None, None, None), ("Total", 1, None, 1)]
            assert [str(t) for t in out.dtypes[1:]] == [dtype] * 3


def test_a_pivot_value_named_like_the_row_column(step):
    out, _ = step("pivot", T(r=["a", "b"], c=["r", "x"], v=[1, 2]), index="r", columns="c", values="v")
    assert list(out.columns) == ["r", "r (2)", "x"]
    assert rows(out) == [("a", 1, None), ("b", None, 2)]


def test_blanks_are_one_group_however_they_are_held(step):
    table = T(r=["a", NA, "", " "], c=[2025, 2025, 2026, NAN], v=[1, 2, 3, 4])
    out, _ = step("pivot", table, index="r", columns="c", values="v", totals="rows only")
    assert list(out.columns) == ["r", "2025", "2026", "nan", "Total"]
    assert rows(out) == [("a", 1, None, None, 1), (None, 2, 3, 4, 9)]


def test_a_long_number_stays_whole(step):
    out, _ = step("pivot", T(r=["a", "b"], c=["x", "y"], id=[BIG, BIG + 2]), index="r", columns="c",
                  values="id", agg="first")
    assert rows(out) == [("a", BIG, None), ("b", None, BIG + 2)]


@pytest.mark.parametrize("agg, north, south, both", [
    ("sum", 510, 375, 885), ("mean", 255, 187.5, 221.25), ("median", 255, 187.5, 235),
    ("min", 190, 95, 95), ("max", 320, 280, 320), ("count", 2, 2, 4),
    ("distinct count", 2, 2, 4), ("first", 320, 280, 320)])
def test_every_aggregation_and_its_totals(step, agg, north, south, both):
    held = [SALES, SALES.set_axis([0, 0, 1, 1]), SALES.astype({"region": "category"}),
            SALES.astype({"amount": "Int64"}), SALES.assign(amount=SALES["amount"].map(D))]
    for table in held:
        settings = dict(index="region", columns="month", values="amount", agg=agg)
        out, _ = step("pivot", table, **settings, totals="rows + columns")
        assert rows(out) == [("North", north, north), ("South", south, south), ("Total", both, both)]
        built = matrix(table, ["region"], ["month"], ["amount"], agg=agg)
        assert cells(built.frame["Jan"]) == [north, south]
        assert built.style["grand"]["values"] == {"Jan": both}


class TestAmountsHeldAsText:
    """They used to be joined: North 320190."""
    ASK = dict(index="region", columns="month", values="amount")

    @pytest.mark.parametrize("agg", ["sum", "mean", "median", "min", "max", "std"])
    def test_the_step_stops_and_offers_convert_types(self, step, agg):
        for ask in (lambda t: step("pivot", t, **self.ASK, agg=agg)[0],
                    lambda t: matrix(t, ["region"], ["month"], ["amount"], agg=agg).frame):
            with pytest.raises(NotNumbers, match="'amount' is text, not numbers") as stop:
                ask(TEXT)
            fixed, _ = step("convert_types", TEXT, **stop.value.fix["params"])
            assert rows(ask(fixed)) == rows(ask(SALES))

    def test_counting_and_first_take_text(self, step):
        assert rows(step("pivot", TEXT, **self.ASK, agg="count")[0]) == [("North", 2), ("South", 2)]
        assert rows(step("pivot", TEXT, **self.ASK, agg="first")[0]) == [("North", "320"), ("South", "280")]

    def test_one_row_to_a_cell_is_handed_on(self, step):
        for value, want in (("amount", ["320", None]), ("name", ["Bo", None])):
            out, _ = step("pivot", TEXT[::2].assign(m=["x", "y"]), index="region", columns="m", values=value)
            assert cells(out["x"]) == want
        # but not where there are totals
        with pytest.raises(NotNumbers):
            step("pivot", TEXT[::2], **self.ASK, totals="rows only")

    def test_words_compare_and_do_not_add_up(self, step):
        for held in ("str", "object", "category"):
            table = SALES.astype({"name": held})
            ask = {**self.ASK, "values": "name"}
            assert rows(step("pivot", table, **ask, agg="min")[0]) == [("North", "Al"), ("South", "Cy")]
            with pytest.raises(NotNumbers, match="Choose count, distinct count, first or last"):
                step("pivot", table, **ask)

    def test_values_left_empty_takes_the_numbers_and_names_the_rest(self, step):
        table = TEXT.assign(cost=[D("1.10"), D(2), D(3), D(4)], qty=[1, 2, 3, 4])
        ask = {**self.ASK, "values": ""}
        out, ctx = step("pivot", table, **ask)
        assert rows(out) == [("North", D("3.10"), 3), ("South", D(7), 7)]
        assert list(out.columns) == ["region", "cost_Jan", "qty_Jan"]
        assert "left out: name, amount" in ctx.logs[0]
        assert len(step("pivot", table, **ask, agg="count")[0].columns) == 5
        built = matrix(table, ["region"], ["month"])
        assert list(built.frame.columns) == ["region", "cost_Jan", "qty_Jan"]
        assert "amount" in built.notes[0]


#: by alphabet the largest are 25/04/2026 and 31/12/2025
DUE = T(region=["North", "North", "South", "South", "South"], month=["Jan", "Jan", "Jan", "Jan", "Feb"],
        due=["25/04/2026", "03/05/2026", "31/12/2025", "01/06/2026", NA])


@pytest.mark.parametrize("held", ["str", "object", "category"])
def test_the_latest_of_dates_held_as_text(step, held):
    table = DUE.astype({"due": held})
    ask = dict(index="region", columns="month", values="due", totals="rows + columns")
    out, _ = step("pivot", table, **ask, agg="max")
    assert rows(out) == [("North", "03/05/2026", None, "03/05/2026"), ("South", "01/06/2026", None, "01/06/2026"),
                         ("Total", "01/06/2026", None, "01/06/2026")]
    assert not out.attrs
    out, _ = step("pivot", table, **ask, agg="min")
    assert cells(out["Total"]) == ["25/04/2026", "31/12/2025", "31/12/2025"]
    built = matrix(table, ["region"], ["month"], ["due"], agg="max")
    assert cells(built.frame["Jan"]) == ["03/05/2026", "01/06/2026"]
    assert built.style["grand"]["values"]["Jan"] == "01/06/2026"
    built = matrix(table.assign(year=[2026] * 4 + [2027]), ["region"], ["year", "month"], ["due"], agg="max")
    assert built.style["grand"]["faces"] == {"2026 · max": ["03/05/2026", "01/06/2026"], "2027 · max": [None, None]}
    with using("month"), pytest.raises(DateOrderError, match="'due' has '25/04/2026'"):
        step("pivot", table, **ask, agg="max")


@pytest.mark.parametrize("held", ["str", "object"])
def test_sorted_labels_that_are_dates_as_text(step, held):
    table = T(day=["01/06/2026", "25/04/2026", NA, "03/05/2026", "25/04/2026"], n=[1, 2, 3, 4, 5], one=["a"] * 5)
    table = table.astype({"day": held})
    out, _ = step("pivot", table, index="day", columns="one", values="n", order="sorted")
    assert rows(out) == [("25/04/2026", 7), ("03/05/2026", 4), ("01/06/2026", 1), (None, 3)]
    out, _ = step("pivot", table, index="one", columns="day", values="n", order="sorted")
    assert list(out.columns) == ["one", "25/04/2026", "03/05/2026", "01/06/2026", "nan"]
    built = build_matrix(table, ["day"], ["one"], ["n"], order="sorted")
    assert cells(built.frame["day"]) == ["25/04/2026", "03/05/2026", "01/06/2026", None]


def test_sorted_true_and_false_with_a_blank_among_them(step):
    table = T(r=[True, NA, False], one=["a"] * 3, n=[1, 2, 3])
    out, _ = step("pivot", table, index="r", columns="one", values="n", order="sorted")
    assert rows(out) == [(False, 3), (True, 1), (None, 2)]


def test_two_columns_with_one_heading(step):
    table = SALES.assign(more=1).set_axis(["region", "month", "name", "n", "n"], axis=1)
    out, _ = step("pivot", table, index="region", columns="month")
    assert rows(out) == [("North", 510, 2), ("South", 375, 2)]
    with pytest.raises(ValueError, match="2 columns are called 'n'"):
        step("pivot", table, index="region", columns="month", values="n")


@pytest.mark.parametrize("name, settings", [
    ("pivot", dict(index="region, name", columns="month", totals="rows + columns", fill="0")),
    ("pivot", dict(index="region", columns="month, name", values="amount")),
    ("crosstab", dict(rows="region", cols="month")),
    ("crosstab", dict(rows="region", cols="month", values="amount", normalize="all", margins=True))])
def test_a_table_without_rows(step, name, settings):
    out, _ = step(name, SALES[:0], **settings)
    assert len(out) == 0 and out.columns[0] == "region"


# ------------------------------------------------------------- the matrix

@pytest.mark.parametrize("nothing", [NA, "", " "])
def test_the_matrix_shows_the_blank_row_it_counts(nothing):
    table = T(region=["North", nothing, "South"], month=["Jan"] * 3, sales=[100, 50, 25])
    built = matrix(table, ["region"], ["month"], ["sales"])
    assert cells(built.frame["Jan"]) == [100, 50, 25]
    assert built.style["grand"]["values"] == {"Jan": 175}


def test_blank_headings_and_what_they_fold_to():
    table = T(r=["a", "b", "c"], year=[2025, NAN, 2026], q=["Q1", "Q1", NA], v=[100, 50, 25])
    built = matrix(table, ["r"], ["year", "q"], ["v"])
    assert list(built.frame.columns) == ["r", "2025_Q1", "nan_Q1", "2026_nan"]
    assert built.style["grand"]["faces"] == {
        "2025 · sum": [100, None, None], "nan · sum": [None, 50, None], "2026 · sum": [None, None, 25]}
    assert built.style["grand"]["values"] == {
        "2025_Q1": 100, "nan_Q1": 50, "2026_nan": 25, "2025 · sum": 100, "nan · sum": 50, "2026 · sum": 25}


def test_what_a_rule_reads_stays_beside_its_cell():
    table = T(r=["a", NA, "a", NA], c=["x", "x", NA, NA], v=[1, 2, 3, 4], s=["ok", "no", "no", "ok"])
    built = build_matrix(table, ["r"], ["c"], ["v"], style=style_payload(
        {"format_rules": "v if s = no => bg red"}))
    assert rows(built.frame) == [("a", 1, 3, None, "yes"), (None, 2, 4, "yes", None)]


def test_a_rule_finds_its_column_by_how_the_heading_reads():
    table = T(r=["a", "b"], c=["x", "x"], v=[1, 2]).assign(**{" state ": ["ok", "no"]})
    table[2025.0] = ["no", "ok"]
    for rule, flags in (("v if state = no => bg red", [None, "yes"]), ("v if 2025 = no => bg red", ["yes", None])):
        built = build_matrix(table, ["r"], ["c"], ["v"], style=style_payload({"format_rules": rule}))
        assert cells(built.frame.iloc[:, -1]) == flags and not built.notes


def test_a_rule_that_measures_text_is_left_out_and_said():
    built = build_matrix(TEXT.assign(n=1), ["region"], ["month"], ["n"], style=style_payload(
        {"format_rules": "n scale green by amount"}))
    assert cells(built.frame["Jan"]) == [2, 2]
    assert "amount" in built.notes[0]


def test_a_matrix_without_rows():
    assert matrix(SALES[:0], ["region"], ["month"], ["amount"]).frame.empty


# --------------------------------------------------------------- Crosstab

PENS = T(region=["North", "North", "South"], product=["Pens", "Ink", "Pens"], amount=[10, 20, 5])
#: a fourth row without a region, and row numbers that repeat
GAP = pd.concat([PENS, T(region=[NA], product=["Ink"], amount=[7])]).set_axis([0, 1, 0, 1])


def test_crosstab_has_its_row_names(step):
    out, _ = step("crosstab", PENS, rows="region", cols="product")
    assert list(out.columns) == ["region", "Pens", "Ink"]
    assert rows(out) == [("North", 1, 1), ("South", 1, 0)]
    # on the rows as well, without a name
    assert list(out.index) == ["North", "South"] and out.index.name is None
    assert out.loc["South", "Pens"] == 1


@pytest.mark.parametrize("fill, cell", [("", None), ("0", 0), ("none", "none")])
def test_crosstab_fills_its_empty_cells(step, fill, cell):
    out, _ = step("crosstab", PENS, rows="region", cols="product", values="amount", fill_value=fill)
    assert rows(out) == [("North", 10, 20), ("South", 5, cell)]


@pytest.mark.parametrize("held", ["str", "object", "category"])
def test_crosstab_says_what_it_left_out(step, held):
    ask = dict(rows="region", cols="product", values="amount", margins=True)
    table = GAP.astype({"region": held})
    out, ctx = step("crosstab", table, **ask)
    assert rows(out) == [("North", 10, 20, 30), ("South", 5, None, 5), ("Total", 15, 20, 35)]
    assert "left out 1 row with no region or no product" in ctx.logs[0]
    out, ctx = step("crosstab", table, **ask, keep_missing=True)
    assert rows(out) == [("North", 10, 20, 30), ("South", 5, None, 5), (None, None, 7, 7),
                         ("Total", 15, 27, 42)]
    assert "left out" not in "\n".join(ctx.logs)


def test_crosstab_adds_up_no_text(step):
    ask = dict(rows="region", cols="month", values="amount")
    for more in ({}, {"margins": True}, {"normalize": "rows"}, {"agg": "max"}):
        with pytest.raises(NotNumbers, match="'amount' is text"):
            step("crosstab", TEXT, **ask, **more)
    out, _ = step("crosstab", SALES, **ask, margins=True)
    assert rows(out) == [("North", 510, 510), ("South", 375, 375), ("Total", 885, 885)]
    # shares are worked out even where each cell has one row
    with pytest.raises(NotNumbers):
        step("crosstab", TEXT[::2], **ask, normalize="all")


@pytest.mark.parametrize("how, margins, want", [
    ("rows", False, [(1/3, 2/3), (1, 0)]),
    ("rows", True, [(1/3, 2/3), (1, 0), (15/35, 20/35)]),
    ("columns", True, [(10/15, 1, 30/35), (5/15, 0, 5/35)]),
    ("all", True, [(10/35, 20/35, 30/35), (5/35, 0, 5/35), (15/35, 20/35, 1)])])
def test_crosstab_shares(step, how, margins, want):
    out, _ = step("crosstab", PENS, rows="region", cols="product", values="amount",
                  normalize=how, margins=margins)
    assert np.allclose(out.iloc[:, 1:].astype(float), want)


@pytest.mark.parametrize("held", ["float64", "Float64", "Int64"])
def test_crosstab_shares_of_a_row_without_amounts(step, held):
    """West has sent nothing in yet, and only West has a March."""
    table = T(region=["North", "North", "South", "South", "West", "West"],
              month=["Jan", "Feb", "Jan", "Feb", "Jan", "Mar"],
              amount=pd.array([10, 30, 20, 20, NAN, NAN], dtype="Float64").astype(held))
    for how, north in (("rows", [.25, .75]), ("columns", [1/3, .6]), ("all", [.125, .375])):
        for agg in ("sum", "mean", "max"):
            out, _ = step("crosstab", table, rows="region", cols="month", values="amount", agg=agg, normalize=how)
            assert all(pd.api.types.is_float_dtype(t) for t in out.dtypes[1:])
            assert np.allclose(out.iloc[0, 1:3].astype(float), north)
            # blanks add up to 0, but they have no average and no largest
            nothing = [0 if agg == "sum" else None] * 3
            assert cells(out.iloc[2, 1:]) == cells(out["Mar"]) == nothing


@pytest.mark.parametrize("order, down, across", [
    ("as seen", ["North", "East", "West"], ["Mar", "Jan", "Feb"]),
    ("sorted", ["East", "North", "West"], ["Feb", "Jan", "Mar"])])
def test_crosstab_goes_by_the_order_of_the_whole_table(step, order, down, across):
    table = T(region=["North", "East", "West", "North", NA, "East"], month=[NA, "Jan", "Jan", "Feb", "Mar", "Mar"],
              amount=[5, 1, 2, 3, 9, 4])
    table = pd.concat([table[4:5], table.drop(4)])
    out, _ = step("crosstab", table, rows="region", cols="month", values="amount", order=order, margins=True)
    assert list(out["region"]) == [*down, "Total"] and list(out.columns[1:]) == [*across, "Total"]
    by = {(r, c): v for r, *vs in rows(out) for c, v in zip(out.columns[1:], vs) if v is not None}
    assert by == {("North", "Feb"): 3, ("North", "Total"): 3, ("East", "Jan"): 1, ("East", "Mar"): 4,
                  ("East", "Total"): 5, ("West", "Jan"): 2, ("West", "Total"): 2, ("Total", "Mar"): 4,
                  ("Total", "Jan"): 3, ("Total", "Feb"): 3, ("Total", "Total"): 10}
    # what has no category stands last
    out, _ = step("crosstab", table, rows="region", cols="month", order=order, keep_missing=True)
    assert cells(out["region"]) == [*down, None] and list(out.columns[1:]) == [*across, "nan"]


def test_crosstab_leaves_the_kind_of_its_labels(step):
    for labels in ([2026, 2025, 2026], pd.array([2026, NA, 2025], dtype="Int64"), [2026.0, NAN, 2025],
                   pd.to_datetime(["2026-02-01", "2026-01-01", NA]), pd.Categorical(["b", "a", "b"], ["a", "b", "c"]),
                   [D(2), D(1), NA], [True, False, NA]):
        table = T(r=labels, n=1)
        out, _ = step("crosstab", table, rows="r", cols="r")
        assert out["r"].dtype == table["r"].dtype and list(out["r"]) == list(table["r"].dropna().unique())
        assert out.iloc[:, 1:].to_numpy().sum() == table["r"].notna().sum()
    out, _ = step("crosstab", T(r=["a", "a"], y=[2025, NAN]), rows="r", cols="y", keep_missing=True)
    assert list(out.columns) == ["r", "2025", "nan"]


def test_crosstab_by_a_heading_that_is_a_number(step):
    out, _ = step("crosstab", PENS.rename(columns={"product": 2025, "region": "region "}),
                  rows="region", cols="2025")
    assert list(out.columns) == ["region ", "Pens", "Ink"]
