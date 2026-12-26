"""The functions and spellings of a formula (core/formulas): if, round, text
joined by & and +, and = for a comparison. Every answer here was worked out by
hand first. The last part holds what pandas could do all along to the answers
it always gave."""
import operator
import random
import re
from decimal import (
    ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP, ROUND_UP, Decimal,
)

import numpy as np
import pandas as pd
import pytest

from flograph.core import formulas
from flograph.core.amounts import NotNumbers
from flograph.core.conditions import evaluate
from flograph.core.formulas import FormulaError, half_up
from flograph.core.script import compile_run
from flograph.core.sheet.functions import call_function
from tests.conftest import FakeContext
from tests.test_column_names_with_spaces import run_node

_ = None
T, F = True, False


def table() -> pd.DataFrame:
    return pd.DataFrame({
        "price": [2.5, 10.0, _, -1.25], "qty": [4, 1, 3, 5],
        "a": [1, 5, 3, 2], "b": [2, 4, 3, 1],
        "region": ["North", "south ", _, ""],
        "name": ["Robert", "Al", "Jo", _], "code": ["007", "12", "300", "45"],
        "cost": ["1,200.50", "90", "7", "15"], "ok": [T, F, T, F],
        "maybe": pd.array([T, _, F, T], dtype="boolean"),
        "whole": [1.0, 2.0, _, 4.0], "unit price": [1.005, 2.0, 0.5, 4.0],
        "day": pd.to_datetime(["2026-01-31 00:00", "2026-04-03 10:30", _,
                               "2024-02-29 00:00"]),
        "end": pd.to_datetime(["2026-02-28", "2026-04-01", "2026-01-01", _]),
        "kind": pd.Categorical(["x", "y", "x", _]), "empty": [_] * 4,
    })


def plain(answer) -> list:
    return [None if pd.isna(cell) else cell for cell in answer]


def work(formula, data=None, ctx=None):
    return evaluate(table() if data is None else data, formula, ctx)


# ------------------------------------------------------------- the functions

@pytest.mark.parametrize("formula, answer", [
    ('if(a > b, "yes", "no")', ["no", "yes", "no", "yes"]),
    ('IF(a > b; "yes"; "no")', ["no", "yes", "no", "yes"]),
    ('if(a > b, 1)', [_, 1, _, 1]),
    ('if(a > b, price, None)', [_, 10.0, _, -1.25]),
    ('if(price > 0, 1, 0)', [1, 1, 0, 0]),          # a blank doesn't pass
    ('if(maybe, 1, 0)', [1, 0, 0, 1]),
    ('if(empty, 1, 0)', [0, 0, 0, 0]),
    ('if(ok, if(a > b, 1, 2), 3)', [2, 3, 2, 3]),
    ('if(and(a > b, qty > 1), 1, 0)', [0, 0, 0, 1]),
    ('if(OR(a > b, ok), 1, 0)', [1, 1, 1, 1]),
    ('if(NOT(ok), 1, 0)', [0, 1, 0, 1]),
    ('if(region IN ("North", "x"), 1, 0)', [1, 0, 0, 0]),
    ('if(ok, day, end)', [pd.Timestamp("2026-01-31"),
                          pd.Timestamp("2026-04-01"), _, _]),
    ("round(price, 1)", [2.5, 10.0, _, -1.3]),
    ("round(price)", [3, 10, _, -1]),
    ("ROUND(unit price, 2)", [1.01, 2.0, 0.5, 4.0]),
    ("round(price * qty, 1)", [10.0, 10.0, _, -6.3]),
    ("round(qty * 1000 + 500, -3)", [5000, 2000, 4000, 6000]),
    ("max(price, 5)", [5.0, 10.0, 5.0, 5.0]),
    ("min(price, qty)", [2.5, 1.0, 3.0, -1.25]),
    ("MAX(a, b, 3)", [3, 5, 3, 3]),
    ("max(day, end)", [pd.Timestamp("2026-02-28"),
                       pd.Timestamp("2026-04-03 10:30"),
                       pd.Timestamp("2026-01-01"),
                       pd.Timestamp("2024-02-29")]),
    ("upper(name)", ["ROBERT", "AL", "JO", _]),
    ("lower(name)", ["robert", "al", "jo", _]),
    ("trim(region)", ["North", "south", _, ""]),
    ("left(name, 3)", ["Rob", "Al", "Jo", _]),
    ("left(name)", ["R", "A", "J", _]),
    ("right(name, 3)", ["ert", "Al", "Jo", _]),
    ("right(name, 0)", ["", "", "", _]),
    ("mid(name, 2, 2)", ["ob", "l", "o", _]),
    ("mid(name, a, 1)", ["R", "", "", _]),
    ("left(name, len(name) - 1)", ["Rober", "A", "J", _]),
    ("left(kind, 1)", ["x", "y", "x", _]),
    ("left(qty, 1)", ["4", "1", "3", "5"]),
    ("len(name)", [6, 2, 2, 0]),
    ("isblank(region)", [F, F, T, T]),
    ("coalesce(price, 0)", [2.5, 10.0, 0.0, -1.25]),
    ("coalesce(region, name)", ["North", "south ", "Jo", _]),
    ("coalesce(empty, qty)", [4, 1, 3, 5]),
    ("coalesce(price, None, 7)", [2.5, 10.0, 7.0, -1.25]),
    ("year(day)", [2026, 2026, _, 2024]),
    ("month(day)", [1, 4, _, 2]),
    ("day(day)", [31, 3, _, 29]),                   # a function and a column
    ("year(day) * 100 + month(day)", [202601, 202604, _, 202402]),
])
def test_a_function_gives_one_value_for_each_row(formula, answer):
    assert plain(work(formula)) == answer


@pytest.mark.parametrize("formula, answer", [
    ('name & " x"', ["Robert x", "Al x", "Jo x", " x"]),
    ('region & "-" & qty', ["North-4", "south -1", "-3", "-5"]),
    ("name & region", ["RobertNorth", "Alsouth ", "Jo", ""]),
    ('whole & ""', ["1", "2", "", "4"]),            # and not 1.0
    ('a & "" & b', ["12", "54", "33", "21"]),
    ('ok & "!"', ["True!", "False!", "True!", "False!"]),
    ('end & "x"', ["2026-02-28x", "2026-04-01x", "2026-01-01x", "x"]),
    ('name & "@x.com"', ["Robert@x.com", "Al@x.com", "Jo@x.com", "@x.com"]),
    ('left(name, 1) & "." & upper(region)', ["R.NORTH", "A.SOUTH ", "J.",
                                             "."]),
    ('name + " x"', ["Robert x", "Al x", "Jo x", _]),
    ('"x " + name + "-" + code', ["x Robert-007", "x Al-12", "x Jo-300", _]),
    ("code + 'x'", ["007x", "12x", "300x", "45x"]),
    ("name + region", ["RobertNorth", "Alsouth ", _, _]),
])
def test_text_is_joined(formula, answer):
    assert plain(work(formula)) == answer


@pytest.mark.parametrize("formula, answer", [
    ("region = 'North'", [T, F, F, F]),
    ("region <> 'North'", [F, T, T, T]),
    ("a = b", [F, F, T, F]),
    ("=a + b", [3, 9, 6, 3]),
    ("a ^ 2", [1, 25, 9, 4]),
    ("a > b OR ok", [T, T, T, T]),
    ("a > b AND NOT ok", [F, T, F, T]),
    ("ok = TRUE", [T, F, T, F]),
    ("ABS(a - b)", [1, 1, 0, 1]),
    ("Sqrt(qty) = 2", [T, F, F, F]),
    ("region = 'a = b'", [F, F, F, F]),             # in quotes it is text
    ("price.clip(upper = 5)", [2.5, 5.0, _, -1.25]),    # and here a setting
    ("day = '2026-04-03'", [F, T, F, F]),           # the whole day, as ==
    ("left(name, 2) = 'Al' & ok", [F, F, F, F]),
])
def test_what_excel_writes_another_way(formula, answer):
    assert plain(work(formula)) == answer


def test_two_single_values_make_a_single_one():
    assert work('"Q" & 5') == "Q5"
    assert work('5 & "" & None') == "5"


def test_text_joined_beside_a_comparison_goes_in_brackets():
    assert plain(work('(name & "x") = "Alx"')) == [F, T, F, F]
    with pytest.raises(FormulaError, match="Put the joined text in brackets"):
        work('name & "x" = "Alx"')


@pytest.mark.parametrize("name", ["day", "left", "if", "or", "OR", "max",
                                  "And", "TRUE"])
def test_a_column_may_have_the_name_of_a_function_or_a_word(name):
    data = pd.DataFrame({name: [1, 2], "b": [5, 1]})
    typed = f"`{name}`" if name in ("if", "or") else name
    assert plain(work(f"{typed} * 2", data)) == [2, 4]
    assert plain(work(f"if({typed} > b, {typed}, 0)", data)) == [0, 2]


# ------------------------------------------------------------------ rounding

def test_a_half_goes_away_from_zero_by_the_digits_you_see():
    rnd = random.Random(3)
    texts = [f"{rnd.choice(('', '-'))}{rnd.randrange(10 ** rnd.randrange(1, 9))}"
             f".{rnd.randrange(10 ** 4):04}{rnd.choice(('', '5'))}"
             for _i in range(3000)] + ["1.005", "2.675", "0.5", "-2.5", "0"]
    for digits in (0, 1, 2, 3, 4):
        by_hand = [float(Decimal(text).quantize(
            Decimal(1).scaleb(-digits), ROUND_HALF_UP)) for text in texts]
        assert half_up(np.array(texts, dtype=float), digits).tolist() \
            == by_hand


