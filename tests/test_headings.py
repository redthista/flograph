"""How a setting finds its column (core/headings), and tables put on top of
each other: a heading is what a person reads."""
import datetime as dt
import random

import pandas as pd
import pytest

from flograph.core import compile_run, headings
from flograph.core.column_refs import as_typed
from flograph.core.text_assist import (
    lint_conditional_column, lint_expression, lint_quality_gate, lint_rename)
from tests.conftest import FakeContext

JAN = pd.Timestamp("2026-01-01")


def table(*names):
    return pd.DataFrame([[0] * len(names)], columns=list(names))


# ----------------------------------------------------------- how it reads

@pytest.mark.parametrize("heading, seen", [
    ("region", "region"), (" Amount ", "Amount"), ("Net\nsales", "Net sales"),
    (2025, "2025"), (2025.0, "2025"), ("2025.0", "2025"), (1.5, "1.5"),
    ("v2.0", "v2.0"), (JAN, "2026-01-01"), (dt.date(2026, 1, 1), "2026-01-01"),
    ("2026-01-01 00:00:00", "2026-01-01"),
    (pd.Timestamp("2026-01-01 09:30"), "2026-01-01 09:30"), (True, "True"),
    (dt.time(9, 30), "09:30:00"), (dt.time(0, 0), "00:00:00"),
    (None, "None"),
])
def test_how_a_heading_reads(heading, seen):
    assert headings.reads(heading) == seen


# ------------------------------------------------------------ one column

@pytest.mark.parametrize("names, name, found", [
    (["Region", 2025, 2026], "2025", 2025),
    (["Region", 2025.0], "2025", 2025.0),
    (["Region", JAN], "2026-01-01", JAN),
    (["Region", JAN], "2026-01-01 00:00:00", JAN),    # as the picker wrote it
    ([0, 1, 2], "1", 1),                              # header off
    ([" Lead"], "Lead", " Lead"),
    (["Amount", " Amount"], "Amount", "Amount"),      # the exact one
    (["Amount", " Amount"], " Amount", " Amount"),
    ([2025, "2025.0"], "2025", 2025),
    (["a b"], "`a b`", "a b"),
    (["a b"], '"a b"', "a b"),
])
def test_find(names, name, found):
    got = headings.find(table(*names), name)
    assert got == found and type(got) is type(found)


@pytest.mark.parametrize("names, name, said", [
    (["id", "amount", "name", "amount"], "amount",
     r"2 columns are called 'amount' \(columns 2 and 4\)"),
    ([" Amount", "Amount "], "Amount", "2 columns are called 'Amount'"),
    ([2025, "2025"], "2025", "2 columns are called '2025'"),
    (["Amount"], "amount", "Did you mean 'Amount'"),
    (["Units", "Units.1"], "Units_1", "Did you mean 'Units.1'"),
    (["qty", "Unit Price"], "unitprice", "Did you mean 'Unit Price'"),
    (["qty", "price"], "prcie", "Did you mean 'price'"),
    (["2024", "Q1 sales"], "2025", "called '2025'. The table"),
    (["%", "a"], "", "called ''. The table"),
    (["Region", JAN], "__UNNAMED__1", "has the heading in the file"),
    (["a", "b"], "", "No column called ''.* The table has: a, b"),
    (["a", "b"], None, "No column called ''"),
])
def test_what_cannot_be_told_is_said(names, name, said):
    with pytest.raises(ValueError, match=said):
        headings.find(table(*names), name)


def test_two_columns_do_no_harm_where_each_is_treated_by_itself():
    twice = table("amount", "amount")
    assert headings.find(twice, "amount", each=True) == "amount"
    assert headings.find_all(twice, "amount", each=True) == ["amount"]
    with pytest.raises(ValueError, match="2 columns are called"):
        headings.find_all(twice, "amount")
    with pytest.raises(ValueError, match="2 columns are called"):
        headings.twins(twice, ["qty", "amount"])
    headings.twins(twice, ["qty"])


# --------------------------------------------------------- several columns

