"""core/compare.py: how two results of one step differ, for the next step and
for a reader (flograph issue #156)."""
from __future__ import annotations

import datetime as dt
import io
import pickle
import random
import re
import threading
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from flograph.core import compare as module
from flograph.core.compare import compare, compare_outputs
from flograph.core.managed_folder import ManagedFolder
from flograph.engine.cache_persistence import _dump
from flograph.engine.frames import normalize_strings


def saved(value):
    """What is read back from a project file."""
    held = io.BytesIO()
    _dump(value, held)
    return normalize_strings(pickle.loads(held.getvalue()))


def table(**columns):
    return pd.DataFrame(columns)


def cells(*values):
    return table(a=pd.Series(list(values), dtype=object))


def as_text(values, storage="python", blank=np.nan):
    return pd.array(values, dtype=pd.StringDtype(storage, na_value=blank))


SALES = table(region=["North", "South", "East", None],
              amount=[100.0, 250.5, 30.25, 70.0], qty=[1, 2, 2, 4],
              day=pd.to_datetime(["2024-01-02", "2024-02-01", None, "2024-03-05"]),
              ok=[True, False, True, True])
MANY = table(number=range(500), group=[*"abcde"] * 100,
             amount=np.random.default_rng(1).normal(100, 30, 500))
SHUFFLED = MANY.sample(frac=1, random_state=2, ignore_index=True)
IDS = "a1" * 16, "b2" * 16

SAME = {
    "a table": (SALES, SALES.copy()),
    "text kept two ways in memory": (table(a=as_text(["a", None])), table(a=["a", None])),
    "infinity": (table(a=[np.inf, 1.5]), table(a=[np.inf, 1.5])),
    "no rows": (SALES.head(0), SALES.head(0)),
    "two columns of one name": (pd.DataFrame([[1, 2]], columns=["a", "a"]),) * 2,
    "headings on two rows": (pd.DataFrame([[1, 2]], columns=pd.MultiIndex.from_tuples(
        [("x", "a"), ("x", "b")])),) * 2,
    "cells with lists": (cells([1, 2], ["a"]), cells([1, 2], ["a"])),
    "cells with arrays": (cells(np.array([1, 2]), None), cells(np.array([1, 2]), None)),
    "cells of all sorts": (cells(1, "x", None, dt.date(2024, 1, 1)),
                           cells(1, "x", None, dt.date(2024, 1, 1))),
    "groups cut from figures": (table(a=pd.cut([1, 5, 9], 3)), table(a=pd.cut([1, 5, 9], 3))),
    "categories of whole numbers with a blank": (table(a=pd.Categorical([1, 2, None])),) * 2,
    "categories true and false with a blank": (table(a=pd.Categorical([True, None])),) * 2,
    "a column": (pd.Series([1.5, 2.0], name="p"), pd.Series([1.5, 2.0], name="p")),
    "a blank": (float("nan"), float("nan")),
    "text": ("Sales are up", "Sales are up"),
    "a list": (["a", 1, None], ["a", 1, None]),
    "a record": ({"a": [{"b": 1}], "t": SALES}, {"a": [{"b": 1}], "t": SALES.copy()}),
    "a file": (b"abc", b"abc"),
    "an array": (np.arange(6.0).reshape(2, 3), np.arange(6.0).reshape(2, 3)),
    "a folder of files": (ManagedFolder((("a.csv", b"1"),)), ManagedFolder((("a.csv", b"1"),))),
}

