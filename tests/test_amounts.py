"""Numbers held as text: how they are read (core/amounts.py), and the step
that turns them into numbers, Convert Types."""
import datetime as dt
from decimal import Decimal as D

import numpy as np
import pandas as pd
import pytest

from flograph.core import amounts, dates, infographic, status_cards, svgplot
from flograph.core.amounts import Marks, NotNumbers
from flograph.core.controls import (as_iso_date, multi_values, reduce_bound,
                                    values_from_source)
from flograph.core.losses import no_examples
from flograph.core.script import compile_run
from flograph.core.sheet import evaluate_sheet, parse_sheet

from tests.conftest import FakeContext


@pytest.fixture
def convert(registry):
    """Convert Types on a table, or on cells as the column 'revenue'."""
    spec = registry.get("flograph.transform.convert_types")
    run = compile_run(spec.source, "test-convert")

    def go(cells, ctx=None, **params):
        table = cells if isinstance(cells, pd.DataFrame) \
            else pd.DataFrame({"revenue": cells})
        ctx = ctx or FakeContext()
        ctx.params = {**spec.default_params(), "columns": "revenue", **params}
        return run(ctx, table=table)
    return go


# ------------------------------------------------------------- one cell

@pytest.mark.parametrize("text, number", [
    ("320", 320), (" -12.5 ", -12.5), ("1,234.50", 1234.5), ("1,250", 1250),
    ("9,50", 9.5), ("1.250,25", 1250.25), ("1.250", 1.25), ("0,950", 0.95),
    ("1.234.567", 1234567), ("1,234,567", 1234567), ("12,34,567", 1234567),
    ("1 234,5", 1234.5), ("1\u00a0234", 1234), ("1'234.50", 1234.5),
    ("£1,234.50", 1234.5), ("-£45", -45), ("£-45", -45), ("(45)", -45),
    ("(£1,200)", -1200), ("\u221245", -45), ("280,00 €", 280), ("12%", 0.12),
    ("1e3", 1000), (7, 7), (2.5, 2.5),
    ("1,2,3", None), ("12,34", 12.34), ("1,23,45", None), ("5£5", None),
    ("£1.2m", None), ("12 kg", None), ("n/a", None), ("", None), ("£", None),
    ("inf", None), ("1e999", None), ("2026-01-02", None), (None, None), (True, None),
    (float("nan"), None)])
def test_one_cell(text, number):
    assert amounts.cell(text) == number


# ------------------------------------------------------ what a column holds

#: cells, kind, the total worked by hand (None: a person has to look)
SHAPES = [
    (["320", "280", "190", "95"], "plain", 885),
    ([" 320", "280 ", "-12.5"], "plain", 587.5),
    (["1,234.50", "280", "190", "95"], "marked", 1799.5),
    (["£1,200", "£280", "£190", "£95"], "marked", 1765),
    (["(45)", "280", "190", "95"], "marked", 520),
    (["1 234", "280"], "marked", 1514),
    (["12%", "8%", "80%"], "marked", 1),
    (["1.234,56", "280,00", "190,00", "95,00"], "marked", 1799.56),
    (["1.250", "280,50"], "marked", 1530.5),
    (["1'234.50", "10"], "marked", 1244.5),
    (["¥1,200", "¥95"], "marked", 1295),
    (["320", "n/a", "190", "95"], "mixed", 605),
    (["£1,200", "TBC", "TBC", "£95"], "mixed", 1295),
    (["320", "", None, "285"], "plain", 605),
    ([320, "280", 190.0, "95"], "plain", 885),
]


@pytest.mark.parametrize("cells, kind, total", SHAPES)
@pytest.mark.parametrize("dtype", [object, "str", "string", "category"])
def test_a_column_is_read_as_a_whole(cells, kind, total, dtype):
    if dtype != object and any(isinstance(c, (int, float)) for c in cells):
        dtype = object
    series = pd.Series(cells, dtype=dtype, index=[7] * len(cells))
    look = amounts.look(series)
    assert look.kind == kind
    out = amounts.read(series, look.marks)
    assert out.sum() == pytest.approx(total)
    assert list(out.index) == [7] * len(cells)


@pytest.mark.parametrize("cells, kind", [
    (["Ann", "Bob"], "words"), (["2026-01-02", "2026-03-04"], "words"),
    (["7 High St", "9", "Low Rd", "Mill Ln"], "words"),
    ([], "empty"), ([None, None], "empty"), (["", "  "], "empty"),
    ([1, 2.5], "numbers"), ([D("1.5"), None], "numbers"),
    ([True, False], "numbers")])
def test_what_a_column_holds(cells, kind):
    assert amounts.look(pd.Series(cells, dtype=object)).kind == kind


