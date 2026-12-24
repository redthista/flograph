"""Drawn pictures and machine-learning steps: amounts that are not plain
numbers, rows that share a place, rows that can't be drawn, and tables with no
rows. The figures are worked out by hand.

North sells 60 and 50 in January, South 70: 110 against 70. In February North
sells 30, South 20."""
import re
from decimal import Decimal as D

import pandas as pd
import pytest

from flograph.core.amounts import NotNumbers
from flograph.core.script import compile_run

from tests.conftest import FakeContext, install_fake_weblib

PLACES = {"who": ["N", "N", "S", "N", "S"],
          "when": ["Jan", "Jan", "Jan", "Feb", "Feb"]}
SOLD = [60, 50, 70, 30, 20]
MARKED = ["£60", "£50", "£70", "£30", "£20"]
LONG = {"label_column": "who", "period_column": "when", "value_column": "v"}
PICTURES = [
    ("viz.waffle", {"label_column": "who", "value_column": "v"}),
    ("viz.bump_chart", LONG),
    ("viz.slope_chart", LONG),
    ("viz.sankey_flow", {"source": "who", "target": "when", "value": "v"}),
    ("viz.circle_pack", {"group_by": "who", "size_by": "v"}),
    ("viz.sparkline_card", {"column": "v"}),
]


def sold(values=SOLD, **columns):
    return pd.DataFrame({**PLACES, "v": values, **columns})


@pytest.fixture
def step(registry, monkeypatch, tmp_path):
    """step("viz.waffle", {settings}, table=...) -> (result, context)"""
    for name in ("d3", "echarts"):
        install_fake_weblib(monkeypatch, tmp_path, name)

    def go(name, settings, **inputs):
        spec = registry.get(f"flograph.{name}")
        ctx = FakeContext({**spec.default_params(), **settings})
        return compile_run(spec.source, f"test-{name}")(ctx, **inputs), ctx
    return go


def words(out):
    """What a drawing shows, as text."""
    page = out["html"]
    drawn = page[page.index("<svg"):page.rindex("</svg>")]
    return " ".join(re.sub("<[^>]*>", " ", drawn).split())


# ------------------------------------------------------------ the amounts
@pytest.mark.parametrize("name, settings", PICTURES)
def test_amounts_are_drawn_however_they_are_held(step, name, settings):
    for held, plain in ((list(map(str, SOLD)), SOLD),
                        (pd.array(SOLD, dtype="Int64"), SOLD),
                        (list(map(D, SOLD)), list(map(float, SOLD)))):
        out, _ = step(name, settings, table=sold(plain))
        other, ctx = step(name, settings, table=sold(held))
        assert other["html"] == out["html"] and ctx.losses == []


@pytest.mark.parametrize("name, settings", PICTURES)
def test_marks_stop_a_picture_and_the_fix_is_offered(step, name, settings):
    with pytest.raises(NotNumbers, match="'v' is text.*£60") as caught:
        step(name, settings, table=sold(MARKED))
    assert caught.value.fix["params"]["columns"] == "v"


@pytest.mark.parametrize("name, settings", PICTURES)
def test_a_word_among_the_digits_is_left_out_and_said(step, name, settings):
    _, ctx = step(name, settings, table=sold(["60", "TBC", "70", "30", "20"]))
    assert "1 of 5 values in 'v'" in ctx.losses[0]
    assert "'TBC'" in ctx.losses[0]


@pytest.mark.parametrize("name, settings", PICTURES)
def test_no_rows_is_said_on_the_picture(step, name, settings):
    out, _ = step(name, settings, table=sold().head(0))
    assert "No rows" in out["html"]


def test_an_amount_that_is_text_is_named_when_rows_are_counted(step):
    _, ctx = step("viz.waffle", {"label_column": "who"},
                  table=pd.DataFrame({"who": ["N", "S"],
                                      "x": ["1,250", "1,300"]}))
    assert any("'x'" in line and "1,250" in line for line in ctx.logs)