HELD = {
    # the last digits a computer makes up
    "rounding in a total": (table(a=[sum([0.1] * 10), 0.3]), table(a=[1.0, 0.1 + 0.2])),
    "rounding where a sum comes to nought": (table(a=[1000.25, 0.0]), table(a=[1000.25, 2.8e-14])),
    "rounding in a value": (0.1 + 0.2, 0.3),
    "a note kept with a table": (SALES, SALES.copy()),
    "figures kept in half the space": (table(a=np.array([0.1, 2.35], "f4")), table(a=[0.1, 2.35])),
    # the order of rows, columns, items and entries, and row numbers
    "rows in another order": (MANY, SHUFFLED),
    "rows in another order, with rounding": (
        MANY, SHUFFLED.assign(amount=SHUFFLED["amount"] * (1 + 1e-15))),
    "row labels in another order": (table(v=[1, 2]).set_axis(["N", "S"]),
                                    table(v=[2, 1]).set_axis(["S", "N"])),
    "columns in another order": (SALES, SALES[["qty", "region", "amount", "day", "ok"]]),
    "row numbers": (SALES, SALES.set_axis([4, 5, 6, 7])),
    "items in another order": (["a", "b", "c"], ["c", "a", "b"]),
    "entries in another order": ({"a": 1, "b": 2}, {"b": 2, "a": 1}),
    # the same thing to read, but another to the next step
    "text that became a number": (table(a=["100", "250.5", None]), table(a=[100, 250.5, np.nan])),
    "a number that became text": (table(a=[100, 250]), table(a=["100", "250"])),
    "a value of text that became a number": ("100", 100),
    "text that became a date": (table(a=["2024-01-02", None]),
                                table(a=pd.to_datetime(["2024-01-02", None]))),
    "true that became text": (table(a=[True, False]), table(a=["True", "FALSE"])),
    "whole numbers now with decimals": (table(a=[1, 2]), table(a=[1.0, 2.0])),
    "whole numbers that can be blank": (table(a=[1, 2]), table(a=pd.array([1, 2], "Int64"))),
    "text that can be blank": (table(a=["a", None]), table(a=as_text(["a", None], blank=pd.NA))),
    "text now in categories": (table(a=["a", "b"]), table(a=pd.Categorical(["a", "b"]))),
    "whole numbers now in categories": (table(a=pd.array([1, 2, None], "Int64")),
                                        table(a=pd.Categorical([1, 2, None]))),
    "categories in another order": (table(a=pd.Categorical(["a", "b"], ["a", "b"])),
                                    table(a=pd.Categorical(["a", "b"], ["b", "a"]))),
    "dates kept as single values": (cells(dt.date(2024, 1, 1), None),
                                    table(a=pd.to_datetime(["2024-01-01", None]))),
    "a time zone on the same clock time": (
        table(a=pd.to_datetime(["2024-01-02 09:00"])),
        table(a=pd.to_datetime(["2024-01-02 09:00"]).tz_localize("UTC"))),
    "a long code, text to a whole number": (table(a=["90071992547409931", None]),
                                            table(a=pd.array([90071992547409931, None], "Int64"))),
    "a heading that became text": (table(**{"2024": [1]}), pd.DataFrame({2024: [1]})),
    "one blank for another": (None, float("nan")),
    "exact decimals": (Decimal("1.5"), 1.5),
    "line ends": ("a\r\nb", "a\nb"),
    "made-up names in a page": tuple(f'<div id="map_{i}">x</div>' for i in IDS),
}

HELD["a note kept with a table"][1].attrs["unit"] = "GBP"

MOVED = {
    "one penny in a million": (table(a=[1234567.89, 10.0]), table(a=[1234567.90, 10.0])),
    "one penny in a hundred billion": (table(a=[98765432100.12]), table(a=[98765432100.13])),
    "less than a penny": (table(a=[1234567.891]), table(a=[1234567.892])),
    "less than a penny at half the space": (table(a=np.array([100.25], "f4")),
                                            table(a=np.array([100.2502], "f4"))),
    "a long code with a blank below it": (table(a=[5012345678900.0, np.nan]),
                                          table(a=[5012345678901.0, np.nan])),
    "a longer one": (table(a=[90071992547409931]), table(a=[90071992547409932])),
    "a long code that lost its last digits": (table(a=[90071992547409931, 1]),
                                              table(a=[90071992547409931.0, 1.0])),
    "a number too long for a computer": (cells(2 ** 70, 1), cells(2 ** 70 + 1, 1)),
    "007 to 7": (table(a=["007", "12"]), table(a=[7, 12])),
    "a value of 007 to 7": ("007", 7),
    "1E3 to 1,000": (table(a=["1E3"]), table(a=[1000])),
    "very small figures": (table(a=[2.1e-13, 3e-13]), table(a=[2.2e-13, 3e-13])),
    "a small figure beside a large one": (table(a=[1e12, 0.004]), table(a=[1e12, 0.005])),
    "blank to nought": (table(a=[1.0, np.nan]), table(a=[1.0, 0.0])),
    "empty text to blank": (table(a=["x", ""]), table(a=["x", None])),
    "a space at the end": (table(a=["North "]), table(a=["North"])),
    "a capital letter": (table(a=["north"]), table(a=["North"])),
    "a date, month first": (table(a=pd.to_datetime(["2024-01-02"])),
                            table(a=pd.to_datetime(["2024-02-01"]))),
    "a date a long way off": (cells(dt.datetime(3000, 1, 1)), cells(dt.datetime(3000, 1, 2))),
    "a length of time": (table(a=pd.to_timedelta(["1h"])), table(a=pd.to_timedelta(["2h"]))),
    "true to false": (table(a=[True, True]), table(a=[True, False])),
    "true that became 1": (table(a=[True, False, None]), table(a=[1, 0, None])),
    "a value of true that became 1": (True, 1),
    "true that became 1 in a list": ([True, "a"], [1, "a"]),
    "a blank among categories": (table(a=pd.Categorical([True, None])),
                                 table(a=pd.Categorical([True, False]))),
    "two cells swapped": (table(k=["a", "b", "c"], v=[1.0, 2.0, 3.0]),
                          table(k=["a", "b", "c"], v=[2.0, 1.0, 3.0])),
    "labels against other rows": (table(v=[1, 2]).set_axis(["N", "S"]),
                                  table(v=[2, 1]).set_axis(["N", "S"])),
    "one row twice for another": (table(k=["a", "a", "b"]), table(k=["a", "b", "b"])),
    "one of two columns of one name": (pd.DataFrame([[1, 2]], columns=["a", "a"]),
                                       pd.DataFrame([[3, 2]], columns=["a", "a"])),
    "a list in a cell": (cells([1, 2]), cells([1, 3])),
    "one of the things in a mixed column": (cells(1, "n/a", 3), cells(1, "n/a", 4)),
    "a column renamed": (SALES, SALES.rename(columns={"qty": "quantity"})),
    "no rows left": (SALES, SALES.head(0)),
    "no table left": (SALES, None),
    "a column": (pd.Series([1.0, 2.0]), pd.Series([1.0, 3.0])),
    "a figure": (10250.0, 9870.0),
    "a figure to blank": (5, None),
    "text": ("Sales are up 4%", "Sales are up 5%"),
    "a line of a report": ("# T\n\nTotal 5\n", "# T\n\nTotal 6\n"),
    "a list": (["North"], ["North", "South"]),
    "figures of a list in another order": ([1, 2], [2, 1]),
    "an entry gone": ({"a": 1, "b": 2}, {"a": 1}),
    "a record of tables": ({"a": SALES, "b": MANY}, {"a": SALES, "b": MANY.head(10)}),
    "a record inside a list": ([{"b": 1, "c": [1, None]}], [{"b": 1, "c": [1, 2]}]),
    "a figure in a page": ("<div><b>1,000</b></div>", "<div><b>1,200</b></div>"),
    "a code in a page": tuple(f"<table><td>{i}</td></table>" for i in IDS),
    "a file": (b"abc", b"abd"),
    "an array": (np.arange(6.0), np.arange(6.0) * 2),
    "a folder of files": (ManagedFolder((("a.csv", b"1"),)), ManagedFolder((("a.csv", b"2"),))),
}


