"""Group By with several calculations at once: the lines of its Results box
(core/summarise.py) and what the step makes of them. The answers are worked
out by hand, or by a plain loop over the rows."""
import datetime as dt
import statistics

import pandas as pd
import pytest

from flograph.core import summarise
from flograph.core.amounts import NotNumbers
from flograph.core.conditions import rule_lines
from flograph.core.headings import find
from flograph.core.script import compile_run
from flograph.core.summarise import CALCULATIONS, ROWS, Result, read_line

from tests.conftest import FakeContext

ORDERS = pd.DataFrame({
    "region": ["N", "S", "N", "S", "N"],
    "amount": [10.0, None, 5.0, 7.5, 1.0],
    "unit price": [2, 4, 6, 8, 1],
    "customer": ["Ann", "Bob", "Ann", "", "Cy"],
    "day": pd.to_datetime(["2026-03-02", "2026-01-09", "2026-02-01",
                           "2026-12-01", "2026-11-05"]),
})


def cells(column) -> list:
    return [None if pd.isna(cell) else cell for cell in column.tolist()]


def rows(table) -> list:
    return list(zip(*(cells(table.iloc[:, at])
                      for at in range(len(table.columns)))))


@pytest.fixture
def group(registry):
    """group(table, "Total = sum of amount") -> (result, context)"""
    spec = registry.get("flograph.transform.group_by")

    def go(table, results="", **settings):
        ctx = FakeContext({**spec.default_params(), "by": "region",
                           "results": results, **settings})
        before = table.copy()
        out = compile_run(spec.source, "test-group-by")(ctx, table=table)
        pd.testing.assert_frame_equal(table, before)
        return out, ctx
    return go


# ---------------------------------------------------------------- the lines

@pytest.mark.parametrize("line, result", [
    ("Revenue = sum of amount", Result("Revenue", "sum", "amount")),
    ("  Average price=MEAN  of  unit price ",
     Result("Average price", "mean", "unit price")),
    ("Orders = rows", Result("Orders", ROWS)),
    ("Customers = distinct count of customer",
     Result("Customers", "distinct count", "customer")),
    ("Customers = count distinct of customer",
     Result("Customers", "distinct count", "customer")),
    ("Total = sum of cost of goods", Result("Total", "sum", "cost of goods")),
    ("Total = sum of net, before tax",
     Result("Total", "sum", "net, before tax")),
    ("sum of amount", Result("sum of amount", "sum", "amount", named=False)),
    ("rows", Result("rows", ROWS, named=False)),
    ("average of amount",
     Result("average of amount", "mean", "amount", named=False)),
    # with an = in the heading, or in the name
    ("sum of `a = b`", Result("sum of a = b", "sum", "`a = b`", named=False)),
    ("Total = sum of `a = b`", Result("Total", "sum", "`a = b`")),
    ("Total = sum of a = b", Result("Total", "sum", "a = b")),
    ("`a = b` = sum of c", Result("a = b", "sum", "c")),
    ("`# of orders` = rows", Result("# of orders", ROWS)),
    ("5` pipe = sum of 6` pipe", Result("5` pipe", "sum", "6` pipe")),
    ("5` pipe = rows", Result("5` pipe", ROWS)),
])
def test_a_line_is_read(line, result):
    assert read_line(line) == result


@pytest.mark.parametrize("line, says", [
    ("Total = summ of amount", "'summ' is none of the calculations: sum, "),
    ("Total = sum(amount)", "Write it like this: Total = sum of amount"),
    ("sum amount", "Write it like this: Total = sum of amount"),
    ("Total = amount", "Write it like this: Total = sum of amount"),
    ("Total = sum", "sum of which column? "),
    ("Orders = count", "To count the rows, write: Orders = rows"),
    ("Orders = rows of amount", "write: Orders = count of amount"),
    ("Total =", "there is no calculation"),
    ("= sum of amount", "no name in front of the ="),
    ("sum of a = b", "sum of `a = b`"),
    ("5` pipe = summ of amount", "'summ' is none of the calculations"),
])
def test_a_line_that_cannot_be_read_says_what_was_meant(line, says):
    with pytest.raises(ValueError) as stop:
        read_line(line)
    assert says in str(stop.value)
    # and what it says can be read
    for part in str(stop.value).split("rite it like this: ")[1:]:
        read_line(part.split(". ")[0])


HEADINGS = ["amount", "unit price", "net, before tax", "a = b", "cost of goods",
            "rows", "5` pipe", 'the "big" one', " spaced ", "# number", "a = 5`",
            "`quoted`", "sum of amount", "${price}", 2026, "two\nlines"]


