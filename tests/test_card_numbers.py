"""The cards and controls: a total that would be wrong stays blank and says
why, a card stops on an amount written with marks, and what a step leaves out
it says. The figures are worked out by hand.

North sells 320 and 280, South 190 and 95: 600, 285 and 885 together."""
from decimal import Decimal as D

import pandas as pd
import pytest

from flograph.core import table_bands, table_totals as tt
from flograph.core.amounts import NotNumbers
from flograph.core.dates import using
from flograph.core.script import compile_run
from flograph.core.table_format import parse_rules

from tests.conftest import FakeContext

REVENUE = [320, 280, 190, 95]
DUE = ["25/04/2026", "03/05/2026", "01/06/2026", "10/01/2026"]


def sales(**columns):
    return pd.DataFrame({"region": ["N", "N", "S", "S"], "cost": [1, 2, 3, 4],
                         **columns})


@pytest.fixture
def step(registry):
    """step("viz.card", {settings}, port=...) -> (result, context)"""
    def go(name, settings, **inputs):
        spec = registry.get(f"flograph.{name}")
        ctx = FakeContext({**spec.default_params(), **settings})
        return compile_run(spec.source, f"test-{name}")(ctx, **inputs), ctx
    return go


def layout(rules, table):
    """{(kind of row, its label): its totals}"""
    plan = tt.plan_from_rules(parse_rules(rules), table)
    return {(s.kind, s.label): s.values
            for s in tt.build_layout(table, plan).specials}


# ------------------------------------------------------ Show Table's totals

@pytest.mark.parametrize("cells", [
    ["320", "280", "190", "95"], ["£1,320", "280", "190", "95"],
    ["320", "n/a", "190", "95"]])
@pytest.mark.parametrize("how", ["sum", "average", "median", "range", "std",
                                 "variance"])
def test_amounts_held_as_text_get_no_total(step, cells, how):
    table = sales(revenue=cells)
    out, ctx = step("viz.show_table", {
        "format_rules": f"revenue, cost total {how}", "totals_out": True},
        table=table)
    total = out["table"].iloc[-1]
    assert pd.isna(total["revenue"]) and not pd.isna(total["cost"])
    [line] = ctx.losses
    assert line.startswith("No total for 'revenue'. 'revenue' is text")
    assert "Convert Types" in line
    got = layout(f"group region\nrevenue total {how}", table)
    assert {row.get("revenue") for row in got.values()} == {None}


@pytest.mark.parametrize("cells, how, north, south, total, said", [
    # North, South and all of it. The alphabet puts 95 last and 190 first.
    (["320", "280", "190", "95"], "max", "320", None, None, "Not every"),
    (["320", "280", "190", "95"], "min", "280", None, None, "Not every"),
    (["£1,320", "280", "190", "95"], "min", "280", None, None, "Not every"),
    (["320", "95", "190", "95"], "min", None, None, None, "No"),
    (["95", "320", "1", "10"], "max", None, "10", None, "Not every"),
    (["95", "320", "400", "978"], "max", None, "978", "978", "Not every"),
    # one width, or blank: nothing to say
    (["2025", "2024", "2026", "2023"], "max", "2025", "2026", "2026", ""),
    (["007", "012", None, "003"], "min", "007", "003", "003", ""),
    (["9.50", "8.25", "n/a", None], "max", "9.50", None, "9.50", ""),
    (["1001", "1002A", "1002", "1004"], "max", "1002A", "1004", "1004", ""),
    # words among them
    (["2025", "2024", "TBC", "2023"], "max", "2025", None, None, "Not every"),
    ([5, 6, 7, "n/a"], "max", None, None, None, "No"),
])
def test_the_largest_of_text_shows_where_the_alphabet_has_it_right(
        step, cells, how, north, south, total, said):
    table = sales(fee=pd.Series(cells, dtype=object))
    out, ctx = step("viz.show_table", {
        "format_rules": f"group region\nfee total {how}",
        "totals_out": True}, table=table)
    rows = out["table"][out["table"]["cost"].isna()]["fee"]
    assert [None if pd.isna(v) else v for v in rows] == [north, south, total]
    if not said:
        assert ctx.losses == []
        return
    [line] = ctx.losses
    assert line.startswith(f"{said} total for 'fee'") and "button" not in line
    assert "Convert Types" in line


