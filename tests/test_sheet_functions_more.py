"""The wider function library, through real formulas on a real sheet:
lookups, conditional aggregates, IFERROR and the IS… checks, maths, text and
dates, and date arithmetic."""
from datetime import date

import pytest

from flograph.core import dates
from flograph.core.sheet import (FUNCTION_CATEGORIES, FUNCTION_HELP,
                                 FUNCTION_NAMES, evaluate_sheet, parse_sheet)
from flograph.core.sheet.values import FormulaError

# Region  Product  Units  Price   Date
ROWS = [
    ["North", "Widget", "10", "2.5", "2026-01-05"],
    ["South", "Gadget", "4", "9.99", "2026-01-12"],
    ["North", "Gizmo", "7", "14", "2026-02-01"],
    ["East", "Widget", "", "2.5", "2026-03-15"],
    ["South", "Widget", "20", "2.5", "2026-03-31"],
]


def calc(formula):
    """Evaluate `formula` in a spare column of the table above."""
    sheet = parse_sheet({
        "columns": [{"name": n} for n in
                    ("Region", "Product", "Units", "Price", "Date", "X")],
        "rows": [row + [""] for row in ROWS]})
    sheet.rows[0][5] = formula
    result = evaluate_sheet(sheet)
    return result.values[0][5]


@pytest.mark.parametrize("formula,want", [
    # conditional aggregates
    ('=SUMIF([Region], "North", [Units])', 17.0),
    ('=SUMIF(C1:C5, ">5")', 37.0),
    ('=SUMIFS([Units], [Region], "South", [Product], "Wid*")', 20.0),
    ('=COUNTIF([Product], "Widget")', 3.0),
    ('=COUNTIF([Units], "<>")', 4.0),
    ('=COUNTIFS([Region], "North", [Price], ">=10")', 1.0),
    ('=AVERAGEIF([Product], "Widget", [Price])', 2.5),
    ('=MAXIFS([Units], [Region], "North")', 10.0),
    ('=MINIFS([Price], [Product], "<>Widget")', 9.99),
    ("=COUNTBLANK(C1:C5)", 1.0),
    ('=COUNTIF([Date], ">2026-02-01")', 2.0),
    # lookups
    ('=VLOOKUP("Gizmo", B1:D5, 3, FALSE)', 14.0),
    ('=XLOOKUP("Gadget", [Product], [Region])', "South"),
    ('=XLOOKUP("Nope", [Product], [Region], "none")', "none"),
    ('=MATCH("East", [Region], 0)', 4.0),
    ("=INDEX(A1:D5, 3, 2)", "Gizmo"),
    ("=INDEX([Product], 2)", "Gadget"),
    ('=CHOOSE(2, "lo", "mid", "hi")', "mid"),
    ("=VLOOKUP(5, {}, 2)".format("C1:D2"), FormulaError("#N/A")),
    # logic and errors
    ("=IFERROR(1/0, 99)", 99.0),
    ('=IFNA(MATCH("zz", [Region], 0), "missing")', "missing"),
    ('=IFS(C1>50, "big", C1>5, "mid", TRUE, "small")', "mid"),
    ('=SWITCH(A1, "South", 1, "North", 2, 0)', 2.0),
    ("=ISBLANK(C4)", True),
    ("=ISNUMBER(C1)", True),
    ("=ISTEXT(A1)", True),
    ("=ISERROR(1/0)", True),
    ("=XOR(TRUE, FALSE)", True),
    # maths
    ("=ROUNDUP(2.341, 1)", 2.4),
    ("=ROUNDDOWN(-2.349, 2)", -2.34),
    ("=INT(-2.5)", -3.0),
    ("=SUMPRODUCT([Units], [Price])", 25 + 39.96 + 98 + 50),
    ("=MEDIAN(C1:C5)", 8.5),
    ("=LARGE([Units], 2)", 10.0),
    ("=SMALL([Units], 1)", 4.0),
    ("=RANK(C3, [Units])", 3.0),
    ("=LOG(8, 2)", 3.0),
    ("=PRODUCT(2, 3, 4)", 24.0),
    # text
    ('=SUBSTITUTE("a-b-c", "-", " ")', "a b c"),
    ('=SUBSTITUTE("a-b-c", "-", " ", 2)', "a-b c"),
    ('=FIND("g", "Gadget")', 4.0),
    ('=SEARCH("g", "Gadget")', 1.0),
    ('=REPLACE("Widget", 1, 3, "Gad")', "Gadget"),
    ('=PROPER("hello wide world")', "Hello Wide World"),
    ('=REPT("ab", 3)', "ababab"),
    ('=TEXTJOIN(", ", TRUE, A1:A3)', "North, South, North"),
    ('=VALUE("£1,200")', 1200.0),
    ('=VALUE("25%")', 0.25),
    ('=TEXT(1234.5, "#,##0.00")', "1,234.50"),
    ('=TEXT(0.256, "0.0%")', "25.6%"),
    ('=TEXT(E1, "dd/mm/yyyy")', "05/01/2026"),
    ('=TEXT(E1, "d mmm yyyy")', "5 Jan 2026"),
    ('=EXACT("a", "A")', False),
    # dates
    ("=DATE(2026, 13, 1)", "2027-01-01"),
    ("=DATE(2026, 3, 0)", "2026-02-28"),
    ("=YEAR(E1)", 2026.0),
    ("=MONTH(E3)", 2.0),
    ("=DAY(E5)", 31.0),
    ("=WEEKDAY(E1)", 2.0),           # 5 Jan 2026 is a Monday
    ("=WEEKDAY(E1, 2)", 1.0),
    ("=EDATE(E5, 1)", "2026-04-30"),
    ("=EOMONTH(E1, 1)", "2026-02-28"),
    ("=DAYS(E2, E1)", 7.0),
    ('=DATEDIF("2020-05-10", "2026-03-01", "Y")', 5.0),
    ('=DATEDIF("2020-05-10", "2026-03-01", "YM")', 9.0),
    ("=NETWORKDAYS(E1, E2)", 6.0),
    # date arithmetic
    ("=E1+7", "2026-01-12"),
    ("=E2-E1", 7.0),
    ("=E3-1", "2026-01-31"),
    ('=E1="5/1/2026"', True),
    # the largest of a column of dates is a date; of anything else, as before
    ("=MAX([Date])", "2026-03-31"),
    ("=MIN(E1:E5, C4)", "2026-01-05"),
    ('=MAX("tbc", E1:E5)', "2026-03-31"),
    ('=MAX(E1, "1 Feb 2027")', "2027-02-01"),
    ('=MAX("2026-01-05 09:30", E1)', "2026-01-05 09:30:00"),
    ('=MAXIFS([Date], [Region], "North")', "2026-02-01"),
    ('=MINIFS([Date], [Units], ">9")', "2026-01-05"),
    ('=MINIFS([Date], [Region], "West")', 0.0),
    ("=MAX([Region])", 0.0),
    ("=MAX(A1:E5)", 20.0),
])
def test_formula(formula, want):
    got = calc(formula)
    if isinstance(want, FormulaError):
        assert isinstance(got, FormulaError) and got.code == want.code
    elif isinstance(want, float):
        assert got == pytest.approx(want)
    else:
        assert got == want


