"""Card, Group By, Sort, Statistics, Data Profile, Window Function, Expression
and Diff Tables on tables that used to give a wrong figure with a green light.
The answers are worked out by hand."""
import datetime as dt
from decimal import Decimal as D

import pandas as pd
import pytest

from flograph.core.amounts import NotNumbers
from flograph.core.dates import DateOrderError, using
from flograph.core.pairing import KeysDiffer
from flograph.core.script import compile_run

from tests.conftest import FakeContext

NAN = float("nan")


def T(**columns):
    return pd.DataFrame(columns)


def cells(column) -> list:
    return [None if pd.isna(v) else v for v in column.tolist()]


def rows(table) -> list:
    """Every row as a tuple, None for a blank."""
    return list(zip(*(cells(table.iloc[:, at])
                      for at in range(len(table.columns)))))


@pytest.fixture
def step(registry):
    """step("sort", table, by=..., ...) -> (result, context)"""
    def go(name, table, **settings):
        spec = registry.get(f"flograph.{'viz' if name == 'card' else 'transform'}.{name}")
        ctx = FakeContext({**spec.default_params(), **settings})
        inputs = table if isinstance(table, dict) else {"table": table}
        before = {port: one.copy() for port, one in inputs.items()}
        out = compile_run(spec.source, f"test-{name}")(ctx, **inputs)
        for port, one in inputs.items():
            pd.testing.assert_frame_equal(one, before[port])
        return (out["value"] if name == "card" else out), ctx
    return go


@pytest.fixture
def fixed(step):
    """The result with the step the stop offers put in front."""
    def go(name, table, **settings):
        with pytest.raises(NotNumbers) as stop:
            step(name, table, **settings)
        assert repr(stop.value.column) in str(stop.value)
        assert stop.value.fix["type_id"] == "flograph.transform.convert_types"
        made, _ctx = step("convert_types", table, **stop.value.fix["params"])
        return step(name, made, **settings)[0]
    return go


SALES = T(region=["N", "N", "S", "S"], fee=["320", "280", "190", "95"])
MARKS = T(region=["N", "N", "S", "S"], fee=["1,234.50", "280", "190", "95"])
#: the order they are in is the order of time, and the alphabet's the other way
DAYS = ["25/03/2026", "03/04/2026", "01/06/2026"]
#: account numbers, one of them split
CODES = ["1001", "1002A", "1002", "1004"]


# -------------------------------------------------------------------- Card

@pytest.mark.parametrize("fee, how, answer", [
    (["320", "280", "190", "95"], "Sum", 885),
    (["320", "280", "190", "95"], "Average", 221.25),
    (["320", "280", "190", "95"], "Max", 320),
    (["320", "280", "190", "95"], "Min", 95),
    (["19,910", "978.50"], "Max", 19910),
    (["1,234.50", "280", "190", "95"], "Sum", 1799.5),
    (["£1,200", "£280", "£190", "£95"], "Sum", 1765),
    (["320", "n/a", "190", "95"], "Sum", 605),
    ([320, "280", 190, 95], "Sum", 885),
])
def test_card_stops_on_text_amounts_and_its_fix_gives_the_total(fixed, fee, how, answer):
    assert fixed("card", T(fee=pd.Series(fee, dtype=object)), column="fee",
                 aggregation=how) == answer