# ------------------------------------------------- two rows for one place
def test_bump_chart_adds_up_the_rows_of_one_place_before_ranking(step):
    out, ctx = step("viz.bump_chart", LONG, table=sold())
    # North 110 over 70 and 30 over 20: first in both months. Two dots each.
    assert words(out) == "Jan Feb 1 1 N N 2 2 S S"
    assert "added up 2 rows for 'N' in 'Jan'" in ctx.logs


def test_slope_chart_adds_up_the_rows_of_one_place(step):
    out, ctx = step("viz.slope_chart", LONG, table=sold())
    assert "110" in words(out) and "50" not in words(out)
    assert "added up 2 rows for 'N' in 'Jan'" in ctx.logs
    # A blank in the second row doesn't take the first one's place.
    out, _ = step("viz.slope_chart", LONG,
                  table=sold([60, None, 70, 30, 20]))
    assert "60" in words(out)


# -------------------------------------------------- rows that aren't drawn
@pytest.mark.parametrize("name, settings", PICTURES[:5])
def test_a_row_without_a_name_is_said(step, name, settings):
    table = sold()
    table.loc[4, "who"] = None
    _, ctx = step(name, settings, table=table)
    assert any("1 of 5 rows" in line for line in ctx.losses)


def test_a_waffle_shares_out_only_what_is_above_0(step):
    table = pd.DataFrame({"who": ["A", "B", "C"], "v": [30, 10, -20]})
    out, ctx = step("viz.waffle", {"label_column": "who", "value_column": "v"},
                    table=table)
    # 30 and 10 of 40, not of 20: 75% and 25%.
    assert "75%" in out["html"] and "25%" in out["html"]
    assert "less than 0" in ctx.losses[0] and "'C'" in ctx.losses[0]


@pytest.mark.parametrize("pick", ["2026", "2026.0"])
@pytest.mark.parametrize("name, settings", [
    ("viz.waffle", {"label_column": "year", "value_column": "v"}),
    ("viz.sankey_flow", {"source": "year", "target": "who", "value": "v"}),
    ("viz.circle_pack", {"group_by": "year", "size_by": "v"}),
])
def test_a_click_on_a_year_finds_its_rows(step, name, settings, pick):
    table = pd.DataFrame({"year": [2025.0, 2026.0, 2026.0, None],
                          "who": list("abcd"), "v": [1, 2, 3, 4]})
    out, _ = step(name, {**settings, "selected": f'["{pick}"]'}, table=table)
    assert out["table"]["v"].tolist() == [2, 3]
    assert out["selected"] == ["2026"]


@pytest.mark.parametrize("name, settings", [
    *PICTURES[:3],
    ("viz.tile_map", {"region_column": "who", "value_column": "v",
                      "grid": "Custom", "custom_grid": "N, 0, 0\nS, 0, 1"})])
def test_a_click_on_what_is_gone_is_said(step, name, settings):
    settings = {**settings, "on_click": "select many"}
    for picked, on_click, rows, lost in (
            ('["West"]', "select many", 5, True),
            ('["West", "N"]', "select many", 3, False),
            ('["West"]', "nothing", 5, False)):
        out, ctx = step(name, {**settings, "selected": picked,
                               "on_click": on_click}, table=sold())
        assert len(out["table"]) == rows
        assert ["'West' was clicked" in line for line in ctx.losses] == \
            [True] * lost


def test_a_click_that_show_plotly_cannot_use_is_said(step):
    clicked = {"y": "v", "on_click": "select one", "selected": '["N"]'}
    out, ctx = step("viz.show_plotly", clicked, table=sold())
    assert len(out["table"]) == 5 and "no column to filter on" in ctx.losses[0]
    out, ctx = step("viz.show_plotly", {**clicked, "x": "who"}, table=sold())
    assert len(out["table"]) == 3 and not ctx.losses


