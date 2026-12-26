"""The pop-out editor's lint and vocabulary per text box (core/text_assist):
the node's own parser run line by line, and tried against the first rows of
the table coming in when there is one."""
import pandas as pd
import pytest

from flograph.core import headings
from flograph.core.text_assist import (
    TextAssist, assist_for, lint_conditional_column, lint_expression,
    lint_quality_gate, lint_rename, lint_results, lint_table_rules,
)

SAMPLE = pd.DataFrame({"score": [95, 40], "unit price": [1.0, 2.0],
                       "qty": [1, 2], "region": ["n", "s"]})


def marks(found):
    return [(d.line, d.severity) for d in found]


class TestConditionalColumn:
    def test_good_rules_pass(self):
        assert lint_conditional_column(
            "score >= 90 and region = n => A\nunit price > 1 or qty = 2 => B\n"
            "=> C", SAMPLE) == []

    def test_a_line_with_no_operator(self):
        found = lint_conditional_column("score >= 90 => A\nregion north => x",
                                        SAMPLE)
        assert marks(found) == [(2, "error")]
        assert "no operator" in found[0].message
        # the line is the editor's to show; the node's "rule 2:" is dropped
        assert not found[0].message.startswith("rule")

    def test_an_unknown_column_is_a_warning(self):
        assert marks(lint_conditional_column("scor > 1 => x", SAMPLE)) == [
            (1, "warning")]

    def test_columns_arent_checked_without_a_table(self):
        assert lint_conditional_column("scor > 1 => x", None) == []

    def test_a_rule_after_the_fallback(self):
        found = lint_conditional_column("=> x\nscore > 1 => y", SAMPLE)
        assert marks(found) == [(2, "error")]
        assert "never match" in found[0].message

    def test_a_bad_pattern(self):
        assert marks(lint_conditional_column("region matches ([ => x",
                                             SAMPLE)) == [(1, "error")]

    def test_a_missing_result_column(self):
        assert marks(lint_conditional_column("score > 1 => @nope",
                                             SAMPLE)) == [(1, "warning")]


class TestExpression:
    def test_good_lines_pass(self):
        assert lint_expression("total = unit price * qty\ndouble = total * 2",
                               SAMPLE) == []

    def test_an_unknown_name_against_the_table(self):
        assert marks(lint_expression("x = nope * 2", SAMPLE)) == [(1, "error")]

    def test_a_line_that_assigns_nothing(self):
        found = lint_expression("qty * 2", None)
        assert marks(found) == [(1, "error")]
        assert "new_column = expression" in found[0].message

    def test_a_syntax_error_without_a_table(self):
        assert marks(lint_expression("x = (qty *", None)) == [(1, "error")]

    def test_only_the_names_on_record_still_catch_a_missing_column(self):
        """No rows in memory, just the column names the cache recorded."""
        names_only = SAMPLE.head(0)
        found = lint_expression("x = nope * 2", names_only)
        assert marks(found) == [(1, "warning")]
        assert "nope" in found[0].message
        assert lint_expression(
            "total = unit price * qty\ndouble = abs(total) * 2\n"
            "north = region == 'n'", names_only) == []

    @pytest.mark.parametrize("sample", [SAMPLE, SAMPLE.head(0), None],
                             ids=["rows", "names", "nothing"])
    @pytest.mark.parametrize("lines", [
        "size = if(qty >= 2, 'big', 'small')\nlabel = region & ' - ' & size",
        "size = IF(unit price > 1 AND region IN ('n', 'x'); 1; 0)",
        "north = region = 'n'\nother = region <> 'n'\nsquare = qty ^ 2",
        "far = round(unit price, 1) + max(qty, 2)\nlong = len(region) > 1",
        "mail = region & '@x.com'\nodd = region.str.contains('n')",
        "inch = region & ' 5\"'\nname = region = 'O''Neil'"])
    def test_functions_and_joined_text_pass(self, lines, sample):
        assert lint_expression(lines, sample) == []

    @pytest.mark.parametrize("sample", [SAMPLE, SAMPLE.head(0), None],
                             ids=["rows", "names", "nothing"])
    @pytest.mark.parametrize("formula, message", [
        ("left()", "left() takes 1 or 2 values"),
        ("uper(region)", "Did you mean upper()?"),
        ("'x' if qty > 1 else 'y'", "Write if("),
        ("if(qty > 1,5; 1; 0)", "a , and a ;"),
        ("qty *", "nothing after the *"), ("(qty", "not closed"),
        ('region & """"', "Three quotes in a row"),
        ("floor(`unit price`, 5)", "unit price")])
    def test_what_is_wrong_shows_while_it_is_typed(self, formula, message,
                                                   sample):
        found, = lint_expression(f"x = {formula}", sample)
        assert found.severity == "error" and message in found.message

    @pytest.mark.parametrize("sample", [SAMPLE, SAMPLE.head(0), None],
                             ids=["rows", "names", "nothing"])
    @pytest.mark.parametrize("formula, message", [
        ("qty = 1 or 4", "such as a = 1 or a = 4, and 4 is a number"),
        ("if('yes', 1, 0)", "if() needs a test first"),
        ("not 'x'", "not needs a test")])
    def test_a_value_where_a_test_must_stand(self, formula, message, sample):
        found, = lint_expression(f"x = {formula}", sample)
        assert found.severity == "error" and message in found.message

    @pytest.mark.parametrize("formula, severity, message", [
        ("qty > 1 and region", "error", "region holds text"),
        ("qty & region = '2n'", "error", "Put the joined text in brackets"),
        ("region = TRUE", "error", 'Write region = "Yes"'),
        ("qty & qty", "warning", 'write qty & "" & qty')])
    def test_what_only_the_cells_can_tell(self, formula, severity, message):
        found, = lint_expression(f"x = {formula}", SAMPLE)
        assert found.severity == severity and message in found.message

    def test_two_kinds_in_a_column_are_a_warning(self):
        found, = lint_expression("x = if(qty > 1, qty, 'none')", SAMPLE)
        assert found.severity == "warning" and "both" in found.message

    def test_a_new_column_costs_no_search_for_one_that_it_may_mean(
            self, monkeypatch):
        """This runs as somebody types, once for each line."""
        def searched(*_args):
            raise AssertionError("looked for a heading like it")

        monkeypatch.setattr(headings, "_nearest", searched)
        assert lint_expression("x = qty * 2\ny = x + 1", SAMPLE) == []

    def test_names_with_spaces_pass_without_a_table(self):
        assert lint_expression("total = unit price * qty\nflag = a and b",
                               None) == []