@pytest.mark.parametrize("held, how, answer", [
    ([D("1.10"), D("2.20")], "Sum", D("3.30")),
    ([D("1.10"), D("2.30")], "Average", 1.7),
    (["320", "95"], "Count", 2),
    (["320", "95"], "Last", "95"),
    (["Bo", None, "Al"], "Max", "Bo"),
    (pd.Categorical(["Bo", "Al"]), "Min", "Al"),
    (pd.Categorical(["low", "high"], ["low", "high"], ordered=True), "Max", "high"),
    ([True, False, True], "Sum", 2),
    # numbers held as text, as they are written
    (["2024", "2025", "n/a"], "Max", "2025"), (["012", "007", None], "Min", "007"),
    (["9.50", "8.25"], "Max", "9.50"), (["320", "95", "978"], "Max", "978"),
    (["2024", "TBC"], "Min", "2024"),
    (CODES, "Max", "1004"), (CODES, "Min", "1001"),
    # as it is written, and the latest there is
    (DAYS, "Max", "01/06/2026"), (DAYS, "Min", "25/03/2026"),
    (["2026-04-03", "2026-12-01"], "Max", "2026-12-01"),
    ([], "First", None), ([], "Sum", 0),
])
def test_card_on_what_it_can_work_with(step, held, how, answer):
    value, _ctx = step("card", T(fee=held), column="fee", aggregation=how)
    assert value == answer or value == pytest.approx(answer)


def test_card_says_no_in_plain_words(step):
    for held, words in ((["Al", "Bo"], "'fee' is text, not numbers"),
                        (pd.to_datetime(["2026-04-03"]), "'fee' holds dates"),
                        ([dt.date(2026, 4, 3), 5], "fee")):
        with pytest.raises(ValueError, match=words) as stop:
            step("card", T(fee=held), column="fee")
        assert "dtype" not in str(stop.value)
    # 19910 or 19.91: only a person can tell, and it is not 978
    with pytest.raises(NotNumbers, match="can be read two ways: as 19910, or as 19.91"):
        step("card", T(fee=["19,910", "978"]), column="fee", aggregation="Max")
    with pytest.raises(NotNumbers, match="holds text among its numbers.*'n/a'"):
        step("card", T(fee=[5, "n/a", 7]), column="fee", aggregation="Max")
    with pytest.raises(DateOrderError, match="'04/25/2026'"):
        step("card", T(fee=["04/25/2026", "05/03/2026"]), column="fee",
             aggregation="Max")


# ---------------------------------------------------------------- Group By

@pytest.mark.parametrize("table, how, answer", [
    (SALES, "sum", [("N", 600), ("S", 285)]),
    (SALES, "max", [("N", 320), ("S", 190)]),
    (SALES, "min", [("N", 280), ("S", 95)]),
    (SALES, "mean", [("N", 300), ("S", 142.5)]),
    (MARKS, "sum", [("N", 1514.5), ("S", 285)]),
    (MARKS, "max", [("N", 1234.5), ("S", 190)]),
])
def test_group_by_stops_on_text_amounts(fixed, table, how, answer):
    assert rows(fixed("group_by", table, by="region", agg=how,
                      values="fee")) == answer
    # nothing chosen, and nothing but the amounts to choose
    assert rows(fixed("group_by", table, by="region", agg=how)) == answer


@pytest.mark.parametrize("fee, how, answer", [
    (["2024", "2025", "2023", "n/a"], "max", ["2025", "2023"]),
    (["012", "007", "101", "099"], "min", ["007", "099"]),
    # out of order as a whole, and right for each region
    (["320", "978", "20", "95"], "max", ["978", "95"]),
    (CODES, "max", ["1002A", "1004"]), (CODES, "min", ["1001", "1002"]),
])
def test_group_by_shows_the_largest_of_text_that_is_right(step, fee, how, answer):
    out, _ctx = step("group_by", T(region=["N", "N", "S", "S"], fee=fee),
                     by="region", agg=how, values="fee")
    assert cells(out["fee"]) == answer


def test_group_by_with_no_value_columns_takes_every_number(step):
    table = T(region=["N", "N", "S"], net=[D("1.10"), D("2.20"), D("3")],
              n=pd.array([1, None, 2], "Int64"), ok=[True, True, False],
              held=pd.Series([True, None, False], dtype=object),
              any=pd.Series([1, 2.5, 3], dtype=object), fee=["3", "4", "5"],
              name=["a", "b", "c"], took=pd.to_timedelta([1, 2, 3], unit="h"))
    out, ctx = step("group_by", table, by="region")
    assert list(out.columns) == ["region", "net", "n", "ok", "any"]
    assert rows(out) == [("N", D("3.30"), 1, 2, 3.5), ("S", D("3"), 2, 0, 3)]
    assert "'fee' (such as '3')" in ctx.logs[0] and "name" not in ctx.logs[0]
    with pytest.raises(ValueError, match="no columns of numbers"):
        step("group_by", table[["region", "name"]], by="region")