def test_a_large_number_has_nothing_to_round():
    big = [2.0 ** 52 + 1, -2.0 ** 60, 1e300, np.inf]
    assert half_up(np.array(big), 2).tolist() == big
    ids = pd.DataFrame({"id": [9007199254740993, 5]})
    assert plain(work("round(id, 2)", ids)) == [9007199254740993, 5]


# ---------------------------------------------- the text functions of a Table

@pytest.mark.parametrize("name, more", [
    ("UPPER", ()), ("LOWER", ()), ("TRIM", ()), ("LEN", ()), ("LEFT", (3,)),
    ("RIGHT", (2,)), ("MID", (2, 3)), ("LEFT", (0,)), ("RIGHT", (0,))])
def test_the_text_functions_agree_with_those_of_the_table(name, more):
    texts = ["Robert", "", " a  b ", "x", "\u00e9t\u00e9 1", "a\u00a0 b",
             "\U0001f600 ab"]
    formula = f"{name}(t{''.join(f', {one}' for one in more)})"
    assert plain(work(formula, pd.DataFrame({"t": texts}))) == [
        call_function(name, [text, *more]) for text in texts]


# ------------------------------------------------------- how a column is held

def test_whole_numbers_stay_whole():
    """Also with a blank among them, and to the last of 17 digits."""
    data = pd.DataFrame({"id": [9007199254740993, 5], "ok": [T, F]})
    assert plain(work("if(ok, id)", data)) == [9007199254740993, _]
    assert plain(work('id & ""', data)) == ["9007199254740993", "5"]
    assert work("if(ok, id, 1)", data).dtype == "int64"
    assert work("if(ok, ok)", data).dtype == "boolean"


@pytest.mark.parametrize("held", ["Int64", "Float64", "object", "category",
                                  "int64[pyarrow]", "decimal"])
def test_numbers_however_they_are_held(held):
    if held.endswith("[pyarrow]"):
        pytest.importorskip("pyarrow")
    cells = pd.Series([Decimal("1"), _, Decimal("3")]) if held == "decimal" \
        else pd.Series([1, _, 3], dtype="Int64").astype(held)
    data = pd.DataFrame({"n": cells, "ok": [T, T, F]})
    assert plain(work("round(n, 1)", data)) == [1, _, 3]
    assert plain(work("max(n, 2)", data)) == [2, 2, 3]
    assert plain(work("coalesce(n, 2.5)", data)) == [1, 2.5, 3]
    assert plain(work("if(ok, n, 0)", data)) == [1, _, 0]
    assert plain(work('n & "x"', data)) == ["1x", "x", "3x"]


@pytest.mark.parametrize("held", ["object", "str", "string", "category",
                                  "string[pyarrow]", "large_string[pyarrow]"])
def test_text_however_it_is_held(held):
    if "pyarrow" in held:
        pytest.importorskip("pyarrow")
    data = pd.DataFrame({"t": pd.Series(["ab", _, "cd"]).astype(held),
                         "ok": [T, T, F]})
    assert plain(work("left(t, 1)", data)) == ["a", _, "c"]
    assert plain(work('t & "x"', data)) == ["abx", "x", "cdx"]
    assert plain(work('t + "x"', data)) == ["abx", _, "cdx"]
    assert plain(work('"x" + t', data)) == ["xab", _, "xcd"]
    assert plain(work('if(ok, t, "z")', data)) == ["ab", _, "z"]
    assert plain(work('coalesce(t, "z")', data)) == ["ab", "z", "cd"]


@pytest.mark.parametrize("formula", [
    'if(price > 1, "a", "b")', "round(price, 1)", "max(price, 1)",
    "left(name, 2)", "mid(name, qty, 1)", "len(name)", "isblank(name)",
    "coalesce(price, 0)", "year(day)", 'name & "x"', 'name + "x"', "a = b",
    "name & region", 'if(price > 1, price, "")'])
def test_a_table_without_rows(formula):
    assert len(work(formula, table().iloc[:0])) == 0


def test_the_rows_keep_their_labels():
    data = table().set_axis([7, 7, 1, 1])
    for formula in ('if(ok, "a", price)', "left(name, len(name) - 1)",
                    'name & "x"', "max(price, qty)"):
        answer = work(formula, data)
        assert answer.index.tolist() == [7, 7, 1, 1]
        assert plain(answer) == plain(work(formula))


def test_the_table_coming_in_is_not_changed():
    data = table()
    work('if(isblank(region), upper(name), region & "x")', data)
    pd.testing.assert_frame_equal(data, table())


FILTER = "flograph.transform.filter_rows"


@pytest.mark.parametrize("name", formulas.PANDAS + formulas._RARELY_USED)
def test_a_value_too_many_is_not_written_over(registry, name):
    """numpy puts its answer into it, and that is the cells of the step
    before."""
    data = pd.DataFrame({"price": [.5, 1.], "pack": [5., 10.], "c": [2., 3.]})
    before = data.copy()
    more = "price, pack, c" if name == "arctan2" else "price, pack"
    for spelt in {name, name.upper() if name in formulas.PANDAS else name}:
        formula = f"{spelt}({more})"
        for type_id, params in (
                (TestSteps.EXPRESSION, {"expressions": f"x = {formula}"}),
                (FILTER, {"query": f"{formula} > 1"}),
                (FILTER, {"query": f"price > 0 and {formula} = 1"})):
            with pytest.raises(FormulaError, match=r"takes [12] values?, as "):
                run_node(registry, type_id, params, table=data)
            pd.testing.assert_frame_equal(data, before)


@pytest.mark.parametrize("formula", [
    "price.clip(lower=5, inplace=True)", "price.fillna(0, inplace=True)",
    "price.mask(price > 1, 0, inplace=True)", "abs(price.clip(5, inplace=True))",
    "price.where(price > 1, 0, inplace=True)", "price.replace(1, 7, inplace=True)",
    "FLOOR(price.clip(lower=5, inplace=True))", "price.array.fillna(0)",
    "price.array.__setitem__(0, 9)", "price._values.fill(0)",
    "price.array.to_numpy().fill(0)", "price.values.fill(0)",
])
def test_nor_is_a_column_changed_in_its_place(registry, formula):
    data = pd.DataFrame({"price": [.5, 1., _, 9.], "pack": [5., 10., 1., 2.]})
    before = data.copy()
    for type_id, params in (
            (TestSteps.EXPRESSION, {"expressions": f"x = {formula}"}),
            (FILTER, {"query": f"{formula} > 1"})):
        try:
            run_node(registry, type_id, params, table=data)
        except (TypeError, ValueError):
            pass                        # it needn't be of any use
        pd.testing.assert_frame_equal(data, before)


# ------------------------------------------------------- what the log says

def said(formula, data=None) -> list:
    ctx = FakeContext()
    work(formula, data, ctx)
    return ctx.logs


def lost(formula, data=None) -> list:
    """What puts an amber triangle on the step."""
    ctx = FakeContext()
    work(formula, data, ctx)
    return ctx.losses


def test_two_kinds_in_one_column_stay_what_they_are():
    assert plain(work('if(ok, price, "n/a")')) == [2.5, "n/a", _, "n/a"]
    line, = said('if(ok, price, "n/a")')
    assert "numbers in some rows and text in others" in line
    assert "holds both" in line and "None" not in line
    line, = said('if(ok, price, "")')
    assert "Write None" in line
    assert said("if(ok, price, None)") == []
    assert said('if(qty > 0, price, "n/a")') == []      # only one is used


def test_an_and_between_numbers_is_said_to_join_nothing():
    line, = lost("a & b")
    assert 'a & "" & b' in line
    for formula in ("(a > 1) & ok", "ok & maybe"):
        assert said(formula) == lost(formula) == []


def test_an_empty_text_finds_no_blank_cell():
    line, = said('if(region = "", "none", region)')
    assert "isblank(region)" in line
    assert said('if(code = "", 1, 0)') == []            # none is blank
    assert said('region == ""') == said('(region == "") & ok') == []


# ------------------------------------------------------------ what is wrong

@pytest.mark.parametrize("formula, message", [
    ('"x" if ok else "y"', 'Write if(a > b, "yes", "no")'),
    ("round()", "round() takes 1 or 2 values, as in round(price, 2)"),
    ("if(ok)", "if() takes 2 or 3 values"),
    ("max(price)", "write price.max()"),
    ("mid(name, 2)", "mid() takes 3 values"),
    ("coalesce(name)", "2 or more values"),
    ("vlookup(name, 2)", "Join brings in"),
    ("SUMIF(a, b)", "Group By"),
    ("uper(name)", "Did you mean upper()?"),
    ("conct(name)", 'a & " " & b'),
    ("LOG(qty)", "log10(a) what Excel calls LOG"),
    ("xyz(name)", "There are: if, and, or, round"),
    ("prcie * 2", "Did you mean 'price'?"),
    ("unitprice * 2", "Did you mean 'unit price'?"),
    ("price * 1,5", "without a comma, as in 1000.5"),
    ("price > 1,000", "without a comma"),
    ("if(price > 1,5; 1; 0)", "a , and a ;"),
    ("qty * 50%", "0.5 for 50%"),
    ("round(price, 1", "opened and not closed"),
    ("round(price, 1))", "a ) too many"),
    ('name & "x', "quote is opened"),
    ("price *", "nothing after the *"),
    ("price qty", "nothing between price and qty"),
    ("-a^2", "in two ways"),
    ("a^b^2", "in two ways"),
    ("a = 1 or 4", "such as a = 1 or a = 4, and 4 is a number"),
    ("a = 1 and 4", "such as a = 1 and b = 4, and 4 is a number"),
    ('if(name, "x", "y")', "needs a test first"),
    ("round(day, 1)", "round() needs numbers, and day holds dates"),
    ("round(price, qty)", "one whole number of decimals"),
    ("max(day, qty)", "values of one kind"),
    ("max(day, '2026-01-01')", "Make a column of that date"),
    ("day + 30", "The Date Arithmetic step moves dates by days"),
    ("day - a", "The Date Arithmetic step"),
    ("if(day + 30 > '2026-01-01', 1, 0)", "The Date Arithmetic step"),
    ("year(price > 1)", "year() needs dates"),
    ("name + 'x' + qty", "write & in place of +"),
    ("name & ok", 'write name & "" & ok'),
    ("left(name, 0 - 1)", "Write a number from 0 up"),
    ("mid(name, 0, 2)", "Write a number from 1 up"),
    ("left(name, a - 3)", "Write max(a - 3, 0)"),
    ("price > 1 and name", "write not(isblank(name))"),
    ("day = TRUE", 'a date in quotes, as in day = "2026-01-31"'),
    ("day == 1", 'a date in quotes, as in day = "2026-01-31"'),
    ("name.dt.year", "Turn its columns into dates with Convert Types"),
    ('name & """"', """in the other kind of quotes, as in '5"'"""),
    ("name = '''x'''", '''in the other kind of quotes, as in "O'Neil"'''),
])
def test_what_is_wrong_is_said(formula, message):
    with pytest.raises(FormulaError) as stop:
        work(formula)
    assert message in str(stop.value)
    assert "Robert" not in str(stop.value)      # and no cell is shown