@pytest.mark.parametrize("kind, name", [
    (kind, name) for kind, pairs in (("same", SAME), ("held", HELD), ("moved", MOVED))
    for name in pairs])
def test_a_saved_result_against_a_new_one(kind, name):
    old, new = {"same": SAME, "held": HELD, "moved": MOVED}[kind][name]
    for a, b in ((saved(old), new), (saved(new), old)):
        found = compare(a, b)
        assert found.kind == kind, found.words
        # only then is there nothing to do for the step below
        assert found.strict is (kind == "same")
        assert bool(found.words) is (kind != "same")


class TestWhatIsSaid:

    def said(self, old, new):
        found = compare(old, new)
        assert found.kind == "moved"
        return found.what, found.old, found.new, found.change, found.words

    def test_the_total_that_moved(self):
        assert self.said(table(amount=[1_000_000.0, 288_000.5], note=["a", "b"]),
                         table(amount=[535_056.02, 0.0], note=["a", "b"])) == (
            "amount, added up", "1,288,000.50", "535,056.02", "-752,944.48",
            "amount adds up to 535,056.02, was 1,288,000.50.")

    def test_rows_then_columns_then_totals(self):
        what, old, new, change, words = self.said(
            SALES, SALES.head(3).drop(columns="day").assign(tax=1.5))
        assert (what, old, new, change) == ("qty, added up", "9", "5", "-4")
        assert words == ("3 rows, was 4. Columns gone: day; new: tax. "
                         "qty adds up to 5, was 9, and 1 more column changed.")

    def test_rows_and_a_column_that_is_a_number_now(self):
        """What a Group By gives once text amounts are read as numbers."""
        old = table(name=["a", "b"], vat=["12", "3"], gone=[np.nan, np.nan])
        new = table(name=["a", "b", None], vat=[3, 3, 5], gone=["x", "y", "z"])
        assert self.said(old, new)[::4] == (
            "rows", "3 rows, was 2. vat is now a number, was text.")

    def test_the_column_that_moved_most_is_the_one_that_counts(self):
        what, *_, words = self.said(table(a=[100.0, 1.5], b=[1.0, 1.5], c=["x", "y"]),
                                    table(a=[101.0, 1.5], b=[2.0, 1.5], c=["x", "z"]))
        assert what == "b, added up"
        assert words == ("b adds up to 3.50, was 2.50. a adds up to 102.50, was 101.50. "
                         'c: 1 of 2 values differ, such as "z", was "y" (row 2).')

    def test_rows_where_no_total_says_more(self):
        assert self.said(table(name=["a", "b"]), table(name=["a", "b", "b"])) == (
            "rows", "2", "3", "+1", "3 rows, was 2.")

    @pytest.mark.parametrize("name, old, new, one, other", [
        # no two alike, so each stands for something
        ("ticket", [1, 2, 3], [1, 2, 4], "3", "4"),
        ("Order ID", [7, 7, 8], [7, 7, 9], "8", "9"),
        ("orderId", [70000, 70000], [70000, 70001], "70000", "70001"),
        ("Year", [2023, 2023], [2023, 2024], "2023", "2024"),
        ("when", [2023, 2023], [2023, 2024], "2023", "2024"),
        # a blank among them has turned them into decimals
        ("item", [5012345678900.0, np.nan, 5012345678900.0],
         [5012345678900.0, np.nan, 5012345678917.0], "5012345678900", "5012345678917"),
        ("tax rate", [0.2, 0.2], [0.2, 0.25], "0.20", "0.25"),
        # joined end to end these would "add up" to 1020
        ("amount", ["10", "20"], ["10", "30"], '"20"', '"30"'),
    ])
    def test_what_is_no_sum_is_not_added_up(self, name, old, new, one, other):
        what, was, now, _, words = self.said(pd.DataFrame({name: old}), pd.DataFrame({name: new}))
        assert (what, was, now) == (f"{name}, row {len(old)}", one, other)
        assert words == (f"{name}: 1 of {len(old)} values differ, "
                         f"such as {other}, was {one} (row {len(old)}).")

    @pytest.mark.parametrize("old, new, words", [
        (table(paid=[True, False]), table(paid=[1, 0]),
         "paid is now a number, was true or false: 2 of 2 values differ, "
         "such as 1, was True (row 1)."),
        (table(paid=[True]), table(paid=[1]),
         "paid is now a number, was true or false: 1, was True."),
        (True, 1.0, "Now a number, was true or false: 1, was True."),
        (np.True_, 2, "Now a number, was true or false: 2, was True."),
    ])
    def test_true_that_became_a_number(self, old, new, words):
        assert self.said(old, new)[4] == words

    def test_beside_a_category_with_a_blank(self):
        grade = pd.Categorical([1, 2, None])
        assert self.said(table(grade=grade, sales=[1.5, 2.0, 3.0]),
                         table(grade=grade, sales=[3.0, 4.0, 6.0]))[4] == (
            "sales adds up to 13.00, was 6.50.")

    @pytest.mark.parametrize("heading, name", [
        (1, "column 1"), ("2024", "column 2024"), ("0-30", "column 0-30"), ("Q1", "Q1")])
    def test_a_heading_that_is_a_number(self, heading, name):
        old, new = (pd.DataFrame({heading: [1.5, last]}) for last in (2.0, 3.0))
        assert self.said(old, new) == (
            f"{name}, added up", "3.50", "4.50", "+1.00", f"{name} adds up to 4.50, was 3.50.")
        assert self.said(old.head(1) + 1, old.head(1))[4] == f"{name} is 1.50, was 2.50."
        assert compare(old, old.astype(str)).words == (
            f"{name} is now text, was a number. It reads the same.")
        assert self.said(old, old.set_axis(["x"], axis=1))[4] == f"Columns gone: {heading}; new: x."

    @pytest.mark.parametrize("old, new, words", [
        (table(**{"amount ": [1], "b": [2]}), table(amount=[1], c=[2]),
         'Columns gone: "amount ", b; new: "amount", c.'),
        ({1: "a"}, {"1": "a"}, 'Entries gone: 1; new: "1".'),
        ({None: "a"}, {"b": "a"}, "Entries gone: None; new: b."),
        (["North ", "East"], ["North"], '1 item, was 2. Items gone: "North ", East; new: "North".'),
    ])
    def test_names_that_look_the_same(self, old, new, words):
        assert self.said(old, new)[4] == words

    def test_a_code_has_no_step(self):
        assert self.said(table(year=[2023]), table(year=[2024]))[1:4] == ("2023", "2024", "")

    def test_a_total_that_stays_put(self):
        # but for rounding: 0.1 + 0.2 + 0.3 is not 0.3 + 0.2 + 0.1
        assert self.said(table(k=[*"abc"], v=[0.1, 0.2, 0.3]),
                         table(k=[*"abc"], v=[0.3, 0.2, 0.1]))[4] == (
            "v: 2 of 3 values differ, such as 0.30, was 0.10 (row 1), but it adds up to the same.")

    def test_text_to_a_number_and_not_all_of_it(self):
        assert self.said(table(a=["100", "n/a"]), table(a=[100, np.nan]))[4] == (
            'a is now a number, was text: 1 of 2 values differ, such as blank, was "n/a" (row 2).')

    @pytest.mark.parametrize("old, new, said", [
        (10250, 9870, ("10,250", "9,870", "-380")),
        (1000, 1000.5, ("1,000.00", "1,000.50", "+0.50")),
        (10.001, 10.0024, ("10.0010", "10.0024", "+0.0014")),
        (0.2, 0.0004, ("0.2000", "0.0004", "-0.1996")),
        (0.004, 0.4, ("0.004", "0.400", "+0.396")),
        (0.0425, 0.0465, ("0.0425", "0.0465", "+0.0040")),
        # the step is the one between the two figures that are shown
        (1 / 3, 2 / 3, ("0.333", "0.667", "+0.334")),
        # what is left of a sum that comes to nought
        (4250000.1, 2.8e-10, ("4,250,000.10", "0.00", "-4,250,000.10")),
        (np.float32(0.1), np.float32(0.3), ("0.10", "0.30", "+0.20")),
        (2 ** 70, 2 ** 70 + 1, ("1,180,591,620,717,411,303,424",
                                "1,180,591,620,717,411,303,425", "+1")),
        (1e300, 2.5e300, ("1.00E+300", "2.50E+300", "+1.50E+300")),
        (10 ** 400, 0, ("1.00E+400", "0.00", "-1.00E+400")),
        (2.1e-13, 3.2e-13, ("2.10E-13", "3.20E-13", "+1.10E-13")),
        (2.1e-7, 2.2e-7, ("0.00000021", "0.00000022", "+0.00000001")),
        (2.1e-7, None, ("0.00000021", "blank", "")),
        (-0.001, 5.0, ("-0.001", "5.000", "+5.001")),
        (float("inf"), 2, ("inf", "2", "")),
        ("up 4%", "up 5%", ('"up 4%"', '"up 5%"', "")),
        (True, False, ("True", "False", "")),
        (dt.date(2024, 1, 2), dt.date(2024, 2, 1), ("2024-01-02", "2024-02-01", "")),
    ])
    def test_as_many_decimals_as_it_takes(self, old, new, said):
        assert self.said(old, new) == ("", *said, f"{said[1]}, was {said[0]}.")

    def test_a_long_text_from_where_it_differs(self):
        _, old, new, _, _ = self.said("word " * 200 + "one", "word " * 200 + "two")
        assert "one" in old and "two" in new and len(old) < 60

    def test_figures_that_are_too_long_in_a_column(self):
        assert self.said(table(a=[1e300, 1e300]), table(a=[1e300, 2e300]))[1:4] == (
            "1.00E+300", "2.00E+300", "")

    def test_the_line_of_a_text(self):
        assert self.said("# T\nTotal 5", "# T\nTotal 6")[::4] == (
            "Line 2", 'Line 2 is "Total 6", was "Total 5".')

    def test_a_part_of_a_record(self):
        assert self.said({"n": 1, "sales": SALES}, {"n": 1, "sales": SALES.assign(qty=1)})[::4] == (
            "sales: qty, added up", "sales: qty adds up to 4, was 9.")


