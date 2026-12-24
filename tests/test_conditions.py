"""A condition means the same wherever it is typed: Conditional Column, Filter
Rows, the Data Quality Gate, the rules of a Show Table, and what is ticked or
clicked. Then what stands beside it: ranking, binning, and pandas formulas.

Every answer here was worked out by hand first."""
from datetime import time
from decimal import Decimal

import pandas as pd
import pyarrow as pa
import pytest

from flograph.core import clock, dates, ranks
from flograph.core.amounts import NotNumbers
from flograph.core.conditions import (evaluate, listing, mask, parse_condition,
                                      picker, rule_lines, same_value,
                                      shown_text)
from flograph.core.graph import Graph
from flograph.core.input_panel import parse_fields, run_panel, suggest_field
from flograph.core.node import NodeInstance
from flograph.core.slicer import paths_mask, slicer_columns
from flograph.core.table_format import (_condition_mask, column_stats,
                                        evaluate_column, evaluate_rows,
                                        parse_rules, parse_rules_lenient,
                                        style_payload, style_report)
from flograph.core.script import compile_run
from flograph.core.table_picks import filter_frame
from flograph.engine import introspect
from flograph.ui.inspector.pandas_model import PandasModel
from tests.conftest import FakeContext
from tests.test_column_names_with_spaces import run_node

TODAY = pd.Timestamp.today().normalize()
NUMBERS = [250, 1500, 900, 2000]
DUE = pd.to_datetime(["2020-01-10", "2099-03-01", "2020-02-01", None])
PERIODS = ["Jan 2026", "Mar 2026", "Q1 2026", "Apr 2026", "Q2 2026", "2026"]


def days(*offsets):
    return [TODAY + pd.Timedelta(days=n) for n in offsets]


# (cells, condition, rows that pass counting from 1). The first word of the
# condition is the column. Conditional Column, Filter Rows and, where nothing
# hangs on capitals, a table rule have to agree on each.
EVERYWHERE = [
    # numbers, however they are typed
    (NUMBERS, "x > 1,000", [2, 4]),
    (NUMBERS, "x < 1,000", [1, 3]),
    (NUMBERS, "x = 1,500", [2]),
    (NUMBERS, "x > £1,000", [2, 4]),
    (NUMBERS, "x == 900", [3]),
    (NUMBERS, "x <> 900", [1, 2, 4]),
    ([-300, 300], "x = (300)", [1]),
    ([0.1, 0.3, 1e6], "x >= 1e6", [3]),
    ([Decimal("0.10"), Decimal("7")], "x > 0.1", [2]),
    ([9007199254740992, 9007199254740993, 9007199254740994],
     "x = 9007199254740993", [2]),
    # dates
    (DUE, "x < today", [1, 3]),
    (DUE, "x >= today", [2]),
    (days(-1, 0, 1), "x = today", [2]),
    (days(-31, -5, 0, 5), "x = last 30 days", [2, 3]),
    (["15/12/2025", "02/01/2026", "25/03/2026"], "x > 2026-01-01", [2, 3]),
    (pd.to_datetime(["2025-12-15", "2026-01-02"]), "x > 01/01/2026", [2]),
    (pd.to_datetime(["2025-12-31", "2026-01-01"]), "x > 2025", [2]),
    (pd.to_datetime(["2026-04-03 17:00", "2026-04-04 00:00"]),
     "x <= 3/4/2026", [1]),
    # true or false
    ([True, False, True], "x = true", [1, 3]),
    ([True, False, True], "x != true", [2]),
    ([True, False, True], "x = 1", [1, 3]),
    ([True, False, None], "x = no", [2]),
    # a blank passes only the tests that say not
    ([5.0, 10.0, None, 20.0], "x != 10", [1, 3, 4]),
    (pd.array([5, 10, None, 20], dtype="Int64"), "x != 10", [1, 3, 4]),
    (["open", "shut", None, " "], "x != open", [2, 3, 4]),
    (["open", "shut", None, " "], "x is empty", [3, 4]),
    ([None, None], "x < 5", []),
    ([], "x = 5", []),
    # text
    (["007", "7", "7.0", " 7"], "x = 7", [2, 3, 4]),
    (["007", "7", "7.0"], "x = 007", [1]),
    (["now", "later", "soon"], "x = now", [1]),
    (["now", "later", "soon"], "x = today", []),
    (["10-12", "12-10", "10/12", "2-4"], "x = 10-12", [1]),
    (["1.2.3", "01.02.03"], "x = 1.2.3", [1]),
    (["AB123", "123", "123X", "12"], r"x matches \d{3}", [1, 2, 3]),
    (["Tom and Jerry", "Tom"], 'x = "Tom and Jerry"', [1]),
    # times of day and lengths of time, held as text or not
    (["8:05", "9:30", "10:15", "13:00", ""], "x > 10:00", [3, 4]),
    (["9:30 AM", "10:15 AM", "1:00 PM", "12:05 am"], "x > 10:00 AM", [2, 3]),
    (["09:30", "9:30:15", "10:15"], "x <= 9:30", [1]),
    (["09:30", "9:31", "TBC"], "x = 9:30", [1]),
    ([time(8, 5), time(17, 0), None], "x > 9:30", [2]),
    (["37:30", "112:00", "8:15"], "x > 40:00", [2]),
    (pd.to_timedelta([1, 3, 12], unit="D"), "x > 2 days", [2, 3]),
    (pd.to_timedelta([0, 3], unit="D"), "x > 0", [2]),
    (pd.to_timedelta(["1 days", "0 days 01:30:00", None]), "x = 90 min", [2]),
    (["1 days", "3 days", "12 days 00:00:00"], "x > 2 days", [2, 3]),
    (["90 min", "2 hours", "45 min", "1h 15m"], "x > 1 hour", [1, 2, 4]),
    (["6 months", "12 months", "1 year"], "x > 9 months", [2, 3]),
    (["-1 days +23:00:00", "0 days 01:00:00"], "x < 0 min", [1]),
    (["5 kg", "12 kg", "100 kg"], "x > 10 kg", [2, 3]),
    # days and months without a year: a day is all of it, and so is a month
    (["Jan 31", "Feb 28", "Mar 31", "Apr 30"], "x > Jan 31", [2, 3, 4]),
    (["25-Apr", "3-May", "2-Jun", "n/a", None], "x > 25-Apr", [2, 3]),
    (["25-Apr", "3-May", "2-Jun", "9-Feb"], "x <= 3-May", [1, 2, 4]),
    (["Jan", "Feb", "Mar"], "x > Jan", [2, 3]),
    (["Jan", "Feb", "Mar"], "x = Jan", [1]),
    (["25-Apr", "3-May", "2-Jun"], "x > Apr", [2, 3]),
    # a month or a quarter beside others
    (["Mar-26", "Apr-26", "May-26"], "x > Apr-26", [3]),
    (["April 2026", "May 2026", "December 2025"], "x >= May 2026", [2]),
    (["12/2025", "01/2026", "02/2026"], "x > 01/2026", [3]),
    (["Apr-26", "03/05/2026", "TBC"], "x >= 2026-04-01", [1, 2]),
    (["Q4 2025", "Q1 2026", "Q2 2026"], "x > Q1 2026", [3]),
    # one of them that is there is only itself, whatever lies inside it
    (PERIODS, "x = Q1 2026", [3]),
    (PERIODS, "x = q1 2026", [3]),
    (PERIODS, "x = 2026", [6]),
    (PERIODS, "x != 2026", [1, 2, 3, 4, 5]),
    (PERIODS, "x = Jan 2026", [1]),
    (PERIODS, "x > Q1 2026", [4, 5]),
    (PERIODS, "x < Q2 2026", [1, 2, 3, 6]),
    (["Jan 2026", "05/02/2026", "Q2 2026", "2026", "n/a"], "x = Q1 2026",
     [1, 2]),
    (["Q1 2026", "05/02/2026", "2026"], "x = Feb 2026", [2]),
    (["Q1 2026", "2026"], "x = Jan 2026", []),
    (["2026-04-25", "25/04/2026", "Apr 2026"], "x = 25/04/2026", [1, 2]),
    # whole numbers that spell days
    ([20260403, 20260425, 20251231], "x >= 1/4/2026", [1, 2]),
    # a code is no number: only the very text
    (["1.1", "1.10", "1.2"], "x = 1.10", [2]),
    (["1.1", "1.10", "1.2"], "x = 1.1", [1]),
    (["2", "2.0", "3"], "x = 2.0", [2]),
    (["2", "3"], "x = 2.0", [1]),
    (["10.50", "9.99"], "x = 10.5", [1]),
    (["1E5", "100000"], "x = 1E5", [1]),
    (["1E5", "100000"], "x = 100000", [2]),
    (["+44", "44"], "x = +44", [1]),
    (["(12)", "-12"], "x = (12)", [1]),
    (["12-05-26", "20-45-12", "04-25-30"], "x = 12-05-26", [1]),
    # true is not 1, whichever comes first
    ([True, 1, "n/a", 0, False], "x = 1", [2]),
    ([1, True, "n/a", 0, False], "x = true", [2]),
    ([True, 1, "n/a", 0, False], "x = 0", [4]),
    ([True, 1, 2.5, False], "x = true", [1]),
    ([True, 1, 2.5, False], "x != 1", [1, 3, 4]),
    ([True, "", False], "x = 1", [1]),
    # a date that can't be in the flow's order is just that text
    (["04/03/2026", "04/25/2026", "12/31/2025"], "x = 04/25/2026", [2]),
    (["04/03/2026", "04/25/2026", "12/31/2025"], "x != 04/25/2026", [1, 3]),
]