def test_group_by_keeps_blanks_as_one_group(step):
    for region in (["N", None, "", None], pd.Categorical(["N", None, "", None]),
                   ["N", " ", None, ""]):
        out, _ctx = step("group_by", T(region=region, n=[1, 2, 3, 4]), by="region")
        assert rows(out) == [("N", 1), (None, 9)]
    out, _ctx = step("group_by", T(region=["N", "", ""], n=[1, 2, 3]), by="region")
    assert rows(out) == [("", 5), ("N", 1)]


def test_group_by_takes_text_as_it_is_where_nothing_is_added_up(step):
    table = T(region=["N", "S", "S"], month=["Jan", "Jan", "Feb"],
              state=["320", None, "late"])
    for how in ("sum", "min", "max"):
        out, _ctx = step("group_by", table, by="region, month", agg=how, values="state")
        assert rows(out) == [("N", "Jan", "320"), ("S", "Feb", "late"), ("S", "Jan", None)]


@pytest.mark.parametrize("name, how, answer", [
    (["Bo", "Al", None, "Cy"], "max", [("N", "Bo"), ("S", "Cy")]),
    (["Bo", "Al", None, None], "min", [("N", "Al"), ("S", None)]),
    ([*DAYS, None], "max", [("N", "03/04/2026"), ("S", "01/06/2026")]),
    ([*DAYS, None], "min", [("N", "25/03/2026"), ("S", "01/06/2026")]),
    (["2026-04-03", "2026-12-01", "2026-01-01", ""], "max",
     [("N", "2026-12-01"), ("S", "2026-01-01")]),
])
def test_group_by_largest_of_names_and_dates(step, name, how, answer):
    for dtype in ("str", object, "category"):
        table = T(region=["N", "N", "S", "S"], name=pd.Series(name, dtype=dtype))
        out, _ctx = step("group_by", table, by="region", agg=how, values="name")
        assert rows(out) == answer
        if dtype != "category":
            assert out["name"].dtype == table["name"].dtype


def test_group_by_repeated_headings_and_no_rows(step):
    twins = pd.DataFrame([["N", 1, 10], ["N", 2, 20], ["S", 3, 30]],
                         columns=["region", "n", "n"])
    for values in ("", "n"):
        out, _ctx = step("group_by", twins, by="region", values=values)
        assert list(out.columns) == ["region", "n", "n"]
        assert rows(out) == [("N", 3, 30), ("S", 3, 30)]
    out, _ctx = step("group_by", twins, by="region", agg="count", values="region, n")
    assert list(out.columns) == ["region", "region_count", "n", "n"]
    assert rows(out) == [("N", 2, 2, 2), ("S", 1, 1, 1)]
    for empty in (SALES.iloc[:0], T(region=[], fee=[]).astype(object)):
        out, _ctx = step("group_by", empty, by="region")
        assert list(out.columns) == ["region", "fee"] and len(out) == 0
    named = T(region=["S", "N"], n=[1, 2]).rename_axis("region")
    assert rows(step("group_by", named, by="region")[0]) == [("N", 2), ("S", 1)]