def test_a_total_nobody_sees_is_not_missed(step):
    table = sales(fee=["95", "320", "400", "978"])
    rules = "group region\nsubtotal none\nfee total max"
    assert step("viz.show_table", {"format_rules": rules},
                table=table)[1].losses == []


def test_true_and_false_are_no_number_to_total(step):
    flags = {"ok": [True, False, True, True],
             "held": pd.Series([True, None, True, True], dtype=object)}
    assert layout("total sum", sales(**flags)) == {
        ("total", "Total"): {"cost": 10}}
    assert layout("ok, held total sum", sales(**flags)) == {
        ("total", "Total"): {"ok": 3, "held": 3}}
    both = sales(**flags)[["cost", "held"]]
    assert table_bands.row_aggregate(both, "sum").tolist() == [1, 2, 3, 4]


def test_counting_still_works_on_text(step):
    table = sales(revenue=["320", None, "190", "190"])
    for how, want in (("count", 3), ("rows", 4), ("distinct", 2),
                      ("first", "320"), ("last", "190"), ("mode", "190")):
        assert layout(f"revenue total {how}", table) == {
            ("total", "Total"): {"revenue": want}}


def test_every_number_column_says_which_ones_it_passed_over(step):
    table = sales(revenue=["320", "280", "190", "95"], name=list("ABCD"),
                  year=["2025"] * 4)
    out, ctx = step("viz.show_table", {
        "totals": "sum", "format_rules": "group year"}, table=table)
    assert ctx.losses == []
    assert [line for line in ctx.logs if line.startswith("totals")] == [
        "totals — Left out, as text and not numbers: 'revenue' (such as "
        "'320'). Convert Types turns them into numbers."]


@pytest.mark.parametrize("column", [
    REVENUE, [float(n) for n in REVENUE], [D(n) for n in REVENUE],
    pd.array(REVENUE, dtype="Int64"), pd.Series(REVENUE, dtype=object)])
def test_every_kind_of_number_gets_its_total(step, column):
    got = layout("group region\ntotal sum", sales(revenue=column))
    assert {key: row["revenue"] for key, row in got.items()} == {
        ("group", "N"): 600, ("group", "S"): 285, ("total", "Total"): 885}
    got = layout("revenue total max", sales(revenue=column))
    assert got["total", "Total"]["revenue"] == 320


def test_the_latest_of_dates_held_as_text():
    # by alphabet the largest is 25/04/2026 and the smallest 01/06/2026
    got = layout("group region\ndue total max", sales(due=DUE))
    assert [row["due"] for row in got.values()] == [
        "01/06/2026", "03/05/2026", "01/06/2026"]
    assert tt.aggregate(pd.Series(DUE), "min") == "10/01/2026"
    # month first, 03/05 is 5 March and 01/06 is 6 January
    months = pd.Series(["03/05/2026", "01/06/2026", "02/12/2026"])
    with using("month"):
        assert tt.aggregate(months, "max") == "03/05/2026"
    assert tt.aggregate(months, "max") == "02/12/2026"


def test_the_latest_date_leaves_the_words_out(step):
    table = sales(due=["25/04/2026", "TBC", "n/a", "03/05/2026"])
    out, ctx = step("viz.show_table", {
        "format_rules": "group region\ndue total max", "totals_out": True},
        table=table)
    rows = out["table"][out["table"]["cost"].isna()]["due"]
    assert rows.tolist() == ["25/04/2026", "03/05/2026", "03/05/2026"]
    [line] = ctx.losses
    assert line.startswith("1 of 4 values in 'due' can't be read as a date, "
                           "such as 'TBC', so")


@pytest.mark.parametrize("due, last, first", [
    (["2026-03-21", "2026-04-03", "2025", "2026-01-15"], "2026-04-03", "2025"),
    (["21/03/2026", "03/04/2026", "2025", "2025"], "03/04/2026", "2025")])
def test_the_latest_of_dates_and_a_year(step, due, last, first):
    for how, want in (("max", last), ("min", first)):       # both were blank
        out, ctx = step("viz.show_table", {
            "format_rules": f"due total {how}", "totals_out": True}, table=sales(due=due))
        assert out["table"].due.iloc[-1] == want and ctx.losses == []


def test_dates_in_no_order_have_no_latest(step):
    table = sales(due=["25/04/2026", "04/25/2026", "01/06/2026", "02/06/2026"])
    out, ctx = step("viz.show_table", {"format_rules": "due total max"},
                    table=table)
    [line] = ctx.losses
    assert line.startswith("No total for 'due'.")


