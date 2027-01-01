"""A Table with an input keeps on record which columns were the input's
(Sheet.wired). When the step before gives others, those that are gone leave
the table, and the user's formulas go on reading the columns they read. One
that is gone and that a formula reads stays, with #REF! in its cells."""
import json

import pandas as pd
import pytest

from flograph.core.sheet import (
    evaluate_sheet, merge_linked_sheet, parse_sheet, sheet_from_dataframe,
    sheet_to_dict,
)
from flograph.core import NodeRegistry, compile_run
from tests.conftest import FakeContext

INPUT = pd.DataFrame({"Id": [1, 2], "Qty": [3, 4], "Price": [10, 20]})


def sheet(columns, *rows, **more):
    names = columns.split() if isinstance(columns, str) else columns
    return parse_sheet({"version": 2, "columns": [{"name": n} for n in names],
                        "rows": [list(row) for row in rows], **more})


def edited(total="=C{0}*D{0}", given=INPUT, rate=("2", "3"), **more):
    """Rate, Disc and Total beside the input, stored as an edit stores it."""
    typed = sheet([*given.columns, "Rate", "Disc", "Total"],
                  *[[""] * given.shape[1] + [rate[n], str(100 * n + 100), total.format(n + 1)] for n in range(2)],
                  **more)
    stored = merge_linked_sheet(sheet_from_dataframe(given), typed)
    return parse_sheet(json.loads(json.dumps(sheet_to_dict(stored))))


def merged(given, stored):
    out = merge_linked_sheet(sheet_from_dataframe(given), stored)
    result = evaluate_sheet(out)
    at = out.column_names().index("Total")
    return " ".join(out.column_names()), ("stops" if result.errors else [row[at] for row in result.values]), out


def test_the_record_is_kept():
    stored = edited()
    assert stored.wired == ["Id", "Qty", "Price"] == stored.copy().wired
    assert merged(INPUT, stored)[:2] == ("Id Qty Price Rate Disc Total", [20, 60])
    assert "wired" not in sheet_to_dict(sheet("A B", ["", ""]))
    for junk in ("Id", 3, None, {}):
        assert sheet("A", [""], wired=junk).wired is None


CHANGES = {
    "renamed": (INPUT.rename(columns={"Qty": "Pieces"}), "Id Pieces Price"),
    "one more in front": (INPUT.assign(New=7)[["New", "Id", "Qty", "Price"]], "New Id Qty Price"),
    "one more behind": (INPUT.assign(New=7), "Id Qty Price New"),
    "split": (INPUT.assign(**{"Id2": 9})[["Id", "Id2", "Qty", "Price"]], "Id Id2 Qty Price"),
    "one fewer": (INPUT[["Id", "Price"]], "Id Price"),
    "another order": (INPUT[["Price", "Id", "Qty"]], "Price Id Qty"),
    "all others": (INPUT.rename(columns=str.upper), "ID QTY PRICE")}


@pytest.mark.parametrize("total", ["=C{0}*D{0}", "=$C{0}*$D{0}", "=PRODUCT(C{0}:D{0})", "=C{0}*VAT"])
@pytest.mark.parametrize("change", CHANGES)
def test_formulas_follow_their_columns(change, total):
    given, names = CHANGES[change]
    stored = edited(total, rate=("2", "2"), names={"VAT": "$D$1"})
    got, values, out = merged(given, stored)
    if total.startswith("=PRODUCT") and change == "another order":
        names = "Id Qty Price"                  # others would stand between them
    assert got == names + " Rate Disc Total"
    between = total.startswith("=PRODUCT") and change == "one more behind"
    assert values == ([140, 280] if between else [20, 40])      # a range takes in what comes between, as in Excel
    again = merged(given, parse_sheet(sheet_to_dict(out)))
    assert again[:2] == (got, values)


def test_a_formula_whose_column_is_gone_stops():
    gone = INPUT[["Id", "Qty"]]
    for total in ("=C{0}*D{0}", "=[@Price]*[@Rate]", "=VLOOKUP(A{0},A$1:C$2,3)"):
        assert merged(gone, edited(total))[1] == "stops"
    assert merged(gone, edited("=SUM(A{0}:C{0})"))[1] == "stops"        # not a sum of what is left
    more = INPUT.assign(New=7)[["Id", "New", "Qty", "Price"]]
    assert merged(more, edited("=VLOOKUP(A{0},A$1:C$2,3)"))[:2] == (
        "Id Qty Price New Rate Disc Total", [10, 20])                   # it counts to the third