@pytest.mark.parametrize("dtype", ["str", object, "category"])
@pytest.mark.parametrize("due, first, last, down", [
    (["25/03/2026", "TBC", "03/04/2026", None, "n/a", "01/06/2026"],
     "25/03/2026", "01/06/2026",
     ["01/06/2026", "03/04/2026", "25/03/2026", "TBC", "n/a", None]),
    (["2026-03-25", "TBC", "2026-04-03", None, "n/a", "2026-06-01"],
     "2026-03-25", "2026-06-01",
     ["2026-06-01", "2026-04-03", "2026-03-25", "TBC", "n/a", None]),
])
def test_dates_with_a_word_among_them_go_by_time(step, dtype, due, first, last, down):
    table = T(due=pd.Series(due, dtype=dtype), region=["N", "S", "N", "S", "S", "N"], n=1)
    for how, answer in (("Min", first), ("Max", last)):
        value, ctx = step("card", table, column="due", aggregation=how)
        assert value == answer and "such as 'TBC'" in ctx.losses[0]
        out, ctx = step("group_by", table, by="region", agg=how.lower(), values="due")
        assert rows(out) == [("N", answer), ("S", None)] and len(ctx.losses) == 1
    out, ctx = step("sort", table, by="due", descending=True)
    assert cells(out["due"]) == down
    assert ctx.losses[0].startswith("1 of 6 values in 'due' can't be read as a date")
    assert cells(step("sort", table, by="due")[0]["due"]) == down[2::-1] + down[3:]
    window = dict(order_by="due", output_column="x")
    out, ctx = step("window_function", table, function="rank", **window)
    assert cells(out["x"]) == [1, None, 2, None, None, 3] and len(ctx.losses) == 1
    out, ctx = step("window_function", table, function="cummax", value_column="due", **window)
    assert cells(out["x"]) == [due[0], None, due[2], None, None, due[5]]
    assert len(ctx.losses) == 1


# -------------------------------------------------------------------- Sort

@pytest.mark.parametrize("held, down, answer", [
    (["190", "95", "320", "280"], True, [320, 280, 190, 95]),
    (["1", "10", "11", "2"], False, [1, 2, 10, 11]),
    (["1250", "990", "2400", "85", "310"], True, [2400, 1250, 990, 310, 85]),
    (["£9.00", "£1,200", "£250"], True, [1200, 250, 9]),
    (["19,910", "978.50", None], True, [19910, 978.5, None]),
])
def test_sort_stops_where_the_alphabet_is_not_the_order(step, fixed, held, down, answer):
    table = T(fee=held)
    assert cells(fixed("sort", table, by="fee", descending=down)["fee"]) == answer
    # the way out for codes: the order there was
    out, _ctx = step("sort", table, by="fee", descending=down,
                     text_numbers="sort as text")
    pd.testing.assert_frame_equal(
        out, table.sort_values("fee", ascending=not down, kind="stable"))


@pytest.mark.parametrize("held, answer", [
    (["4100", "4000", "4010"], ["4000", "4010", "4100"]),       # one width
    (["Bo", None, "Al"], ["Al", "Bo", None]),
    (["2", "1", "Hall"], ["1", "2", "Hall"]),
    (CODES, ["1001", "1002", "1002A", "1004"]),
    (["2026-04-03", "2025-12-01"], ["2025-12-01", "2026-04-03"]),
    (["01/06/2026", "n/a", "25/03/2026", "03/04/2026"], [*DAYS, "n/a"]),
    (pd.Categorical(["10", "9", "8"], ["8", "9", "10"], ordered=True), ["8", "9", "10"]),
    (pd.Categorical(["10", "9", "8"], ["8", "9", "10"]), ["8", "9", "10"]),
])
def test_sort_goes_on_with_words_codes_and_dates(step, held, answer):
    out, ctx = step("sort", T(at=held), by="at")
    assert cells(out["at"]) == answer
    assert not ctx.losses or "n/a" in held