def conditional(registry, table, rule, **params):
    return run_node(registry, "flograph.transform.conditional_column",
                    {"rules": f"{rule} => 1\n=> 0", "output_column": "hit",
                     **params}, table=table)["hit"]


def kept(registry, table, **params):
    """The rows Filter Rows keeps, from 1, and that no row is in neither."""
    table = table.assign(**{"row no": range(1, len(table) + 1)})
    wired = {k: params.pop(k) for k in ("wired",) if k in params}
    out = run_node(registry, "flograph.transform.filter_rows", params,
                   table=table, **{"value": v for v in wired.values()})
    assert len(out["filtered"]) + len(out["rejected"]) == len(table)
    return out["filtered"]["row no"].tolist()


def painted(cells, rule, whole=None):
    rule = parse_rules(f"{rule} => bg red")[0]
    hits = _condition_mask(cells, rule.op, rule.value, whole)
    assert hits.dtype == bool
    return [i for i, hit in enumerate(hits, 1) if hit]


@pytest.mark.parametrize("cells, rule, rows", EVERYWHERE,
                         ids=[f"{i} {r}" for i, (_, r, _w)
                              in enumerate(EVERYWHERE)])
def test_a_condition_is_the_same_everywhere(registry, cells, rule, rows):
    table = pd.DataFrame({"x": cells}, index=[7] * len(cells))
    hits = conditional(registry, table, rule).tolist()
    assert [i for i, hit in enumerate(hits, 1) if hit] == rows
    assert kept(registry, table, conditions=rule) == rows
    assert painted(table["x"], rule) == rows


class TestCapitals:
    STATUS = pd.DataFrame({"status": ["Open", "open", "closed"]})

    def test_they_only_count_where_somebody_asked(self, registry):
        assert conditional(registry, self.STATUS,
                           "status = open").tolist() == [1, 1, 0]
        assert conditional(registry, self.STATUS, "status = open",
                           case_sensitive=True).tolist() == [0, 1, 0]
        assert kept(registry, self.STATUS, conditions="status = open") == [1, 2]

    def test_a_table_rule_minds_them(self):
        assert painted(self.STATUS["status"], "status = open") == [2]


class TestTextBesideANumber:
    def test_plain_digits_are_read_and_words_are_counted(self):
        ctx = FakeContext()
        cells = pd.Series(["1500", "2300", "40", "", "n/a", "n/a"])
        assert mask(cells, ">", "1000", column="u", ctx=ctx).tolist() == [
            True, True, False, False, False, False]
        assert ctx.logs == ["2 of 5 values in 'u' aren't numbers, such as "
                            "'n/a', so they don't pass"]
        assert not ctx.losses

    @pytest.mark.parametrize("step", ["conditional", "filter", "gate"])
    @pytest.mark.parametrize("cells, fixed", [
        (["1,500", "2,300", "9,100"], False),       # or is it a decimal comma?
        (["1,500", "£2,300.50", "9,100"], True)])
    def test_amounts_with_marks_stop(self, registry, step, cells, fixed):
        table = pd.DataFrame({"u": cells})
        with pytest.raises(NotNumbers) as stopped:
            if step == "conditional":
                conditional(registry, table, "u < 1000")
            elif step == "filter":
                kept(registry, table, conditions="u < 1000")
            else:
                gate(registry, table, "u < 1000")
        fix = stopped.value.fix
        assert "Convert Types" in str(stopped.value)
        assert fix["params"]["columns"] == "u"
        assert fixed == (not fix.get("or"))     # a button for each reading

    @pytest.mark.parametrize("formula", [
        "v == 10", "v != 10", "10 < v", "v in [9, 10]", "m > 5", "v > -5",
        "v > w", "a > b", "v < n", "v == v.max()", "a.sum() > 1", "v * 2 > 3",
        "n / v > 1", "m == m.max()"])
    def test_a_formula_on_numbers_held_as_text_stops(self, registry, formula):
        table = pd.DataFrame({
            "v": ["10", "9", "7"], "w": ["1", "20", "7"], "n": [1, 2, 3],
            "a": ["£10", "£9", "£7"],
            "b": ["£1", "£20", "£7"],
            "m": ["10", "9", "TBC"]})
        with pytest.raises(NotNumbers, match="Convert Types") as stopped:
            kept(registry, table, query=formula)
        assert stopped.value.fix["params"]["columns"] in ("v", "a", "m")

    @pytest.mark.parametrize("formula, rows", [
        ("y >= z", 2), ("y == y.max()", 1), ("s > u", 3), ("s == s.max()", 1),
        ("i == i.max()", 1), ("n == n.max()", 1), ("v == w", 1),
        ("m == m.max()", 1), ("m >= m.cummin()", 3), ("l == l.max()", 1)])
    def test_a_formula_whose_text_order_is_right_goes_on(
            self, registry, formula, rows):
        table = pd.DataFrame({
            "y": ["12", "10", "11"], "z": ["13", "10", "10"], "n": [1, 2, 3],
            "s": ["x", "y", "z"], "u": ["q", "r", "a"],
            "v": ["10", "9", "7"], "w": ["1", "20", "7"],
            "i": ["2026-04-25", "2026-05-03", "2026-01-01"],
            "m": ["2026-04", "2026-05", "2025-12"],
            "l": ["25/04/2026", "24/12/2025", "13/02/2026"]})   # by luck
        assert len(kept(registry, table, query=formula)) == rows

    def test_words_beside_a_number(self, registry):
        table = pd.DataFrame({"s": ["x", "y"], "n": [1, 2], "o": [1, "x"]})
        with pytest.raises(ValueError, match="'s' holds text, so .* with 3"):
            kept(registry, table, query="s > 3")
        assert kept(registry, table, query="s == 3 or n == 2") == [2]
        assert kept(registry, table, query="o == 1 and n < 2.5") == [1]
        assert kept(registry, pd.DataFrame({"v": ["10", "9"]}),
                    query="v != 7") == [1, 2]

    def test_the_latest_of_dates_held_as_text(self, registry):
        table = pd.DataFrame({"d": ["25/04/2026", "03/05/2026"]})
        with pytest.raises(dates.NotDates, match="by the alphabet") as stopped:
            kept(registry, table, query="d == d.max()")
        assert stopped.value.fix["params"]["to"] == "datetime"

    def test_a_table_rule_reads_them_if_there_is_one_way(self):
        cells = pd.Series(["1,500", "2,300", "900.5", "40", "", "n/a"])
        assert painted(cells, "u > 1000") == [1, 2]
        assert painted(cells, "u top 1") == [2]
        assert painted(cells, "u between 2000 1000") == [1]

    SHARES = pd.DataFrame({"u": ["5%", "45%", "60%", "100%"]})

    @pytest.mark.parametrize("rule", ["scale", "bar", "icons arrows"])
    @pytest.mark.parametrize("cells, says", [
        (["£10", "£9"], "nothing for 'a': text, not numbers, such as '£10'"),
        (["10", "TBC"], "nothing for 1 of 2 cells in 'a'"),
        (["10", None], ""), ([10, None], ""), ([None, None], "")])
    def test_what_a_scale_cannot_measure_is_said(self, rule, cells, says):
        said = " ".join(style_report(
            style_payload({"format_rules": f"a {rule}"}),
            pd.DataFrame({"a": cells})))
        assert says in said and bool(said) == bool(says)

    def test_percentages_are_amounts_with_a_mark(self, registry):
        for rule in ("u > 50%", "u > 50", "u = 60"):
            for asked in (conditional, lambda r, t, c: kept(r, t, conditions=c)):
                with pytest.raises(NotNumbers) as stopped:
                    asked(registry, self.SHARES, rule)
                assert stopped.value.fix["params"]["columns"] == "u"
        assert kept(registry, self.SHARES, conditions="u = 60%") == [3]
        assert not mask(pd.Series(["0.6", "60"]), "=", "60%").any()
        assert painted(self.SHARES["u"], "u > 50%") == [3, 4]
        assert painted(self.SHARES["u"], "u < 50%") == [1, 2]
        # 50 may be half, or fifty times it: the step says which to write
        assert painted(self.SHARES["u"], "u < 50") == []
        said = style_report(style_payload({"format_rules": "u < 50 => bg red"}),
                            self.SHARES)
        assert "'u' holds percentages" in said[0]

    def test_a_code_that_is_only_there_as_a_number_is_said(self):
        ctx = FakeContext()
        hits = mask(pd.Series(["10.5", "9"]), "=", "10.50", column="u", ctx=ctx)
        assert not hits.any() and "'u' has '10.5'" in ctx.logs[0]

    def test_the_stop_counts_cells(self):
        cells = pd.Series(["£1,500"] * 4 + ["n/a"] * 3)
        with pytest.raises(NotNumbers, match="3 of 7 cells"):
            mask(cells, ">", "1000", column="u")

    @pytest.mark.parametrize("op, typed, says", [
        (">", "50", "Then write 0.5 for 50."),
        ("=", "60", "Then write 0.6 for 60."),
        (">=", "60%", "Then write 0.6 for 60%."), (">", "0.5", "")])
    def test_a_percentage_is_typed_as_its_share(self, registry, op, typed,
                                                says):
        table = pd.DataFrame({"m": ["12%", "60%", "100%"]})
        with pytest.raises(NotNumbers, match="'12%' becomes 0.12") as stopped:
            kept(registry, table, conditions=f"m {op} {typed}")
        said = str(stopped.value)
        assert said.endswith(says) and ("write" in said) == bool(says)
        table = run_node(registry, "flograph.transform.convert_types",
                         stopped.value.fix["params"], table=table)
        assert kept(registry, table, conditions=f"m {op} " + (
            said.split()[-3] if says else typed)) == (
                [2] if op == "=" else [2, 3])

    @pytest.mark.parametrize("cells, value, says", [
        (["8:05", "9:30", "10:15"], "noon", "'10:15' comes before '8:05'"),
        (["9", "10", "n/a"], "lots", "'10' comes before '9'"),
        (["25/04/2026", "03/05/2026"], "soon",
         "'03/05/2026' comes before '25/04/2026'"),
        (["5 kg", "12 kg", "3 lb"], "10 kg", "'10 kg' comes before '5 kg'"),
        (["08:05", "09:30"], "noon", ""), (["1001", "1500"], "A", ""),
        (["2026-04-03", "2026-05-01"], "soon", ""),
        (["open", "closed", "9"], "m", "")])
    def test_by_alphabet_only_where_that_is_right_or_said(self, cells, value,
                                                          says):
        ctx = FakeContext()
        mask(pd.Series(cells), ">", value, column="x", ctx=ctx)
        assert len(ctx.logs) == bool(says) and says in "".join(ctx.logs)

    @pytest.mark.parametrize("cells, rule, says", [
        (NUMBERS, "x > lots", "'lots' isn't a number, and 'x' holds numbers"),
        (NUMBERS, "x > 50%", "such as 250. If that means 250%, write 50"),
        (["5", "100"], "x > 50%", "such as 5. If that means 5%, write 50"),
        ([None, 0.12, 0.6, 1.5], "x > 50%",
         "such as 0.12. If that means 12%, write 0.5"),
        ([0.12, 0.6], "x = 12.5%", "If that means 12%, write 0.125"),
        ([0, 0.0], "x > 50%", "'50%' isn't a number, and 'x' holds numbers"),
        (pd.to_timedelta([1, 3], unit="D"), "x > 2",
         "'2' isn't a length of time, and 'x' holds lengths of time. Try 2 d"),
        (DUE, "x > soon", "'soon' isn't a date, and 'x' holds dates"),
        ([True, False], "x = maybe", "'x' holds true and false"),
        (["a"], "x matches (", "isn't a valid pattern")])
    def test_what_cannot_be_compared_stops(self, registry, cells, rule, says):
        table = pd.DataFrame({"x": cells})
        with pytest.raises(ValueError, match="(?s)" + says):
            conditional(registry, table, rule)
        with pytest.raises(ValueError, match="(?s)" + says):
            kept(registry, table, conditions=rule)
        # a table's colours never stop anything: its step says why instead
        assert painted(table["x"], rule) == []
        style = style_payload({"format_rules": f"{rule} => bg red"})
        assert says in " ".join(style_report(style, table))