# --------------------------------------------------------- Sparkline Card
@pytest.mark.parametrize("values, aggregation, shown", [
    (["320", "280", "190", "95"], "Sum", 885),
    (["100", "TBC", "200", "300"], "Average", 200),
    (["100", "TBC", "200", "300"], "Count", 4),
    ([D("0.1"), D("0.2"), D("0.3"), None], "Sum", 0.6),
    (["25/04/2026", "03/05/2026", "01/12/2025", None], "Max", "03/05/2026"),
    (["25/04/2026", "03/05/2026", "01/12/2025", None], "Min", "01/12/2025"),
    (["pear", "apple", "fig", None], "Max", "pear"),
])
def test_sparkline_card_figures(step, values, aggregation, shown):
    out, _ = step("viz.sparkline_card",
                  {"column": "x", "aggregation": aggregation},
                  table=pd.DataFrame({"x": values}))
    assert out["value"] == (pytest.approx(shown)
                            if isinstance(shown, float) else shown)


def test_sparkline_card_goes_by_the_dates_and_not_their_spelling(step):
    table = pd.DataFrame({"d": ["25/04/2026", "03/05/2026", "01/12/2025"],
                          "x": [1, 2, 3], "o": ["9", "10", "8"]})
    out, _ = step("viz.sparkline_card",
                  {"column": "x", "aggregation": "Last", "order_by": "d"},
                  table=table)
    assert out["value"] == 2 and out["trend"] == pytest.approx(-1 / 3)
    with pytest.raises(NotNumbers, match="'10' would come before"):
        step("viz.sparkline_card", {"column": "x", "order_by": "o"},
             table=table)


def stock(days, **settings):
    return {"column": "x", "order_by": "d", "aggregation": "Last",
            **settings}, pd.DataFrame({"d": days, "x": [100, 90, 5, 80][:len(days)]})


@pytest.mark.parametrize("days, said", [
    (["2026-04-01", "2026-04-02", None, "2026-04-03"], 1),
    (["01/04/2026", "02/04/2026", "", "03/04/2026"], 1),
    (["01/04/2026", "02/04/2026", "TBC", "03/04/2026"], 2),
    (pd.to_datetime(["2026-04-01", "2026-04-02", None, "2026-04-03"]), 1),
    (pd.Categorical(["lo", "mid", None, "hi"], ["lo", "mid", "hi"], ordered=True), 1),
    ([1, 2, None, 3], 1), (["1", "2", "TBC", "3"], 1), (["a", "b", " ", "c"], 1),
    (["a", "b", "n/a", "c"], 1), (["01/04/2026", "02/04/2026", "n/a", "03/04/2026"], 1),
])
def test_a_row_without_a_date_has_no_place_in_a_sparkline(step, days, said):
    for aggregation, shown in (("Last", 80), ("First", 100), ("Sum", 275),
                               ("Min", 5), ("Count", 4)):
        settings, table = stock(days, aggregation=aggregation)
        out, ctx = step("viz.sparkline_card", settings, table=table)
        assert (out["value"], out["trend"]) == (shown, pytest.approx(-0.2))
        assert len(ctx.losses) == said
        assert ctx.losses[-1] == (
            "1 of 4 rows has nothing in 'd' to go by, so it is left out of "
            "the line, and of First and Last.")


def test_a_sparkline_without_any_date_takes_the_rows_as_they_come(step):
    settings, table = stock([None, "", "n/a", None])
    out, ctx = step("viz.sparkline_card", settings, table=table)
    assert out["value"] == 80 and out["trend"] == pytest.approx(-0.2)
    assert ctx.losses == ["'d' has nothing to go by, so the rows are taken as "
                          "they come."]
    for days, shown in (([], None), (["2026-04-01"], 100)):
        settings, table = stock(days)
        out, ctx = step("viz.sparkline_card", settings, table=table)
        assert out["value"] == shown and not ctx.losses