def test_the_offered_step_converts_what_it_was_offered_for(convert):
    for cells, kind, total in SHAPES:
        with pytest.raises(NotNumbers) as stop:
            amounts.amounts(pd.Series(cells), "revenue", "sum")
        fix = stop.value.fix
        assert fix["type_id"] == "flograph.transform.convert_types"
        out = convert(cells, **fix["params"])["revenue"]
        assert out.sum() == pytest.approx(total), cells
        assert out.dtype == ("Int64" if total % 1 == 0 and not any(
            mark in cell for cell in cells if isinstance(cell, str)
            for mark in ".%")
            else float), cells
    for name in ("Sales, net", 2024, " a "):        # headings, too
        table = pd.DataFrame({name: ["£1,200", "£95"], "x": ["1", "2"]})
        with pytest.raises(NotNumbers) as stop:
            amounts.ready(table, [name], "sum")
        out = convert(table, **stop.value.fix["params"])
        assert out[name].sum() == 1295 and out["x"].tolist() == ["1", "2"]


@pytest.mark.parametrize("cells, to, kept", [
    (["9007199254740993", "9007199254740995", "95"], "int",
     [9007199254740993, 9007199254740995, 95]),
    (["9,007,199,254,740,993", "5"], "int", [9007199254740993, 5]),
    (["-9223372036854775807", "5"], "int", [-9223372036854775807, 5]),
    (["1,200", "\u00a35", "n/a"], "int", [1200, 5, None]),
    ([2001.0, "2002", 7], "int", [2001, 2002, 7]),
    (["0", "10", "200"], "int", [0, 10, 200]),
    ([1.5, "2,000", "\u00a37"], "float", [1.5, 2000, 7]),
    (["1,234.00", "95"], "float", [1234, 95]),      # pennies may follow
    (["0.50", "00.75", "1e-3"], "float", [.5, .75, .001]),
    (["1.234,50", "9"], "float", [1234.5, 9]),
    (["5%", "100%"], "float", [.05, 1])])
def test_the_offer_keeps_every_number(convert, cells, to, kept):
    with pytest.raises(NotNumbers) as stop:
        amounts.amounts(pd.Series(cells, dtype=object), "revenue", "sum")
    fix = stop.value.fix["params"]
    assert fix["to"] == to
    assert ('Target type "int"' in str(stop.value)) == (to == "int")
    out = convert(cells, **fix)["revenue"]
    assert [None if pd.isna(n) else n for n in out] == kept


@pytest.mark.parametrize("how", ["sum", "max", "sort"])
@pytest.mark.parametrize("cells, said", [
    (["7", "0012", "100"], "'0012' would become 12"),
    (["\u00a37", "007", "100"], "'007' would become 7"),
    (["7", "1E5", "20"], "'1E5' would become 100000"),
    (["7", "99999999999999999999", "10"], "'99999999999999999999' would "),
    (["7.5", "9007199254740993", "10"],
     "'9007199254740993' would become 9007199254740992")])
def test_no_click_for_codes_and_long_numbers(cells, said, how):
    column = pd.Series(cells, dtype=object)
    with pytest.raises(NotNumbers) as stop:
        amounts.in_order(column, "part") if how == "sort" \
            else amounts.amounts(column, "part", how)
    words = str(stop.value)
    assert stop.value.fix is None and said in words and "'part'" in words
    assert "put a Convert Types step in front" in words


def test_the_message_names_the_column_a_cell_and_the_setting():
    def said(cells, how="sum"):
        with pytest.raises(NotNumbers) as stop:
            amounts.amounts(pd.Series(cells), "revenue", how)
        return str(stop.value), stop.value.fix

    assert said(["£1,234.50", "280"])[0] == (
        "'revenue' is text, not numbers, such as '£1,234.50'. Put a Convert "
        "Types step in front of this one, with Thousands mark \",\".")
    # A decimal point will do for these.
    for cell in ("(45)", "12%"):
        words, fix = said([cell, "280"])
        assert "Decimal" not in words and fix["params"]["decimal"] == "."
    # Real numbers with a word among them: the word is what to show.
    words, fix = said(pd.Series([5, "n/a", 7], dtype=object), "max")
    assert words.startswith("'revenue' holds text among its numbers. 1 of 3 "
                            "cells can't be read as a number ('n/a').")
    assert fix["params"]["on_error"] == "set missing"
    # 12% is no 12 afterwards, and a setting such as "over 50" has to follow.
    for cells in (["12%", "50%"], ["280", "12%"], ["12%", "8%", "n/a"]):
        words, fix = said(cells)
        assert words.endswith("'12%' becomes 0.12 there.")
        assert fix["label"] == "Read 12% as 0.12"
    assert said(["280", "95"])[1]["label"] == "Put Convert Types in front"
    # A cell with a figure in it is not for a click to throw away.
    words, fix = said(["£1.2m", "£280", "£190"])
    assert "'£1.2m'" in words and "Put it right first" in words
    assert fix is None
    words, fix = said(["Ann", "Bob"])
    assert "can't be added up" in words and "Choose count" in words
    assert fix is None