@pytest.mark.parametrize("name", ["", "Total", "a = b", "# number", "5` pipe",
                                  "`Total`", "sum of x", "rows"])
@pytest.mark.parametrize("heading", HEADINGS, ids=repr)
def test_what_is_written_is_read_back(name, heading):
    table = pd.DataFrame([[1] * len(HEADINGS)], columns=HEADINGS)
    text = summarise.write_line(name, "sum", heading)
    [(number, line)] = rule_lines(text, table.columns)
    result = read_line(line)
    assert (number, result.how) == (1, "sum")
    assert find(table, result.column) == heading
    assert result.named == bool(name) and (not name or result.name == name)


def test_every_calculation_is_one_the_step_does(group):
    for how in CALCULATIONS:
        out, _ctx = group(ORDERS, f"x = {how} of unit price")
        assert list(out.columns) == ["region", "x"] and len(out) == 2


# --------------------------------------------------------------- the answers

def test_several_calculations_side_by_side(group):
    out, ctx = group(ORDERS, "# the month\nRevenue = sum of amount\n\n"
                             "Orders = rows\nPaid = count of amount\n"
                             "Customers = distinct count of customer\n"
                             "First = min of day\nmean of unit price")
    assert list(out.columns) == ["region", "Revenue", "Orders", "Paid",
                                 "Customers", "First", "mean of unit price"]
    assert rows(out) == [
        ("N", 16, 3, 3, 2, dt.datetime(2026, 2, 1), 3),
        ("S", 7.5, 2, 1, 2, dt.datetime(2026, 1, 9), 6)]
    assert ctx.logs == ["5 rows -> 2 groups"]


def test_the_two_settings_for_one_calculation_play_no_part(group):
    alone, _ctx = group(ORDERS, "Orders = rows")
    out, _ctx = group(ORDERS, "Orders = rows", agg="max", values="no such")
    pd.testing.assert_frame_equal(out, alone)


@pytest.mark.parametrize("empty", ["", "  ", "\n \n"])
def test_an_empty_box_is_one_aggregation(group, empty):
    out, _ctx = group(ORDERS, empty, agg="sum")
    assert list(out.columns) == ["region", "amount", "unit price"]
    assert rows(out) == [("N", 16, 9), ("S", 7.5, 12)]


def test_a_project_from_before_has_no_results_setting(registry):
    spec = registry.get("flograph.transform.group_by")
    ctx = FakeContext({"by": "region", "agg": "max", "values": "amount"})
    out = compile_run(spec.source, "test-group-by")(ctx, table=ORDERS)
    assert rows(out) == [("N", 10), ("S", 7.5)]


def test_against_a_plain_loop(group):
    table = pd.DataFrame({
        "region": ["a", "b", None, "a", "", "b", "a", None, "c", "a"],
        "n": [3, None, 5, 1, 8, 2, None, 4, None, 1.5]})
    held = {}
    for region, n in zip(table.region, table.n):
        held.setdefault(None if pd.isna(region) or not region else region,
                        []).append(None if pd.isna(n) else n)
    ways = {"sum": sum, "mean": statistics.mean, "median": statistics.median,
            "min": min, "max": max, "count": len,
            "distinct count": lambda known: len(set(known)),
            "first": lambda known: known[0], "last": lambda known: known[-1],
            "std": statistics.stdev}
    assert set(ways) == set(CALCULATIONS)
    out, _ctx = group(table, "\n".join(
        [f"{how} of n" for how in ways] + ["rows"]))
    got = {row[0]: row[1:] for row in rows(out)}
    assert set(got) == {"a", "b", "c", None}
    for region, cells_ in held.items():
        known = [n for n in cells_ if n is not None]
        want = []
        for how, way in ways.items():
            if len(known) < (2 if how == "std" else 1):     # an empty group
                want.append(0 if "count" in how or how == "sum" else None)
            else:
                want.append(pytest.approx(way(known)))
        assert list(got[region]) == want + [len(cells_)], region


def test_a_group_with_nothing_in_it(group):
    table = pd.DataFrame({"region": ["N", "N"], "fee": [None, None],
                          "paid": [True, True]}).astype({"fee": float})
    out, _ctx = group(table, "a = sum of fee\nb = mean of fee\nc = max of fee"
                             "\nd = count of fee\ne = rows\nf = sum of paid")
    assert rows(out) == [("N", 0, None, None, 0, 2, 2)]


def test_no_rows(group):
    out, _ctx = group(ORDERS.head(0), "Total = sum of amount\nOrders = rows\n"
                                      "First = min of day\nmax of customer")
    assert list(out.columns) == ["region", "Total", "Orders", "First",
                                 "max of customer"]
    assert len(out) == 0