class TestTheDay:
    def noted(self, cells, value):
        seen = set()
        clock.listen(seen)
        try:
            mask(pd.Series(cells), "<", value)
        finally:
            clock.listen(None)
        return seen

    def test_is_noted_where_the_answer_goes_by_it(self):
        assert self.noted(DUE, "today") == {clock.DAY}
        assert self.noted(DUE, "this month") == {clock.MONTH}
        assert self.noted(DUE, "2026-04-03") == set()
        assert self.noted(["a", "b"], "today") == set()     # a word there

    def test_is_noted_for_a_formula_too(self):
        seen = set()
        clock.listen(seen)
        try:
            evaluate(pd.DataFrame({"d": DUE}), "d >= 'today - 7'")
        finally:
            clock.listen(None)
        assert seen == {clock.DAY}

    def test_the_order_is_the_flows(self):
        cells = pd.Series(["03/04/2026", "04/03/2026"])
        with dates.using("month"):
            assert mask(cells, "=", "2026-04-03").tolist() == [False, True]
        assert mask(cells, "=", "2026-04-03").tolist() == [True, False]

    def test_one_that_cannot_be_in_it(self, registry):
        table = pd.DataFrame({"x": ["03/04/2026", "3/4/2026", "04/25/2026"]})
        for typed in ("03/04/2026", "2026-04-03", "2026"):
            with pytest.raises(dates.DateOrderError, match="04/25/2026"):
                kept(registry, table, conditions=f"x = {typed}")
        # the colours of a table never stop: there it is the very text
        assert painted(table["x"], "x = 03/04/2026") == [1]
        ctx = FakeContext()
        assert mask(table["x"], "=", "04/25/2026", column="x",
                    ctx=ctx).tolist() == [False, False, True]
        assert "can't be day first" in ctx.logs[0]
        with dates.using("month"):
            assert kept(registry, table, conditions="x = 04/25/2026") == [3]

    @pytest.mark.parametrize("zone, first, asked, rows", [
        # midnight is left out that day, and 01:30 comes twice on the other
        ("America/Havana", "2026-03-07 05:00", ">= 2026-03-08", [2]),
        ("Europe/London", "2026-10-25 00:30", ">= 2026-10-25 01:30", [1, 2]),
        ("Europe/London", "2026-10-24 00:30", "= 2026-10-25", [2])])
    def test_when_the_clocks_change(self, zone, first, asked, rows):
        step = "h" if "01:30" in asked else "D"
        cells = pd.Series(pd.date_range(first, periods=2, freq=step,
                                        tz="UTC")).dt.tz_convert(zone)
        op, value = asked.split(" ", 1)
        assert rows_of(mask(cells, op, value)) == rows


class TestFilterRows:
    PEOPLE = pd.DataFrame({"customer": ["Ann", "Bob", "Smith, Jones"]})
    GAPS = pd.DataFrame({"n": pd.array([5, 10, None, 20], dtype="Int64")})

    @pytest.mark.parametrize("match, wired, rows", [
        ("is one of", PEOPLE.iloc[:0], []),
        ("is not one of", PEOPLE.iloc[:0], [1, 2, 3]),
        ("is one of", PEOPLE.iloc[2:], [3]),            # not cut at its comma
        ("is one of", PEOPLE.iloc[1:], [2, 3]),
        ("is one of", [], [1, 2, 3])])                  # a control, unticked
    def test_wired_values(self, registry, match, wired, rows):
        assert kept(registry, self.PEOPLE, column="customer", match=match,
                    wired=wired) == rows

    @pytest.mark.parametrize("cells, wired, rows", [
        (["1.1", "1.10", "1.2"], ["1.10"], [2]),
        (["1.1", "1.10", "1.2"], ["1.1"], [1]),
        (["(12)", "-12", "+44", "44"], ["(12)", "+44"], [1, 3]),
        (["7", "7.0", "007"], ["7"], [1]),
        (["7", "7.0", "007"], [7], [1, 2]),             # a number is one
        (["03/04/2026", "2026-04-03"], ["2026-04-03"], [2]),
        ([1, 2, 1000], ["1", "1,000"], [1, 3]),
        ([True, 1, "n/a"], [True, 1], [1, 2])])
    def test_a_wired_list_of_codes(self, registry, cells, wired, rows):
        table = pd.DataFrame({"c": pd.Series(cells, dtype=object)})
        for way in (wired, pd.DataFrame({"c": pd.Series(wired, dtype=object)})):
            assert kept(registry, table, column="c", match="is one of",
                        wired=way) == rows

    @pytest.mark.parametrize("cells, value, rows", [
        ([1000, 1, 0, 2000], "1,000", [1]),
        ([1000, 1, 0, 2000], "1, 2,000", [2, 4]),
        ([1000000, 12050, 1], "1,000,000,12,050", [1, 2]),
        ([100, 200, 300], "100,200", [1, 2]),           # as it always was
        ([1250, 1, 250], "1,250", [2, 3]),
        (["1", "000", "1000"], "1,000", [1, 2])])       # codes, not numbers
    def test_a_typed_list_beside_numbers(self, registry, cells, value, rows):
        assert kept(registry, pd.DataFrame({"n": cells}), column="n",
                    match="is one of", value=value) == rows

    def test_a_list_that_may_be_one_number_is_said(self, registry):
        spec = registry.get("flograph.transform.filter_rows")
        ctx = FakeContext({**spec.default_params(), "column": "n",
                           "match": "is one of", "value": "1,250"})
        compile_run(spec.source, "one of")(ctx, pd.DataFrame({"n": [1250, 1]}))
        assert "'1,250' is read as 1 and 250" in ctx.logs[0]

    def test_a_query_leaves_no_row_out_of_both(self, registry):
        assert kept(registry, self.GAPS, query="n > 8") == [2, 4]

    def test_a_query_that_is_no_test(self, registry):
        with pytest.raises(ValueError, match="no test that a row can pass"):
            kept(registry, self.GAPS, query="n + 1")

    def test_one_of_is_equals_for_each(self, registry):
        table = pd.DataFrame({"d": ["2026-12-22", "2026-12-23", "soon"]})
        assert kept(registry, table, column="d", match="is one of",
                    value="22/12/2026, soon") == [1, 3]