def test_two_ways_to_read_a_cell_are_two_buttons():
    def said(cells, how="sum"):
        with pytest.raises(NotNumbers) as stop:
            amounts.amounts(pd.Series(cells), "revenue", how)
        return stop.value

    why = said(["19,910", "978"], "max")
    assert str(why) == (
        "'revenue' is text, not numbers, so '19,910' would come before '978'. "
        "'19,910' can be read two ways: as 19910, or as 19.91. There is a "
        "button for each, which puts a Convert Types step in front of this "
        "one.")
    one, two = why.fix, why.fix["or"]
    assert (one["label"], two["label"]) == (
        "Read 19,910 as 19910", "Read 19,910 as 19.91")
    assert one["port"] is None and "port" not in two
    for fix, want in ((one, [19910, 978]), (two, [19.91, 978])):
        assert fix["type_id"] == "flograph.transform.convert_types"
        assert fix["params"]["columns"] == "revenue"
        assert amounts.convert_types(pd.Series(["19,910", "978"]),
                                     fix["params"])[0].tolist() == want
    # In a log there is no button, so the settings are named.
    why.fix = None
    assert 'with Thousands mark "," it is 19910' in str(why)
    assert "button" not in str(why)
    # A click never throws an amount or the 0 of a code away.
    for cells in (["19,910", "£1.2m", "978"], ["007", "19,910"]):
        why = said(cells)
        assert why.fix is None and "button" not in str(why)
    why = said(["19,910", "n/a"])
    assert "leaves blank what can't be read" in str(why)
    assert why.fix["params"]["on_error"] == why.fix["or"]["params"][
        "on_error"] == "set missing"


def test_what_goes_through_as_it_is():
    for cells in ([1, 2], [1.5, None], [True, False],
                  pd.array([1, None], "Int64"), [D("1.5"), D("2")],
                  pd.to_timedelta([1, 2], "h")):
        series = pd.Series(cells)
        assert amounts.amounts(series, "n", "sum") is series
    names = pd.Series(["Ann", "Bob"])
    for how in ("count", "first", "last", "min", "max"):
        assert amounts.amounts(names, "n", how) is names
    sizes = pd.Series(pd.Categorical(["1", "2"], ordered=True))
    assert amounts.amounts(sizes, "n", "max") is sizes
    # pandas can't do these on Decimals by itself.
    assert amounts.amounts(pd.Series([D("1"), D("3")]), "n",
                           "std").std() == pytest.approx(2 ** .5)
    assert amounts.amounts(pd.Series([D("1"), 2.5], dtype=object), "n",
                           "sum").sum() == 3.5
    pa = pytest.importorskip("pyarrow")
    held = pd.Series([D(1), D(2)], dtype=pd.ArrowDtype(pa.decimal128(9, 0)))
    assert amounts.amounts(held, "n", "sum") is held
    assert amounts.amounts(held, "n", "mean").mean() == 1.5     # it was 2
    assert amounts.amounts(held, "n", "std").groupby(
        [1, 1]).std().tolist() == pytest.approx([.5 ** .5])
    with pytest.raises(NotNumbers, match="holds dates"):
        amounts.amounts(pd.Series(pd.to_datetime(["2026-01-01"])), "d", "sum")


@pytest.mark.parametrize("cells, least, most", [
    (["2025", "2024", None], "2024", "2025"), (["012", "007"], "007", "012"),
    (["9.50", "8.25"], "8.25", "9.50"), (["4010", "4000"], "4000", "4010"),
    (["£1,200", "£3,400"], "£1,200", "£3,400"),
    # nothing there is neither the smallest nor the largest
    (["2025", "n/a", "2024", " ", "-", "none", "nil"], "2024", "2025"),
    (pd.Categorical(["2025", "2024"], ["2025", "2024"]), "2024", "2025")])
def test_a_maximum_takes_text_the_alphabet_has_right(cells, least, most):
    for how, want in (("min", least), ("max", most)):
        # the largest so far, `code.cummax()`, goes the same way
        for asked in (how, "cum" + how):
            got = amounts.amounts(pd.Series(cells), "code", asked).dropna()
            assert getattr(got.astype(object), how)() == want


@pytest.mark.parametrize("cells", [
    ["95", "320"], ["9.50", "10.25"], ["19,910", "978"], [5, "7"],
    ["2024", "2025", "TBC"], ["2024", "-", "-", "n/a", "n/a", "none", "TBC"],
    pd.Categorical(["2", "10"], ["2", "10"])])