MONTHS = dict(Item="x", Jan=1, Feb=2, Mar=4, Apr=8, May=16)


def of(*names):
    return pd.DataFrame({name: [MONTHS.get(name, 100)] * 2 for name in names})


def quarter(total, *names):
    given = of(*names)
    typed = sheet(" ".join(names) + " Fee Total", *[[""] * len(names) + ["5", total.format(n)] for n in (1, 2)])
    return merge_linked_sheet(sheet_from_dataframe(given), typed)


@pytest.mark.parametrize("total, first, then", [
    ("=SUM(B{0}:D{0})", 7, 14), ("=B{0}+C{0}+D{0}", 7, 14), ("=D{0}-C{0}", 2, 4), ("=SUM(B$1:D$2)", 14, 28),
    ("=SUMPRODUCT(B{0}:D{0},B{0}:D{0})", 21, 84), ("=D{0}+E{0}", 9, 13)])
def test_the_last_three_months(total, first, then):
    stored = quarter(total, "Item", "Jan", "Feb", "Mar")
    assert merged(of("Item", "Jan", "Feb", "Mar"), stored)[1] == [first] * 2
    names, values, out = merged(of("Item", "Feb", "Mar", "Apr"), stored)
    assert (names, values) == ("Item Feb Mar Apr Fee Total", [then] * 2)
    assert merged(of("Item", "Mar", "Apr", "May"), out)[1] == merged(of("Item", "Mar", "Apr", "May"), stored)[1]