def gate(registry, table, rules):
    out = run_node(registry, "flograph.transform.data_quality_gate",
                   {"rules": rules}, table=table)
    return out["report"]["violations"].tolist()


class TestTheGate:
    TABLE = pd.DataFrame({
        "yr": [2025, 2026, None], "n": [5, 2000, None], "s": ["a", "", "  "],
        "st": ["open", "Open", None], "code": ["AB123", "123", "123X"],
        "d": pd.to_datetime(["2025-12-31", "2026-01-01", None])})

    @pytest.mark.parametrize("rule, violations", [
        ("yr in 2025 | 2026", 0), ("yr in 2025 | 2027", 1),
        ("n > 1 000", 1), ("n between 1 and 1,000", 1), ("s not_null", 2),
        ("d >= 2026", 1), ("d >= 2026-01-01", 1),
        ("st == open", 1), ("st in open", 1),           # capitals count here
        (r"code regex \d{3}", 2)])                      # and it is the whole cell
    def test_blanks_pass_its_value_checks(self, registry, rule, violations):
        assert gate(registry, self.TABLE, rule) == [violations]

    def test_words_left_over_stop_it(self, registry):
        with pytest.raises(ValueError, match="'5 apples' isn't a number"):
            gate(registry, self.TABLE, "n > 5 apples")


    def test_true_is_no_second_1(self, registry):
        table = pd.DataFrame({"x": [True, 1, "n/a", 1, 0]})
        assert gate(registry, table, "x unique") == [2]

    def test_what_goes_by_alphabet_is_said(self, registry):
        spec = registry.get("flograph.transform.data_quality_gate")
        ctx = FakeContext({**spec.default_params(), "rules": "x < noon"})
        compile_run(spec.source, "gate")(ctx, pd.DataFrame(
            {"x": ["9:30", "10:15"]}))
        assert "'10:15' comes before '9:30'" in ctx.logs[0]


class TestConditionalColumn:
    def test_a_code_as_the_answer(self, registry):
        table = pd.DataFrame({"id": [1, 2]})
        for written in ("007", '"007"'):
            out = run_node(registry, "flograph.transform.conditional_column",
                           {"rules": f"id = 1 => {written}\n=> -",
                            "output_column": "w"}, table=table)
            assert out["w"].tolist() == ["007", "-"]