def test_names_go_by_alphabet_and_have_no_sum(step):
    table = sales(name=["Bo", "Al", "Cy", "Di"])
    assert layout("name total max", table)["total", "Total"]["name"] == "Di"
    out, ctx = step("viz.show_table", {"format_rules": "* total sum"},
                    table=table)
    assert ctx.losses == []


def test_a_folded_heading_has_no_part_of_a_sum(step):
    # jan 100, feb 150, mar 300: 550, and not 400
    table = pd.DataFrame({"r": ["N", "S"], "jan": [100, 200],
                          "feb": ["150", "80"], "mar": [300, 400]})
    months = table[["jan", "feb", "mar"]]
    for how in ("sum", "average", "median", "range"):
        assert table_bands.row_aggregate(months, how).isna().all()
    # without feb the row is right where feb is empty, or not the largest
    assert table_bands.row_aggregate(months, "max").tolist() == [300, 400]
    for how, feb, want in (("max", ["950", "80"], [None, 400]),
                           ("min", ["150", "80"], [100, None]),
                           ("max", ["1,500", "n/a"], [None, 400]),
                           ("max", ["TBC", "5"], [None, 400]),
                           ("sum", ["150", None], [None, 600])):
        got = table_bands.row_aggregate(months.assign(feb=feb), how)
        assert [None if pd.isna(v) else v for v in got] == want
    assert table_bands.row_aggregate(months, "count").tolist() == [3, 3]
    for feb in ([150, 80], [D(150), D(80)]):
        got = table_bands.row_aggregate(months.assign(feb=feb), "sum")
        assert got.tolist() == [550, 680]
    # a column of names under the heading is no part of the sum either way
    named = months.assign(feb=["Bo", "Al"])
    assert table_bands.row_aggregate(named, "sum").tolist() == [400, 600]
    rules = 'jan, feb, mar heading "Q1" sum'
    _, ctx = step("viz.show_table", {"format_rules": rules}, table=table)
    [line] = ctx.losses
    assert line.startswith("Folded, 'Q1' shows no sum. 'feb' is text")
    _, ctx = step("viz.show_table", {"format_rules": rules},
                  table=table.assign(feb=["150", None]))
    assert ctx.losses[0].startswith("Folded, 'Q1' shows no sum in some rows.")
    _, ctx = step("viz.show_table", {
        "format_rules": rules.replace("sum", "max")}, table=table)
    assert ctx.losses == []
    _, ctx = step("viz.show_table", {"format_rules": rules, "hide": "feb"},
                  table=table)
    assert ctx.losses == []


def test_a_matrix_of_text_amounts_offers_the_fix(step):
    table = sales(revenue=["320", "280", "190", "95"], month=["Jan"] * 4)
    asked = {"mode": "matrix", "matrix_rows": "region",
             "matrix_columns": "month", "matrix_values": "revenue"}
    with pytest.raises(NotNumbers) as stop:
        step("viz.show_table", asked, table=table)
    assert stop.value.fix["port"] == "table"
    out, _ = step("viz.show_table", asked, table=table.astype({"revenue": int}))
    assert out["table"]["Jan"].tolist() == [600, 285]


def test_a_matrix_shows_the_largest_code(step):
    table = sales(code=["1001", "1002A", "1002", "1004"], month=["Jan"] * 4)
    out, ctx = step("viz.show_table", {
        "mode": "matrix", "matrix_rows": "region", "matrix_columns": "month",
        "matrix_values": "code", "matrix_agg": "max"}, table=table)
    assert out["table"]["Jan"].tolist() == ["1002A", "1004"]
    assert not ctx.losses


def test_a_matrix_finds_any_heading(step):
    table = pd.DataFrame({"Region, UK": ["N", "S"], 2025: ["Jan", "Jan"],
                          " net ": [600, 285]})
    out, _ = step("viz.show_table", {
        "mode": "matrix", "matrix_rows": '"Region, UK"',
        "matrix_columns": "2025", "matrix_values": "net"}, table=table)
    assert out["table"]["Jan"].tolist() == [600, 285]


# ------------------------------------------------- one number on a card

ONE_NUMBER = [("viz.goal_card", "value", {"comparison": 100}),
              ("viz.goal_card", "comparison", {"value": 100}),
              ("viz.plain_english_summary", "value", {"previous": 100}),
              ("viz.plain_english_summary", "previous", {"value": 100}),
              ("viz.status_light", "value", {})]