def test_a_maximum_stops_where_the_alphabet_is_wrong(cells):
    column = pd.Series(cells)
    for how in ("min", "max", "cummin", "cummax"):
        with pytest.raises(NotNumbers, match="'code'"):
            amounts.amounts(column, "code", how)


def test_the_largest_so_far_of_names_needs_no_numbers():
    names = pd.Series(["Hall", "Ayr", None])
    assert amounts.amounts(names, "who", "cummax") is names


def test_a_maximum_that_comes_out_right_goes_through():
    column = pd.Series(["95", "320", "978", "978", "TBC", "10"])
    groups = [1, 1, 2, 2, 3, 3]

    def largest(cells):
        return cells.groupby(groups).max()

    with pytest.raises(NotNumbers) as stop:
        amounts.amounts(column, "n", "max", work=largest)
    cells, right = stop.value.compared.answers(largest)
    assert cells.tolist() == ["95", "978", "TBC"]
    assert right.tolist() == [False, True, False]


def test_steps_that_read_plain_digits_go_on_doing_so():
    def plain(cells):
        ctx = FakeContext()
        return amounts.amounts(pd.Series(cells), "revenue", "sum", ctx,
                               plain=True), ctx.losses

    out, said = plain(["320", "280", None])
    assert out.sum() == 600 and not said
    out, said = plain(["320", "n/a", "190"])
    assert out.sum() == 510
    assert "1 of 3 values in 'revenue'" in said[0] and "'n/a'" in said[0]
    for cells in (["1,234.50", "280"], ["£5", "6"], ["5", "£1.2m"]):
        with pytest.raises(NotNumbers):
            plain(cells)


def test_ready_leaves_a_table_turned_round_alone():
    table = pd.DataFrame({"who": ["Ann", "Bob"], 5: ["7", "9"]})
    assert amounts.ready(table, [5], "sum", keys=["who"]) is table
    for more in ({"totals": True}, {"keys": []}):
        with pytest.raises(NotNumbers):
            amounts.ready(table, [5], "sum", **{"keys": ["who"], **more})
    twice = pd.concat([table, table])
    with pytest.raises(NotNumbers):
        amounts.ready(twice, [5], "sum", keys=["who"])
    out = amounts.ready(twice, [5], "sum", keys=["who"], plain=True)
    assert out[5].sum() == 32 and table[5].tolist() == ["7", "9"]
    # Two columns with one heading are both seen to.
    twins = pd.DataFrame([["1", "2"], ["3", "4"]], columns=["n", "n"])
    assert amounts.ready(twins, ["n"], "sum",
                         plain=True).sum().tolist() == [4, 6]


def test_order_stops_only_where_it_would_differ():
    for cells in (["1", "2", "10", "11"], ["95", "1,200"], ["(5)", "3", "-7"],
                  ["10", "9", "Hall"], ["1", "2", "10", "TBC", "n/a"],
                  ["£95", "£320", "TBC"], ["9", "10", "9 kg"],
                  ["95", "320", "1.2m"]):
        for dtype in (object, "str", "string", "category"):
            with pytest.raises(NotNumbers, match="would come before|text, not"):
                amounts.in_order(pd.Series(cells, dtype=dtype), "week")
    with pytest.raises(NotNumbers) as stop:
        amounts.in_order(pd.Series(["1", "2", "10", "11"]), "week")
    assert "'11' would come before '2'" in str(stop.value)
    assert stop.value.fix["params"]["columns"] == "week"
    for cells in (["4010", "4000", "4100"], ["Ann", "Bob"], ["1", "2", "3"],
                  ["2026-01-02", "2025-12-31"], ["2", "1", "Hall"], [2, 1],
                  [], [None], ["", "5"], ["1001", "1002A", "1002", "1004"],
                  ["Hall", "Ann", "Bob", "10", "9"]):
        amounts.in_order(pd.Series(cells, dtype=object), "code")
    amounts.in_order(pd.Series(pd.Categorical(
        ["2", "10"], ["2", "10"], ordered=True)), "size")
    # A category goes by its own order, whether or not it says so.
    amounts.in_order(pd.Series(pd.Categorical(["10", "2"], ["2", "10"])), "n")
    with pytest.raises(NotNumbers, match="'10' would come before '2'"):
        amounts.in_order(pd.Series(["10", "2"], dtype="category"), "n")


def test_a_date_among_text_and_an_endless_number_are_a_stop_too():
    for cells in (["320", dt.date(2026, 1, 2), "95"], ["1e999", "95", "320"]):
        for ask in (lambda column: amounts.in_order(column, "n"),
                    lambda column: amounts.amounts(column, "n", "max")):
            with pytest.raises(NotNumbers, match="'n'"):
                ask(pd.Series(cells, dtype=object))