@pytest.mark.parametrize("names, setting, found", [
    (["a", "b", "c"], " a ,c,", ["a", "c"]),
    (["a", "b", "c"], "c, a, c", ["c", "a"]),
    (["a"], "", []), (["a"], None, []), (["a"], " , ", []),
    (["region", "net, gbp"], 'region, "net, gbp"', ["region", "net, gbp"]),
    (["region", "net, gbp"], "region, net, gbp", ["region", "net, gbp"]),
    (["Sales", "GBP", "Sales, GBP"], '"Sales, GBP"', ["Sales, GBP"]),
    (['12" pipe', "Men's"], "12\" pipe, Men's", ['12" pipe', "Men's"]),
    (["Region", 2025, JAN], "2025, 2026-01-01", [2025, JAN]),
    (["Amount", " Amount"], '" Amount"', [" Amount"]),
])
def test_find_all(names, setting, found):
    assert headings.find_all(table(*names), setting) == found


def test_an_old_setting_keeps_its_meaning_and_the_other_reading_is_said():
    ctx = FakeContext()
    assert headings.find_all(table("Sales", "GBP", "Sales, GBP"),
                             "Sales, GBP", ctx) == ["Sales", "GBP"]
    assert "put it in quotes" in ctx.logs[0]


def test_every_missing_name_is_said():
    with pytest.raises(ValueError, match="'x'.*'y'.* The table has: a"):
        headings.find_all(table("a"), "a, x, y")


def test_a_list_comes_back_as_it_was_stored():
    odd = ["region", "Net, GBP", " Amount", '12" pipe', 'a "b", c', "`x`",
           "Men's", "# units", "2025"]
    assert headings.split(headings.join(odd)) == odd
    assert headings.join(["region", "Net, GBP"]) == 'region, "Net, GBP"'


def test_no_saved_setting_changes_its_meaning():
    """Any list of columns that was found before is read the same now."""
    draw = random.Random(7)
    pool = ["a", "b", "a, b", "b, c", "c", '"a"', "a b", "2025", "d,e", "d"]
    tried = 0
    for _ in range(6000):
        names = draw.sample(pool, draw.randint(1, 6))
        setting = draw.choice([", ", ","]).join(
            draw.choice(pool) for _ in range(draw.randint(1, 4)))
        before = [part.strip() for part in setting.split(",") if part.strip()]
        if all(name in names for name in before):
            tried += 1
            assert headings.find_all(table(*names), setting) \
                == list(dict.fromkeys(before)), (names, setting)
    assert tried > 500


def test_unique():
    assert headings.unique(["a", "a", "a_1", "a"]) == ["a", "a.1", "a_1", "a.2"]
    assert headings.unique(["a", "a", "a.1", 1]) == ["a", "a.2", "a.1", "1"]


# ------------------------------------------------ on top of each other

def stacked(registry, params=None, **tables):
    spec = registry.get("flograph.transform.concatenate")
    ctx = FakeContext({**spec.default_params(), **(params or {})})
    result = compile_run(spec.source, "concatenate")(ctx, **tables)
    return result, "\n".join(ctx.logs)


@pytest.mark.parametrize("one, other, kept", [
    ("Amount", " Amount", "Amount"), (" Amount", "Amount", "Amount"),
    (2025, "2025", 2025), ("2025.0", 2025, 2025),
    (JAN, "2026-01-01", "2026-01-01"),
])
@pytest.mark.parametrize("columns", ["union", "intersection"])
def test_headings_that_read_the_same_are_one_column(registry, one, other,
                                                    kept, columns):
    result, said = stacked(registry, {"columns": columns},
                           top=pd.DataFrame({one: [10]}),
                           bottom=pd.DataFrame({other: [20]}))
    assert list(result.columns) == [kept]
    assert result[kept].sum() == 30 and result[kept].dtype == "int64"
    assert "was taken as" in said


def test_other_capitals_stay_apart_and_the_log_says_who_lacks_what(registry):
    result, said = stacked(registry, top=table("id", "Amount"),
                           bottom=table("id", "AMOUNT"))
    assert list(result.columns) == ["id", "Amount", "AMOUNT"]
    assert "bottom: no column 'Amount'" in said
    assert "top: no column 'AMOUNT'" in said