def test_by_output_that_both_have():
    found = compare_outputs({"table": SALES, "rows": 4, "gone": 1},
                            {"table": SALES, "rows": 3, "new": 1})
    assert {port: d.kind for port, d in found.items()} == {"table": "same", "rows": "moved"}


KEY = "sk-live-9Fq2LmZ7xWv4Rt8"
LONG = f"A report made for the sales team {KEY} on "
BLOCK = "First\n-- BEGIN --\nMIIEvQIBADANBg\nkqhkiG9w0BA%s\n-- END --\nTotal %d"
SECRETS = {
    "a text": (LONG + "Monday", LONG + "Tuesday"),
    "a text that goes on": (LONG + "Monday", None),
    "a cell": (table(a=[LONG + "Monday"] * 2), table(a=[LONG + "Tuesday"] * 2)),
    "a cell on its own": (cells([LONG]), cells(LONG)),
    "a line": ("a\n" + LONG + "Monday", "a\n" + LONG + "Tuesday"),
    "a heading": (table(**{"x" * 40 + LONG + "Monday": [1]}), table(a=[1])),
    "a heading with a space": tuple(
        table(**{"x" * 40 + heading: [1]}) for heading in (LONG, LONG[:-1])),
    "a key of a record": ({"x" * 40 + LONG: 1}, {"b": 1}),
    "an item": (["x" * 40 + LONG], ["a", "b"]),
    "inside a record": ([{"a": LONG + "Monday"}], [{"a": LONG + "Tuesday"}]),
    "over two lines": (BLOCK % ("A", 5), BLOCK % ("B", 5)),
    "above the line that differs": (BLOCK % ("A", 5), BLOCK % ("A", 6)),
}