def test_headings_that_need_care(group):
    table = pd.DataFrame({"region": ["N", "N"], "net, x": [1, 2],
                          "a = b": [3, 4], " spaced ": [5, 6], 2026: [7, 8],
                          "cost of goods": [9, 10]})
    out, _ctx = group(table, "sum of net, x\nsum of `a = b`\nsum of spaced\n"
                             "sum of 2026\nsum of cost of goods")
    assert rows(out) == [("N", 3, 7, 11, 15, 19)]


def test_one_column_worked_out_twice(group):
    out, _ctx = group(ORDERS, "low = min of amount\nhigh = max of amount\n"
                              "again = min of amount")
    assert rows(out) == [("N", 1, 10, 1), ("S", 7.5, 7.5, 7.5)]


@pytest.mark.parametrize("text, says", [
    ("Total = sum of amount\n Total  = rows",
     "Results, line 2: 'Total' is the name of the result on line 1 too"),
    ("# a note\n\nregion = rows",
     "Results, line 3: 'region' is the name of a Group by column too"),
    ("sum of amount\nsum of amnt",
     "Results, line 2: No column called 'amnt'. Did you mean 'amount'? "),
    ("Orders = count of rows", "To count the rows, write: Orders = rows"),
    ("sum of amount as Total", "Total = sum of amount"),
    ("sum of amount\nTotal: rows", "Results, line 2: "),
    ("# only a note", "There is nothing to work out in Results. "),
])
def test_it_stops_and_names_the_line(group, text, says):
    with pytest.raises(ValueError) as stop:
        group(ORDERS, text)
    assert says in str(stop.value)


# --------------------------------------------- text, dates and mixed columns

def test_amounts_held_as_text_stop_with_the_fix(group, registry):
    table = ORDERS.assign(amount=["1,200.50", "30", "7", "8", "9"])
    for how in ("sum", "mean", "median", "std", "max"):
        with pytest.raises(NotNumbers) as stop:
            group(table, f"Orders = rows\nx = {how} of amount")
        assert "'amount'" in str(stop.value)
    fix = registry.get(stop.value.fix["type_id"])
    made = compile_run(fix.source, "test-fix")(FakeContext(
        {**fix.default_params(), **stop.value.fix["params"]}), table=table)
    assert rows(group(made, "x = max of amount")[0]) == [("N", 1200.5),
                                                         ("S", 30)]
    # counting asks nothing of them
    assert rows(group(table, "x = count of amount")[0]) == [("N", 3),
                                                            ("S", 2)]


def test_text_that_cannot_be_averaged_names_its_column(group):
    with pytest.raises(ValueError, match="customer"):
        group(ORDERS, "mean of unit price\nmean of customer")


def test_what_is_left_out_is_said_once(group):
    table = ORDERS.assign(day=["02/03/2026", "09/01/2026", "TBC",
                               "01/12/2026", "05/11/2026"])
    out, ctx = group(table, "First = min of day\nLast = max of day")
    assert rows(out) == [("N", "02/03/2026", "05/11/2026"),
                         ("S", "09/01/2026", "01/12/2026")]
    assert len(ctx.losses) == 1 and "TBC" in ctx.losses[0]


@pytest.mark.parametrize("kind", ["str", "object", "category", "string"])
def test_the_largest_of_words(group, kind):
    table = ORDERS.assign(customer=pd.Series(
        ["Ann", None, "Cy", None, "Bob"]).astype(kind))
    out, _ctx = group(table, "min of customer\nmax of customer")
    assert rows(out) == [("N", "Ann", "Cy"), ("S", None, None)]


@pytest.mark.parametrize("kind", ["str", "object", "string"])
def test_words_that_are_all_blank_stay_a_column_of_text(group, kind):
    table = ORDERS.assign(customer=pd.Series([None] * 5).astype(kind))
    for some in (table, table.iloc[:0]):
        out, _ctx = group(some, "low = min of customer")
        assert out["low"].isna().all()
        assert out["low"].dtype == table["customer"].dtype


def test_pandas_own_blanks_and_arrow_give_the_same(group):
    text = ("sum of amount\nmean of unit price\nrows\ncount of customer\n"
            "distinct count of customer\nmax of customer\nmin of day")
    want = rows(group(ORDERS, text)[0])
    assert rows(group(ORDERS.convert_dtypes(), text)[0]) == want
    pytest.importorskip("pyarrow")
    arrow = ORDERS.convert_dtypes(dtype_backend="pyarrow")
    assert rows(group(arrow, text)[0]) == want