def test_today():
    assert calc("=TODAY()") == date.today().isoformat()


US = [["01/15/2027", "100", "12-13-26"], ["11/30/2026", "50", "12-11-26"],
      ["02/28/2027", "25", "12-34-56"], ["n/a", "1", ""]]


def _in_order(formula, order):
    sheet = parse_sheet({
        "columns": [{"name": n} for n in ("Due", "Amount", "Code", "X")],
        "rows": [row + [""] for row in US]})
    sheet.rows[0][3] = formula
    with dates.using(order):
        result = evaluate_sheet(sheet)
    return result.values[0][3], result


@pytest.mark.parametrize("formula,want", [
    ('=IF(A1<"2026-12-23", "late", "ok")', "ok"),
    ('=A1="2027-01-15"', True),
    ("=A1<>A2", True),
    ('=SUMIF([Due], ">=2027-01-01", [Amount])', 125.0),
    ('=SUMIFS([Amount], [Due], "2027-01-15")', 100.0),
    ('=AVERAGEIF([Due], "<2027-01-01", [Amount])', 50.0),
    ("=COUNTIF([Due], A3)", 1.0),
    ('=COUNTIF([Due], "<>2027-01-15")', 3.0),
    ('=XLOOKUP("2027-02-28", [Due], [Amount])', 25.0),
    ('=XLOOKUP("2027-01-01", [Due], [Amount], "", 1)', 100.0),
    ('=VLOOKUP("2027-01-15", A1:B4, 2, FALSE)', 100.0),
    ('=MATCH("2027-01-20", A1:A2, 1)', 2.0),
    ('=SWITCH(A1, "2027-01-15", "yes", "no")', "yes"),
    ("=A1+30", "2027-02-14"),
    ("=A1-A2", 46.0),
    ("=EDATE(A1, 1)", "2027-02-15"),
    ('=TEXT(A1, "d mmm yyyy")', "15 Jan 2027"),
    ('=NETWORKDAYS("2027-01-11", "2027-01-15", A1)', 4.0),
    ("=MAX(A1:A3)", "2027-02-28"),
    ('=MINIFS([Due], [Amount], ">1")', "2026-11-30"),
    ('=IFERROR(A1+30, "none")', "2027-02-14"),
])
def test_a_date_the_other_way_round_is_no_answer(formula, want):
    """Read in its own order it works; in the other the cell is an error
    that says so, IFERROR or not, and never an answer."""
    got, result = _in_order(formula, "month")
    assert got == (pytest.approx(want) if isinstance(want, float) else want)
    assert not result.wrong_dates
    got, result = _in_order(formula, "day")
    assert isinstance(got, FormulaError)
    assert "can't be day first" in result.errors[(0, 3)]
    assert result.wrong_dates[(0, 3)] in [row[0] for row in US]