class TestSecrets:
    """They are known by the whole of a text, and not by the end of it."""

    def hide(self, text):
        return re.sub(r"(?s)-- BEGIN.*END --", "<hidden 2>", text).replace(KEY, "<hidden 1>")

    @pytest.mark.parametrize("name", SECRETS)
    def test_are_taken_out_before_a_text_is_cut(self, name):
        old, new = SECRETS[name]
        for found in (compare(old, new, self.hide),
                      compare_outputs({"out": new}, {"out": old}, self.hide)["out"]):
            assert found.kind == "moved"
            shown = " ".join((found.what, found.old, found.new, found.words))
            assert not any(KEY[i:i + 5] in shown for i in range(len(KEY) - 4)), shown
            assert "MIIE" not in shown and "kqhk" not in shown
        # nothing is held on to: behind `hide` there may be a whole flow
        assert module._hide.get() is str

    def test_the_line_is_that_of_the_text(self):
        found = compare(*SECRETS["above the line that differs"], self.hide)
        assert found.words == 'Line 6 is "Total 6", was "Total 5".'

    def test_two_that_look_the_same_once_hidden(self):
        found = compare(*SECRETS["over two lines"], self.hide)
        assert (found.old, found.new, found.words) == ("", "", "Line 4 differs.")
        found = compare(LONG + "Monday", LONG + "Tuesday", lambda text: "x" * 50)
        assert (found.old, found.new, found.words) == ("", "", "Text differs.")

    def test_one_that_can_not_be_hidden_is_not_shown(self):
        found = compare(LONG, LONG + "x", lambda text: 1 / 0)
        assert (found.kind, found.words) == (
            "unsure", "These two results can't be compared, so there may be a change.")