CODES = ["1001", "1002", "1002A", "1004"]


@pytest.mark.parametrize("dtype", [object, "str", "string", "category"])
def test_codes_go_by_the_alphabet(dtype):
    codes = pd.Series([*CODES, None, "n/a"], dtype=dtype)
    assert amounts.look(codes).codes
    for how, want in (("min", "1001"), ("max", "1004")):
        for asked in (how, "cum" + how):
            got = amounts.amounts(codes, "code", asked).dropna().astype(object)
            assert getattr(got, how)() == want
    amounts.in_order(codes, "code")
    with pytest.raises(NotNumbers):         # they still have no total
        amounts.amounts(codes, "code", "sum")


@pytest.mark.parametrize("cells", [
    [*CODES, "TBC"], [*CODES, "99A"], ["12", "14A", "3"], ["9", "10", "9kg"],
    ["1001", "1002", "1.2m"], ["100", "200", "£1.2m"], ["100", "200", "3 kg"]])
def test_what_is_no_column_of_codes_still_stops(cells):
    with pytest.raises(NotNumbers):
        amounts.amounts(pd.Series(cells), "code", "max")


def test_rows_go_by_the_alphabet_of_codes_and_say_so():
    def rows(cells, **how):
        ctx = FakeContext()
        out = amounts.rows_in_order(pd.DataFrame({"no": cells}), ["no"],
                                    ctx=ctx, **how)
        return out[0].tolist(), ctx.losses

    assert rows(CODES[::-1]) == (CODES, [])     # the numbers' order as well
    house = ["9", "10A", "10"]
    order = ["10", "10A", "9"]
    line = ("'no' holds codes among its numbers, such as '10A', so it goes by "
            "the alphabet, with 10 before 9.")
    assert rows(house) == (order, [line])
    assert rows(house, as_text=False) == (
        order, [line + ' Choose "sort as text" if that is right.'])
    assert rows(house, as_text=True) == (order, [])
    assert no_examples(line).startswith("'no' holds codes among its numbers")
    assert "10A" not in no_examples(line)


def test_rows_in_order_stop_only_where_the_rows_would_differ():
    table = pd.DataFrame({"id": [2, 1, 3], "n": ["95", "320", "7"],
                          "g": [1, 1, 2]})
    def rows(*by, **how):
        return amounts.rows_in_order(table, by, **how).index.tolist()

    assert rows("id", "n") == [1, 0, 2]         # n has nothing to settle
    assert rows("n", as_text=True) == [1, 2, 0]
    for by in (["n"], ["g", "n"]):
        with pytest.raises(NotNumbers, match="'n' is text"):
            rows(*by)
    # each row in a group of its own is in order there
    assert rows("n", within=pd.Series([0, 1, 2])) == [1, 2, 0]
    # 2,500 may be 2.5, and then it comes before the 7
    table = pd.DataFrame({"g": [1, 1, 2, 2], "n": [7, "2,500", 9, " "]})
    with pytest.raises(NotNumbers, match="two ways"):
        rows("g", "n")


@pytest.mark.parametrize("cells", [
    ["£1,234.50", "£95", "(£3)", "TBC"], ["12%", "8.5 %", "7"],
    ["1.234,56", "9,50", "7"], ["1 234", "-5", ""]])
def test_a_text_is_read_once_however_often_it_stands_there(cells, monkeypatch):
    seen, digits = [], amounts._digits
    monkeypatch.setattr(amounts, "_digits",
                        lambda texts: seen.append(len(texts)) or digits(texts))

    def made(column):
        seen.clear()
        got = amounts.read(column, amounts.look(column).marks)
        return got.tolist(), sum(seen)

    few, work = made(pd.Series(cells))
    many, same = made(pd.Series(cells * 500))
    assert np.array_equal(many, few * 500, equal_nan=True)
    assert same == work


def test_value_columns_are_the_ones_with_numbers():
    table = pd.DataFrame({
        "region": ["N", "S"], "n": [1, 2], "d": [D("1.5"), D("2")],
        "ok": [True, False], "price": ["£5", "£6"], 7: [1.0, None],
        "when": pd.to_datetime(["2026-01-01", "2026-01-02"]),
        "may": pd.array([True, None], "boolean"),
        "held": pd.Series([True, None], dtype=object)})
    ctx = FakeContext()
    assert amounts.value_columns(table, ["n"], ctx) == ["d", 7]
    assert "'price' (such as '£5')" in ctx.logs[0]
    for other in ("region", "ok", "may", "held"):
        assert other not in ctx.logs[0]
    # for a step that always took true and false
    assert amounts.value_columns(table, ["n"], flags=True) == [
        "d", "ok", 7, "may"]