def test_a_blank_date_beside_a_blank_amount_costs_a_sparkline_nothing(step):
    settings, table = stock(["01/04/2026", "02/04/2026", None, "03/04/2026"])
    table["x"] = [100, 90, None, 80]
    out, ctx = step("viz.sparkline_card", settings, table=table)
    assert out["value"] == 80 and not ctx.losses


@pytest.mark.parametrize("values", [
    ["pear", "apple"], pd.to_datetime(["2026-01-01", "2026-01-02"])])
def test_sparkline_card_does_not_add_up_what_has_no_sum(step, values):
    with pytest.raises(NotNumbers, match="can't be added up"):
        step("viz.sparkline_card", {"column": "x", "aggregation": "Sum"},
             table=pd.DataFrame({"x": values}))


# ------------------------------------------------------- machine learning
# y is 3a + b, b is 0 or 1 in turn.
A = [1, 2, 3, 4, 5, 6, 7, 8]
B = [0, 1] * 4
Y = [3, 7, 9, 13, 15, 19, 21, 25]
LINE = {"target_column": "y", "algorithm": "linear"}


def learn(kind=int):
    return pd.DataFrame({"a": list(map(kind, A)), "b": B,
                         "y": list(map(kind, Y))})


def test_a_model_learns_from_exact_decimals(step):
    pytest.importorskip("sklearn")
    out, _ = step("ml.train_model", LINE, table=learn(D))
    assert out["metrics"].set_index("metric")["value"]["R2"] == \
        pytest.approx(1)
    for held in (learn(), learn(D), learn(str)):
        said, _ = step("ml.predict", {}, model=out["model"], table=held)
        assert said["predictions"].tolist() == pytest.approx(Y)
    marked = learn().assign(a=[f"£{a}" for a in A])
    with pytest.raises(NotNumbers, match="'a' is text"):
        step("ml.predict", {}, model=out["model"], table=marked)
    said, _ = step("ml.predict", {}, model=out["model"],
                   table=learn().head(0))
    assert list(said["table"]) == ["a", "b", "y", "prediction"]


def test_cross_validation_takes_exact_decimals_as_amounts(step):
    pytest.importorskip("sklearn")
    out, _ = step("ml.cross_validation", {**LINE, "folds": 2},
                  table=learn(D))
    assert out["summary"].set_index("metric")["mean"]["R2"] == \
        pytest.approx(1)


def test_a_target_held_as_text(step):
    pytest.importorskip("sklearn")
    out, ctx = step("ml.train_model",
                    {**LINE, "algorithm": "random forest", "trees": 2},
                    table=learn().assign(y=list(map(str, Y))))
    assert "accuracy" in out["metrics"]["metric"].tolist()
    assert any("'y' is text" in line for line in ctx.logs)
    out, _ = step("ml.train_model", {**LINE, "task": "regression"},
                  table=learn().assign(y=list(map(str, Y))))
    assert "R2" in out["metrics"]["metric"].tolist()
    with pytest.raises(NotNumbers, match="'y' is text"):
        step("ml.train_model", {**LINE, "task": "regression"},
             table=learn().assign(y=[f"£{y}" for y in Y]))


@pytest.mark.parametrize("name, settings, port", [
    ("ml.correlation_matrix", {}, "matrix"),
    ("ml.feature_scaler", {}, "scaled"),
    ("ml.kmeans_clustering", {"k": 2}, "clusters"),
    ("ml.outlier_detection", {"threshold": 0.5}, "flags"),
])
def test_exact_decimals_count_as_numbers(step, name, settings, port):
    if name == "ml.kmeans_clustering":
        pytest.importorskip("sklearn")
    out, _ = step(name, settings, table=learn())
    exact, ctx = step(name, settings, table=learn(D))
    check = (pd.testing.assert_frame_equal
             if isinstance(out[port], pd.DataFrame)
             else pd.testing.assert_series_equal)
    check(exact[port], out[port])
    assert ctx.losses == []
    text, ctx = step(name, settings, table=learn().assign(t=["1,250"] * 8))
    assert any("'t'" in line and "1,250" in line for line in ctx.logs)