class TestWhatCannotBeCompared:

    def test_is_never_called_the_same(self, monkeypatch):
        def fail(*_):
            raise MemoryError
        monkeypatch.setattr(module, "_line_up", fail)
        found = compare(SALES, SALES.copy())
        assert (found.kind, found.strict) == ("unsure", False)
        assert "can't be compared" in found.words

    def test_things_that_will_not_be_read(self):
        class Awkward:
            def __eq__(self, other):
                raise RuntimeError
        endless = [1]
        endless.append(endless)
        again = [1]
        again.append(again)
        for old, new in ((Awkward(), Awkward()), (threading.Lock(), threading.Lock()),
                         (endless, again), (cells(Awkward()), cells(Awkward()))):
            assert compare(old, new).kind == "unsure"

    def test_a_column_that_would_take_too_long(self, monkeypatch):
        monkeypatch.setattr(module, "MOST_CELLS", 3)
        old, new = (cells(*([n] for n in range(5))) for _ in range(2))
        assert compare(old, new).words == "a can't be compared, so there may be a change."

    def test_only_one_of_many_cells_is_written_out(self, monkeypatch):
        written = []
        monkeypatch.setattr(module, "_figures", lambda *_: written.append(1) or ("1", "2", "+1"))
        assert compare(cells("a", *range(500)), cells("a", *range(1, 501))).kind == "moved"
        assert len(written) == 1