@pytest.mark.parametrize("name", ["mode", "eomonth", "time", "sign", "isin",
                                  "xor", "rand"])
def test_no_function_is_offered_that_does_something_else(name):
    """mod is no mode, and month no eomonth."""
    with pytest.raises(FormulaError) as stop:
        work(f"{name}(price)")
    assert "Did you mean" not in str(stop.value)
    assert "There are: if, and, or" in str(stop.value)


@pytest.mark.parametrize("name, way", [("roundup", ROUND_UP),
                                       ("rounddown", ROUND_DOWN)])
def test_what_is_offered_for_roundup_rounds_like_it(name, way):
    offered = formulas.INSTEAD[name].partition(": ")[2]
    typed = ["1.15", "-1.15", "0.291", "-0.291", "2.675", "-7.001", "0", "3",
             "8.29", "-8.29", "1234567.891", "19.999", "0.1", "-0.004"]
    got = work(offered, pd.DataFrame({"a": [float(one) for one in typed]}))
    assert plain(got) == pytest.approx(
        [float(Decimal(one).quantize(Decimal("0.01"), way)) for one in typed],
        abs=1e-9)


def test_what_is_offered_for_steps_and_days_is_right():
    data = pd.DataFrame({"a": [0, 12, 13], "b": [5, 7, 8]})
    for name, answer in (("ceiling", [0, 15, 15]), ("mround", [0, 10, 15])):
        offered = re.search(r"\w+\(a / 5\) \* 5", formulas.INSTEAD[name])[0]
        assert plain(work(offered, data)) == answer
    assert plain(work("(a + b) / 2", data)) == [2.5, 9.5, 10.5]
    assert plain(work("(end - day).dt.days")) == [28, -3, _, _]


@pytest.mark.parametrize("name, way", [("floor", ROUND_FLOOR),
                                       ("ceil", ROUND_CEILING)])
@pytest.mark.parametrize("step", ["5", "0.1", "0.25", "pack", "(pack * 2)"])
def test_what_is_offered_for_floor_by_steps_is_right(name, way, step):
    typed = ["0.3", "12", "-7.25", "0.7", "10", "8.1", "0"]
    data = pd.DataFrame({"price": [float(one) for one in typed],
                         "pack": [.1] * len(typed)})
    with pytest.raises(FormulaError) as stop:
        work(f"{name}(price, {step})", data)
    size = {"pack": Decimal("0.1"), "(pack * 2)": Decimal("0.2")}.get(step) \
        or Decimal(step)
    offered = str(stop.value).partition(" write ")[2]
    assert plain(work(offered, data)) == pytest.approx([
        float((Decimal(one) / size).quantize(1, way) * size) for one in typed])


def test_what_is_offered_for_a_logarithm_is_right():
    with pytest.raises(FormulaError) as stop:
        work("log(a, 2)")
    offered = str(stop.value).partition(" write ")[2]
    assert plain(work(offered)) == pytest.approx(np.log2([1, 5, 3, 2]))


def test_a_sign_that_is_no_formula():
    with pytest.raises(FormulaError, match="goes in backticks"):
        work("price($) * 2")
    with pytest.raises(FormulaError, match="heading class goes in backticks"):
        work("class * 2", pd.DataFrame({"class": [1]}))


@pytest.mark.parametrize("formula", ["round(cost, 1)", "max(cost, 5)",
                                     "round(cost * 2, 1)", "if(ok, cost * 2)"])
def test_amounts_held_as_text_stop_with_the_button(formula):
    with pytest.raises(NotNumbers) as stop:
        work(formula)
    assert stop.value.fix and stop.value.column == "cost"


def test_every_formula_that_a_message_offers_works():
    offered = {tried for text in formulas.INSTEAD.values()
               for written in re.findall(r"Write (?:.*: )?(.+?)(?: for |$)",
                                         text)
               for tried in re.split(r",? or (?=\w+[.( ])", written)}
    assert len(offered) > 12
    numbers = pd.DataFrame({"a": [1.5, 2], "b": [1, 3]})
    texts = pd.DataFrame({"a": ["ab", "x"], "b": ["c", _]})
    dates = pd.DataFrame({"a": pd.to_datetime(["2026-01-01"] * 2),
                          "b": pd.to_datetime(["2026-01-05"] * 2)})
    for formula in offered:
        answers = 0
        for data in (numbers, texts, dates):
            try:
                work(formula, data)
                answers += 1
            except (ValueError, TypeError, AttributeError):
                pass
        assert answers, formula


def test_every_example_of_a_function_works():
    data = pd.DataFrame({"a": [1, 2], "b": [2, 1], "price": [1.25, _],
                         "name": ["Al", _],
                         "date": pd.to_datetime(["2026-01-01", _])})
    for name, (_least, _most, example, _work) in formulas.FUNCTIONS.items():
        assert example.startswith(name + "(")
        assert len(work(example, data)) == 2


# ----------------------------------------------------------------- the steps

class TestSteps:
    EXPRESSION = "flograph.transform.expression"

    def test_an_expression_uses_what_an_earlier_line_made(self, registry):
        out = run_node(registry, self.EXPRESSION, {"expressions":
            "flag = region = 'North'\n"
            "line total = round(unit price * qty, 1)\n"
            'label = if(flag, "N", "-") & line total  # as text\n'},
            table=table())
        assert out["flag"].tolist() == [T, F, F, F]
        assert out["line total"].tolist() == [4.0, 2.0, 1.5, 20.0]
        assert out["label"].tolist() == ["N4", "-2", "-1.5", "-20"]

    def test_the_line_is_named_where_there_are_more(self, registry):
        with pytest.raises(FormulaError, match="^line 2: left"):
            run_node(registry, self.EXPRESSION, {
                "expressions": "x = a\ny = left()"}, table=table())
        with pytest.raises(FormulaError, match="^left"):
            run_node(registry, self.EXPRESSION, {
                "expressions": "y = left()"}, table=table())

    @pytest.mark.parametrize("formula, said", [
        ("(qty & a) + empty", 'write qty & "" & a'),
        ('len(if(ok, qty, "x") & "") + empty * 2', "the column holds both")])
    def test_a_line_is_said_once(self, registry, formula, said):
        """Where nothing can be worked out with a wholly blank column as it
        stands, the step tries again with it held as text and as numbers."""
        ctx = FakeContext({"expressions": f"x = {formula}"})
        source = registry.get(self.EXPRESSION).source
        compile_run(source, "test-once")(ctx, table=table())
        line, = ctx.logs + ctx.losses
        assert said in line

    def test_an_empty_text_stays_one_when_the_step_tries_again(self, registry):
        """pandas can't compare numbers held as objects with a gap in them,
        so the step does it again with columns that it can."""
        data = pd.DataFrame({
            "note": [_, "", _], "qty": [1, 100, 5],
            "limit": pd.Series([250, _, 0], dtype=object)})
        out = run_node(registry, self.EXPRESSION, {"expressions":
            "x = note.isna() or qty < limit\n"
            'y = if(note <> "" or qty < limit, 1, 0)\n'
            'z = if(qty < limit, "low", note)'}, table=data)
        assert out["x"].tolist() == [T, F, T]
        assert out["y"].tolist() == [1, 0, 1]
        assert plain(out["z"]) == ["low", "", _]

    def test_only_the_column_at_fault_is_named(self, registry):
        with pytest.raises(ValueError, match="and region holds text"):
            run_node(registry, self.EXPRESSION, {
                "expressions": "x = len(name) * qty + region * price"},
                table=table())

    def test_joining_with_a_plus_says_what_to_write(self, registry):
        with pytest.raises(ValueError, match="write & in place of +"):
            run_node(registry, self.EXPRESSION, {
                "expressions": "x = name + qty"}, table=table())

    @pytest.mark.parametrize("query, rows", [
        ('left(code, 1) = "3" or round(price, 0) = 3', [0, 2]),
        ("if(isblank(region), ok, a > b)", [1, 2]),
        ('(name & "x") = "Alx"', [1]),
    ])
    def test_the_query_of_filter_rows_has_them_too(self, registry, query,
                                                   rows):
        out = run_node(registry, "flograph.transform.filter_rows",
                       {"query": query}, table=table())
        assert out["filtered"]["code"].tolist() == [
            table()["code"][row] for row in rows]


# ---------------------------------------------------------- and, or and not

HELD = {
    "bool": lambda cells: pd.Series(cells, dtype=bool),
    "object": lambda cells: pd.Series(cells, dtype=object),
    "boolean": lambda cells: pd.Series(cells, dtype="boolean"),
    "arrow": lambda cells: pd.Series(cells, dtype="bool[pyarrow]"),
    "float": lambda cells: pd.Series(cells, dtype=float),
    "Int64": lambda cells: pd.Series(cells, dtype="Int64"),
}