@pytest.mark.parametrize("name, settings, ports", [
    ("ml.correlation_matrix", {}, {}),
    ("ml.feature_scaler", {}, {"scaled": 0}),
    ("ml.kmeans_clustering", {}, {"table": 0, "clusters": 0, "centers": 0}),
    ("ml.outlier_detection", {}, {"flags": 0, "cleaned": 0}),
    ("ml.train_test_split", {}, {"train": 0, "test": 0}),
    ("ml.label_encode", {"columns": "a"}, {"encoded": 0}),
    ("ml.one_hot_encode", {"columns": "a"}, {"table": 0}),
    ("ml.model_evaluation",
     {"actual_column": "a", "predicted_column": "y"}, {}),
])
def test_a_table_without_rows_goes_through(step, name, settings, ports):
    out, _ = step(name, settings, table=learn().head(0))
    assert {port: len(out[port]) for port in ports} == ports


@pytest.mark.parametrize("held", ["bool", "boolean", "object"])
@pytest.mark.parametrize("name, settings, port, has_flags", [
    ("correlation_matrix", {}, "matrix", False),
    ("feature_scaler", {}, "scaled", False),
    ("kmeans_clustering", {"k": 2}, "centers", True),
    ("outlier_detection", {}, "cleaned", True),
    ("train_model", LINE, "metrics", True),
    ("cross_validation", {**LINE, "folds": 2}, "scores", True)])
def test_true_and_false_count_where_they_always_did(step, name, settings,
                                                    port, has_flags, held):
    """With no column named, a step goes by the columns it always took."""
    if port in ("centers", "metrics", "scores"):
        pytest.importorskip("sklearn")
    table = learn().assign(
        ok=pd.Series([True, True, False, True] * 2, dtype=held))
    setting, names = (("feature_columns", "a, b") if settings == LINE
                      or "folds" in settings else ("columns", "a, b, y"))
    if has_flags and held != "object":
        names += ", ok"
    out, ctx = step(f"ml.{name}", settings, table=table)
    want, said = step(f"ml.{name}", {**settings, setting: names}, table=table)
    pd.testing.assert_frame_equal(out[port], want[port])
    assert ctx.logs == said.logs and not ctx.losses
    # named by hand, they count as numbers
    step(f"ml.{name}", {**settings, setting: "a, ok"}, table=table)


@pytest.mark.parametrize("name, settings", [
    ("show_plotly", {"x": "who", "kind": "bar"}),
    ("chart_per_value_plotly", {"split_by": "who", "x": "when",
                                "kind": "bar"})])
def test_a_chart_without_y_draws_no_true_and_false(step, name, settings):
    out, _ = step(f"viz.{name}", settings, table=sold())
    also, _ = step(f"viz.{name}", settings,
                   table=sold(ok=[True, False, True, True, False]))
    for port in ("figure", "figures"):
        one, other = (o.get(port, []) for o in (out, also))
        drawn = [[f.to_plotly_json()["data"] for f in (
            fs if isinstance(fs, list) else [fs])] for fs in (one, other)]
        assert str(drawn[0]) == str(drawn[1])


def test_a_heading_that_is_a_number_is_found(step):
    pytest.importorskip("sklearn")
    table = learn().rename(columns={"a": 2025})
    out, _ = step("ml.train_model", {**LINE, "feature_columns": "2025, b"},
                  table=table)
    said, _ = step("ml.predict", {}, model=out["model"], table=table)
    assert said["predictions"].tolist() == pytest.approx(Y)
    split, _ = step("ml.train_test_split", {"stratify": "2025"},
                    table=pd.DataFrame({2025: ["x", "y"] * 10}))
    assert len(split["train"]) == 16
    codes, _ = step("ml.label_encode", {"columns": "2025"},
                    table=pd.DataFrame({2025: ["b", "a"]}))
    assert codes["encoded"][2025].tolist() == [1, 0]