@pytest.mark.parametrize("formula,want", [
    ('=A1="01/15/2027"', True),             # the same text is the same date
    ('=IF(A4="2027-01-15", 1, 0)', 0.0),    # n/a is no date
    ('=COUNTIF([Amount], ">20")', 3.0),
    ('=A1&" due"', "01/15/2027 due"),
    ("=COUNTA([Due])", 4.0),
    # sort codes, or shelves, that happen to read as dates
    ('=XLOOKUP("12-13-26", [Code], [Amount])', 100.0),
    ('=COUNTIF([Code], "12-11-26")', 1.0),
    ('=COUNTIF([Code], "2026-12-13")', 0.0),
    ("=C1=C2", False),
])
def test_what_asks_nothing_of_a_date_goes_on(formula, want):
    for order in ("day", "month"):
        got, result = _in_order(formula, order)
        assert got == want and not result.wrong_dates


# shelves, versions and months, beside one real date
LABELS = [["12-05-26", "10", "2026-04"], ["2026-05-12", "20", "2026-05"],
          ["1.10.12", "40", "2026-10"], ["", "80", ""],
          ["n/a", "160", "Q1 2026"], ["2025.4.3", "320", "2025.04.03"]]


def _labels(formula, col_type="auto", order="day"):
    sheet = parse_sheet({"version": 2, "columns": [
        {"name": "Code", "type": col_type}, {"name": "Amount"},
        {"name": "Month"}, {"name": "X"}],
        "rows": [row + [""] for row in LABELS]})
    sheet.rows[0][3] = formula
    with dates.using(order):
        return evaluate_sheet(sheet).values[0][3]


@pytest.mark.parametrize("formula,want", [
    ('=COUNTIF([Code], "2026-05-12")', 1.0),
    ('=COUNTIF([Code], "12-05-26")', 1.0),
    ('=COUNTIF([Code], ">2026-01-01")', 1.0),
    ('=SUMIF([Code], "<>2026-05-12", [Amount])', 610.0),
    ('=MATCH("2026-05-12", [Code], 0)', 2.0),
    ('=VLOOKUP("1.10.12", A1:B5, 2, FALSE)', 40.0),
    ('=COUNTIF([Code], "2025.04.03")', 0.0),
    ('=COUNTIF([Code], "2025-04-03")', 0.0),
    ("=A6=C6", False),
    ('=XLOOKUP("2026-05-12", [Code], [Amount])', 20.0),
    ('=SUMIF([Month], "2026-04", [Amount])', 10.0),
    ('=COUNTIF([Month], "2026-04-01")', 0.0),
    ('=COUNTIF([Month], ">2026-04-15")', 0.0),
    ('=MATCH("2026-05", C1:C3, 1)', 2.0),
    ("=MAX([Month])", 0.0),
    ("=C1<C2", True),
    ("=A1<A3", False),
    ('=C1="2026-04-01"', False),
    ('=SWITCH(C1, "2026-04-01", 1, 0)', 0.0),
    ('=A1&"!"', "12-05-26!"),
])
@pytest.mark.parametrize("order", ["day", "month"])
@pytest.mark.parametrize("col_type", ["auto", "text"])
def test_a_code_or_a_month_is_a_label(formula, want, order, col_type):
    assert _labels(formula, col_type, order) == want