def kinds_of_true() -> list:
    """The ways to hold true and false that these libraries have."""
    try:
        import pyarrow  # noqa: F401
    except ImportError:
        return [kind for kind in HELD if kind != "arrow"]
    return list(HELD)


@pytest.mark.parametrize("fresh", [False, True])
@pytest.mark.parametrize("words, judge", [
    (["{a} and {b}", "{b} and {a}", "and({a}, {b})"],
     lambda a, b: F if F in (a, b) else _ if _ in (a, b) else T),
    (["{a} or {b}", "{b} or {a}", "or({a}, {b})", "{a} | {b}"],
     lambda a, b: T if T in (a, b) else _ if _ in (a, b) else F),
    (["not ({a} and {b})", "not ({b} and {a})", "NOT(AND({a}, {b}))"],
     lambda a, b: T if F in (a, b) else _ if _ in (a, b) else F),
])
def test_a_blank_leaves_open_what_the_other_side_does_not_settle(
        words, judge, fresh):
    """However the two columns are held, and whichever of them comes first."""
    pairs = [(a, b) for a in (T, F, _) for b in (T, F, _)]
    for one in kinds_of_true():
        for two in kinds_of_true():
            here = [pair for pair in pairs if not (
                one == "bool" and pair[0] is _ or two == "bool"
                and pair[1] is _)]
            data = pd.DataFrame({"a": HELD[one]([a for a, _b in here]),
                                 "b": HELD[two]([b for _a, b in here])})
            for formula in words:
                formula = formula.format(a="a", b="b")
                if fresh:
                    formula = f"({formula}) = TRUE"
                answer = [bool(cell) for cell in plain(work(formula, data))]
                assert answer == [judge(*pair) is T for pair in here], (
                    one, two, formula)


@pytest.mark.parametrize("formula, answer", [
    ("not flag", [F, T, F, T]),                     # and not -2 and -1
    ("if(not(flag), 1, 0)", [0, 1, 0, 1]),
    ("if(flag, 1, 0)", [1, 0, 1, 0]),
    ("if(and(flag, qty > 1), 1, 0)", [1, 0, 1, 0]),
    ("not paid", [F, T, F, F]),                     # open: it didn't pass
    ("paid or due == 0", [T, T, T, F]),
    ("due == 0 or paid", [T, T, T, F]),
    ('if(or(paid, due = 0), "fine", "chase")',
     ["fine", "fine", "fine", "chase"]),
    ('if(NOT(paid), "chase", "ok")', ["ok", "chase", "ok", "ok"]),
    ("and(a > 1, TRUE)", [F, T, T, T]),
    ("and(price.max() > 3, ok)", [T, F, T, F]),
])
def test_true_and_false_with_blanks_and_flags(formula, answer):
    data = table().assign(flag=[1, 0, 1, 0], due=[5, 0, 0, 7],
                          paid=pd.Series([T, F, _, _], dtype=object))
    assert plain(work(formula, data)) == answer


def ways_to_hold(cells: list) -> dict:
    """The same numbers in every kind of column that can hold them."""
    filled = [cell for cell in cells if cell is not _]
    whole = all(cell == int(cell) for cell in filled)
    small, most = min(filled), max(map(abs, filled))
    kinds = ["object"] + (["Int64"] if whole else ["Float64"]) \
        + ["Int32"] * (whole and most < 2 ** 31) \
        + ["float64"] * (most < 2 ** 53) \
        + ["int64"] * (whole and _ not in cells)
    exact = [_ if cell is _ else Decimal(str(cell)) for cell in cells]
    held = {kind: pd.Series(cells, dtype=kind) for kind in kinds} | {
        "Decimal": pd.Series(exact, dtype=object)}
    try:
        import pyarrow as pa
    except ImportError:
        return held
    arrows = [pa.int64()] * whole + [pa.uint64()] * (whole and small >= 0) \
        + [pa.float64()] * (not whole)
    held |= {str(kind): pd.Series(pd.array(cells, dtype=pd.ArrowDtype(kind)))
             for kind in arrows}
    kind = pa.decimal128(20, 0 if whole else 2)
    return held | {str(kind): pd.Series(pd.array(
        exact, dtype=pd.ArrowDtype(kind)))}


def test_one_and_nought_and_minus_one_are_true_and_false():
    """Access and ODBC write -1 for true."""
    for yes, cells in ((1, [1, 0, _, 1]), (-1, [-1, 0, _, -1]),
                       (1, [1, 0, 0, 1]), (-1, [-1, 0, 0, -1])):
        for held, flag in ways_to_hold(cells).items():
            data = pd.DataFrame({"flag": flag, "n": [5, 6, 7, 1]})
            for formula, answer in (
                    ("if(flag, 1, 0)", [1, 0, 0, 1]),
                    ("if(and(n > 1, flag), 1, 0)", [1, 0, 0, 0]),
                    ("if(or(flag, n = 6), 1, 0)", [1, 1, 0, 1]),
                    ("if(not(flag), 1, 0)", [0, 1, cells[2] == 0, 0])):
                assert plain(work(formula, data)) == answer, (held, yes)
            assert [bool(cell) for cell in plain(work(
                "n > 1 and flag", data))] == [T, F, F, F], (held, yes)


def test_not_turns_a_flag_round_in_a_query(registry):
    data = pd.DataFrame({"paid": [1, 0, 1, 0], "amount": [9, 1, 1, 9]})
    for query in ("not paid or amount > 5", "~paid | (amount > 5)"):
        kept = run_node(registry, FILTER, {"query": query}, table=data)
        assert kept["filtered"].index.tolist() == [0, 1, 3], query


def test_other_numbers_below_nought_are_no_test():
    with pytest.raises(FormulaError, match="such as change <> 0, and"):
        work("ok and change", table().assign(change=[-1, 0, 1, 2]))


def test_flags_that_worked_before_keep_their_type():
    data = pd.DataFrame({"flag": [1, 0, 1], "n": [3, 0, 5],
                         "maybe": pd.array([T, _, F], dtype="boolean")})
    assert work("n > 1 and flag", data).dtype == bool
    assert work("flag & flag", data).tolist() == [1, 0, 1]
    assert plain(work("not maybe", data)) == [F, _, T]


@pytest.mark.parametrize("formula, message", [
    ('if(and(a > 1, region), 1, 0)', 'such as region = "Yes", and region '
                                     'holds text'),
    ("a > 1 and region", "and needs a test on each side"),
    ("region or a > 1", "or needs a test on each side"),
    ("a > 1 and qty", "such as qty > 0, and qty holds numbers"),
    ("a > 1 and price", "price holds numbers"),
    ("ok or day", 'such as day > "2026-01-31", and day holds dates'),
    ("not region", 'not needs a test, such as region = "Yes"'),
    ("not qty", "not needs a test, such as qty > 0"),
    ("not (ok and qty)", "and needs a test on each side"),
    ("ok and (a > 1 or left(name, 1))", "left(name, 1) holds text"),
    ("if(qty, 1, 0)", "if() needs a test first, such as qty > 0"),
    ('region == "North" or "South"', "'South' is text"),
    ('if(region, "x", "y")', "if() needs a test first"),
])
def test_each_side_of_an_and_is_a_test(registry, formula, message):
    with pytest.raises(FormulaError, match=re.escape(message)):
        work(formula)
    with pytest.raises(FormulaError, match=re.escape(message)):
        run_node(registry, "flograph.transform.filter_rows",
                 {"query": formula}, table=table())


# --------------------------------------------------- an & that joins nothing

@pytest.mark.parametrize("formula, answer", [
    ("qty & empty", ["4", "1", "3", "5"]),
    ("left(qty & empty, 1)", ["4", "1", "3", "5"]),
    ("day & empty", ["2026-01-31", "2026-04-03 10:30:00", "", "2024-02-29"]),
    ('if((qty & empty) = "4", 1, 0)', [1, 0, 0, 0]),
    ('(qty & kind) = "4x"', [T, F, F, F]),
    ("ok & empty", [F, F, F, F]),                   # still a test
    ("empty & ok", [F, F, F, F]),
])
def test_a_column_with_nothing_in_it_joins(formula, answer):
    assert plain(work(formula)) == answer
    assert lost(formula) == []


@pytest.mark.parametrize("formula", [
    'if(qty & kind = "4x", 1, 0)', 'qty & kind = "4x"',
    "if(ok & qty, 1, 0)", "left(qty & a, 2)", "(qty & a) = 41",
    'if(qty & a, 1, 0)', "left(empty & empty, 1) & qty & a = 4",
    # A column of nothing but 0 and 1, or with nothing in it, may hold more
    # tomorrow.
    "if(one & kind = '1x', 1, 0)", "one & kind = '1x'", "ok = TRUE & one",
    "if(a > 1 & one, 1, 0)", "if(a > 1 & minus, 1, 0)",
    "if(empty & name = 'Al', 1, 0)", "empty & name = 'Al'",
    "if(a > 1 & empty, 1, 0)", "left(one & two, 2)", "RIGHT(one & minus, 2)",
    "mid(one & two, 1, 2)", "len(one & two)", "UPPER(one & two)",
    "lower(two & one)", "trim(one & two)", "left(ok & one, 4)",
    "if(not one & kind = '1x', 1, 0)", "if(~one & kind = '1x', 1, 0)",
    "if(not code = kind & one, 1, 0)", "not code = kind & one",
    "left(ok & empty, 4)", "(one & two) = '11'", "'11' = (one & two)",
    "(one & two) = code", "(one & two) IN ('11', '10')",
    "if((ok & empty) = 'True', 1, 0)", "if((one & two) & a > 1, 1, 0)",
])
def test_an_and_that_was_meant_to_join_stops(formula):
    with pytest.raises(FormulaError) as stop:
        work(formula, with_flags())
    assert re.search(r"in brackets|write \w+ & \"\" & \w+|needs a test",
                     str(stop.value))