class TestQualityGate:
    def test_good_rules_pass(self):
        assert lint_quality_gate(
            "unit price >= 0\nregion in n | s\nqty between 0 and 9\n@rows >= 1",
            SAMPLE) == []

    def test_an_unknown_check(self):
        found = lint_quality_gate("qty sometimes", SAMPLE)
        assert marks(found) == [(1, "error")]
        assert "unknown check" in found[0].message

    def test_between_needs_two_bounds(self):
        assert marks(lint_quality_gate("qty between 1", SAMPLE)) == [(1, "error")]

    def test_a_bad_pattern(self):
        assert marks(lint_quality_gate("region regex ([", SAMPLE)) == [(1, "error")]

    def test_an_unknown_column_is_a_warning(self):
        assert marks(lint_quality_gate("nope not_null", SAMPLE)) == [(1, "warning")]


class TestRename:
    def test_a_heading_with_a_sign_of_its_own(self):
        import pandas as pd

        sample = pd.DataFrame({"a=b": [1]})
        assert lint_rename("`a=b` = x", sample) == []
        assert marks(lint_rename("`a=b`", sample)) == [(1, "error")]

    def test_marks(self):
        found = lint_rename("qty = quantity\nnope = x\nregion = quantity\n"
                            "just words", SAMPLE)
        assert marks(found) == [(2, "warning"), (3, "warning"), (4, "error")]


class TestGroupByResults:
    def test_good_lines_pass(self):
        assert lint_results("# the month\nTotal = sum of unit price\n\n"
                            "Orders = rows\nmax of region\n"
                            "Each = mean of ${column}", SAMPLE) == []

    def test_marks(self):
        found = lint_results("Total = summ of qty\nsum of quantity\n"
                             "Mean = mean of region\nMean = rows", SAMPLE)
        assert marks(found) == [(1, "error"), (2, "warning"), (3, "error"),
                                (4, "error")]
        assert "none of the calculations" in found[0].message
        assert "'quantity'" in found[1].message
        assert "'region' is text" in found[2].message
        assert "the result on line 3" in found[3].message

    def test_only_the_names_on_record_still_catch_a_missing_column(self):
        text = "sum of quantity\nmean of region"
        assert marks(lint_results(text, SAMPLE.head(0))) == [(1, "warning")]
        assert lint_results(text, None) == []

    def test_a_box_with_only_notes_in_it(self):
        """The step stops on it; an empty one is one Aggregation."""
        assert marks(lint_results("# later", SAMPLE)) == [(1, "error")]
        assert lint_results(" \n", SAMPLE) == []


class TestTableRules:
    def test_a_style_the_rules_dont_have(self):
        found = lint_table_rules("score > 5 => bg green\nscore > 5 => sparkle")
        assert marks(found) == [(2, "error")]
        assert "sparkle" in found[0].message


class TestAssistFor:
    def test_a_known_box(self):
        assist = assist_for("flograph.transform.expression", "expressions")
        assert assist.lint is lint_expression
        assert {"if", "round", "coalesce", "floor", "log"} <= set(
            assist.keywords)
        assert len(set(assist.keywords)) == len(assist.keywords)
        assert "sqrt" in assist.keywords

    def test_a_box_with_a_rules_manager_speaks_the_rules_language(self):
        assist = assist_for("flograph.viz.show_table", "rules", rule_wizard=True)
        assert assist.lint is lint_table_rules
        assert "scale" in assist.keywords
        assert assist.quote("unit price") == '"unit price"'

    def test_group_by_offers_its_calculations(self):
        assist = assist_for("flograph.transform.group_by", "results")
        assert {"sum", "distinct count", "rows"} <= set(assist.keywords)
        assert assist.quote("unit price") == "unit price"
        assert assist.quote("a = b") == "`a = b`"

    def test_an_unknown_box_gets_nothing(self):
        assert assist_for("user.thing", "notes") == TextAssist()