def test_a_code_is_a_day_where_the_column_is_of_dates():
    # as the grid shows it and the step gives it out
    assert _labels("=A1", "date") == "2026-05-12"
    assert _labels("=A1", "date", "month") == "2026-12-05"
    assert _labels("=A6", "date") == "2025-04-03"
    assert _labels('=COUNTIF([Code], "2026-05-12")', "date") == 2
    assert _labels('=COUNTIF([Code], "12-05-26")', "date") == 2
    assert _labels('=SUMIF([Code], "12-05-26", [Amount])', "date") == 30


def test_a_code_where_a_date_is_asked_for():
    assert _labels("=A1+7") == "2026-05-19"
    assert _labels("=A1+7", order="month") == "2026-12-12"
    assert _labels('=A1<"2026-06-01"') is True
    assert _labels("=C1+1").code == "#VALUE!"     # a month has no day
    assert _labels("=A2+99999999").code == "#NUM!"


def test_an_amount_written_with_a_comma_is_compared_by_value():
    """`<` and `>` go by value as `=` does, not by letters or not at all."""
    sheet = parse_sheet({"version": 2, "columns": [
        {"name": "Paid"}, {"name": "X"}],
        "rows": [["1,234", '=COUNTIF([Paid], "<="&A1)'],
                 ["9,000", '=COUNTIF([Paid], ">1,500")'], ["n/a", ""],
                 ["", ""], ["1,234", ""]]})
    assert [row[1] for row in evaluate_sheet(sheet).values[:2]] == [2, 1]


LONG = [["9007199254740993", "first"], ["9007199254740992", "second"],
        ["12345678901234567890", "third"]]


@pytest.mark.parametrize("formula,want", [
    ("=A1", 9007199254740993),
    ('="No. "&A1', "No. 9007199254740993"),
    ("=A1=A2", False),
    ("=A1>A2", True),
    ('=A1="9007199254740993"', True),
    ("=COUNTIF([Id], A2)", 1.0),
    ('=COUNTIF([Id], "9007199254740993")', 1.0),
    ('=COUNTIF([Id], ">9007199254740992")', 2.0),
    ("=XLOOKUP(A2, [Id], [What])", "second"),
    ("=VLOOKUP(12345678901234567890, A1:B3, 2, FALSE)", "third"),
    ("=MATCH(A1, [Id], -1)", 1.0),
    ("=MAX(A1:A2)", 9007199254740993),
    ('=MINIFS([Id], [What], "first")', 9007199254740993),
    ("=SMALL([Id], 2)", 9007199254740993),
    ("=RANK(A1, [Id])", 2.0),
    ('=VALUE("9007199254740993")', 9007199254740993),
])
def test_a_long_whole_number_keeps_its_digits(formula, want):
    sheet = parse_sheet({"columns": [{"name": "Id"}, {"name": "What"},
                                     {"name": "X"}],
                         "rows": [row + [""] for row in LONG]})
    sheet.rows[0][2] = formula
    assert evaluate_sheet(sheet).values[0][2] == want


def test_lookup_ignores_errors_elsewhere_in_the_table():
    sheet = parse_sheet({"columns": [{"name": "k"}, {"name": "v"},
                                     {"name": "x"}],
                         "rows": [["a", "=1/0", ""], ["b", "2", ""],
                                  ["", "", '=VLOOKUP("b", A1:B2, 2, FALSE)']]})
    assert evaluate_sheet(sheet).values[2][2] == 2.0


def test_every_function_is_documented_in_a_category():
    documented = {entry[0] for entry in FUNCTION_HELP}
    assert set(FUNCTION_NAMES) - {"AVG"} <= documented   # AVG: an alias
    assert all(entry[4] in FUNCTION_CATEGORIES for entry in FUNCTION_HELP)
    assert len(FUNCTION_NAMES) > 90