def with_flags() -> pd.DataFrame:
    return table().assign(one=[1, 1, 0, 1], two=[0, 1, 1, 0],
                          minus=[-1, 0, 0, -1])


@pytest.mark.parametrize("formula, answer", [
    ("if(one & two, 1, 0)", [0, 1, 0, 0]),
    ("if(ok & one, 1, 0)", [1, 0, 0, 0]),
    ("if(ok & empty, 1, 0)", [0, 0, 0, 0]),
    ("if(ok & maybe & a > 0, 1, 0)", [1, 0, 0, 0]),
    ("if(and(a > 1, one), 1, 0)", [0, 1, 0, 1]),
    ("if(a > 1 and one, 1, 0)", [0, 1, 0, 1]),
    ("if((a > 1 or ok) & one = 1, 1, 0)", [1, 1, 0, 1]),
    ("if(a > 1 & empty.str.contains('x'), 1, 0)", [0, 0, 0, 0]),
    ("(a > 1) & empty.str.contains('x')", [F, F, F, F]),
    ("left(ok & maybe, 1)", ["T", "F", "F", "F"]),
    ("left(one & empty, 1)", ["1", "1", "0", "1"]),
    ("(one & '' & two) = '11'", [F, T, F, F]),
    ("if(not (one & kind) = '1x', 1, 0)", [0, 1, 1, 1]),
    ("if((not code = kind) & one, 1, 0)", [1, 1, 0, 1]),
    ("if((not ok) & (a > 1), 1, 0)", [0, 1, 0, 1]),
])
def test_one_that_asks_for_both_still_does(formula, answer):
    assert plain(work(formula, with_flags())) == answer
    assert lost(formula, with_flags()) == []


def test_an_old_or_between_two_kinds_of_flags_keeps_its_numbers():
    """1 is true in one of them and -1 in the other."""
    data = pd.DataFrame({"neg": [-1, 0, -1, 0], "num": [1, 0, 0, 1]})
    assert work("neg | num", data).tolist() == [-1, 0, -1, 1]
    assert work("(neg | num) * 10", data).tolist() == [-10, 0, -10, 10]


def test_brackets_in_a_chain_change_nothing():
    """The two flags in them are no text, though one has nothing in it."""
    data = with_flags()
    data["none"] = pd.Series([_] * 4, dtype="boolean")
    for formula in ("if((ok & none) & a > 0, 1, 0)",
                    "if(ok & (none & a > 0), 1, 0)"):
        assert plain(work(formula, data)) == [0, 0, 0, 0]
    with pytest.raises(FormulaError, match='side, such as empty = "Yes"'):
        work("if((ok & empty) & a > 0, 1, 0)", data)


@pytest.mark.parametrize("formula, answer", [
    ("qty & a", [0, 1, 3, 0]), ("qty | a", [5, 5, 3, 7]),
    ("qty & region == 'North'", [F, F, F, F]),
    ("qty & a == 1", [F, F, F, F]), ("ok & qty", [F, F, T, F]),
    ("ok & region", [T, F, T, F]),
    ("empty & name == 'Al'", [F, F, F, F]),
    ("(one & two) == '11'", [F, F, F, F]),
    ("(ok & empty) == 'True'", [F, F, F, F]),
])
def test_an_old_formula_keeps_its_answer_and_says_so(registry, formula,
                                                     answer):
    assert plain(work(formula, with_flags())) == answer
    line, = lost(formula, with_flags())
    assert "test" in line and len(line) < 300
    if "|" not in formula and "==" in formula or ">" in formula:
        ctx = FakeContext({**registry.get(FILTER).default_params(),
                           "query": formula})
        kept = compile_run(registry.get(FILTER).source, "query")(
            ctx, table=with_flags())["filtered"]
        assert kept.index.tolist() == [
            row for row in range(4) if answer[row]]
        assert ctx.losses == [line]


@pytest.mark.parametrize("formula, answer", [
    ("(a > 1) & one", [F, T, F, T]), ("minus & (a > 1)", [F, F, F, T]),
    ("a > 1 & one", [F, T, F, T]),
    ("one & region == 'North'", [T, F, F, F]),
    ("(region == 'North') & one", [T, F, F, F]),
])
def test_a_flag_beside_a_test_is_no_news_in_an_old_formula(formula, answer):
    """It was always right, so there is nothing to look at."""
    assert plain(work(formula, with_flags())) == answer
    assert lost(formula, with_flags()) == []


def test_a_comparison_in_its_own_brackets_can_mean_one_thing_only():
    """In a new formula too, wherever it stands and however it is typed."""
    for formula in ("if((a > 1) & one, 1, 0)", "if(one & ( a > 1 ), 1, 0)",
                    "if(ok & (a > 1) & one | (a > 1) & one, 1, 0)",
                    "if((région > 1) & one, 1, 0)"):
        data = with_flags()
        data["région"] = data["a"]
        assert plain(work(formula, data)) == [0, 1, 0, 1], formula
        assert lost(formula, data) == []
    for formula in ("if(a > 1 & one, 1, 0)", "if(one & a > 1, 1, 0)",
                    "if((one & a > 1), 1, 0)", "if((a > 1 & one), 1, 0)"):
        with pytest.raises(FormulaError, match="Put the joined text"):
            work(formula, with_flags())


# ----------------------------------------------- a text beside TRUE or FALSE

@pytest.mark.parametrize("formula, write", [
    ("paid = TRUE", 'paid = "TRUE"'), ("paid <> true", 'paid <> "TRUE"'),
    ("if(paid == False, 1, 0)", 'paid = "false"'),
    ("TRUE = paid", 'paid = "TRUE"'), ("yes = TRUE", 'yes = "Yes", or another'),
    ("paid in (TRUE, FALSE)", 'paid = "TRUE"'),
    ("left(paid, 4) = TRUE", 'left(paid, 4) = "TRUE"'),
])
def test_a_text_is_never_true_and_says_so(registry, formula, write):
    data = pd.DataFrame({"paid": ["TRUE", "false", _], "yes": ["Yes", "No", _]})
    message = "holds text, so none of it is equal to "
    for held in ("object", "str", "category"):
        with pytest.raises(FormulaError, match=message) as stop:
            work(formula, data.astype(held))
        assert f"Write {write}" in str(stop.value)
    if "if" not in formula:
        with pytest.raises(FormulaError, match=message):
            run_node(registry, FILTER, {"query": formula}, table=data)


@pytest.mark.parametrize("formula, answer", [
    ("paid == True", [F, F, F]), ("paid != True", [T, T, T]),
    ("paid.isin([True])", [F, F, F]),
])
def test_an_old_formula_with_true_keeps_its_answer(formula, answer):
    data = pd.DataFrame({"paid": ["TRUE", "false", _]})
    assert plain(work(formula, data)) == answer
    line, = lost(formula, data)
    assert "paid holds text" in line and '"TRUE"' in line


def test_true_is_found_where_it_is_true():
    data = pd.DataFrame({
        "mixed": pd.Series([T, "", F, _], dtype=object),
        "some": pd.Series([T, "x", 1, _], dtype=object), "empty": [_] * 4,
        "paid": ["TRUE", "FALSE", "", _]})
    for formula, answer in (
            ("mixed = TRUE", [T, F, F, F]), ("mixed == True", [T, F, F, F]),
            ("some = TRUE", [T, F, T, F]), ("empty = TRUE", [F] * 4),
            ('paid = "TRUE"', [T, F, F, F])):
        assert plain(work(formula, data)) == answer
        assert lost(formula, data) == []


# ------------------------------------------------------ two constants, blanks

@pytest.mark.parametrize("formula, passes", [
    ("'All' == 'All'", T), ("'All' = 'All'", T), ("'All' != 'All'", F),
    ("'All' <> 'x'", T), ("'All' in ('x', 'All')", T), ("'a' < 'b'", T),
    ("'All' not in ('x', 'All')", F), ("'' == ''", T), ("'a' > 'b'", F),
    ("name.iloc[0] == 'Robert'", T), ("name.iloc[0] == name.iloc[1]", F),
    ("name.max() == 'Robert'", T), ("'x' + 'y' == 'xy'", T),
    ("('x' & 'y') = 'xy'", T), ("5 == '5'", F),
    ("'2026-04-03' < '2026-05-01'", T),
    ("if('All' = 'All', TRUE, FALSE)", T),
    # by the alphabet each day is before today
    ("'2000-01-31' <= 'today'", T), ("'2999-01-31' <= 'today'", F),
    ("'today' > '31/01/2999'", F), ("'today' == 'today'", T),
    ("'2000-01' = 'this month'", F),
    # a day lies in a period, on whichever side that stands
    ("'this year' = 'today'", T), ("'this year' <> 'today'", F),
    ("'this year' < 'today'", F), ("'this year' >= 'today'", T),
    ("'last 7 days' = 'today'", T), ("'this year' = '2000-01-31'", F),
    ("'this year' > '2000-01-31'", T), ("'this year' < '2999-01-31'", T),
])
def test_two_constants_are_compared_like_a_column_with_the_first(
        registry, formula, passes):
    data = table().assign(name=["Robert", "Al", "Jo", "Bo"])
    assert plain(work(formula, data)) == [passes] * 4
    kept = run_node(registry, "flograph.transform.filter_rows",
                    {"query": f"{formula} or name == 'Al'"}
                    if "if" not in formula else {"query": formula},
                    table=data)["filtered"]
    assert len(kept) == (4 if passes else 1)