def test_what_counts_on():
    from flograph.core.sheet.engine import _same_places as same
    assert same(["A", "2024", "2025"], ["A", "2025", "2026"])
    assert same(["Sales Q3 2025", "Sales Q4 2025"], ["Sales Q4 2025", "Sales Q1 2026"])
    assert same(["Jan", "Feb", "Mar est"], ["Feb", "Mar", "Apr est"])
    assert same(["Mar25", "Feb25", "Jan25"], ["Apr25", "Mar25", "Feb25"])
    assert same(["Jan", "Feb"], ["May", "Jun"])
    assert not same(["Jan", "Feb"], ["Feb", "Jan"])                 # only in another order
    assert not same(["Mar", "Feb", "Jan", "Qty"], ["Jan", "Feb", "Mar", "Pieces"])
    assert not same(["Id", "Qty", "Price"], ["Id", "Price", "Weight"])
    days = "Mon Tue Wed Thu Fri Sat Sun".split()
    assert same(days, days[1:] + days[:1]) and same(days[:3], days[1:4])
    assert same(["Nov", "Dec"], ["Dec", "Jan 27"]) and same(["JanSales", "FebSales"], ["FebSales", "MarSales"])
    assert same(["30th Nov", "1st Dec"], ["1st Dec", "2nd Dec"])
    assert same(["Week 51", "Week 52"], ["Week 52", "Week 1"])
    # codes of accounts or shops, of which one went and one came
    assert not same(["4711", "5020", "6100"], ["4711", "6100", "7300"])
    assert not same(["101", "102", "103"], ["101", "103", "104"])
    assert not same(["Mar", "Feb", "Jan"], ["Apr", "Mar", "Jan"])
    assert same(["2019", "2024", "2025"], ["2019", "2025", "2026"])     # one to compare with
    assert not same(["Sales 2025", "Cost 2025"], ["Cost 2025", "Sales 2026"])
    assert not same(["Market", "Marge"], ["Marge", "Decor"])
    # dates by any step, however they are written
    for days in (["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"], ["17/12/2026", "18/12/2026", "21/12/2026", "4/1/2027"],
                 ["12/17/2026", "12/18/2026", "12/21/2026", "1/4/2027"], ["17 Dec", "18 Dec", "21 Dec", "4 Jan"],
                 ["H1 2025", "H2 2025", "H1 2026", "H2 2026"], ["Thu", "Fri", "Mon", "Wed"], ["Jan 2026", "Mar 2026", "Apr 2026", "Jul 2026"]):
        assert same(days[:3], days[1:]) and same(days[1:], days[:3]) and same(days[2::-1], days[:0:-1])
    for days in (["05.01.26", "06.01.26", "09.01.26", "12.01.26"], ["30.12.", "31.12.", "04.01.", "05.01."],
                 ["01/05/26", "01/06/26", "01/09/26", "01/12/26"]):
        assert same(days[:3], days[1:]) and same(days[1:], days[:3])
    for days in (["20250928", "20250929", "20250930", "20251001"], ["202511", "202512", "202601", "202602"],
                 ["Sales 04.09", "Sales 05.09", "Sales 08.09", "Sales 09.09"], ["04/09/25 net", "05/09/25 net", "08/09/25 net", "09/09/25 net"],
                 ["11/26", "12/26", "01/27", "02/27"], ["26-10", "26-11", "26-12", "27-01"], ["Q1/25", "Q2/25", "Q3/25", "Q4/25"], ["Sales Q3-25", "Sales Q4-25", "Sales Q1-26", "Sales Q2-26"],
                 ["Q1 25", "Q2 25", "Q3 25", "Q4 25"], ["3Q25", "4Q25", "1Q26", "2Q26"], ["H1 25", "H2 25", "H1 26", "H2 26"],
                 ["202611", "202612", "202613", "202614"], ["202551", "202552", "202601", "202602"],
                 ["Thu 04.09.", "Fri 05.09.", "Mon 08.09.", "Tue 09.09."], ["Tue 30 Sep", "Wed 1 Oct", "Thu 2 Oct", "Fri 3 Oct"]):
        assert same(days[:3], days[1:]) and same(days[1:], days[:3])
        assert not same(days, days[1:] + days[:1]) and not same(days, days[-1:] + days[:-1])
    # nothing typed for some months: the last twelve go on by any number of them
    for style in ("{m:02}/{y}", "{m:02}-{y}", "{y}-{m:02}", "20{y}{m:02}", "{m:02}.20{y}", "Sales {m:02}/{y}"):
        months = [style.format(m=n % 12 + 1, y=25 + n // 12) for n in range(24)]
        assert [same(months[:12], months[n:n + 12]) for n in range(1, 10)] == [True] * 9, style
    for style in ("Q{q}/{y}", "Q{q}-{y}", "Q{q} {y}", "{q}Q{y}", "Q{q} 20{y}", "Umsatz Q{q}/{y}"):
        quarters = [style.format(q=n % 4 + 1, y=25 + n // 4) for n in range(9)]
        assert same(quarters[:4], quarters[1:5]) and same(quarters[:4], quarters[2:6]), style
    for days in (["01/09", "08/09", "15/09"], ["29.09.", "30.09.", "01.10."], ["9/29", "9/30", "10/1"], ["01.09.", "02.09.", "03.09.", "04.09."],
                 ["Mon 01.09.", "Tue 02.09.", "Wed 03.09.", "Thu 04.09.", "Fri 05.09."], ["20250901", "20250902", "20250903"],
                 [f"{month} 2026" for month in "Jan Feb Mar Apr May Jun Jul".split()]):
        assert not same(days, days[1:] + days[:1]) and not same(days, days[-1:] + days[:-1]) and not same(days, days[::-1])
    assert same(["Jan: 1/2", "Feb: 1/2", "Mar: 1/2"], ["Feb: 1/2", "Mar: 1/2", "Apr: 1/2"])
    # text sorts months and days by the alphabet
    assert not same(["Feb", "Jan", "Mar"], ["Apr", "Feb", "Mar"])
    assert not same(["Dec 2025", "Jan 2026", "Nov 2025"], ["Nov 2025", "Dec 2025", "Jan 2026"])
    assert not same(["01.12.2025", "24.11.2025"], ["24.11.2025", "01.12.2025"]) and not same(["Mon", "Thu"], ["Thu", "Mon"])
    assert not same(["101", "105", "112"], ["105", "112", "120"])
    # Plan and Actual of 101, 102 and 103, of which 102 went and 104 came
    pairs = [f"{kind} {n}" for n in range(101, 105) for kind in ("Plan", "Actual")]
    assert same(pairs[:6], pairs[2:]) and not same(pairs[:6], pairs[:2] + pairs[4:])
    # two kinds of counting headings beside each other
    assert same(["2026-12-07", "2026-12-14", "W50", "W51"], ["2026-12-14", "2026-12-21", "W51", "W52"])
    assert not same(["2026-12-07", "2026-12-14", "W50", "W51"], ["2026-12-14", "2026-12-21", "W51", "Notes"])
    # the same columns in another order
    week = "Mon Tue Wed Thu Fri".split()
    assert same(week, week[1:] + week[:1]) and not same(week, week[3:] + week[:3])
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    assert not same(months[3:] + months[:3], months) and not same(months, months[3:] + months[:3])
    assert not same(["Q2", "Q3", "Q4", "Q1"], ["Q1", "Q2", "Q3", "Q4"])


def stored_again(out):
    return parse_sheet(json.loads(json.dumps(sheet_to_dict(out))))


def run(given, stored):
    ctx = FakeContext({"data": json.dumps(sheet_to_dict(stored))})
    registry = NodeRegistry()
    registry.load_builtins()
    script = registry.get("flograph.io.table").source
    try:
        return list(compile_run(script, "test-table")(ctx, table=given)["Total"]), ctx.logs
    except ValueError as err:
        return str(err), ctx.logs


@pytest.mark.parametrize("total", [
    "=C{0}*D{0}", "=$C{0}*D{0}", "=[@Price]*D{0}", "=[@price]*D{0}", "=SUM(C$1:C{0})*D{0}", "=PRODUCT(B{0}:C{0})*D{0}",
    "=SUM(NUMS)", "=COUNTIF([Price],\">5\")", "=IFERROR(C{0}*D{0},0)", "=COUNTBLANK(NUMS)"])
def test_a_column_that_comes_back(total):
    """A step tried in front of the table, or a comment typed while the
    column was gone, left #REF! in the formulas for good, and a COUNTIF
    counted nothing without a word."""
    stored = edited(total, names={"NUMS": "$B$1:$C$2"})
    right, without = merged(INPUT, stored)[1], INPUT[["Id", "Qty"]]
    names, _, out = merged(without, stored)
    assert names == "Id Qty Price Rate Disc Total" and out.gone == {"Price": "Total"}
    assert [row[2] for row in out.rows] == ["=#REF!"] * 2 and [row[-1] for row in out.rows] == [row[-1] for row in stored.rows]
    said, _ = run(without, stored)
    assert said == ("the input has no column 'Price' any more, and formulas in 'Total' read it. Bring it back in a step "
                    "before this one, or change those formulas.")
    again = stored_again(out)
    assert again.wired == ["Id", "Qty", "Price"] and run(without, again)[0] == said == run(without.iloc[:0], again)[0]
    assert merged(INPUT, again)[:2] == (names, right)
    assert merged(INPUT[["Price", "Id", "Qty"]], again)[1] == right
    grown = merge_linked_sheet(sheet_from_dataframe(pd.concat([without, without])), again)
    assert grown.cell(3, 2) == "=#REF!" and grown.cell(3, 5) == total.format(4)
    done = edited("=B{0}*2")                    # nothing reads it: it goes
    assert merged(without, done)[:2] == ("Id Qty Rate Disc Total", [6, 8])


@pytest.mark.parametrize("name", ["Price [kg]", "Price]", " Price", "Price (kg)", "Wk2", "2"])
def test_whatever_the_column_is_called(name):
    """The formulas of a column are read as one with the row's number left
    open, which must not touch the names of columns either."""
    given = INPUT.rename(columns={"Price": name})
    stored = edited(given=given)
    _, values, out = merged(given[["Id", "Qty"]], stored)
    assert values == "stops" and merged(given, stored_again(out))[1] == [20, 60]


def test_what_the_log_says():
    stored = quarter("=D{0}-C{0}", "Item", "Jan", "Feb", "Mar")
    assert len(run(of("Item", "Jan", "Feb", "Mar"), stored)[1]) == 2
    values, said = run(of("Item", "Feb", "Mar", "Apr"), stored)
    assert values == [4, 4] and "read those: 'Mar' for 'Feb', 'Apr' for 'Mar'" in said[0]
    values, said = run(of("Item", "Unit", "Jan", "Feb", "Mar"), stored)
    assert values == [2, 2] and "=D1-C1 is now =E1-D1" in said[0]
    values, said = run(INPUT[["Price", "Id", "Qty"]], edited("=SUM(B{0}:C{0})"))
    assert values == [13, 24] and "keeps its own" in said[0]


@pytest.mark.parametrize("total, want", [("=SUM(B{0}:D{0})", 7), ("=D{0}-B{0}", 3)])
@pytest.mark.parametrize("back", ["Item Jan Feb Mar Target Unit", "Item Target Jan Feb Mar"])
def test_a_month_that_is_out_for_a_while(back, total, want):
    """New columns came to stand in front of the one that was kept, and so
    inside the sum."""
    given = {"Item": ["x"], "Jan": [1], "Feb": [2], "Mar": [4], "Target": [1000], "Unit": ["pc"]}
    stored = stored_again(edited(total, pd.DataFrame(given)[["Item", "Jan", "Feb", "Mar"]]))
    out = merged(pd.DataFrame(given)[[n for n in back.split() if n != "Mar"]], stored)[2]
    assert out.gone == {"Mar": "Total"}
    assert merged(pd.DataFrame(given)[back.split()], stored_again(out))[1] == [want]


def test_after_quite_another_table():
    """With as many columns by then, counting those that are kept, it passed
    for one with other names in the same places."""
    from flograph.core.sheet.engine import cut_off
    years = pd.DataFrame({"Item": [0], "2025": [1], "2026": [2], "2027": [4], "2028": [8], "Unit": [0]})
    stored = edited("=SUM(B{0}:D{0})", years.drop(columns="2028"))
    other = pd.DataFrame({"Other": [100], "Thing": [200]})
    for how, want in (("typed", "stops"), ("cut", [14])):
        shown = merged(other, stored)[2]
        assert list(shown.gone) == ["2025", "2026", "2027"]
        if how == "cut":
            cut_off(shown, stored)
        shown = stored_again(shown)
        assert merged(years.drop(columns="2025"), shown)[1] == want
        assert merged(years.drop(columns="2028"), shown)[1] == [7]


@pytest.mark.parametrize("tried", [
    ["Item", "Feb", "Mar"], ["Apr", "Item", "Jan", "Feb", "Mar"], ["Item", "Mar", "Feb", "Jan"], ["Item", "Jan", "Mar"],
    ["Item", "Mar"], ["Jan", "Feb", "Mar"], {"Feb": "Feb sales"}, {"Jan": "One", "Feb": "Two", "Mar": "Three"}])
@pytest.mark.parametrize("total, first, then, after", [
    ("=D{0}-C{0}", 2, 4, 8), ("=SUM(B{0}:D{0})", 7, 14, 28), ("=D{0}*2", 8, 16, 32), ("=[@Mar]", 4, 4, 4)])
def test_after_a_step_that_was_only_tried(tried, total, first, then, after):
    """It gave other columns, the wire was cut and put back, and then came
    next month's file: all as if it had never been there."""
    from flograph.core.sheet.engine import cut_off
    months = "Item", "Jan", "Feb", "Mar"
    given = of(*months, "Apr")
    stored = stored_again(quarter(total, *months))
    trial = given[list(months)].rename(columns=tried) if isinstance(tried, dict) else given[tried]
    for _again in range(2):
        shown = merge_linked_sheet(sheet_from_dataframe(trial), stored)
        cut_off(shown, stored)
        stored = stored_again(shown)
        assert stored.before.column_names() == [*months, "Fee", "Total"]
    for names, value in ((months, first), (("Item", "Feb", "Mar", "Apr"), then), (("Item", "Mar", "Apr", "May"), after)):
        _names, values, out = merged(of(*names), stored)
        assert values == [value] * 2 and out.before is None


def test_after_a_filter_that_was_only_tried():
    """It took rows out, and what was typed beside them went from the table."""
    from flograph.core.sheet.engine import cut_off
    stored = edited()
    shown = merge_linked_sheet(sheet_from_dataframe(INPUT[:1]), stored)
    cut_off(shown, stored)
    again = stored_again(shown)
    assert [row[3] for row in again.rows] == ["2"]
    assert merge_linked_sheet(sheet_from_dataframe(INPUT), again) == merge_linked_sheet(sheet_from_dataframe(INPUT), stored)
    assert [row[:3] for row in again.before.rows] == [["1", "3", "10"], ["2", "4", "20"]]    # the rows are known by them
    # nothing to keep: the same table, or nothing typed beside it
    for other in (INPUT, INPUT * 7):
        cut_off(shown := merge_linked_sheet(sheet_from_dataframe(other), stored), stored)
        assert shown.before is None
    bare = merge_linked_sheet(sheet_from_dataframe(INPUT), sheet("Id Qty Price"))
    cut_off(shown := merge_linked_sheet(sheet_from_dataframe(INPUT[["Id"]]), bare), bare)
    assert shown.before is None


def test_what_a_tried_step_had_out_of_sight():
    """Notes, colours and the like come back, also where nothing was typed
    beside the input, and where a column was made wider meanwhile."""
    from flograph.core.sheet.engine import cut_off, look_on
    given = pd.DataFrame({"Id": range(1, 6), "Qty": [3] * 5, "Price": [10] * 5})
    looks = dict(notes=[[0, 2, "one"], [4, 2, "five"], [3, 0, "id"]], styles=[[4, 1, {"b": True}]], hidden_rows=[3],
                 row_heights=[[4, 60]], groups=[[1, 3]], names={"Prices": "$C$1:$C$5"})
    columns = [{"name": "Id"}, {"name": "Qty"}, {"name": "Price", "width": 99, "choices": ["10", "20"], "total": "sum"}]
    stored = merge_linked_sheet(sheet_from_dataframe(given), parse_sheet(
        {"version": 2, "columns": columns, "rows": [["", "", ""]] * 5, **looks}))
    want = sheet_to_dict(merge_linked_sheet(sheet_from_dataframe(given), stored))
    for tried in (given[:2], given.drop(columns="Price"), given.rename(columns={"Price": "Cost"})):
        shown = merge_linked_sheet(sheet_from_dataframe(tried), stored)
        cut_off(shown, stored)
        again = stored_again(shown)
        assert sheet_to_dict(merge_linked_sheet(sheet_from_dataframe(given), again)) == want
        again.columns[1].width = 222
        look_on(again)
        out = sheet_to_dict(merge_linked_sheet(sheet_from_dataframe(given), stored_again(again)))
        assert out["columns"][1].pop("width") == 222 and out == want


def test_what_stands_beside_rows_that_a_filter_took_out():
    """To make a column wider or type a word while the filter stands took it
    all away."""
    from flograph.core import Graph
    from flograph.ui.spreadsheet.binding import commit_edit, describe_pending, draft_of, submit
    from PySide6.QtGui import QUndoStack
    registry = NodeRegistry()
    registry.load_builtins()
    given = pd.DataFrame({"Id": range(1, 6), "Qty": [3] * 5})
    columns = [{"name": "Id"}, {"name": "Qty"}, {"name": "Note"}]
    stored = merge_linked_sheet(sheet_from_dataframe(given), parse_sheet({
        "version": 2, "columns": columns, "rows": [["", "", word] for word in "abcde"], "notes": [[0, 2, "one"], [4, 2, "five"]],
        "styles": [[3, 2, {"b": True}]], "hidden_rows": [2], "row_heights": [[4, 60]], "groups": [[1, 3]]}))
    want = sheet_to_dict(stored)

    def edit_behind_the_filter(change, held=False, rows=2):
        graph, stack = Graph(), QUndoStack()
        source = graph.add_node(registry.instantiate("flograph.io.table"))
        node = graph.add_node(registry.instantiate("flograph.io.table"))
        graph.connect(source.id, "table", node.id, "table")
        node.params.update(data=json.dumps(want), apply="submit" if held else node.params.get("apply"))
        for step in change:
            shown = merge_linked_sheet(sheet_from_dataframe(given[:rows]), parse_sheet(draft_of(node) or node.params["data"]))
            step(shown)
            commit_edit(graph, stack, node.id, sheet_to_dict(shown))
        assert len(json.loads(draft_of(node) or '{"rows": [0, 0]}')["rows"]) == 2     # what the grid shows
        assert describe_pending(node) in ("", "1 change not submitted")
        if held and draft_of(node):
            submit(graph, stack, node.id)
        return sheet_to_dict(merge_linked_sheet(sheet_from_dataframe(given), parse_sheet(node.params["data"])))

    def wider(sheet):
        sheet.columns[2].width = 222

    def typed(sheet):
        sheet.rows[0][2] = "new"

    for held in (False, True):
        out = edit_behind_the_filter([wider], held)
        assert out["columns"][2].pop("width") == 222 and out == want
        out = edit_behind_the_filter([typed, wider, typed], held)
        assert [row[2] for row in out["rows"]] == ["new", *"bcde"] and out["columns"][2].pop("width") == 222
        assert out.pop("known") == ["Id"]       # chosen with the first word typed
        assert {key: out[key] for key in out if key != "rows"} == {key: want[key] for key in want if key != "rows"}


def test_a_look_leaves_the_type_of_the_users_column():
    from flograph.core.sheet.engine import cut_off, look_on
    stored = edited()
    shown = merge_linked_sheet(sheet_from_dataframe(INPUT.assign(Rate=["a", "b"])), stored)
    cut_off(shown, stored)
    look_on(shown)
    assert [col.type for col in shown.before.columns] == [col.type for col in stored.columns]


def test_a_column_kept_from_another_input_and_a_new_order():
    """A sum over Qty and Price took Cost in as well, which stood there from before."""
    stored = edited("=SUM(B{0}:C{0})")
    stored = merge_linked_sheet(sheet_from_dataframe(INPUT.rename(columns={"Price": "Cost"})), stored)
    stored = merge_linked_sheet(sheet_from_dataframe(INPUT), edited("=SUM(B{0}:C{0})", INPUT.rename(columns={"Price": "Cost"}), unplugged=True))
    stored.unplugged, stored.wired = True, ["Id", "Qty", "Cost"]
    first = merged(INPUT, stored)[1]
    assert merged(INPUT[["Price", "Qty", "Id"]], stored)[1] == first


def test_a_table_typed_in_or_dressed_after_the_wire_was_cut():
    from flograph.core import Graph
    from flograph.core.sheet.engine import cut_off
    from flograph.ui.spreadsheet.binding import commit_edit
    from PySide6.QtGui import QUndoStack
    registry = NodeRegistry()
    registry.load_builtins()
    stored = edited()
    shown = merge_linked_sheet(sheet_from_dataframe(INPUT[["Qty", "Id"]][:1]), stored)
    cut_off(shown, stored)

    def committed(change) -> tuple:
        graph, stack = Graph(), QUndoStack()
        node = graph.add_node(registry.instantiate("flograph.io.table"))
        node.params["data"] = json.dumps(sheet_to_dict(shown))
        now = stored_again(shown)
        change(now)
        commit_edit(graph, stack, node.id, sheet_to_dict(now))
        now = parse_sheet(node.params["data"])
        return now, merge_linked_sheet(sheet_from_dataframe(INPUT), now)

    def wider(now):
        now.columns[now.column_names().index("Rate")].width = 222
        now.notes[0, now.column_names().index("Rate")] = "checked"
        now.freeze_cols = 1

    now, out = committed(wider)
    at = out.column_names().index("Rate")
    assert now.before is not None and [row[at] for row in out.rows] == ["2", "3"]
    assert out.columns[at].width == 222 and out.notes == {(0, at): "checked"} and out.freeze_cols == 1

    def typed(now):
        now.rows[0][now.column_names().index("Rate")] = "9"

    now, out = committed(typed)
    assert now.before is None and [row[out.column_names().index("Rate")] for row in out.rows] == ["9", ""]


def test_a_column_from_before_the_wire_was_cut(registry):
    """It stays as the user's own, with old figures beside new rows."""
    spec = registry.get("flograph.io.table")
    data = {"version": 2, "columns": [{"name": n} for n in ("Id", "Price", "Note", "Total")], "wired": ["Id", "Price"],
            "known": ["Id"], "unplugged": True, "rows": [["A", "10", "x", "=B1*2"], ["B", "20", "", "=B2*2"]]}
    ctx = FakeContext({**spec.default_params(), "data": json.dumps(data)})
    compile_run(spec.source, "t")(ctx, table=pd.DataFrame({"Id": ["B", "A"]}))
    assert len(ctx.losses) == 1 and "no column 'Price'" in ctx.losses[0] and "Delete it here" in ctx.losses[0]
    ctx = FakeContext({**spec.default_params(), "data": json.dumps(data)})
    compile_run(spec.source, "t")(ctx, table=pd.DataFrame({"Id": ["B", "A"], "Price": [20, 10]}))
    assert not ctx.losses


def test_after_the_wire_was_cut():
    """All of the table is the user's then. Its letters still go by what
    they read: next month's file, and a sum of four months."""
    kept = quarter("=SUM(B{0}:D{0})", "Item", "Jan", "Feb", "Mar")
    for row, jan in zip(kept.rows, ("1", "10")):
        row[1:4] = [jan, "2", "4"]
    kept.unplugged = True
    names, values, out = merged(of("Item", "Feb", "Mar", "Apr"), stored_again(kept))
    assert names == "Item Feb Mar Apr Jan Fee Total" and values == [14, 14] and not out.unplugged
    assert merged(of("Item", "Feb", "Mar", "Apr"), stored_again(out))[:2] == (names, values)


def test_typed_before_there_was_an_input():
    """Its letters stood for its own columns, and read the input's."""
    typed = sheet("Qty Price Total", ["3", "10", "=A1*B1"], ["4", "20", "=A2*B2"], wired=[])
    given = pd.DataFrame({"Id": [1, 2], "Size": [7, 8]})
    assert merged(given, typed)[:2] == ("Id Size Qty Price Total", [30, 80])
    fresh = sheet("Total B", ["=A1", ""], ["7", ""], wired=[])
    assert merge_linked_sheet(sheet_from_dataframe(given), fresh).column_names() == ["Id", "Size", "Total"]


def test_blank_columns():
    """One of the user's own stays, for a letter counts it. One that was the
    input's goes with it, and Total read it in Rate's place."""
    given = INPUT.assign(Note=None)[["Id", "Note", "Price"]]
    stored = edited(given=given)
    assert merged(given.rename(columns={"Note": "Remark"}), stored)[:2] == ("Id Remark Price Rate Disc Total", [20, 60])
    assert merged(given.drop(columns="Note"), stored)[:2] == ("Id Price Rate Disc Total", [20, 60])
    stored = edited(rate=("", ""))
    assert merged(INPUT, stored)[:2] == ("Id Qty Price Rate Disc Total", [0, 0])


def test_a_sheet_without_the_record():
    """Stored by an earlier version: a blank column goes, as it did there,
    and the letters behind it go along."""
    blank = sheet("Id Qty Price A Rate Total", ["", "", "", "", "2", "=C1*E1"], ["", "", "", "", "3", "=C2*E2"])
    assert merged(INPUT, blank)[:2] == ("Id Qty Price Rate Total", [20, 60])
    read = sheet("Id Qty Price Rate Total", ["", "", "", "", "=C1*D1"], ["", "", "", "", "=C2*D2"])
    assert merged(INPUT, read)[:2] == ("Id Qty Price Rate Total", [0, 0])
    named = sheet("Id Qty Price Rate Total", ["", "", "", "", "=C1*VAT"], ["", "", "", "", "=C2*VAT"],
                  names={"VAT": "$D$1"})
    assert merged(INPUT, named)[:2] == ("Id Qty Price Rate Total", [0, 0])
    # Only one of the input's columns stored, by hand: letters go by place.
    short = sheet("Id Total", ["", "=B1*C1"], ["", "=B2*C2"])
    assert merged(INPUT, short)[:2] == ("Id Qty Price Total", [30, 80])


def test_one_formula_filled_down_is_read_once(monkeypatch):
    from flograph.core.sheet import formula
    given = pd.DataFrame({"Id": range(3000), "Price": 2})
    typed = sheet("Id Price Rate Total", *[["", "", "3", f'=B{n}*C{n}+ROUND(10,10)*0+A{n - 1 or 1}*LEN("Q1")*0'] for n in range(1, 3001)])
    stored = merge_linked_sheet(sheet_from_dataframe(given), typed)
    calls, real = [], formula.follow_layout
    monkeypatch.setattr(formula, "follow_layout", lambda *a: calls.append(1) or real(*a))
    out = merge_linked_sheet(sheet_from_dataframe(given.assign(New=1)[["New", "Id", "Price"]]), stored)
    assert out.cell(2999, 4) == '=C3000*D3000+ROUND(10,10)*0+B2999*LEN("Q1")*0'
    assert out.cell(9, 4) == '=C10*D10+ROUND(10,10)*0+B9*LEN("Q1")*0'
    assert len(calls) < 40