@pytest.mark.parametrize("name, port, other", ONE_NUMBER)
@pytest.mark.parametrize("text", ["£1,234.50", "12%", "(45)"])
def test_a_card_stops_on_marks(step, name, port, other, text):
    cell = pd.DataFrame({"total": [text]})
    with pytest.raises(NotNumbers) as stop:
        step(name, {}, **{port: cell}, **other)
    # with one table going in, the engine knows the input by itself
    assert stop.value.fix["port"] == (
        None if name == "viz.status_light" else port)
    with pytest.raises(NotNumbers) as stop:
        step(name, {}, **{port: text}, **other)
    assert stop.value.fix is None


@pytest.mark.parametrize("name, port, other", ONE_NUMBER)
def test_a_card_reads_plain_digits(step, name, port, other):
    wants = step(name, {}, **{port: 85}, **other)[0]
    for given in ("85", " 85 ", pd.DataFrame({"total": ["85"]}), D(85)):
        assert step(name, {}, **{port: given}, **other)[0] == wants


# ------------------------------------------ HTML Template, Story, Alert List

SCORES = pd.DataFrame({"who": ["Bo", "Al", "Cy", "Di"],
                       "score": ["£320", "TBC", "280", None]})


@pytest.mark.parametrize("name, port, settings", [
    ("viz.html_template", "data", {"value_column": "score"}),
    ("viz.html_template", "data", {"value_column": "who", "bindings":
                                   "best = max(score)"}),
    ("viz.story", "steps", {"bindings": "all = sum(score)"})])
def test_what_no_total_has_is_said(step, name, port, settings):
    _, ctx = step(name, settings, **{port: SCORES})
    assert ctx.losses == [
        "1 of 3 values in 'score' aren't numbers, so no total has them, such "
        "as 'TBC'. Put a number there, or leave the cell empty."]


@pytest.mark.parametrize("name, port, settings", [
    ("viz.html_template", "data", {"value_column": "score",
                                   "layout": "kpi strip"}),
    ("viz.html_template", "data", {"bindings": "n = count(score)",
                                   "value_column": "who"}),
    ("viz.story", "steps", {"bindings": "a = first(score)\nb = sum(who)"})])
def test_nothing_is_said_where_nothing_is_added_up(step, name, port, settings):
    assert step(name, settings, **{port: SCORES})[1].losses == []


def test_the_total_of_a_template_reads_marks(step):
    out, _ = step("viz.html_template", {
        "value_column": "score", "bindings": "all = sum(score)",
        "template": "{{_total}} and {{all}}"}, data=SCORES)
    assert "600 and 600" in out["html"]


@pytest.mark.parametrize("label, pick, rows", [
    ([2025, 2026, None, 2026], "2026.0", [1, 3]),
    ([2025, 2026, None, 2026], "2026", [1, 3]),
    ([2025, 2026, None, 2026], "", [2]),
    (pd.to_datetime(["2026-01-01", "2026-02-01"] * 2), "2026-02-01 00:00:00",
     [1, 3]),
    (["Bo", "bo", "Bo ", "Bo"], "Bo", [0, 3])])
def test_a_clicked_block_keeps_its_rows(step, label, pick, rows):
    table = pd.DataFrame({2024: label, "score": [1, 2, 3, 4]})
    out, _ = step("viz.html_template", {
        "label_column": "2024", "value_column": "score",
        "on_click": "select many", "selected": f'["{pick}"]'}, data=table)
    assert list(out["table"].index) == rows


def test_a_template_does_not_guess_between_two_columns(step):
    twice = pd.DataFrame([["Bo", 1, 2]], columns=["who", "score", "score"])
    with pytest.raises(ValueError, match="2 columns are called 'score'"):
        step("viz.html_template", {}, data=twice)


def test_an_alert_reads_a_decimal_comma(step):
    table = pd.DataFrame({"due": ["9,50", "1.250", None]})
    out, _ = step("viz.alert_list", {"message": "{due:,.2f} is due"},
                  table=table)
    assert "<li>9.50 is due</li><li>1,250.00 is due</li><li> is due</li>" \
        in out["html"]


# ------------------------------------------- the Slicer and the controls