@pytest.mark.parametrize("formula, message", [
    ("'100' > 90", "Leave out the quotes"), ("'5' == 5", "Leave out the"),
    ("'03/04/2026' < '01/05/2026'", "Write both as in '2026-04-03'"),
])
def test_what_two_constants_stop_with_can_be_done(formula, message):
    with pytest.raises(FormulaError, match=re.escape(message)):
        work(formula)


@pytest.mark.parametrize("dtype", ["float64", "Int64", "object",
                                   "int64[pyarrow]"])
def test_a_blank_passes_only_not_equal(dtype):
    if "arrow" in dtype:
        pytest.importorskip("pyarrow")
    data = pd.DataFrame({"n": pd.Series([3, _, 4], dtype=dtype)})
    for formula, answer in (
            ("n <> 3", [F, T, T]), ("if(n != 3, 1, 0)", [0, 1, 1]),
            ("n = 3", [T, F, F]), ("if(n > 3, 1, 0)", [0, 0, 1]),
            ("not(n = 3)", [F, T, T]), ("isblank(n) or n = 3", [T, T, F])):
        assert plain(work(formula, data)) == answer, formula
        assert work(formula, data).dtype.kind in "bi"
    # As it was, in a formula that pandas could read all along.
    assert plain(work("n != 3", data)) == (
        [F, T, T] if dtype in ("float64", "object") else [F, _, T])


def test_decimals_of_a_database_are_the_numbers_they_show():
    data = pd.DataFrame({
        "cost": pd.Series([Decimal("9.99"), Decimal("0.10"), _, Decimal(2)],
                          dtype=object), "price": [9.99, 0.1, 1.0, 3.0]})
    assert plain(work("cost == 9.99", data)) == [T, F, F, F]
    assert plain(work("cost != 9.99", data)) == [F, T, T, T]
    assert plain(work("cost >= 0.1", data)) == [T, T, F, T]
    assert plain(work("cost < 0.1", data)) == [F, F, F, F]
    assert plain(work("cost in (0.1, 5)", data)) == [F, T, F, F]
    assert plain(work("cost = price", data)) == [T, T, F, F]


def test_so_are_those_of_arrow(registry):
    kind = pd.ArrowDtype(pytest.importorskip("pyarrow").decimal128(10, 2))
    data = pd.DataFrame({
        "cost": pd.array([Decimal("1.40"), Decimal("1.39"), _], dtype=kind),
        "price": [1.4, 1.4, 1.0]})
    for formula, answer in (
            ("cost == 1.4", [T, F, _]), ("cost > 1.4", [F, F, _]),
            ("cost <= 1.4", [T, T, _]), ("cost == price", [T, F, _]),
            ("cost != 1.4", [F, T, _]), ("cost <> 1.4", [F, T, T]),
            ("if(cost = 1.4, 1, 0)", [1, 0, 0])):
        assert plain(work(formula, data)) == answer, formula
    kept = run_node(registry, FILTER, {"query": "cost = 1.4"}, table=data)
    assert kept["filtered"].index.tolist() == [0]


def test_decimals_and_floats_in_columns_of_anything(registry):
    data = pd.DataFrame({
        "cost": pd.Series([Decimal("1.40"), Decimal("2.50"), _], dtype=object),
        "price": pd.Series([1.4, 2.6, 1.0], dtype=object),
        "short": [1.5, _, _],
        "id": pd.Series([Decimal(5), Decimal(ID), Decimal(ID + 1)],
                        dtype=object),
        "old": pd.Series([Decimal("1.5"), Decimal(ID), Decimal(ID)],
                         dtype=object)})
    for query, rows in (
            ("cost = price", [0]), ("cost < price", [1]),
            ("cost >= price", [0]),
            # `short` makes no float of an id, which would be its neighbour's
            ("coalesce(short, id) = old", [0, 1])):
        kept = run_node(registry, FILTER, {"query": query}, table=data)
        assert kept["filtered"].index.tolist() == rows, query


def test_decimals_and_floats_beside_a_column_of_arrow(registry):
    pa = pytest.importorskip("pyarrow")
    data = pd.DataFrame({
        "short": [1.5, 0.1 + 0.2, _, _, _], "n": range(5),
        "id": [Decimal(7), Decimal(7), Decimal(ID), Decimal(ID + 1), _],
        "old": [Decimal("1.5"), Decimal(1), Decimal(ID), Decimal(ID), _],
        "both": pd.Series([1.5, Decimal(2), _, 2.25, _], dtype=object),
        "price": pd.array([1.5, 2, 1, 2, _], dtype=pd.ArrowDtype(
            pa.float64()))}).astype(dict.fromkeys(
                ("id", "old"), pd.ArrowDtype(pa.decimal128(38, 6))))
    for query, rows in (
            ("coalesce(short, id) = old", [0, 2]),
            ("coalesce(short, id) <> old", [1, 3, 4]),
            ("if(n > 1, id, 1.5) > old", [1, 3]),
            # A blank in `both` passed this in the releases before
            ("price != both", [2, 3, 4])):
        kept = run_node(registry, FILTER, {"query": query}, table=data)
        assert kept["filtered"].index.tolist() == rows, query


@pytest.mark.parametrize("formula, rows", [
    ("size == \"5\"\"\"", [0]), ("name = 'O''Neil'", [0]),
    ("name in ('O''Neil', 'x''y')", [0]), ("name = 'O''''Neil'", [2]),
    ("left(name, 2) = 'O'''", [0, 2]), ("name = '''", []),
    ("name == 'O' 'Neil'", [1]), ("name == \"O'\"'Neil'", [0]),
    ("name.str.contains(r'O''\\w')", [0]), ("name = 'O\\'Neil'", [0]),
    ("size = \"\"", []), ("size == '5' # it's ''' here", [1]),
])
def test_a_quote_typed_twice_is_one_of_the_text(registry, formula, rows):
    data = pd.DataFrame({"size": ['5"', "5", "6"],
                         "name": ["O'Neil", "ONeil", "O''Neil"]})
    if "= '''" in formula:
        with pytest.raises(FormulaError, match="Three quotes in a row"):
            work(formula, data)
        return
    kept = run_node(registry, FILTER, {"query": formula}, table=data)
    assert kept["filtered"].index.tolist() == rows
    assert [row for row, passed in enumerate(plain(work(formula, data)))
            if passed] == rows


def test_it_is_joined_as_one_too():
    joined = work('"say ""hi"" " & name & " it\'s"')
    assert joined[0] == 'say "hi" Robert it\'s'


# ----------------------------------------------------- whole numbers, digits

ID = 12345678901234567          # as a decimal it ends in 68


def digits(answer) -> list:
    """The cells, with numbers made whole, so that one that lost its last
    digit is seen to have."""
    return [_ if pd.isna(cell) else cell if isinstance(cell, str)
            else int(cell) for cell in answer]


def test_an_id_has_the_same_digits_however_it_is_held():
    # A float holds the largest of these, and pandas looks at no other one.
    for cells in ([ID, _, ID + 1, 7], [ID, 5, ID + 1, 7], [12, _, 34, 1],
                  [12, 5, 34, 1]):
        for held, ids in ways_to_hold(cells).items():
            texts = [str(cell or "") for cell in cells]
            data = pd.DataFrame({"id": ids, "n": [1, 2, 3, 4]})
            for formula, answer in (
                    ("coalesce(id, 0)", [cell or 0 for cell in cells]),
                    ('coalesce(id, "-")', [cell or "-" for cell in cells]),
                    ("if(n > 1, id, 0)", [0, *cells[1:]]),
                    ("if(n > 1, 0, id)", [cells[0], 0, 0, 0]),
                    ("max(id, n)", [max(one or 0, at + 1) for at, one
                                    in enumerate(cells)]),
                    (f"min(id, {ID + 1})", [min(one or ID + 1, ID + 1)
                                            for one in cells]),
                    ("round(id, 0)", cells),
                    ("left(id, 17)", [one or _ for one in texts]),
                    ("right(id, 2)", [one[-2:] or _ for one in texts]),
                    ("len(id)", [len(one) for one in texts]),
                    ('id & ""', texts), ('"A" & id', ["A" + one for one in texts]),
                    ('coalesce(id, n) & ""',
                     [one or str(at + 1) for at, one in enumerate(texts)]),
                    (f"id = {cells[0]}", [T, F, F, F]),
                    (f"id <> {cells[2]}", [T, T, F, T]),
                    (f"id IN ({cells[2]}, 3)", [F, F, T, F])):
                assert digits(work(formula, data)) == answer, (held, formula)
                assert lost(formula, data) == [], (held, formula)


def test_two_ids_that_are_held_in_two_ways():
    first, other = [ID, _, 7, _], [ID + 2, ID + 3, 9, _]
    for one, ids in ways_to_hold(first).items():
        for two, old in ways_to_hold(other).items():
            data = pd.DataFrame({"id": ids, "old": old, "n": [1, 2, 3, 4]})
            for formula, answer in (
                    ("coalesce(id, old)", [ID, ID + 3, 7, _]),
                    ("if(n = 1, old, id)", [ID + 2, _, 7, _]),
                    ("max(id, old)", [ID + 2, ID + 3, 9, _]),
                    ("min(id, old)", [ID, ID + 3, 7, _]),
                    ("max(coalesce(id, old), 8)", [ID, ID + 3, 8, 8]),
                    ("round(coalesce(id, old))", [ID, ID + 3, 7, _]),
                    ('id & "" & old', [f"{ID}{ID + 2}", str(ID + 3), "79", ""])):
                assert digits(work(formula, data)) == answer, (one, two, formula)


SIGNS = {"=": operator.eq, "<>": operator.ne, "<": operator.lt,
         ">": operator.gt}