@pytest.mark.parametrize("dtype", [object, "str", "string", "category"])
@pytest.mark.parametrize("held, down, answer, text", [
    (["1200", "320", "7", "95", "TBC"], False, [7, 95, 320, 1200, None],
     ["1200", "320", "7", "95", "TBC"]),
    (["£320", "TBC", "£1,200", "£95"], True, [1200, 320, 95, None],
     ["£95", "£320", "£1,200", "TBC"]),
    (["10", "9", "Hall"], False, [9, 10, None], ["10", "9", "Hall"]),
])
def test_sort_stops_at_a_word_among_amounts(step, fixed, dtype, held, down, answer, text):
    table = T(fee=pd.Series(held, dtype=dtype))
    with pytest.raises(NotNumbers, match='Or choose "sort as text"') as stop:
        step("sort", table, by="fee", descending=down)
    assert stop.value.fix["params"]["on_error"] == "set missing"
    assert cells(fixed("sort", table, by="fee", descending=down)["fee"]) == answer
    out, ctx = step("sort", table, by="fee", descending=down,
                    text_numbers="sort as text")
    assert cells(out["fee"]) == text and not ctx.losses
    # the first column leaves nothing for it to settle
    alone = table.assign(id=range(len(table)))
    assert cells(step("sort", alone, by="id, fee")[0]["fee"]) == held
    window = dict(function="rank", order_by="fee", output_column="x")
    with pytest.raises(NotNumbers) as stop:
        step("window_function", table, **window)
    assert "sort as text" not in str(stop.value)    # it has no such setting
    assert cells(fixed("window_function", table, **window)["x"]).count(None) == 1


def test_a_house_number_among_numbers_is_said(step):
    table = T(no=["9", "10A", "10"])
    out, ctx = step("sort", table, by="no")
    assert cells(out["no"]) == ["10", "10A", "9"]
    assert "goes by the alphabet, with 10 before 9" in ctx.losses[0]
    out, ctx = step("window_function", table, function="rank", order_by="no",
                    output_column="x")
    assert cells(out["x"]) == [3, 2, 1] and len(ctx.losses) == 1


def test_sort_by_several_and_without_an_order(step):
    table = T(due=["03/04/2026", "25/03/2026", "03/04/2026"], n=[2, 5, 1]).rename_axis("n")
    out, _ctx = step("sort", table, by="due, n")
    assert rows(out) == [("25/03/2026", 5), ("03/04/2026", 1), ("03/04/2026", 2)]
    assert list(out.index) == [1, 2, 0] and out.index.name == "n"
    with using("month"):
        assert cells(step("sort", T(due=["12/04/2026", "03/25/2026", "04/05/2026"]),
                          by="due")[0]["due"]) == ["03/25/2026", "04/05/2026", "12/04/2026"]
    # the first column leaves nothing for the second to settle
    table = T(id=[3, 1, 2], fee=["95", "320", "7"])
    assert cells(step("sort", table, by="id, fee")[0]["id"]) == [1, 2, 3]
    mixed = T(code=[1, "x", None])
    with pytest.raises(NotNumbers, match="'code' holds text among its numbers"):
        step("sort", mixed, by="code")
    out, _ctx = step("sort", mixed, by="code", text_numbers="sort as text")
    assert cells(out["code"]) == [1, "x", None]


# ------------------------------------------------------ Statistics, Profile

def test_statistics_counts_every_number_and_names_what_it_leaves_out(step):
    table = T(n=[1, 2, 3], net=[D("1.5"), D("2.5"), D("3.5")], fee=["3", "4", "5"],
              due=DAYS, name=["a", "b", "c"], day=[dt.date(2026, 4, d) for d in (1, 2, 3)],
              at=pd.to_datetime(["2026-04-01", "2026-04-02", "2026-04-03"]).tz_localize("Europe/London"))
    out, ctx = step("statistics", table)
    assert list(out.columns) == ["statistic", "n", "net", "day", "at"]
    line = out.set_index("statistic")
    assert line.loc["mean", "net"] == 2.5 and line.loc["std", "net"] == 1
    assert line.loc["max", "day"] == pd.Timestamp("2026-04-03")
    assert str(line.loc["max", "at"]) == "2026-04-03 00:00:00+01:00"
    [said] = [text for text in ctx.logs if "Convert Types" in text]
    assert "'fee' (such as '3'), 'due' (such as '25/03/2026')" in said and "name" not in said
    out, ctx = step("statistics", table, include="all")
    assert out.set_index("statistic").loc["unique", "fee"] == 3
    assert "without a mean" in ctx.logs[0]