class TestTableRules:
    """Where one blank stopped a rule from painting its block of rows."""

    @pytest.fixture(scope="class")
    def table(self):
        n = 3000
        table = pd.DataFrame({
            "status": ["open", "closed"] * (n // 2),
            "days": pd.array([i % 60 for i in range(n)], dtype="Int64"),
            "due": days(*range(-1100, 1900))})
        table.loc[8, ["status", "days"]] = None
        return table

    @pytest.mark.parametrize("rule, column, cells", [
        ("status = open", "status", 1499), ("days > 30", "days", 1450),
        ("due < today", "due", 1100), ("due >= today", "due", 1900),
        ("status = open => row", "status", 1499)])
    def test_in_blocks_as_on_the_card(self, table, rule, column, cells):
        rule = parse_rules(rule.replace(" => row", "") + " => bg red"
                           + (" row" if "row" in rule else ""))[0]
        memo, hits = {}, 0
        for start in range(0, len(table), 1024):
            rows = table.iloc[start:start + 1024]
            styles = evaluate_rows(rows, [rule], pool_frame=table, memo=memo) \
                if rule.scope == "row" else evaluate_column(
                    rows[column], [rule], column_stats(table[column]),
                    frame=rows, pool_frame=table, memo=memo)
            hits += sum(style is not None for style in styles)
        assert hits == cells

    def test_a_block_reads_text_as_its_whole_column_is_read(self):
        whole = pd.Series(["5", "1,500", "2,000,000"])
        assert painted(whole.iloc[:1], "x > 4", whole) == [1]
        assert painted(whole.iloc[1:2], "x > 1000", whole) == [1]
        mixed = pd.Series([5, "big"], dtype=object)
        assert painted(mixed.iloc[1:], "x = big", mixed) == [1]

    def test_between_takes_dates_and_either_end_first(self):
        cells = pd.Series(pd.to_datetime(["2025-12-31", "2026-02-01", None,
                                          "2026-10-05"]))
        assert painted(cells, "d between 2026-01-01 2026-10-05") == [2, 4]
        assert painted(cells, "d between 5/10/2026..1/1/2026") == [2, 4]

    def test_a_heading_that_is_a_number(self):
        table = pd.DataFrame({"a": [1, 2], 2025: [5, 50]})
        rule = parse_rules("a if 2025 > 10 => bg red")[0]
        styles = evaluate_column(table["a"], [rule], column_stats(table["a"]),
                                 frame=table)
        assert [style is not None for style in styles] == [False, True]

    def test_two_tests_in_one_rule(self):
        rules, errors = parse_rules_lenient(
            "score > 50 and < 80 => bg red\nname = Tom and Jerry => bg red\n"
            "status = open or pending => bg red\nscore between 50 and 80 => bold")
        assert len(rules) == 3 and "Conditional Column" in errors[0]
        table = pd.DataFrame({"score": [40, 60, 90],
                              "name": ["Tom and Jerry", "Tom", "Jerry"],
                              "status": ["open", "closed", "pending"]})
        assert painted(table["name"], "name = Tom and Jerry") == [1]
        assert painted(table["score"], "score between 50 and 80") == [2]
        said = style_report(style_payload({"format_rules": "\n".join((
            "status = open or pending => bg red",
            "name = Tom and Jerry => bg red"))}), table)
        assert len(said) == 1 and "'open or pending'" in said[0]


def test_a_note_that_may_be_a_column_is_said():
    ctx = FakeContext()
    assert list(rule_lines("# units > 5 => a\nn > 1 => b", ["# units", "n"],
                           ctx)) == [(2, "n > 1 => b")]
    assert "`# units`" in ctx.logs[0]
    assert parse_condition("", "a <> 1", ["a"]) == [[("a", "!=", "1", False)]]


# ------------------------------------------------------------ ticks and clicks

YEARS = pd.DataFrame({"year": [2025, 2026, 2026, None],
                      "region": ["n", "s", "n", "s"],
                      "code": ["007", "7", "2026.0", None],
                      "day": pd.to_datetime(["2026-01-01", "2026-01-02",
                                             "2026-01-02 10:00", None],
                                            format="ISO8601")})


def rows_of(hits):
    return [i for i, hit in enumerate(hits, 1) if hit]


class TestTicks:
    @pytest.mark.parametrize("column, ticks, rows", [
        ("year", ["2026"], [2, 3]), ("year", ["2026.0"], [2, 3]),
        ("year", ["(blank)"], [4]), ("code", ["7"], [2]),
        ("code", ["2026"], []), ("day", ["2026-01-01"], [1]),
        ("day", ["2026-01-01 00:00:00"], [1]),
        ("day", ["2026-01-02 10:00:00"], [3])])
    def test_by_value_and_text_by_its_text(self, registry, column, ticks, rows):
        for table in (YEARS, YEARS.convert_dtypes()):
            assert rows_of(paths_mask(table, [column],
                                      [(t,) for t in ticks])) == rows
        flt = {"field": column, "column": column, "columns": [column],
               "op": "in", "kind": "path", "value": [[t] for t in ticks]}
        out = run_node(registry, "flograph.transform.apply_filters",
                       table=YEARS, filters=[flt])["filtered"]
        assert [i + 1 for i in out.index] == rows

    def test_down_a_tree(self):
        assert rows_of(paths_mask(YEARS, ["region", "year"], [
            ("s", "2026.0"), ("n",)])) == [1, 2, 3]
        assert rows_of(paths_mask(YEARS, ["region", "year"], [
            ("s", "(blank)")])) == [4]

    def test_a_card_lists_2026_and_finds_an_old_tick_in_it(
            self, registry, monkeypatch):
        node = NodeInstance("s", registry.get("flograph.viz.slicer"),
                            params={"column": "region, year"})
        graph = Graph()
        graph.add_node(node)
        monkeypatch.setattr(graph, "input_connection", lambda *_a: "wired")
        table = YEARS.set_axis([1, 1, 2, 2])
        monkeypatch.setattr(introspect, "cached_input", lambda *_a: table)
        options = introspect.slicer_options(graph, None, "s")
        assert options.paths == [("n", "2025"), ("n", "2026"),
                                 ("s", "(blank)"), ("s", "2026")]
        assert options.counts[("n",)] == 2
        assert options.listed([("n", "2026.0"), ("s",), ("n", "2024.0")]) == [
            ("n", "2026"), ("s",), ("n", "2024")]

    def test_the_card_of_a_table_marks_what_its_step_keeps(self):
        model = PandasModel(YEARS)
        assert model.pick_texts(0, [1, 3]) == ["2026", "nan"]
        assert model.rows_matching(0, ["2026.0"]) == [1, 2]
        assert model.rows_matching(0, ["nan"]) == [3]
        assert model.rows_matching(3, ["2026-01-01"]) == [0]

    def test_a_heading_that_is_a_number(self):
        table = YEARS.rename(columns={"year": 2025})
        assert slicer_columns("2025, region", table) == [2025, "region"]
        assert rows_of(paths_mask(table, ["2025"], [("2026",)])) == [2, 3]

    def test_a_clicked_blank_is_the_blank(self):
        for column, click in (("year", "nan"), ("day", "NaT")):
            out, _ = filter_frame(YEARS, {"cells": {column: [click]}})
            assert out.index.tolist() == [3]
        out, _ = filter_frame(YEARS, {"cells": {"year": ["2026.0"]}})
        assert out.index.tolist() == [1, 2]

    @pytest.mark.parametrize("cells, listed, old", [
        (pd.Series([0.1, None], dtype="float32"), ["0.1"], "0.1"),
        (pd.Series([0.1, None], dtype="Float32"), ["0.1"], "0.1"),
        (pd.Series([0.1, None], dtype="float[pyarrow]"), ["0.1"], "0.1"),
        (pd.Series([2026.0, None]).astype("category"), ["2026"], "2026.0"),
        (pd.Series([2026.0, None], dtype=object), ["2026"], "2026.0"),
        (pd.Series([Decimal("1.50"), None]), ["1.50"], "1.50"),
        (pd.Series([2026.0, "TBC"]), ["2026", "TBC"], "2026.0"),
        (pd.Series([Decimal("1.50"), None], dtype=pd.ArrowDtype(
            pa.decimal128(5, 2))), ["1.50"], "1.50"),
        (pd.Series([float("inf"), 1]), ["inf", "1"], "inf"),
        (pd.Series([True, 1, "x"]), ["True", "1", "x"], "True"),
        (pd.Series([1, True, "x"]), ["1", "True", "x"], "1")])
    def test_what_is_listed_is_what_a_tick_finds(self, cells, listed, old):
        assert list(shown_text(cells).dropna()) == listed
        assert listing(cells)(old) in listed
        pick = picker(cells)
        for row, text in enumerate(listed, 1):
            assert rows_of(pick([text])) == [row]
        assert rows_of(pick([old])) == [1]

    def test_same_value_takes_real_values_too(self):
        assert rows_of(same_value(YEARS["day"], [YEARS["day"][2]])) == [3]
        assert rows_of(picker(pd.Series([0.1, None]))(["0.1"])) == [1]


def panel(line, stored, table):
    rows, values, _filters, contexts = run_panel(parse_fields(line)[0], stored,
                                                 table)
    return [i + 1 for i in rows.index], values, contexts


class TestInputPanel:
    def test_a_switch_reads_yes_and_no(self):
        table = pd.DataFrame({"paid": ["Yes", "No", "Yes"]})
        assert suggest_field("paid", table["paid"])["shape"] == "toggle"
        assert panel("Paid = toggle paid", {"paid": True}, table)[0] == [1, 3]
        table = pd.DataFrame({"paid": ["True", "False", None]})
        assert panel("Paid = toggle paid", {"paid": True}, table)[0] == [1]

    def test_dates_in_the_flows_order(self):
        table = pd.DataFrame({"d": ["03/04/2026", "05/04/2026", "25/04/2026",
                                    "01/06/2026"]})
        assert panel("D = date range d", {
            "d": '["2026-04-01", "2026-04-30"]'}, table)[0] == [1, 2, 3]

    def test_days_spelled_as_numbers(self, registry):
        table = pd.DataFrame({"day": [20260403, 20260425, 20251231]})
        assert panel("Day = date range day", {}, table)[0] == [1, 2, 3]
        rows, values, _ = panel("Day = date range day", {
            "day": '["2026-04-01", "2026-04-25"]'}, table)
        assert (rows, values["day"]) == ([1, 2], ["2026-04-01", "2026-04-25"])
        with pytest.raises(dates.NotDates, match="holds numbers, not dates"):
            kept(registry, pd.DataFrame({"n": [5, 6]}), conditions="n > today")

    def test_true_is_not_the_1_beside_it(self):
        table = pd.DataFrame({"mix": [1, True, "x"]})
        for tick, row in (("1", 1), ("True", 2)):
            assert panel("X = multi mix", {"x": f'["{tick}"]'}, table)[0] == [
                row]

    @pytest.mark.parametrize("shape, stored, value", [
        ("slicer", '["2026.0"]', ["2026"]), ("choice", "2026.0", "2026")])
    def test_a_year_picked_before_the_blank_came(self, shape, stored, value):
        rows, values, contexts = panel(f"Y = {shape} year", {"y": stored},
                                       YEARS)
        assert (rows, values["y"]) == ([2, 3], value)
        assert contexts["y"][0]["options"] == ["2025", "2026"]

    def test_what_it_cannot_read_is_said(self):
        table = pd.DataFrame({"d": ["2026-04-03", "TBC", "2026-05-01"]})
        ctx = FakeContext()
        rows, *_ = run_panel(parse_fields("D = date d")[0],
                             {"d": "2026-05-01"}, table, ctx=ctx)
        assert rows.index.tolist() == [2]
        assert ctx.logs == ["1 of 3 values in 'd' aren't dates, such as "
                            "'TBC', so they don't pass"]

    def test_amounts_with_marks_stop_it(self):
        with pytest.raises(NotNumbers):
            panel("P = between p", {}, pd.DataFrame({"p": ["1,234.50", "£5"]}))


# ------------------------------------------------------------------- ranking

def window(registry, table, function, order="", by="", value="", **params):
    out = run_node(registry, "flograph.transform.window_function",
                   {"function": function, "order_by": order, "partition_by": by,
                    "value_column": value, "output_column": "w", **params},
                   table=table)["w"]
    return [None if pd.isna(v) else v for v in out]


class TestWindowFunction:
    SHIFTS = pd.DataFrame({"day": [1, 1, 1, 2, 2], "hr": [3, 1, 2, 1, 1]})
    GROUPS = pd.DataFrame({"region": list("NNSSNS"), "prod": list("ababab"),
                           "day": [1, 1, 1, 1, 2, 2], "v": [1, 2, 3, 4, 5, 6]})

    @pytest.mark.parametrize("function, order, want", [
        ("rank", "day, hr", [3, 1, 2, 4, 4]),
        ("dense_rank", "day, hr", [3, 1, 2, 4, 4]),
        ("percent_rank", "day", [0, 0, 0, .75, .75])])
    def test_places(self, registry, function, order, want):
        assert window(registry, self.SHIFTS, function, order) == want

    @pytest.mark.parametrize("rows, n, want", [
        (10, 4, [1, 1, 1, 2, 2, 2, 3, 3, 4, 4]), (3, 5, [1, 2, 3])])
    def test_the_first_tiles_take_the_extra_rows(self, registry, rows, n, want):
        assert window(registry, pd.DataFrame({"v": range(rows)}), "ntile", "v",
                      param_n=n) == want

    def test_two_partitions(self, registry):
        assert window(registry, self.GROUPS, "running_avg", "day",
                      "region, prod", "v") == [1, 2, 3, 4, 3, 5]
        assert window(registry, self.GROUPS, "rolling_sum", "day",
                      "region, prod", "v", param_n=2) == [1, 2, 3, 4, 6, 10]

    def test_a_blank_partition_is_one_too(self, registry):
        table = pd.DataFrame({"cc": ["x", None, "x", None, "y"],
                              "day": [1, 1, 2, 2, 1]}, index=[4, 4, 0, 0, 1])
        assert window(registry, table, "row_number", "day", "cc") == [
            1, 1, 2, 2, 1]
        assert window(registry, table.iloc[:0], "rank", "day", "cc") == []

    def test_amounts_held_as_text(self, registry):
        table = pd.DataFrame({"s": ["9", "10", "100", "20"]})
        for function, order in (("cumsum", ""), ("rank", "s")):
            with pytest.raises(NotNumbers):
                window(registry, table, function, order, value="s")
        # plain digits were always read here
        assert window(registry, table, "rolling_sum", value="s",
                      param_n=2) == [9, 19, 110, 120]


    def test_long_numbers_are_told_apart(self, registry):
        table = pd.DataFrame({"id": [9007199254740993, 9007199254740992, 5]})
        for function, want in (("rank", [3, 2, 1]), ("dense_rank", [3, 2, 1]),
                               ("percent_rank", [1, .5, 0])):
            assert window(registry, table, function, "id") == want


def test_places_of_a_plain_list():
    assert ranks.places_of([10, 20, 20, 5]) == [3, 1, 1, 4]


def binned(registry, cells, **params):
    return run_node(registry, "flograph.transform.numeric_binning", {
        "column": "v", "right": False, "output_column": "w", **params},
        table=pd.DataFrame({"v": cells}))["w"].tolist()


def test_true_and_false_go_in_bins_whatever_holds_them(registry):
    want = binned(registry, [True, False, True], bins=2)
    for dtype in ("boolean", "bool[pyarrow]"):
        got = binned(registry, pd.Series([True, False, None], dtype=dtype),
                     bins=2)
        assert got[:2] == want[:2] and pd.isna(got[2])


def test_the_last_bin_holds_its_top_edge(registry):
    edges = {"method": "custom edges", "edges": "0, 100, 250, 500",
             "labels": "low, mid, high"}
    assert binned(registry, [0, 100, 100, 250, 500], **edges) == [
        "low", "mid", "mid", "high", "high"]
    assert binned(registry, [0, 4, 5, 10], method="quantile", bins=2,
                  labels="low, high") == ["low", "low", "high", "high"]
    with pytest.raises(NotNumbers):
        binned(registry, ["0", "£100", "1,500.00"], **edges)


# ------------------------------------------------------------ pandas formulas

class TestFormulas:
    TABLE = pd.DataFrame({"d": DUE, "t": ["2020-01-01", "2099-01-01", None,
                                          "x"], "n": [1, 2, 3, 4],
                          2025: [10, 20, 30, 40]})

    def expression(self, registry, table, text):
        return run_node(registry, "flograph.transform.expression",
                        {"expressions": text}, table=table)["w"]

    @pytest.mark.parametrize("formula, says", [
        ("t < 'today'", "'t' holds text, so 'today' is compared as a word"),
        ("d < 'soon'", "'soon' isn't a date, and 'd' holds dates")])
    def test_a_date_that_cannot_be_compared_stops(self, registry, formula,
                                                  says):
        with pytest.raises(ValueError, match=says):
            self.expression(registry, self.TABLE, f"w = {formula}")
        with pytest.raises(ValueError, match=says):
            kept(registry, self.TABLE, query=formula)

    def test_what_it_reads_as_meant_goes_on(self, registry):
        assert self.expression(registry, self.TABLE,
                               "w = d < '2026-04-03'").tolist() == [
            True, False, True, False]
        for order in ("day", "month"):
            with dates.using(order):
                assert kept(registry, pd.DataFrame({
                    "d": pd.to_datetime(["2026-04-02", "2026-03-04"])}),
                    query="d < '03/04/2026'") == (
                        [1, 2] if order == "day" else [])
        assert self.expression(registry, self.TABLE,
                               "w = `2025` + n").tolist() == [11, 22, 33, 44]

    WHEN = pd.DataFrame({
        "d": pd.to_datetime(["2026-04-03", "2026-04-04 10:00", None],
                            format="ISO8601"),
        "g": pd.to_timedelta(["3 days", "12 days", None]), "n": [1, 2, 3]})

    @pytest.mark.parametrize("formula, rows", [
        ("d == '2026-04-03'", [1]), ("d != '2026-04-03'", [2, 3]),
        ("d == '2026-04-04'", [2]), ("'2026-04-04' == d", [2]),
        ("d in ['2026-04-03', '2026-04-05']", [1]),
        ("d not in ('2026-04-03',)", [2, 3]),
        ("d.isin(['2026-04-03', 'n/a'])", [1]),
        ("d == '03/04/2026'", [1]), ("d == '2026-04'", [1, 2]),
        ("d == '2026-04-03' & n == 1", [1]),
        ("(d == '2026-04-04') | (n == 3)", [2, 3]),
        ("not d == '2026-04-03'", [2, 3]), ("g == '3 days'", [1]),
        ("d != ''", [1, 2, 3]), ("d >= '2026-04-04'", [2]),
        # all of the day, whichever way it is asked
        ("d <= '2026-04-04'", [1, 2]), ("d > '2026-04-04'", []),
        ("d > '2026-04-03'", [2]), ("'2026-04-04' >= d", [1, 2]),
        ("d <= '04/04/2026'", [1, 2]), ("d.le('2026-04-04')", [1, 2]),
        ("d.between('2026-04-01', '2026-04-04')", [1, 2]),
        ("d.between('2026-04-03', '2026-04-04', inclusive='neither')", []),
        ("'2026-04-03' < d <= '2026-04-04'", [2]),
        ("not d <= '2026-04-03' and n < 3", [2]),
        ("d >= 'Apr-26'", [1, 2]), ("d < 'Q2 2026'", []),
        ("d > '2026-04'", []), ("d >= 'today - 50 years'", [1, 2]),
        ("d < ''", []), ("d.dt.normalize() <= '2026-04-03'", [1])])
    def test_a_quoted_date_finds_its_rows(self, registry, formula, rows):
        assert kept(registry, self.WHEN, query=formula) == rows
        out = self.expression(registry, self.WHEN, f"w = {formula}")
        assert rows_of(out) == rows

    def test_in_a_table_with_repeated_row_labels(self, registry):
        table = self.WHEN.set_axis([7, 7, 7])
        assert kept(registry, table, query="d == '2026-04-03'") == [1]
        assert kept(registry, table, query="d <= '2026-04-04' & n > 1") == [2]

    @pytest.mark.parametrize("dtype", [
        "Europe/London", "timestamp[us][pyarrow]",
        "date32[day][pyarrow]", "category", "object"])
    def test_dates_held_another_way(self, registry, dtype):
        held = pd.Series([pd.Timestamp("2026-01-31"),
                          pd.Timestamp("2026-02-01"), None])
        held = held.dt.date if dtype == "object" else \
            held.dt.tz_localize("Europe/London") if "London" in dtype else \
            held.astype(dtype)
        table = pd.DataFrame({"d": held})
        for formula, rows in (("d <= '2026-01-31'", [1]),
                              ("d > '31/01/2026'", [2])):
            assert kept(registry, table, query=formula) == rows

    @pytest.mark.parametrize("cells, formula, rows", [
        (["2024", "2025", "2026"], "x >= '2025'", [2, 3]),
        (["1001", "1500", "2500"], "x >= '1500'", [2, 3]),
        (["0999", "1500", "2500"], "x.between('1000', '2000')", [2]),
        (["2025-12-31", "2026-01-05", None], "x >= '2026'", [2]),
        (["2025-12-31 10:00", "2026-01-05"], "x >= '2025-12-31'", [1, 2]),
        (["20251231", "20260105"], "x >= '20260101'", [2])])
    def test_text_the_alphabet_has_right_goes_on(self, registry, cells,
                                                 formula, rows):
        table = pd.DataFrame({"x": cells})
        assert kept(registry, table, query=formula) == rows
        self.expression(registry, table, f"w = {formula}")

    @pytest.mark.parametrize("cells, formula, says", [
        (["25/04/2026", "03/05/2026"], "x > '01/04/2026'", "Convert Types"),
        (["2026/04/03", "2026/05/01"], "x <= '2026-04-03'", "Convert Types"),
        (["2024", "05/04/2026"], "x >= '2025'", "Convert Types"),
        (["2024", "20260405"], "x > '01/01/2025'", "read it as dates"),
        (["2024", "20260405", None], "x > '01/01/2025'", "read it as dates"),
        (["25/04/2026", "03/05/2026", "TBC"], "x > '01/04/2026'",
         "leaves 'TBC' blank"),
        (["Apr-26", "May-26"], "x < 'today'", "Convert Types")])
    def test_text_dates_it_has_wrong_stop(self, registry, cells, formula,
                                          says):
        with pytest.raises(dates.NotDates, match=says) as stopped:
            kept(registry, pd.DataFrame({"x": cells}), query=formula)
        # Convert Types would leave 2024 blank, beside other numbers
        assert bool(stopped.value.fix) == ("read it" not in says)

    STAMPS = ["2026-01-05 09:00", "2026-01-31 10:30", "2026-02-01 00:10",
              "2026-02-28 16:00"]

    @pytest.mark.parametrize("cells, formula, rows", [
        (STAMPS, "x <= '2026-01-31'", [1, 2]),
        (STAMPS, "x > '2026-01-31'", [3, 4]),
        (STAMPS, "'2026-01-31' >= x", [1, 2]),
        (STAMPS, "x.between('2026-01-01', '2026-01-31')", [1, 2]),
        (STAMPS, "x <= '2026-01'", [1, 2]),
        (["2026-01-05", "2026-01-31", "2026-02-01"], "x <= '2026-01'", [1, 2]),
        (["2026-01-05", "2026-01-31", "2026-02-01"], "x > '2026-01'", [3]),
        (["2025-11-30", "2025-12-31", "2026-02-01"], "x <= '2025'", [1, 2]),
        (["20251231", "20260105", "20260201"], "x <= '20260105'", None),
        (STAMPS, "x < '2026-02-01'", None), (STAMPS, "x >= '2026-02'", None),
        (STAMPS, "x <= '2026-01-30'", None), (STAMPS, "x < '2026-01'", None),
        (STAMPS, "x <= '2026-01-31 12:00'", None),
        (STAMPS, "x.max() > '2026-01-31'", None),
        (["2026-01-05", "2026-01-31"], "x <= '2026-01-31'", None)])
    def test_all_of_a_typed_day_or_month_counts(self, registry, cells, formula,
                                                rows):
        """By the alphabet 2026-01-31 10:30 comes after 2026-01-31. No `rows`
        where it has them right and the formula goes on."""
        table = pd.DataFrame({"x": cells})
        if rows is None:
            kept(registry, table, query=f"x == x and {formula}")
            return
        with pytest.raises(dates.NotDates, match="compared as a word") as why:
            kept(registry, table, query=formula)
        table = run_node(registry, "flograph.transform.convert_types",
                         why.value.fix["params"], table=table)
        assert kept(registry, table, query=formula) == rows

    def test_one_late_row_on_that_day_is_found_among_many(self):
        cells = [f"{day:%Y-%m-%d %H:%M}" for day in pd.date_range(
            "2026-01-01", periods=30_000, freq="17min") if day.day != 31]
        table = pd.DataFrame({"x": cells})
        assert evaluate(table, "x <= '2026-01-31'").sum() == sum(
            cell < "2026-01-31" for cell in cells)
        table.loc[len(table)] = "2026-01-31 17:00"
        with pytest.raises(dates.NotDates):
            evaluate(table, "x <= '2026-01-31'")

    MONTHS = ["Dec-25", "Jan-26", "Feb-26", "Mar-26", "Apr-26"]

    @pytest.mark.parametrize("order, one, two, formula, rows", [
        (MONTHS, MONTHS, MONTHS[::-1], "a >= 'Feb-26'", [3, 4, 5]),
        (MONTHS, MONTHS, MONTHS[::-1], "'Feb-26' > a", [1, 2]),
        (MONTHS, MONTHS, MONTHS[::-1], "a.between('Jan-26', 'Mar-26')",
         [2, 3, 4]),
        (MONTHS, MONTHS, MONTHS[::-1], "a > b", [4, 5]),
        (MONTHS, MONTHS, MONTHS[::-1], "a < a.max()", [1, 2, 3, 4]),
        (["Q4 2025", "Q1 2026"], ["Q1 2026", "Q4 2025"], ["Q1 2026"] * 2,
         "a >= 'Q1 2026'", [1]),
        (["8", "9", "10", "11"], ["8", "11", "10"], ["10", "9", "10"],
         "a > b", [2]),
        (["8", "9", "10", "11"], ["8", "11", "10"], ["9", "10", "10"],
         "a >= '10'", [2, 3]),
        (["8", "9", "10", "11"], ["8", "11", "10"], ["9", "10", "10"],
         "a <= a.iloc[2]", [1, 3])])
    def test_an_ordered_category_has_its_own_order(self, registry, order, one,
                                                   two, formula, rows):
        kind = pd.CategoricalDtype(order, ordered=True)
        table = pd.DataFrame({"a": pd.Series(one, dtype=kind),
                              "b": pd.Series(two, dtype=kind)})
        ctx = FakeContext()
        assert rows_of(evaluate(table, formula, ctx)) == rows
        assert not ctx.logs and not ctx.losses
        assert kept(registry, table, query=formula) == rows

    @pytest.mark.parametrize("formula, rows", [
        ("due < month.max()", [1, 2, 3]), ("due >= month.max()", []),
        ("text >= month.min()", [1, 2, 3]), ("due < month", [2, 3])])
    def test_but_not_beside_a_column_of_dates(self, formula, rows):
        months = pd.CategoricalDtype(self.MONTHS, ordered=True)
        table = pd.DataFrame({
            "month": pd.Series(["Dec-25", "Jan-26", "Mar-26"], dtype=months),
            "due": pd.to_datetime(["2025-12-28", "2025-12-30", "2026-02-01"]),
            "text": ["28/12/2025", "30/12/2025", "01/02/2026"]})
        assert rows_of(evaluate(table, formula, FakeContext())) == rows

    def test_a_category_without_one_still_stops(self):
        table = pd.DataFrame({"a": pd.Series(self.MONTHS, dtype="category")})
        with pytest.raises(dates.NotDates, match="compared as a word"):
            evaluate(table, "a >= 'Feb-26'")

    @pytest.mark.parametrize("cells, formula, says", [
        (["95", "100"], "x > '90'", "'100' comes before '90'"),
        (["9:05", "10:15"], "x >= '9:00'", "'10:15' comes before '9:00'"),
        (["95", "100"], "x > '0'", ""),
        (["25/04/2026", "03/05/2026"], "x > 'm'", "by alphabet"),
        (["04/25/2026", "03/05/2026"], "x > 'm'", ""),
        (["2026-03-01T10:00+00:00", "2026-07-01T10:00+01:00"],
         "x > '2026-04'", ""),
        ([95, 100], "x == '100'", "Leave out the quotes")])
    def test_what_a_quoted_value_misses_is_said(self, cells, formula, says):
        ctx = FakeContext()
        evaluate(pd.DataFrame({"x": cells}), formula, ctx)
        assert len(ctx.logs) == bool(says) and says in "".join(ctx.logs)

    @pytest.mark.parametrize("convert", ["object", "str", "string[pyarrow]",
                                         "category"])
    @pytest.mark.parametrize("formula, rows", [
        ("sent > due", [1, 3]), ("sent <= due", [2, 4]),
        ("sent.gt(due)", [1, 3]), ("day == due", [1, 2, 3, 4]),
        ("day != due", [5]), ("due in day", [1, 2, 3, 4]),
        ("moved > due", [1, 3]), ("sent > day", [1, 3]),
        ("stop > start", [1, 2, 4]), ("stop == start", [5]),
        ("due == due2", [1, 2, 3, 4]), ("due.shift(1) > due", [2, 4]),
        ("due2 > due2.shift(1)", [3])])
    def test_two_columns_go_by_time(self, registry, convert, formula, rows):
        table = pd.DataFrame({
            "due": ["05/02/2026", "28/01/2026", "03/03/2026", "15/02/2026",
                    "n/a"],
            "sent": ["01/03/2026", "27/01/2026", "02/04/2026", "14/02/2026",
                     None],
            "start": ["9:30", "10:15", "13:00", "8:00", "09:00"],
            "stop": ["10:00", "11:00", "12:30", "16:00", "9:00"]}, dtype=convert)
        table["due2"] = ["2026-02-05", "2026-01-28", "2026-03-03",
                         "2026-02-15", None]
        table["day"] = pd.to_datetime(table["due2"])
        table["moved"] = table["day"] + pd.to_timedelta([1, 0, 1, -1, 0], "D")
        assert kept(registry, table, query=formula) == rows

    def test_a_month_is_not_its_first_day(self, registry):
        table = pd.DataFrame({
            "a": ["Jan 2026", "Q1 2026", "2026-01"],
            "b": ["Q1 2026", "Q1 2026", "Jan 2026"],
            "d": pd.to_datetime(["2026-01-01"] * 3)})
        assert kept(registry, table, query="a == b") == [2, 3]
        assert kept(registry, table, query="a == d") == []

    def test_what_two_columns_leave_out_is_said(self):
        ctx = FakeContext()
        table = pd.DataFrame({"a": ["05/02/2026", "TBC", "03/03/2026"],
                              "b": ["28/01/2026"] * 3})
        assert evaluate(table, "a > b", ctx).tolist() == [True, False, True]
        assert ctx.logs == ["1 of 3 values in 'a' aren't dates, such as "
                            "'TBC', so they don't pass"]
        with pytest.raises(ValueError, match="has times with a time zone"):
            evaluate(pd.DataFrame({
                "a": ["28/01/2026"],
                "b": pd.to_datetime(["2026-01-29"]).tz_localize("UTC")}),
                "a < b")

    PAID = pd.DataFrame({"billed": [100.0, 95.5, 320.0], "id": [1, 2, 3],
                         "paid": ["100", "95.50", "300"],
                         "paid2": ["100.00", "95.50", "300"],
                         "ref": ["7", "8", "9"], "name": ["a", "b", "c"],
                         "code": ["007", "001", "002"]})

    @pytest.mark.parametrize("formula", [
        "billed == paid", "billed != paid", "paid == billed", "billed > paid",
        "billed.eq(paid)", "billed in paid", "paid == billed * 1",
        "paid > paid.shift(1)"])
    def test_numbers_beside_text_stop(self, registry, formula):
        with pytest.raises(NotNumbers) as stopped:
            kept(registry, self.PAID, query=formula)
        assert stopped.value.fix["params"]["columns"] == "paid"

    @pytest.mark.parametrize("one, two, formula, rows", [
        ([100, 95.5, 320, 1200, 8], [100, 95.5, "TBC", 1200, 7], "a == b",
         [1, 2, 4]),
        ([100, 95.5, 320, 1200, 8], [100, 95.5, "TBC", 1200, 7], "a != b",
         [3, 5]),
        ([100, 95.5, 320, 1200, 8], [100, 95.5, "TBC", 1200, 7], "a in b",
         [1, 2, 4]),
        ([1001, 1002, 1003, 1004], [1001, 1002, "1002A", 1005], "a == b",
         [1, 2]),
        # here one is equal by value alone, or before another
        ([100, 95.5, 320], [100, "95.50", "TBC"], "a == b", None),
        ([100, 95.5, 320], [100, "95.50", "TBC"], "a != b", None),
        ([100, 95.5, 320], [100, 95.5, "TBC"], "a > b", None)])
    def test_real_numbers_beside_a_word_go_on(self, registry, one, two,
                                              formula, rows):
        table = pd.DataFrame({"a": one, "b": pd.Series(two, dtype=object)})
        if rows is None:
            with pytest.raises(NotNumbers, match="^'b' "):
                kept(registry, table, query=formula)
        else:
            assert kept(registry, table, query=formula) == rows

    @pytest.mark.parametrize("formula, rows, says", [
        ("id == ref", [], ""), ("billed == name", [], ""),
        ("paid == paid2", [2, 3], "'100' isn't equal to '100.00'"),
        ("paid == ref", [], ""), ("ref > ref.shift(1)", [2, 3], ""),
        ("name == name", [1, 2, 3], ""),
        ("ref == code", [], "so '7' isn't equal to '007'.")])
    def test_text_beside_text_stays_text(self, formula, rows, says):
        ctx = FakeContext()
        table = self.PAID
        assert rows_of(evaluate(table, formula, ctx)) == rows
        assert not ctx.losses and len(ctx.logs) == bool(says)
        assert says in "".join(ctx.logs)
        assert ("Convert Types" in "".join(ctx.logs)) == ("100" in says)

    @pytest.mark.parametrize("formula", [
        "p.rank()", "p.agg('max')", "p.agg(['min', 'max'])", "p.isin([100])",
        "p in [100, 7]", "p.eq(100)", "p.groupby(g).transform('max')",
        "p.groupby(g).max()", "p.idxmax()", "p.fillna('0').max()",
        "p.shift(1).min()", "p.gt(p.shift(1))"])
    def test_another_way_to_ask_is_checked_too(self, formula):
        table = pd.DataFrame({"p": ["100", "95", "7"], "g": list("aaa")})
        with pytest.raises(NotNumbers):
            evaluate(table, formula)
        table["p"] = ["100", "950", "700"]      # the alphabet has these right
        if "[100" not in formula and "(100" not in formula:
            evaluate(table, formula)

    @pytest.mark.parametrize("formula, lost", [
        ("p.astype('float').max()", False), ("p.str.len().max()", False),
        ("p.astype('float').groupby(g).transform('max')", False),
        ("p.rolling(2).max()", False), ("p.to_frame().max()", True)])
    def test_a_chain_is_judged_by_what_it_makes(self, formula, lost):
        ctx = FakeContext()
        evaluate(pd.DataFrame({"p": ["100", "95", "7"], "g": list("aba")}),
                 formula, ctx)
        assert len(ctx.losses) == lost and not ctx.logs

    CHAINS = pd.DataFrame({
        "d": pd.to_datetime(["2026-01-31", "2026-02-01", "2025-12-15"]),
        "size": ["10 kg", "9 kg", "120 kg"], "g": list("aab"),
        "unit price": ["10 GBP", "9 GBP", "120 GBP"],
        "paid": ["100", "95.50", "7"], "n": [1, 2, 3],
        "amount": ["£9", "£10", "£1,200"],
        "due": ["05/02/2026", "28/01/2026", "03/03/2026"]})

    @pytest.mark.parametrize("formula, advice, instead, answer", [
        ("d.dt.strftime('%d/%m/%Y').max()",
         "Use 'd' itself, which holds dates.", "d.max()",
         pd.Timestamp("2026-02-01")),
        ("d.dt.strftime('%b %Y') >= 'Jan 2026'",
         "Use 'd' itself, which holds dates.", "d >= 'Jan 2026'",
         [True, True, False]),
        ("d.astype('str') <= '2026-01'", "Use 'd' itself, which holds dates.",
         "d <= '2026-01'", [True, False, True]),
        ("size.str.replace(' kg', '').max()",
         "Add .astype('float') after size.str.replace(' kg', '').",
         "size.str.replace(' kg', '').astype('float').max()", 120),
        ("size.str.split(' ').str[0].groupby(g).transform('max')",
         "Add .astype('float') after size.str.split(' ').str[0].",
         "size.str.split(' ').str[0].astype('float').groupby(g)"
         ".transform('max')", [10, 10, 120]),
        ("size.str.replace(' kg', '') > 9",
         "Add .astype('float') after size.str.replace(' kg', '').",
         "size.str.replace(' kg', '').astype('float') > 9",
         [True, False, True]),
        ("`unit price`.str.replace(' GBP', '').min()",
         "Add .astype('float') after `unit price`.str.replace(' GBP', '').",
         "`unit price`.str.replace(' GBP', '').astype('float').min()", 9),
        ("paid.where(n < 3 & n > 0).max()",
         "Add .astype('float') after paid.where(n < 3 & n > 0).",
         "paid.where(n < 3 & n > 0).astype('float').max()", 100)])
    def test_the_way_on_after_a_chain(self, formula, advice, instead, answer):
        """No button: Convert Types can't turn '10 kg' into a number, and a
        column of real dates has nothing to turn."""
        with pytest.raises((NotNumbers, dates.NotDates)) as why:
            evaluate(self.CHAINS, formula)
        assert why.value.fix is None and str(why.value).endswith(advice)
        assert str(why.value).startswith("What the formula makes of '")
        got = evaluate(self.CHAINS, instead)
        assert (got.tolist() if isinstance(answer, list) else got) == answer

    @pytest.mark.parametrize("chain, settings, answer", [
        ("amount.str.strip()", {"to": "int", "thousands": ","}, 1200),
        ("due.str.strip()", {"to": "datetime"}, pd.Timestamp("2026-03-03"))])
    def test_a_chain_that_needs_a_column_of_its_own(self, registry, chain,
                                                    settings, answer):
        with pytest.raises((NotNumbers, dates.NotDates)) as why:
            evaluate(self.CHAINS, f"{chain}.max()")
        assert why.value.fix is None
        assert (f"Make {chain} a column of its own in an Expression step "
                f"before this one, and ") in str(why.value)
        table = pd.DataFrame({"w": self.expression(registry, self.CHAINS,
                                                   f"w = {chain}")})
        table = run_node(registry, "flograph.transform.convert_types",
                         {"columns": "w", **settings}, table=table)
        assert evaluate(table, "w.max()") == answer

    def test_one_cell_of_a_column_keeps_the_button(self, registry):
        table = self.CHAINS
        with pytest.raises(NotNumbers, match="^'paid' is text") as why:
            evaluate(table, "paid.iloc[0] > 50")
        table = run_node(registry, "flograph.transform.convert_types",
                         why.value.fix["params"], table=table)
        assert evaluate(table, "paid.iloc[0] > 50")

    @pytest.mark.parametrize("formula, answer", [
        ("x.rank()", [1, 3, 2, 4]), ("x.rank(ascending=False)", [4, 2, 3, 1]),
        ("x.groupby(g).rank()", [1, 2, 1, 2]), ("x.idxmax()", 3),
        ("x.idxmin()", 0), ("x.max()", "1003"),
        ("x.cummax()", ["1001", "1002A", "1002A", "1003"])])
    def test_codes_go_by_the_alphabet(self, formula, answer):
        table = pd.DataFrame({"x": ["1001", "1002A", "1002", "1003"],
                              "g": list("aabb")})
        got = evaluate(table, formula)
        assert (got.tolist() if isinstance(answer, list) else got) == answer
        table["x"] = ["999", "1002A", "1002", "1003"]
        with pytest.raises(NotNumbers):         # 999 comes last there
            evaluate(table, formula)

    @pytest.mark.parametrize("convert", ["object", "str", "string[pyarrow]"])
    @pytest.mark.parametrize("cells, formula, answer", [
        (["2024", None, "2026"], "x.max()", "2026"),
        (["2024", None, "2026"], "x.min()", "2024"),
        (["2024", "", "2026"], "x.max()", "2026"),
        (["8.50", "", "9.99"], "x < x.max()", [True, True, False]),
        (["Ann", None, "Bob"], "x.max()", "Bob"),
        (["2026-01-05", None, "2026-02-14"], "x == x.max()",
         [False, False, True])])
    def test_a_blank_among_text_is_no_trouble(self, convert, cells, formula,
                                              answer):
        table = pd.DataFrame({"x": pd.Series(cells, dtype=convert)})
        got = evaluate(table, formula)
        if isinstance(answer, list):
            got = got.fillna(False).tolist()
        assert got == answer

    @pytest.mark.parametrize("cells, formula", [
        (["2024", "", "2026"], "x.min()"), (["2024", "n/a", "2026"], "x.max()"),
        (["2024", "n/a", "2026"], "x == x.max()")])
    def test_but_none_is_the_largest(self, cells, formula):
        with pytest.raises(NotNumbers, match="Convert Types"):
            evaluate(pd.DataFrame({"x": cells}), formula)

    @pytest.mark.parametrize("cells, says, fix", [
        (["2026-01-05", "n/a", "2026-02-14"], "leaves 'n/a' blank",
         "set missing"),
        (["05/02/2026", "28/01/2026"], "Convert Types first$", None),
        (["9:30", "10:15"], "Card and Group By find the right one$", ""),
        (["45 min", "2 hours"], "such as 2.5 for 2:30$", "")])
    def test_the_way_on_after_the_largest_date(self, registry, cells, says,
                                               fix):
        table = pd.DataFrame({"x": cells})
        with pytest.raises(dates.NotDates, match=says) as stopped:
            evaluate(table, "x.max()")
        assert bool(stopped.value.fix) == (fix != "")
        if stopped.value.fix:
            params = stopped.value.fix["params"]
            assert params.get("on_error") == fix
            table = run_node(registry, "flograph.transform.convert_types",
                             params, table=table)
            assert evaluate(table, "x.max()") == pd.Timestamp(
                "2026-02-14" if "n/a" in cells else "2026-02-05")

    @pytest.mark.parametrize("one, two, answer, amounts", [
        (["01", "02"], ["1234", "0077"], "011234", False),
        (["2025", "2026"], ["01", "12"], "202501", False),
        (["10", "9"], ["5", "12"], "105", True),
        (["1.5", "2.5"], ["1.0", "2.0"], "1.51.0", True)])
    def test_codes_are_joined_and_amounts_are_not(self, one, two, answer,
                                                  amounts):
        ctx = FakeContext()
        table = pd.DataFrame({"a": one, "b": two})
        assert evaluate(table, "a + b", ctx).iloc[0] == answer
        assert (len(ctx.losses), len(ctx.logs)) == (amounts, not amounts)
        assert ("Convert Types" in "".join(ctx.logs + ctx.losses)) == amounts

    def test_a_heading_on_two_columns_stops(self, registry):
        table = pd.DataFrame([[1, 5, 6]], columns=["n", "amount", "amount"])
        assert self.expression(registry, table, "w = n * 2").tolist() == [2]
        with pytest.raises(ValueError, match="2 columns are called 'amount'"):
            self.expression(registry, table, "w = amount * 2")
        with pytest.raises(ValueError, match="2 columns are called 'amount'"):
            kept(registry, table, query="amount > 1")