@pytest.mark.parametrize("first, other, typed", [
    ([_, _, ID, ID + 2, 7], [_, ID + 1, ID, ID + 3, 5], ID + 1),
    ([_, _, 1, 3, 9], [_, 1.4, 1.0, 3.07, 8.25], 1.4),
])
def test_what_a_function_gives_is_compared_like_any_other_column(
        registry, first, other, typed):
    """At once, in the next line and in a query. Row 0 is blank in both."""
    def passes(cells, sign, there) -> list:
        return [sign == "<>" if _ in (one, two) else SIGNS[sign](one, two)
                for one, two in zip(cells, there)]

    made = {"coalesce(new, old)": [two if one is _ else one
                                   for one, two in zip(first, other)],
            "if(n > 2, new, old)": other[:3] + first[3:]}
    for one, new in ways_to_hold(first).items():
        for two, old in ways_to_hold(other).items():
            data = pd.DataFrame({"new": new, "old": old, "n": range(5)})
            lines, wanted = [], {}
            for at, (formula, cells) in enumerate(made.items()):
                lines.append(f"made{at} = {formula}")
                for left, right, there in (
                        (formula, "old", other), (f"made{at}", "old", other),
                        (f"made{at}", typed, [typed] * 5)):
                    for yes, no in ("=", "<>"), ("<", ">"):
                        name = f"x{len(lines)}"
                        lines.append(f"{name} = if({left} {yes} {right}, 1, 0)"
                                     f" - if({left} {no} {right}, 1, 0)")
                        wanted[name] = [int(a) - int(b) for a, b in zip(
                            passes(cells, yes, there),
                            passes(cells, no, there))]
                # pandas can't put the None of `old` in an order
                odd = two == "object" and one in ("Float64", "double")
                for sign in SIGNS if not odd else ():
                    query = f"{formula} {sign} old"
                    kept = run_node(registry, FILTER, {"query": query},
                                    table=data)["filtered"]
                    assert [row in kept.index for row in range(5)] == passes(
                        cells, sign, other), (one, two, query)
            out = run_node(registry, TestSteps.EXPRESSION,
                           {"expressions": "\n".join(lines)}, table=data)
            for name, answer in wanted.items():
                assert out[name].tolist() == answer, (
                    one, two, lines[int(name[1:])])


@pytest.mark.parametrize("gap", [_, "", " "])
@pytest.mark.parametrize("held", [int, Decimal])
def test_an_id_among_blanks_keeps_its_last_digit(registry, held, gap):
    """pandas can't order a None, or add to it, so the step tries again. JSON
    and SQLite can have an empty text there."""
    data = pd.DataFrame({
        "id": pd.Series([gap, held(ID), held(ID + 1), held(7)], dtype=object),
        "old": pd.array([_, ID + 1, ID + 1, 5], dtype="Int64"),
        "one": [1] * 4})
    out = run_node(registry, TestSteps.EXPRESSION, {
        "expressions": "below = if(id < old, 1, 0)\n"
                       "next = if(id + 1 = old, 1, 0)\n"
                       "times = if(id < old, one * 4 / one.sum(), 0)\n"
                       "before = coalesce(id - 1, 0)"}, table=data)
    for name in ("below", "next", "times"):
        assert out[name].tolist() == [0, 1, 0, 0], name
    assert out["before"].tolist() == [0, ID - 1, ID, 6]


@pytest.mark.parametrize("formula, answer", [
    ("if(units > 0, units / units.sum(), 0)", 0.25),
    ("if(units > 0, units / units.agg('sum'), 0)", 0.25),
    ("coalesce(units * 10, 0)", 2.5e19), ("coalesce(units ^ 2, 0)", 6.25e36),
    ("coalesce((units - 1).mul(10), 0)", 2.5e19),
    ("coalesce(most + 0 + most, 0)", 1e19),
])
@pytest.mark.parametrize("held", [int, Decimal])
def test_long_whole_numbers_do_not_run_over(registry, held, formula, answer):
    """Beyond 9.2e18 an Int64 goes on below nought, without a word."""
    data = pd.DataFrame({name: pd.Series([_] + [held(cell)] * 4, dtype=object)
                         for name, cell in (("units", 25 * 10 ** 17),
                                            ("most", 5 * 10 ** 18))})
    out = run_node(registry, TestSteps.EXPRESSION, {
        "expressions": f"new = {formula}"}, table=data)
    assert out["new"].astype(float).tolist() == pytest.approx(
        [0] + [answer] * 4)


def test_an_old_formula_with_an_id_among_blanks_keeps_its_type(registry):
    """Int64 has another answer for a blank."""
    data = pd.DataFrame({"id": pd.Series([ID, _, 7], dtype=object)})
    out = run_node(registry, TestSteps.EXPRESSION, {
        "expressions": "old = id + 1\nlow = ~(id + 1 > 8)\n"
                       "new = if(id > 7, id, 0)"}, table=data)
    assert out["old"].dtype == "float64" and out["old"].tolist()[2] == 8
    assert out["low"].dtype == bool and out["low"].tolist() == [F, T, T]
    assert out["new"].tolist() == [ID, 0, 0]


def test_an_amount_reads_the_same_however_it_is_held():
    for cells in ([1.25, _, 1234.75, -0.05], [1.25, 0.15, 1234.75, -0.05]):
        for held, amounts in ways_to_hold(cells).items():
            texts = ["" if one is _ else str(one) for one in cells]
            data = pd.DataFrame({"amount": amounts, "n": [1, 2, 3, 4],
                                 "unit": ["kg", "x", _, "x"]})
            for formula, answer in (
                    ("coalesce(amount, 0)", [one or 0 for one in cells]),
                    ("if(n > 1, amount, 0.5)", [.5, *cells[1:]]),
                    ("if(n > 1, amount, n)", [1, *cells[1:]]),
                    ("max(amount, 1.5)", [1.5, 1.5, 1234.75, 1.5]),
                    ("min(amount, n)", [1, cells[1] or 2, 3, -0.05]),
                    ("left(amount, 3)", [one[:3] or _ for one in texts]),
                    ("len(amount)", [len(one) for one in texts]),
                    ("amount & unit", [texts[0] + "kg", texts[1] + "x",
                                       texts[2], texts[3] + "x"]),
                    ("amount = 1234.75", [F, F, T, F]),
                    ("if(amount = 1.25, 1, 0)", [1, 0, 0, 0])):
                got = [float(cell) if isinstance(cell, Decimal) else cell
                       for cell in plain(work(formula, data))]
                assert got == answer, (held, formula)


@pytest.mark.parametrize("formula, answer", [
    ("coalesce(id, old)", [ID, 1002, 3]),
    ("coalesce(old, id)", [ID, 1002, 1003]),
    ("if(isblank(id), old, id)", [ID, 1002, 3]),
    ("max(id, old)", [ID, 1002, 1003]), ("min(id, ID2)", [ID, ID + 2, 3]),
    ("max(loose, 5)", [ID, 5, 5]), ("round(id, -2)", [ID + 33, _, 0]),
    ("round(ID2, 0)", [ID, ID + 2, 4]),
])
def test_a_long_number_keeps_its_last_digit(formula, answer):
    data = pd.DataFrame({
        "id": pd.array([ID, _, 3], dtype="Int64"), "old": [_, 1002, 1003],
        "ID2": [ID, ID + 2, 4], "loose": pd.Series([ID, _, 3], dtype=object)})
    got = work(formula, data)
    assert plain(got) == answer and got.dtype.kind == "i"
    assert lost(formula, data) == []


def test_one_that_has_to_stand_beside_decimals_is_said():
    data = pd.DataFrame({"id": [ID, 2, ID], "part": [.5, _, 1.5],
                         "ok": [T, T, F]})
    for formula, many in (("if(ok, id, part)", 1), ("max(id, part)", 2),
                          ("coalesce(part, id)", 0)):
        lines = lost(formula, data)
        assert len(lines) == (many > 0), formula
        for line in lines:
            assert line.startswith(f"{many} of the whole numbers in id")
            assert 'id & ""' in line and line.endswith(f"such as '{ID}'")


@pytest.mark.parametrize("cells", [
    pd.Series([10 ** 20, _, 3], dtype=object),
    pd.array([2 ** 64 - 1, _, 3], dtype="UInt64"),
    np.array([2 ** 64 - 1, 1, 3], dtype="uint64")])
def test_a_number_beyond_64_bits_is_kept_or_refused(cells):
    data = pd.DataFrame({"long": cells, "small": [1, 2, 9], "ok": [T, F, T]})
    first = data["long"].iloc[0]
    for formula in ("max(long, 5)", "round(long, -1)", "min(small, long)"):
        with pytest.raises(FormulaError, match='long & "" makes text of them'):
            work(formula, data)
    for formula in ("if(ok, long, small)", "coalesce(long, small)"):
        assert plain(work(formula, data))[0] == first, formula
    assert plain(work('long & ""', data))[0] == str(first)
    with pytest.raises(FormulaError, match="long > 0, and long holds numbers"):
        work("ok and long", data)


@pytest.mark.parametrize("long", [ID, Decimal(ID)])
def test_a_long_one_among_decimals_of_its_own_column_is_said(long):
    data = pd.DataFrame({"mixed": pd.Series([long, 2.5 if isinstance(
        long, int) else Decimal("2.5"), _], dtype=object)})
    for formula in ("max(mixed, 5)", "round(mixed, 1)"):
        line, = lost(formula, data)
        assert line.startswith("1 of the whole numbers in mixed")


@pytest.mark.parametrize("formula, text", [
    ('0.1 + 0.2 & ""', "0.3"), ('third & "%"', "16.6666666666667%"),
    ('price & ""', "1.005"), ('id & ""', str(ID)), ('1.0 & "x"', "1x"),
    ('big & ""', "1234567890123456.5"), ('small & ""', "1e-07"),
])
def test_a_decimal_is_joined_with_the_digits_excel_shows(formula, text):
    data = pd.DataFrame({"third": [100 / 6], "price": [1.005], "id": [ID],
                         "big": [1234567890123456.5], "small": [1e-7]})
    for data in (data, data.astype(object)):
        joined = work(formula, data)        # one text, or a column of them
        assert joined == text if isinstance(joined, str) else plain(
            joined) == [text]