# -------------------------------------------------------- Model Evaluation
JUDGE = {"actual_column": "a", "predicted_column": "p"}


def test_model_evaluation_takes_exact_decimals_for_amounts(step):
    pytest.importorskip("sklearn")
    out, _ = step("ml.model_evaluation", JUDGE, table=pd.DataFrame(
        {"a": [D(10), D(20)], "p": [D(11), D(22)]}))
    # Out by 1 and by 2.
    scores = out["metrics"].set_index("metric")["value"]
    assert scores["MAE"] == pytest.approx(1.5)


@pytest.mark.parametrize("actual, predicted, column", [
    ([10, 20], ["11", "22"], "p"), (["10", "20"], [11, 22], "a")])
def test_numbers_against_numbers_held_as_text_stop(step, actual, predicted,
                                                   column):
    table = pd.DataFrame({"a": actual, "p": predicted})
    with pytest.raises(NotNumbers, match=f"'{column}' is text") as caught:
        step("ml.model_evaluation", JUDGE, table=table)
    assert caught.value.fix["port"] == "table"
    with pytest.raises(NotNumbers) as caught:
        step("ml.model_evaluation", {}, actual=table[["a"]],
             predicted=table[["p"]])
    assert caught.value.fix["port"] == {"a": "actual", "p": "predicted"}[
        column]


@pytest.mark.parametrize("actual, predicted, right", [
    (["10", "20"], ["10", "22"], 0.5),         # text both: labels, as before
    ([1, 0, 1, 0], [1.0, 0.0, 0.0, 0.0], 0.75),
    ([True, False], [1, 0], 1.0),
])
def test_labels_are_the_same_however_they_are_held(step, actual, predicted,
                                                   right):
    pytest.importorskip("sklearn")
    out, ctx = step("ml.model_evaluation",
                    {**JUDGE, "task": "auto" if actual[0] == "10"
                     else "classification"},
                    table=pd.DataFrame({"a": actual, "p": predicted}))
    scores = out["metrics"].set_index("metric")["value"]
    assert scores["accuracy"] == pytest.approx(right)
    if actual[0] == "10":
        assert any("compared as labels" in line for line in ctx.logs)


# ---------------------------------------------------------- the encoders
def test_values_the_wired_key_has_not_seen_are_said(step):
    seen = pd.DataFrame({"c": ["York", "Leeds"]})
    new = pd.DataFrame({"c": ["York", "Hull", None]})
    key, _ = step("ml.label_encode", {}, table=seen)
    out, ctx = step("ml.label_encode", {}, table=new,
                    mappings=key["mappings"])
    assert out["encoded"]["c"].tolist() == [1, -1, -1]
    assert "1 of 2 values in 'c'" in ctx.losses[0] and "Hull" in ctx.losses[0]
    key, _ = step("ml.one_hot_encode", {}, table=seen)
    out, ctx = step("ml.one_hot_encode", {}, table=new,
                    encoder=key["encoder"])
    assert out["table"].to_numpy().tolist() == [[0, 1], [0, 0], [0, 0]]
    assert "1 of 2 values in 'c'" in ctx.losses[0]


def test_an_encoder_knows_a_whole_number_with_a_blank_beside_it(step):
    key, _ = step("ml.label_encode", {"columns": "c"},
                  table=pd.DataFrame({"c": [1, 2]}))
    out, ctx = step("ml.label_encode", {"columns": "c"},
                    table=pd.DataFrame({"c": [2, None, 1]}),
                    mappings=key["mappings"])
    assert out["encoded"]["c"].tolist() == [1, -1, 0] and not ctx.losses


def test_one_hot_encode_makes_no_second_column_of_a_name(step):
    with pytest.raises(ValueError, match="'c_x' would have the same heading"):
        step("ml.one_hot_encode", {"columns": "c"},
             table=pd.DataFrame({"c": ["x"], "c_x": [1]}))