def test_profile_of_decimals_and_repeated_headings(step):
    table = pd.DataFrame([[D("1.5"), "x"], [D("2.5"), "y"]], columns=["n", "n"])
    out = step("data_profile", table)[0]["profile"]
    assert cells(out["column"]) == ["n", "n"] and cells(out["mean"]) == [2.0, None]
    out = step("data_profile", T(a=[1], b=[2]), columns="b, a")[0]["profile"]
    assert rows(out[["column", "mean"]]) == [("b", 2), ("a", 1)]


# --------------------------------------------------------- Window Function

def test_window_goes_by_the_day_of_text_dates(step):
    table = T(due=[DAYS[2], DAYS[0], DAYS[1]], n=[100, 1, 10], who=["a", "a", "b"])
    def made(**settings):
        out, _ctx = step("window_function", table, order_by="due", output_column="x", **settings)
        assert list(out["due"]) == list(table["due"])
        return cells(out["x"])
    assert made(function="cumsum", value_column="n") == [111, 1, 11]
    assert made(function="rank") == [3, 1, 2]
    assert made(function="cummax", value_column="due") == [DAYS[2], DAYS[0], DAYS[1]]
    assert made(function="cummin", value_column="due", partition_by="who") == [
        DAYS[0], DAYS[0], DAYS[1]]
    assert made(function="cummax", value_column="who", partition_by="n") == ["a", "a", "b"]
    with pytest.raises(NotNumbers, match="'code' holds text among its numbers"):
        step("window_function", T(code=[1, "x"]), order_by="code")


def test_window_on_numbers_held_as_text(step, fixed):
    table = T(who=["a", "a", "b", "b"], year=["2025", "2024", "2023", "n/a"],
              fee=["320", "978", "20", "95"], n=[1, 3, 2, 2])
    def made(**settings):
        return cells(step("window_function", table, output_column="x", **settings)[0]["x"])
    assert made(function="rank", order_by="year") == [3, 2, 1, 4]
    assert made(function="cummax", value_column="year") == ["2025"] * 3 + [None]
    # out of order as a whole, and right for each one's rows
    assert made(function="cummax", value_column="fee", partition_by="who") == [
        "320", "978", "20", "95"]
    assert made(function="row_number", order_by="fee", partition_by="who") == [1, 2, 1, 2]
    # a share is the same in any order
    assert made(function="pct_of_partition", value_column="n", order_by="fee",
                partition_by="who") == [.25, .75, .5, .5]
    out = fixed("window_function", table, function="rank", order_by="fee", output_column="x")
    assert cells(out["x"]) == [3, 4, 1, 2]
    out = fixed("window_function", table, function="cummax", value_column="fee",
                order_by="n", output_column="x")
    assert cells(out["x"]) == [320, 978, 320, 320]


def test_window_largest_so_far_of_a_category(step):
    sizes = ["low", "high", "mid", "low"]
    for ordered, answer in ((True, ["low", "high", "high", "high"]),
                            (False, ["low", "low", "mid", "mid"])):
        table = T(size=pd.Categorical(sizes, ["low", "mid", "high"], ordered=ordered))
        out, _ctx = step("window_function", table, function="cummax",
                         value_column="size", output_column="x")
        assert cells(out["x"]) == answer


# -------------------------------------------------------------- Expression

@pytest.mark.parametrize("formula, amount, cost, answer", [
    ("m = amount - cost", ["320", "1,250.50"], [20, 50], [300, 1200.5]),
    ("m = amount * 2", ["320", "95"], [0, 0], [640, 190]),
    ("m = amount > 100", ["320", "95"], [0, 0], [True, False]),
    ("m = cost / `amount`", ["4", "5"], [20, 50], [5, 10]),
])
def test_expression_stops_on_text_amounts(fixed, formula, amount, cost, answer):
    table = T(amount=amount, cost=cost)
    assert cells(fixed("expression", table, expressions=formula)["m"]) == answer