def test_whole_numbers_as_text():
    out = amounts.whole_text(pd.Series([1001.0, None, 1003.5], index=[3, 3, 3]))
    assert out.tolist() == ["1001", pd.NA, "1003.5"]
    mixed = pd.Series([1001.0, "A1", 5, None], dtype=object)
    assert amounts.whole_text(mixed).tolist() == ["1001", "A1", "5", pd.NA]
    assert amounts.whole_text(pd.Series([1.0, None]).astype(
        "category")).tolist() == ["1", pd.NA]
    assert amounts.whole_text(pd.Series([], dtype=float)).tolist() == []


def test_whole_numbers_keep_every_digit():
    long = pd.Series(["9007199254740993", None])
    assert amounts.read(long, whole=True).tolist() == [9007199254740993, pd.NA]


@pytest.mark.parametrize("dtype", ["Int64", "Float64", "int64[pyarrow]",
                                   "double[pyarrow]", "bool[pyarrow]"])
def test_other_kinds_of_number_column(dtype):
    pytest.importorskip("pyarrow")
    series = pd.Series([1, 0, 1], dtype=dtype)
    assert amounts.is_number(series)
    assert amounts.amounts(series, "n", "sum").sum() == 2
    assert amounts.read(series).tolist() == [1, 0, 1]


# ------------------------------------------------------ the single cells

def test_templates_read_marks():
    def total(*cells):
        return infographic.aggregate("sum", cells)

    assert total("1.234,56", "280,00", "190,00", "95,00") == 1799.56
    assert total("(45)", "280", "190", "95") == 520
    assert total("£1,200", "£280", "£190", "£95") == 1765
    assert total("1,234.50", "280", "190", "95") == 1799.5
    assert infographic.to_number("9,50") == 9.5
    # Shown beside its % sign, 12% stays 12.
    assert infographic.to_number("12%") == 12
    assert infographic.format_value("(1,200)", ",.0f") == "-1,200"


def test_cards_and_charts_read_plain_digits_only():
    for read in (svgplot.to_number, status_cards.to_float):
        assert read(" 85 ") == 85 and read("-1.5") == -1.5
        assert read("n/a") is None and read("") is None
        assert read("north") is None and read("2026-01-02") is None
    assert svgplot.to_number("£95") is None
    for text, want in (("£1,234.50", 'with Thousands mark ","'),
                       ("12%", "with Convert Types."),
                       ("(45)", '"(123) means -123" ticked'),
                       ("1,200", "it is 1200"), ("£1.2m", "Put it right")):
        with pytest.raises(NotNumbers) as stop:
            status_cards.to_float(text)
        assert str(stop.value).startswith(f"'{text}' is text, not a number")
        assert want in str(stop.value) and stop.value.fix is None
        with pytest.raises(NotNumbers, match="'sales' is text, not numbers"):
            status_cards.to_float(pd.DataFrame({"sales": [text]}))


@pytest.mark.parametrize("step, value", [
    ("goal_card", "1,234.50"), ("status_light", "12%"),
    ("plain_english_summary", "(45)")])
def test_the_card_steps_stop_at_marks_with_the_fix(registry, step, value):
    spec = registry.get(f"flograph.viz.{step}")
    run, ctx = compile_run(spec.source, step), FakeContext(
        spec.default_params())
    with pytest.raises(NotNumbers) as stop:
        run(ctx, value=pd.DataFrame({"sales": [value]}))
    fix = registry.get(stop.value.fix["type_id"])
    out = compile_run(fix.source, "fix")(
        FakeContext({**fix.default_params(), **stop.value.fix["params"]}),
        table=pd.DataFrame({"sales": [value]}))
    for good in (out, pd.DataFrame({"sales": ["85"]}), pd.Series(["85"]),
                 "85", 85):
        assert run(ctx, value=good)["html"]


def test_a_template_reads_a_table():
    rows = infographic.rows_from_frame(pd.DataFrame({
        "n": ["1.250", "250,00", None], "who": ["nan", None, "Ann"],
        "k": pd.array([20, 20, None], "Int64"), 7: [1.5, None, 2],
        "day": pd.to_datetime(["2026-01-01", None, None])}))
    # In a column with decimal commas the block and the total agree.
    assert infographic.format_value(rows[0]["n"], ",.0f") == "1,250"
    assert infographic.aggregate("sum", [r["n"] for r in rows]) == 1500
    # A blank is blank however it is held, and no label called nan.
    assert [r["who"] for r in rows] == ["nan", None, "Ann"]
    assert [rows[1][name] for name in ("7", "day")] == [None, None]
    assert rows[2]["k"] is None and rows[0]["k"] == 20
    ties = [{"v": v} for v in (10, 20, 20, 5, None)]
    assert infographic.per_row("rank", ties, "v") == [3, 1, 1, 4, None]