class TestPlotly:

    @pytest.fixture
    def bar(self):
        px = pytest.importorskip("plotly.express")
        return lambda v=(1.5, 2.0, 3.0), **k: px.bar(
            pd.DataFrame({"m": ["Jan", "Feb", "Mar"][:len(v)], "v": v}), x="m", y="v", **k)

    def test_what_is_in_it(self, bar):
        assert compare(saved(bar()), bar()).strict
        found = compare(saved(bar()), bar((1.5, 2.0, 4.0)))
        assert (found.kind, found.what) == ("moved", "v, added up")
        assert found.words == "v adds up to 7.50, was 6.50."
        assert compare(bar(), bar((1.5, 2.0))).words.startswith("2 points, was 3.")
        assert compare(bar(title="A"), bar(title="B")).words == 'Title: "B", was "A".'

    def test_how_it_is_drawn(self, bar):
        for new in (bar(color_discrete_sequence=["red"]), bar(height=300), bar(template="none")):
            found = compare(bar(), new)
            assert (found.kind, found.strict) == ("held", False)
            assert found.words == "The same figures, drawn another way."
        new = bar()
        new._flograph_post_script = "flograph.select([])"
        assert compare(bar(), new).words == "The same figures, drawn another way."

    def test_what_a_file_drops_is_no_difference(self, bar):
        """Its settings for the toolbar, empty ones, and a made-up name."""
        old, new = bar(), bar()
        new._flograph_config = {"scrollZoom": True}
        new.data[0].uid = "a1b2"
        new.data[0].customdata = []
        assert compare(old, new).strict

    def test_a_place_in_a_grid_says_something(self):
        go = pytest.importorskip("plotly.graph_objects")
        for one, other in ((go.Heatmap(z=[[1, 2], [3, 4]]), go.Heatmap(z=[[3, 4], [1, 2]])),
                           (go.Scatter(y=[1, 2]), go.Scatter(y=[2, 1]))):
            assert compare(go.Figure(one), go.Figure(other)).kind == "moved"
        one, other = (go.Bar(x=x, y=y) for x, y in ((["a", "b"], [1, 2]), (["b", "a"], [2, 1])))
        assert compare(go.Figure(one), go.Figure(other)).words == (
            "The same points, in a different order.")

    def test_the_points_go_by_the_title_of_their_axis(self):
        go = pytest.importorskip("plotly.graph_objects")

        def said(*trace, **layout):
            return compare(*(go.Figure(one).update_layout(layout) for one in trace)).what
        bars = go.Bar(x=[1, 2], y=[1.5, 2]), go.Bar(x=[1, 2], y=[1.5, 3])
        assert said(*bars) == "y values, added up"
        assert compare(*map(go.Figure, bars)).words == "y values add up to 4.50, was 3.50."
        assert said(*bars, yaxis_title="<b>Sales</b><br>in GBP") == "Sales in GBP, added up"
        # the title is about something that is not added up
        assert said(*bars, yaxis_title="Average") == "Average, point 2"
        second = [go.Bar(bar, yaxis="y2") for bar in bars]
        assert said(*second, yaxis_title="Sales", yaxis2={"title": {"text": "Costs"}}) == (
            "Costs, added up")
        # the second of two small charts side by side
        assert said(*second, yaxis_title="Sales", yaxis2={"matches": "y"}) == "Sales, added up"
        # two axes of one name are two columns
        assert said(*bars, xaxis_title="Sales", yaxis_title="Sales") == "Sales (2), added up"
        space = [go.Scatter3d(x=[1, 2], y=[1, 2], z=[1.5, last], scene="scene") for last in (2, 3)]
        assert said(*space, scene_zaxis_title="Height") == "Height, added up"
        grid = [go.Heatmap(z=[[1, 2], [3, last]], coloraxis="coloraxis") for last in (4, 5)]
        assert said(*grid, coloraxis_colorbar_title="Rain") == "Rain, point 2"
        assert said(*grid, xaxis_title="Rain") == "z values, point 2"
        # another title by itself is one change, and not two columns
        found = compare(go.Figure(bars[0], {"yaxis_title": "A"}),
                        go.Figure(bars[0], {"yaxis_title": "B"}))
        assert found.words == 'Title: "B", was "A".'

    @pytest.fixture
    def regions(self):
        px = pytest.importorskip("plotly.express")
        old = pd.DataFrame({"month": ["Jan", "Jan", "Feb", "Feb"] * 2, "year": [1] * 4 + [2] * 4,
                            "region": ["North", "South"] * 4,
                            "sales": [100.5, 900.0, 110.0, 950.0, 1.0, 2.0, 3.0, 4.5]})

        def make(table=old, how="bar", **k):
            return getattr(px, how)(table, x="month", y="sales", color="region", **k)
        return old, make

    @pytest.mark.parametrize("how", ["bar", "line", "scatter"])
    @pytest.mark.parametrize("split", [{}, {"facet_col": "year"}, {"animation_frame": "year"}])
    def test_series_that_change_places(self, regions, how, split):
        old, make = regions
        rows = old if split else old.head(4)
        turned = rows.iloc[[i ^ 1 for i in range(len(rows))]]
        first = saved(make(rows, how, **split))
        found = compare(first, make(turned, how, **split))
        assert (found.kind, found.strict, found.words) == (
            "held", False, "The same series, in a different order.")
        # and a figure that did change is held against its own
        turned = turned.assign(sales=turned["sales"].where(turned["sales"] != 900, 901))
        found = compare(first, make(turned, how, **split))
        assert (found.what, found.old, found.new, found.change) == (
            "South: sales, added up", "1,850", "1,851", "+1")

    def test_series_that_come_and_go(self, regions):
        old, make = regions
        old = old.head(4)
        found = compare(make(old), make(old[old["region"] == "South"]))
        assert (found.what, found.old, found.new) == ("Number of series", "2", "1")
        assert found.words == "Number of series is 1, was 2. Series gone: North."
        found = compare(make(old), make(old.replace("North", "East")))
        assert (found.kind, found.words) == ("moved", "Series gone: North; new: East.")
        # figures that changed places with the names staying put
        turned = old.assign(sales=[900.0, 100.5, 950.0, 110.0])
        assert compare(make(old), make(turned)).what == "North: sales, added up"

    def test_figures_that_change_places_between_small_charts(self, regions):
        old, make = regions
        old, new = (make(old.assign(sales=old["sales"].tolist()[at:] + old["sales"].tolist()[:at]),
                         facet_col="year") for at in (0, 4))
        assert compare(old, new).what == "North: sales, added up"
        # it is the chart that counts, and not which of them is listed first
        go = pytest.importorskip("plotly.graph_objects")
        old, new = (go.Figure([go.Bar(name="North", y=y, xaxis=axis)
                               for y, axis in (([1, 2], one), ([3, 5], other))])
                    for one, other in (("x", "x2"), ("x2", "x")))
        assert compare(old, new).kind == "moved"

    def test_the_only_series_under_another_name(self):
        go = pytest.importorskip("plotly.graph_objects")
        old, new = (go.Figure(go.Bar(name=name, y=[1.5, last]))
                    for name, last in (("a", 2), ("b", 3)))
        assert compare(old, new).words == "y values add up to 4.50, was 3.50."

    def test_series_without_a_name_go_by_their_place(self):
        go = pytest.importorskip("plotly.graph_objects")
        old, new = (go.Figure([go.Bar(y=[1.5, 2]), go.Bar(y=[1, last])]) for last in (2.5, 3.5))
        assert compare(old, new).words == "Series 2: y values add up to 4.50, was 3.50."
        assert compare(old, go.Figure(old.data[:1])).words == "Number of series is 1, was 2."

    def test_a_series_moved_to_the_other_axis(self):
        go = pytest.importorskip("plotly.graph_objects")
        old, new = (go.Figure([go.Bar(name="a", y=[1, 2]), go.Bar(name="b", y=[1, 2], yaxis=axis)])
                    for axis in ("y", "y2"))
        assert compare(old, new).words == "The same figures, drawn another way."

    @pytest.fixture
    def drawn(self):
        go = pytest.importorskip("plotly.graph_objects")

        def make(table, bold=True, **cells):
            return go.Figure(go.Table(
                header={"values": [f"<b>{name}</b>" if bold else name for name in table]},
                cells={"values": [table[name].tolist() for name in table],
                       "fill_color": [["red", "blue"] * (len(table) // 2)] * table.shape[1],
                       **cells}))
        return make

    def test_a_table_is_compared_as_a_table(self, drawn):
        old = table(region=["N", "S", "E", "W"], sales=[110.0, 950.0, 100.5, 900.0])
        first = saved(drawn(old))
        assert compare(first, drawn(old)).strict
        for new in (old.assign(sales=[110.0, 951.0, 100.5, 900.0]), old.head(2),
                    old.rename(columns={"sales": "sales "}), old.assign(region=[*"NSEE"])):
            found = compare(first, drawn(new))
            assert (found.kind, found) == ("moved", compare(old, new))
        for new in (drawn(old.iloc[::-1]), drawn(old[["sales", "region"]])):
            assert compare(first, new).kind == "held"
        assert compare(first, drawn(old.iloc[::-1])).words == "The same rows, in a different order."
        one = old[["sales"]]
        assert compare(drawn(one), drawn(one.iloc[::-1])).kind == "held"
        for new in (drawn(old, bold=False), drawn(old, fill_color="red")):
            assert compare(first, new).words == "The same figures, drawn another way."

    def test_a_table_without_headings_and_with_figures_in_a_block(self):
        go = pytest.importorskip("plotly.graph_objects")
        old, new = (go.Figure(go.Table(cells={"values": np.array([[1, 2], [3, last]])}))
                    for last in (3, 4))
        assert compare(saved(old), new).words == (
            "column 2: 1 of 2 values differ, such as 4, was 3 (row 2).")


class TestDrawingsAndModels:
    """A saved one has been written and read, and memory addresses, made-up
    names and shared parts are not what was drawn or learned."""

    def check(self, make, other, thing):
        assert compare(saved(make()), make()).kind in ("same", "held")
        found = compare(saved(make()), other)
        assert (found.kind, found.strict) == ("unsure", False)
        assert found.words == f"{thing} can't be compared, so there may be a change."

    @pytest.mark.parametrize("how", ["plot", "bar", "scatter"])
    def test_matplotlib(self, how):
        Figure = pytest.importorskip("matplotlib.figure").Figure

        def make(last=3):
            figure = Figure(figsize=(3, 2))
            getattr(figure.subplots(), how)([1, 2, 3], [1, 2, last])
            return figure
        self.check(make, make(4), "A chart")
        # one that is still in memory counts how often it was saved
        kept = make()
        saved(kept)
        assert compare(saved(make()), kept).strict

    def test_folium(self):
        folium = pytest.importorskip("folium")

        def make(lat=54):
            drawn = folium.Map(location=[54, -2], zoom_start=5)
            folium.Marker((lat, -2)).add_to(drawn)
            return drawn
        self.check(make, make(55), "A map")

    def test_a_trained_model(self):
        Ridge = pytest.importorskip("sklearn.linear_model").Ridge
        x = np.arange(12.0).reshape(6, 2)

        def make(alpha=1.0):
            return Ridge(alpha=alpha).fit(x, x[:, 0])
        self.check(make, make(2.0), "A trained model")


#: What another edition of a library or a step does to a column without
#: changing what it says
ANOTHER_WAY = {
    "whole": lambda s: s.astype(random.choice(["float64", "Int64", "str", "category"])),
    "money": lambda s: s * (1 + random.choice([-1, 1]) * 1e-15),
    "word": lambda s: s.astype(random.choice([object, "category", "string"])),
    "day": lambda s: s.astype(random.choice(["datetime64[s]", object, "string"])),
    "yes": lambda s: s.astype(random.choice(["boolean", "category", "str"])),
}
OTHERS = {
    "whole": lambda v: v + random.choice([-1, 1]),
    "money": lambda v: round(v + random.choice([-0.01, 0.01]), 2),
    "word": lambda v: random.choice([v + " ", v.upper(), "", None]),
    "day": lambda v: v + pd.Timedelta(random.choice([-1, 1]), "D"),
    "yes": lambda v: not v,
}


@pytest.mark.parametrize("seed", range(60))
def test_one_cell_is_never_missed_and_nothing_is_made_up(seed):
    random.seed(seed)
    rows = random.choice([1, 2, 30])
    old = table(whole=[random.randrange(10 ** random.choice([1, 5, 13])) for _ in range(rows)],
                money=[round(random.uniform(-1e7, 1e7), 2) for _ in range(rows)],
                word=[random.choice(["ab", "cd", "007", "x y"]) for _ in range(rows)],
                day=pd.to_datetime([f"2024-0{random.randrange(1, 9)}-15" for _ in range(rows)]),
                yes=[random.random() < 0.5 for _ in range(rows)])
    new = old.copy()
    for name in random.sample(sorted(ANOTHER_WAY), 2):
        new[name] = ANOTHER_WAY[name](new[name])
    if seed % 2:
        new = new.sample(frac=1, random_state=seed)
    found = compare(saved(old), new)
    assert found.kind == "held", found.words

    name, row = random.choice(sorted(OTHERS)), random.randrange(rows)
    values = old[name].tolist()
    values[row] = OTHERS[name](values[row])
    changed = compare(saved(old), old.assign(**{name: values}))
    assert changed.kind == "moved" and name in changed.words, changed.words