def test_a_slicer_on_a_heading_that_is_a_number(step):
    table = pd.DataFrame({2025: ["a", "b"], "Net, GBP": [1, 2]})
    out, ctx = step("viz.slicer", {
        "column": '2025, "Net, GBP"', "selected": '[["b", "2"]]'}, table=table)
    assert out["table"]["Net, GBP"].tolist() == [2]
    assert out["filters"][0]["columns"] == ["2025", "Net, GBP"]
    assert ctx.logs == ["slicer on '2025', 'Net, GBP': kept 1 of 2 rows"]


def test_a_panel_offers_the_fix(step):
    panel = {"fields": "least = slider amount >=", "value": '{"least": 100}'}
    with pytest.raises(NotNumbers) as stop:
        step("input.input_panel", panel,
             data=pd.DataFrame({"amount": ["£1,200", "90"]}))
    assert stop.value.fix["port"] == "data"
    out, _ = step("input.input_panel", panel,
                  data=pd.DataFrame({"amount": ["1200", "90"]}))
    assert out["filtered"]["amount"].tolist() == ["1200"]


@pytest.mark.parametrize("name, value, want", [
    ("input.slider", 900, {"value": 320}),
    ("input.number", 900, {"value": 320}),
    ("input.between_slider", "[0, 900]", {"low": 0, "high": 320}),
    ("scripting.control_template", 900, {"value": 3.2})])
def test_a_wired_maximum_goes_by_size(step, name, value, want):
    # by alphabet the largest of these is 95
    out, ctx = step(name, {"value": value, "maximum": 500.0},
                    maximum=pd.Series(["320", "95"], name="revenue"))
    assert out == want and ctx.losses == []
    out, ctx = step(name, {"value": value, "maximum": 500.0},
                    maximum=pd.Series(["£1,320", "95"], name="revenue"))
    assert "Maximum is taken from this step's own setting" in ctx.logs[0]


@pytest.mark.parametrize("name, value, want", [
    ("input.date", "2026-12-31", {"value": "2026-06-01"}),
    ("input.date_range", '["2020-01-01", "2026-12-31"]',
     {"start": "2026-01-10", "end": "2026-06-01"})])
def test_a_calendar_goes_by_a_column_of_text_dates(step, name, value, want):
    due = pd.Series(DUE, name="due")
    out, _ = step(name, {"value": value}, minimum=due, maximum=due)
    assert out == want


def test_a_choice_saved_as_2026_0_is_still_offered(step):
    years = pd.Series([2025, 2026, None])
    out, ctx = step("input.choice", {"value": "2026.0"}, options=years)
    assert out == {"value": "2026"} and ctx.logs == []
    _, ctx = step("input.choice", {"value": "2027"}, options=years)
    assert "not among the current options" in ctx.logs[0]


@pytest.mark.parametrize("key", ["text_column", "scene_column"])
def test_a_story_from_a_list_names_a_missing_column(step, key):
    with pytest.raises(ValueError, match="No column called 'zz'"):
        step("viz.story", {key: "zz"}, steps=[{"a": "x", "b": 3}])


# ----------------------------------------------------------- the AI steps

@pytest.mark.parametrize("name, settings", [
    ("ai.llm_classify", {"text_column": "note", "labels": "good | bad"}),
    ("ai.llm_enrich", {"prompt": "Is this good? {note}"}),
    ("ai.llm_extract", {"text_column": "note", "fields": "city: the city"})])
def test_rows_an_ai_step_left_blank_are_said(step, monkeypatch, name, settings):
    from flograph.nodes.ai import _llm

    def chat(provider, base_url, api_key, model, system, user, *rest, **more):
        if "b" in user.rsplit(" ", 1)[-1]:
            raise RuntimeError("timed out")
        return '{"city": "York"}' if "fields" in settings else "good"
    monkeypatch.setattr(_llm, "chat", chat)
    table = pd.DataFrame({"note": ["a", "b", "a"]})
    asked = {**settings, "provider": "openai", "model": "m", "concurrency": 1}
    out, ctx = step(name, {**asked, "on_error": "blank"}, table=table)
    out = out if isinstance(out, pd.DataFrame) else out["table"]
    assert out.iloc[:, -1].isna().tolist() == [False, True, False]
    assert ctx.losses == ["The AI service gave no answer for one text, so its "
                          "rows were left blank: timed out"]
    with pytest.raises(RuntimeError, match="timed out"):
        step(name, asked, table=table)