def test_a_wired_column_gives_its_largest_number():
    cells = ["320", "280", "190", "95"]
    for source in (cells, pd.Series(cells), pd.DataFrame({"n": cells})):
        assert reduce_bound(source, high=True) == 320
        assert reduce_bound(source, high=False) == 95
    for cells in (["£95", "£1,200"], ["1,200", "950"]):
        ctx = FakeContext()
        assert reduce_bound(pd.Series(cells, name="price"), True, ctx) is None
        assert "'price' is text, not numbers" in ctx.logs[0]
    days = ["2026-03-01", "2026-01-02"]
    assert reduce_bound(days, high=True) == "2026-03-01"
    assert reduce_bound(["", None], high=True) is None
    days = pd.Series(["25/04/2026", "03/05/2026"], name="due")
    assert as_iso_date(reduce_bound(days, high=True)) == "2026-05-03"
    assert as_iso_date(reduce_bound(days, high=False)) == "2026-04-25"
    ctx = FakeContext()
    with dates.using("month"):          # the control keeps its own limit
        assert reduce_bound(days, True, ctx) is None
    assert "'25/04/2026', which can't be month first" in ctx.logs[0]


def test_a_control_lists_a_year_as_a_year():
    years = [2026.0, None, 2025]
    for source in (years[::2], pd.Series(years), pd.Series(years, dtype=object),
                   pd.Series(years).astype("category"),
                   pd.DataFrame({"year": years})):
        assert values_from_source(source) == ["2025", "2026"]
    assert values_from_source(pd.Series([0.1, 2.5, None], dtype="float32")) \
        == values_from_source(pd.Series([0.1, 2.5])) == ["0.1", "2.5"]
    assert values_from_source(["2026.0", "b"]) == ["2026.0", "b"]   # text
    # an old tick keeps its place among them, and what it hands on
    assert multi_values('["gone", "2026.0", "2025.0"]', ["2025", "2026"]) \
        == ["2025.0", "2026.0", "gone"]


def test_a_countif_reads_what_is_typed():
    def count(cells, criterion):
        sheet = parse_sheet({"version": 2, "columns": [
            {"name": "n"}, {"name": "how"}], "rows": [
            [cell, f"=COUNTIF([n],{criterion})" if at == 0 else ""]
            for at, cell in enumerate(cells)]})
        return evaluate_sheet(sheet).values[0][1]

    for criterion in ('">1,000"', '">£1,000"', '">1000"'):
        assert count(["1500", "250"], criterion) == 1
        assert count(["Open", "closed"], criterion) == 0
    assert count(["1000", "1,000", "250"], "1000") == 2
    # as before: a cell with 007 in it is 7 to the sheet, and 12_3 is 123
    for typed in ("007", "12_3", "nan", "50%", "1e3"):
        assert count([typed, "x"], f'"{typed}"') == 1


# --------------------------------------------------------- Convert Types

def test_convert_says_what_it_left_blank(convert):
    ctx = FakeContext()
    out = convert(["1,234.50", "280", "190", "95"], ctx,
                  on_error="set missing")
    assert out["revenue"].sum() == 565
    assert ctx.losses == [
        "1 of 4 values in 'revenue' can't be read as numbers and was left "
        "blank, such as '1,234.50'. Choose Thousands mark \",\"."]
    ctx = FakeContext()
    convert(["5", None, " "], ctx, on_error="set missing")
    assert not ctx.losses


@pytest.mark.parametrize("cells, params, said", [
    (["£1,200", "5"], {}, "'£1,200'. Choose Thousands mark \",\"."),
    (["(45)", "5"], {}, "'(45)'. Tick \"(123) means -123\"."),
    (["1.234,56", "280,00"], {"thousands": ","},
     "Choose Decimal mark \",\" and Thousands mark \".\"."),
    (["1,2,3"], {"thousands": ","}, "'1,2,3'. Put it right first."),
    (["9,50", "3.5"], {"thousands": ","}, "Choose Decimal mark \",\"."),
    (["1,200", "950"], {}, "can be read two ways"),
    (["1.234", "5"], {"decimal": ","}, "can be read two ways"),
    (["12.5", "3"], {"to": "int"}, "not whole, such as '12.5'"),
    (["99999999999999999999"], {"to": "int"}, "too long for int"),
    (["maybe"], {"to": "bool"}, "Add the words to True words"),
    (["z"], {"to": "category", "categories": "a, b"}, "to Category order"),
    (["soon"], {"to": "datetime"}, "can't be read as dates, such as 'soon'"),
])
def test_convert_stops_and_says_what_to_change(convert, cells, params, said):
    with pytest.raises(ValueError) as stop:
        convert(cells, **params)
    assert "'revenue'" in str(stop.value) and said in str(stop.value)
    assert type(stop.value).plain