def test_arrows_numbers_work_with_what_a_function_gives():
    """pandas mixes Arrow's whole numbers with none of its own."""
    pytest.importorskip("pyarrow")
    data = table()[["day", "qty", "price"]].convert_dtypes(
        dtype_backend="pyarrow")
    assert plain(work("year(day) - qty", data)) == [2022, 2025, _, 2019]
    assert plain(work("price * month(day)", data)) == [2.5, 40.0, _, -2.5]
    assert plain(work("if(qty > 3, qty, 0) + qty", data)) == [8, 1, 3, 10]


def test_a_chain_of_arrows_ids_and_decimals_goes_pair_by_pair(registry):
    """`fee` is a float beside 2.5 only: Arrow has none for a long id."""
    pytest.importorskip("pyarrow")
    data = pd.DataFrame({
        "id": pd.array([1, _, ID, 4], dtype="int64[pyarrow]"),
        "fee": pd.Series([Decimal("2.5"), Decimal(2), _, Decimal("9.99")],
                         dtype=object)})
    assert plain(work("id < fee <= 2.5", data)) == [T, _, F, F]
    assert plain(work("9.99 >= fee > id", data)) == [T, _, F, T]
    kept = run_node(registry, FILTER, {"query": "id < fee <= 9.99"}, table=data)
    assert kept["filtered"].index.tolist() == [0, 3]


def test_numbers_that_pandas_cannot_mix_are_no_python_error(registry):
    pytest.importorskip("pyarrow")
    data = pd.DataFrame({"one": pd.array([1, _], dtype="Int64"),
                         "two": pd.array([.5, 2], dtype="double[pyarrow]")})
    for type_id, params in (
            (TestSteps.EXPRESSION, {"expressions": "x = one + two"}),
            (TestSteps.EXPRESSION,
             {"expressions": "x = (one > 0) and (two >= one)"}),
            ("flograph.transform.filter_rows", {"query": "one + two > 1"})):
        with pytest.raises((TypeError, ValueError)) as stop:
            run_node(registry, type_id, params, table=data)
        assert "Convert Types can make them all float" in str(stop.value)
    assert plain(work("round(one + two, 1)", data)) == [1.5, _]


@pytest.mark.parametrize("query", ["qty < limit", "words > qty",
                                   "qty > 1 and qty < limit"])
def test_nor_is_a_gap_among_objects_in_a_query(registry, query):
    data = table().assign(limit=pd.Series([_, 1, 3, 9], dtype=object),
                          words=pd.Series(["a", _, "c", "d"], dtype=object))
    with pytest.raises(TypeError, match="^These columns can't be worked out"):
        run_node(registry, "flograph.transform.filter_rows",
                 {"query": query}, table=data)


def test_a_made_column_is_named_for_what_it_holds():
    with pytest.raises(FormulaError, match=r"\(code & 'x'\) holds text"):
        work('(code & "x") * 2')


def test_coalesce_goes_past_an_empty_text():
    assert plain(work('coalesce("", name, "-")')) == ["Robert", "Al", "Jo", "-"]
    assert plain(work('coalesce(name, "")')) == ["Robert", "Al", "Jo", ""]


def test_dates_with_and_without_a_time_zone_are_said():
    data = table()
    data["zoned"] = data["day"].dt.tz_localize("UTC")
    line, = said("if(ok, zoned, day)", data)
    assert "with a time zone in some rows and dates without" in line
    assert said("if(ok, end, day)", data) == []
    with pytest.raises(FormulaError, match="zoned, which has a time zone"):
        work("max(day, zoned)", data)


# ------------------------------------------- what pandas could do all along

def outcome(formula, data):
    """(the answer or None, what was said)."""
    ctx = FakeContext()
    try:
        return evaluate(data, formula, ctx), ctx.logs
    except Exception:
        return None, []


def same(one, two) -> bool:
    if isinstance(one, pd.Series):
        try:        # a step gives the answer a name of its own
            pd.testing.assert_series_equal(one, two, check_names=False)
        except AssertionError:
            return False
        return True
    if isinstance(one, np.ndarray):
        return isinstance(two, np.ndarray) and pd.Series(one).equals(
            pd.Series(two))
    return type(one) is type(two) and (one == two or one != one)


def changed(written, data, monkeypatch) -> tuple:
    """(how many of these formulas pandas can work out by itself, those among
    them that now have another answer or say something else)."""
    now = {formula: outcome(formula, data) for formula in written}
    with monkeypatch.context() as judge:        # nothing here is ours
        judge.setattr(formulas, "read", lambda text, columns=(): None)
        before = {formula: outcome(formula, data) for formula in written}
    held = {formula: answer for formula, answer in before.items()
            if answer[0] is not None}
    return len(held), [
        formula for formula, (answer, logs) in held.items()
        if not same(answer, now[formula][0]) or logs != now[formula][1]]


def formulas_as_typed(count: int) -> list:
    """Formulas put together at random, of what a formula could hold before."""
    rnd = random.Random(7)
    pick = rnd.choice
    numbers = ["price", "qty", "a", "b", "whole", "unit price", "`unit price`"]
    texts = ["region", "name", "code", "kind"]

    def number(deep):
        way = rnd.random()
        if not deep or way < .25:
            return pick([*numbers, "2", "0.5", "-1"])
        if way < .6:
            return (f"{number(deep - 1)} {pick('+ - * / // % **'.split())} "
                    f"{number(deep - 1)}")
        if way < .7:
            return f"({number(deep - 1)})"
        if way < .8:
            return f"{pick(['abs', 'sqrt', 'floor', 'log'])}({number(deep - 1)})"
        return pick(numbers[:4]) + pick([
            ".sum()", ".round(1)", ".fillna(0)", ".max()", ".shift(1)",
            ".clip(lower=1)", ".rank(method='first')", ".between(1, 3)"])

    def text():
        return pick([*texts, f"{pick(texts)} + {pick(texts)}",
                     f"{pick(texts[:3])}.max() + 'x'",
                     pick(texts[:3]) + pick([".str.upper()", ".fillna('-')",
                                             ".str.len()", ".str.cat(code)"])])

    def test(deep):
        one = pick([
            f"{number(1)} {pick('> < >= <= == !='.split())} {number(1)}",
            f"{pick(texts)} {pick(['==', '!='])} {pick(['North', 'x'])!r}",
            f"day {pick(['==', '>', '<='])} '2026-01-31'",
            f"{pick(texts)} in ('North', \"Al\")", "ok", "maybe", "not ok",
            "~ok", f"{pick(texts)}.isna()", "region.str.contains('o')"])
        return one if not deep else pick([
            f"{one} {pick(['and', 'or', '&', '|'])} {test(deep - 1)}",
            f"({one}) {pick(['&', '|'])} ({test(deep - 1)})",
            f"{one} {pick(['&', '|'])} {pick([text(), number(0)])}"])

    return [pick([lambda: number(3), text, lambda: test(2),
                  lambda: f"({test(1)}) * {number(1)}",
                  lambda: f"{number(2)} # a <> b & c",
                  lambda: f"{number(1)} & {number(1)}"])()
            for _i in range(count)]


@pytest.mark.parametrize("rows", [4, 1, 0])
def test_what_worked_before_gives_the_same_answer(rows, monkeypatch):
    held, other = changed(formulas_as_typed(300), table().iloc[:rows],
                          monkeypatch)
    # shift(1) of one row has nothing in it, and so it joins.
    assert held > 150 and [one for one in other if not (
        rows == 1 and ".shift(1) & " in one)] == []


@pytest.mark.parametrize("formula", [
    "'a' + 'b'", "price.values + 1", "index + 1", "index & ok", "1_000 * a",
    "region == r'North'", "region == 'a' + 'b'", "[1, 2, 3, 4]", "qty @ qty",
    "(ok & maybe) | (a > 2)", "ok & region", "day + '1 days'", "True",
    "region.max() + 'x'", "a == 1 == ok", "a if False else b"])
def test_and_so_do_the_odd_ones(formula, monkeypatch):
    assert changed([formula], table(), monkeypatch)[1] == []


def test_and_arrows_own_text(monkeypatch):
    pa = pytest.importorskip("pyarrow")
    data = pd.DataFrame({"t": pd.array(["ab", _, "cd"],
                                       dtype=pd.ArrowDtype(pa.string()))})
    for rows in (3, 0):
        held, other = changed(["t + 'x'", "t + t", "t == 'ab'"],
                              data.iloc[:rows], monkeypatch)
        assert held == 3 and other == []
    assert plain(work("'x' + t + 'y'", data)) == ["xaby", _, "xcdy"]


def test_two_columns_of_any_kind_with_an_and_between_them(monkeypatch):
    data = table().assign(
        words=pd.Series(["x", _, "y", "z"], dtype=object),
        lots=pd.Series(["x", 1, _, T], dtype=object),
        flags=pd.Series([T, _, F, T], dtype=object),
        tenth=[Decimal("1.5"), _, Decimal(2), _])
    names = ["price", "qty", "region", "kind", "ok", "maybe", "day", "empty",
             "words", "lots", "flags", "tenth"]
    held, other = changed(
        [f"{one} {sign} {two}" for one in names for two in names
         for sign in "&|+"], data, monkeypatch)
    assert held > 100
    # What changed. Beside a column with nothing in it, & and | were False in
    # every row, whatever the other one held. Now & joins, and a blank or true
    # is true.
    assert other == [
        "qty & empty", "empty & price", "empty & qty", "empty | ok",
        "empty & words", "empty & lots", "empty | flags", "empty & tenth"]