def test_expression_names_the_column_at_fault(step):
    table = T(amount=["320", "95"], cost=["20", "5"], code=["1", "2"], name=["a", "b"], n=[1, 2])
    with pytest.raises(NotNumbers) as stop:
        step("expression", table, expressions="m = n * cost + n")
    assert stop.value.column == "cost"
    with pytest.raises(ValueError, match="line 2: 'name - 1' needs numbers, and name holds text"):
        step("expression", table, expressions="a = n\nb = name - 1")
    with pytest.raises(NotNumbers) as stop:     # no step in front has this one
        step("expression", table, expressions="a = code\nb = a - 1")
    assert stop.value.fix is None
    out, _ctx = step("expression", table, expressions="m = amount + name")
    assert cells(out["m"]) == ["320a", "95b"]


@pytest.mark.parametrize("nothing", [NAN, None, ""])
def test_expression_on_a_column_with_nothing_in_it(step, nothing):
    table = T(amount=pd.Series([nothing, nothing], dtype=object), n=[1, 2])
    out, _ctx = step("expression", table,
                     expressions="m = amount - n\nbig = amount > 5")
    assert cells(out["m"]) == [None, None] and cells(out["big"]) == [False, False]


# -------------------------------------------------------------- Diff Tables

def diff(step, old, new, **settings):
    out, ctx = step("diff_tables", {"old": old, "new": new},
                    **{"keys": "id", **settings})
    return {port: rows(table) for port, table in out.items()}, ctx


def test_diff_sees_every_digit_and_no_rounding(step):
    big = 9007199254740993
    old = T(id=[1, 2, 3], acct=[big, 5, 6], rate=[0.1 + 0.2, 1.5, 2.0])
    new = T(id=[3, 2, 1], acct=[6, 5, big - 1], rate=[2.01, 1.5, 0.3])
    out, _ctx = step("diff_tables", {"old": old, "new": new}, keys="id")
    assert list(out["changed"].columns) == ["id", "acct__old", "acct__new", "rate__old",
                                            "rate__new", "_changed"]
    # whole numbers stay whole, in the old table's order
    assert rows(out["changed"]) == [(1, big, big - 1, 0.1 + 0.2, 0.3, "acct"),
                                    (3, 6, 6, 2.0, 2.01, "rate")]
    assert rows(out["unchanged"]) == [(2, 5, 1.5)]
    assert rows(out["summary"]) == [(0, 0, 2, 1)]
    # half a penny on a million is a change, however long the number
    out, _ctx = diff(step, T(id=[1], n=[1e12]), T(id=[1], n=[1e12 + 0.01]))
    assert out["summary"] == [(0, 0, 1, 0)]


def test_diff_takes_a_blank_for_a_blank(step):
    old = T(id=[1, 2, None], n=pd.array([None, 5, 7], "Int64"), t=["", None, "x"])
    new = T(id=[None, 1, 2], n=[7.0, NAN, NAN], t=["x", None, " "])
    out, _ctx = diff(step, old, new)
    assert out["changed"] == [(2, 5, None, None, " ", "n")]
    assert out["summary"] == [(0, 0, 1, 2)]


def test_diff_stops_on_text_against_numbers_and_says_which_table(step):
    old, new = T(id=[1, 2, 3], n=[1, 2, 3]), T(id=["1", "2", "4"], n=[1, 2, 3])
    with pytest.raises(KeysDiffer, match="new table") as stop:
        diff(step, old, new)
    assert stop.value.fix["port"] == "new"
    new = T(id=[1, 2, 3], n=["1", "1,250.50", "3"])
    for pair, side in (((old, new), "new"), ((new, old), "old")):
        with pytest.raises(NotNumbers, match=f"text in the {side} one") as stop:
            diff(step, *pair)
        assert stop.value.fix["port"] == side
    # words among real numbers are cells like any other
    was, now = ([pd.Series([1, word], dtype=object) for word in ("n/a", "TBC")])
    out, _ctx = diff(step, T(id=[1, 2], n=was), T(id=[1, 2], n=now))
    assert out["changed"] == [(2, "n/a", "TBC", "n")]