def test_convert_with_the_marks_set(convert):
    def total(cells, **params):
        return convert(cells, **params)["revenue"].sum()

    assert total(["£1,234.50", "280"], thousands=",") == 1514.5
    assert total(["1.234,56", "280,00"], decimal=",", thousands=".") == 1514.56
    assert total(["9,50", "3.5"], decimal=",") == 13
    assert total([320, "280", 190.0, "95"], to="int") == 885
    assert total([D("320"), D("280")], to="int") == 600
    assert total(["£", "5"]) == 5               # nothing but a sign: a blank
    assert convert(["9007199254740993", None],
                   to="int")["revenue"][0] == 9007199254740993


def test_convert_takes_a_heading_with_a_comma(convert):
    table = pd.DataFrame([["5", "a", "6"]], columns=["Sales, net", "x", 2024])
    out = convert(table, columns="Sales, net")
    assert out["Sales, net"].tolist() == [5] and out["x"].tolist() == ["a"]
    out = convert(table, columns='"Sales, net", 2024')
    assert out.dtypes.astype(str).tolist()[::2] == ["float64", "float64"]
    twins = pd.DataFrame([["1", "2"]], columns=["n", "n"])
    assert convert(twins, columns="n").iloc[0].tolist() == [1, 2]
    with pytest.raises(ValueError, match="no columns listed"):
        convert(table, columns=" ")


@pytest.mark.parametrize("target", ["float", "int", "string", "datetime",
                                    "bool", "category"])
def test_convert_nothing_to_convert(convert, target):
    for cells in (pd.Series([], dtype=object), pd.Series([None, None]),
                  pd.Series([None, None], dtype="str", index=[4, 4])):
        out = convert(pd.DataFrame({"revenue": cells}), to=target)
        assert out["revenue"].isna().all()
        assert list(out.index) == list(cells.index)


def test_convert_to_text_and_categories(convert):
    out = convert([1001.0, None], to="string")["revenue"]
    assert out.tolist() == ["1001", pd.NA]
    out = convert([2.0, 1.0, None], to="category", categories="1, 2",
                  ordered=True)["revenue"]
    assert out.cat.codes.tolist() == [1, 0, -1]
    with pytest.raises(ValueError, match="such as '3'"):
        convert([1.0, 3.0], to="category", categories="1, 2")


def test_convert_goes_by_the_flows_date_order(convert):
    def first(cells, **params):
        return convert(cells, to="datetime", **params)["revenue"].iloc[0]

    april, march = pd.Timestamp(2026, 4, 3), pd.Timestamp(2026, 3, 4)
    assert first(["03/04/2026"]) == april
    with dates.using("month"):
        assert first(["03/04/2026"]) == march
        assert first(["03/04/2026"], dayfirst=True) == april
        assert first(["03/04/2026"],
                     date_format="day/month/year (15/03/2024)") == april
        assert first(["2026-04-03"], dayfirst=True) == april
    with pytest.raises(ValueError, match="such as 'TBC'"):
        convert(["2026-04-03", "TBC"], to="datetime")
    iso = "ISO 8601 (2024-03-15T14:30)"
    assert first(["2026-04-03T10:00", "2026-04-03"], date_format=iso) \
        == pd.Timestamp(2026, 4, 3, 10)
    with pytest.raises(ValueError, match="such as '03/04/2026'"):
        convert(["2026-04-03", "03/04/2026"], to="datetime", date_format=iso)
    with pytest.raises(ValueError, match="choose Date format Excel serial"):
        convert([46115.0, None], to="datetime")
    ctx = FakeContext()
    convert(["2026-04-03", "TBC"], ctx, to="datetime", on_error="set missing")
    assert "1 of 2 values in 'revenue'" in ctx.losses[0]


@pytest.mark.parametrize("cells, day", [
    (["04/25/2026", "04/03/2026"], (4, 25)), (["04/25/26"], (4, 25)),
    (["04/25/2026 14:30"], (4, 25)), ([46115.0, None], (4, 3))])
def test_the_step_offered_for_dates_converts_them(convert, cells, day):
    with pytest.raises(ValueError) as stop:
        dates.to_dates(pd.Series(cells), "revenue")
    out = convert(cells, **stop.value.fix["params"])["revenue"]
    assert (out[0].month, out[0].day) == day
    assert out.isna().sum() == pd.Series(cells).isna().sum()
    # Convert Types itself says what to choose, and offers no second one.
    if isinstance(cells[0], str):
        with pytest.raises(ValueError, match="Choose Date format month/day"):
            convert(cells, to="datetime")