def test_a_code_that_is_text_in_one_table_is_one_code(registry):
    top = pd.DataFrame({"acct": [4000.0, None], "amt": [10, 1]})
    result, said = stacked(registry, top=top, bottom=pd.DataFrame(
        {"acct": ["4000", "X150"], "amt": [5, 7]}))
    totals = result.groupby("acct")["amt"].sum()
    assert totals.to_dict() == {"4000": 15, "X150": 7}
    assert result["acct"].isna().sum() == 1
    assert "'acct' is text in bottom and numbers in top" in said
    assert top["acct"].dtype == "float64"       # the table coming in is as it was


def test_what_was_right_stays_as_it_was(registry):
    top = pd.DataFrame({"a": [1, 2], "when": pd.to_datetime(["2026-01-01"] * 2),
                        "c": pd.Categorical(["x", "y"])}, index=[5, 5])
    for how in ({}, {"reset_index": False}):
        result, said = stacked(registry, how, top=top, bottom=top)
        pd.testing.assert_frame_equal(result, pd.concat(
            [top, top], ignore_index=how.get("reset_index", True)))
        alone, _ = stacked(registry, how, top=top)
        pd.testing.assert_frame_equal(
            alone, top.reset_index(drop=True) if not how else top)
    twice = pd.DataFrame([[1, 2]], columns=["v", "v"])
    assert stacked(registry, top=twice, bottom=twice)[0].shape == (2, 2)
    with pytest.raises(ValueError, match="bottom has two columns called 'v'"):
        stacked(registry, top=table("v"), bottom=twice)


def test_a_long_number_survives_a_table_without_the_column(registry):
    long = 9007199254740993
    result, _ = stacked(registry, top=pd.DataFrame({"id": [long]}),
                        bottom=table("other"),
                        in3=pd.DataFrame({"id": [None]}))
    assert result["id"].tolist()[0] == long
    assert result["id"].isna().tolist() == [False, True, True]


def test_an_empty_table_changes_nothing(registry):
    result, _ = stacked(registry, top=pd.DataFrame({"n": [1, 2]}),
                        bottom=pd.DataFrame({"n": pd.Series(dtype="str")}))
    assert result["n"].tolist() == [1, 2] and result["n"].dtype == "int64"


# ---------------------------------------------------- in a box of text

def test_a_heading_with_a_hash_is_typed_so_that_it_is_no_note():
    assert as_typed("# units") == "`# units`"
    assert as_typed("units #") == "units #"


@pytest.mark.parametrize("lint, text", [
    (lint_conditional_column, "# units > 200 => top"),
    (lint_quality_gate, "# units between 0 and 100"),
    (lint_expression, "# units = 5"),
    (lint_rename, "# units = Units"),
])
def test_a_rule_that_is_skipped_as_a_note_is_marked(lint, text):
    sample = pd.DataFrame({"# units": [10, 500]})
    (mark,) = lint(text, sample)
    assert (mark.line, mark.severity) == (1, "warning")
    assert "`# units`" in mark.message
    assert lint("# a note", sample) == lint(text, None) == []


@pytest.mark.parametrize("sample", [
    pd.DataFrame({2025: [10], "2026": [20]}),
    pd.DataFrame({2025: [10], "2026": [20]}).head(0)])
def test_a_bare_year_that_is_also_a_heading_is_marked(sample):
    (mark,) = lint_expression("total = 2025 * 2", sample)
    assert mark.severity == "warning"
    assert mark.message.startswith("2025 is read as the number")
    assert lint_expression("total = `2025` + `2026`\nhalf = total / 7",
                           sample) == []


def test_the_editor_finds_columns_as_the_steps_do():
    sample = pd.DataFrame({2025: [10], " Lead": ["x"]})
    assert lint_conditional_column("2025 > 5 and Lead = x => @2025",
                                   sample) == []
    assert lint_quality_gate("2025 >= 0", sample) == []
    assert lint_rename("2025 = year", sample) == []
    assert lint_expression("Lead = `2025` + 1\nb = Lead", sample) == []
    (mark,) = lint_quality_gate("lead not_null", sample)
    assert "Did you mean 'Lead'" in mark.message