def test_diff_reads_text_dates_beside_real_ones(step):
    real = pd.to_datetime(["2026-04-03", "2026-04-25"])
    for held in (["03/04/2026", "26/04/2026"], [dt.date(2026, 4, 3), dt.date(2026, 4, 26)]):
        out, _ctx = diff(step, T(id=[1, 2], due=real), T(id=[1, 2], due=held))
        assert [row[0] for row in out["changed"]] == [2]
    with pytest.raises(DateOrderError) as stop:
        diff(step, T(id=[1], due=real[:1]), T(id=[1], due=["04/25/2026"]))
    assert stop.value.fix["port"] == "new"
    _out, ctx = diff(step, T(id=[1, 2], due=[real[0], None]), T(id=[1, 2], due=["03/04/2026", "TBC"]))
    assert "TBC" in ctx.losses[0]
    # both text: compared as they are written
    out, _ctx = diff(step, T(id=[1], due=["03/04/2026"]), T(id=[1], due=["2026-04-03"]))
    assert out["summary"] == [(0, 0, 1, 0)]


def test_diff_headings_and_no_rows(step):
    old = T(id=[1], n=[1], gone=[1])
    out, ctx = diff(step, old, T(id=[1], n=[1], extra=[1]))
    assert out["summary"] == [(0, 0, 0, 1)]
    assert any("gone" in line for line in ctx.logs) and any("extra" in line for line in ctx.logs)
    twins = pd.DataFrame([[1, 1, 2]], columns=["id", "n", "n"])
    with pytest.raises(ValueError, match="old table: 2 columns are called 'n'"):
        diff(step, twins, T(id=[1], n=[1]))
    out, _ctx = diff(step, old.iloc[:0], T(id=[1], n=[1], gone=[1]))
    assert out["summary"] == [(1, 0, 0, 0)]
    out, _ctx = diff(step, old.iloc[:0], old.iloc[:0])
    assert out["summary"] == [(0, 0, 0, 0)]


def test_diff_says_what_text_and_numbers_in_one_key_cost(step):
    old = T(id=pd.Series([1, "2", "x"], dtype=object), n=[1, 2, 3])
    new = T(id=pd.Series([1, 2, "x"], dtype=object), n=[1, 2, 3])
    out, ctx = diff(step, old, new)
    assert out["summary"] == [(1, 1, 0, 2)]
    assert any(line.startswith("1 more rows would match") for line in ctx.logs)
    out, ctx = diff(step, new.iloc[:2].astype({"id": "int64"}), old.iloc[:2])
    assert out["summary"] == [(1, 1, 0, 1)]
    assert any(line.startswith("1 more rows would match") for line in ctx.logs)


@pytest.mark.parametrize("cells_", [[True, False, True], [True, None, False],
                                    pd.array([True, None, False], "boolean")])
def test_statistics_take_no_average_of_true_and_false(step, cells_):
    given = pd.DataFrame({"b": cells_, "n": [1, 2, 3]})
    result, _ = step("statistics", given, include="all")
    table = result if isinstance(result, pd.DataFrame) else next(
        iter(result.values()))
    line = table.set_index("statistic")
    assert line.loc["mean", "n"] == 2
    assert "b" not in line or pd.isna(line.loc["mean", "b"])


def test_the_latest_date_on_a_sparkline_card_says_what_it_left_out(registry):
    spec = registry.get("flograph.viz.sparkline_card")
    ctx = FakeContext({**spec.default_params(), "column": "d",
                       "aggregation": "Max"})
    compile_run(spec.source, "s")(ctx, table=T(
        d=["03/04/2026", "TBC", "25/01/2026"]))
    assert any("'TBC'" in line for line in ctx.losses)
