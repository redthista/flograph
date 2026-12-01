"""A live table's `wrap` beats a theme's nowrap (flograph issue #135), and a
group row's label runs over the empty cells beside it, stopping at the
first total (flograph issue #136)."""
from __future__ import annotations

import re

import pandas as pd

from flograph.core.table_format import parse_rules
from flograph.core.table_html import frame_to_html

LONG = "Northern Wholesale and Distribution Division"


def sales() -> pd.DataFrame:
    return pd.DataFrame({
        "division": [LONG, LONG, "Online"],
        "product": ["Oat milk", "Rye bread", "Coffee beans"],
        "units": [120, 85, 95],
        "revenue": [2400.0, 1700.5, 1900.0],
    })


def _row_with(html: str, text: str) -> str:
    for row in re.findall(r"<tr\b.*?</tr>", html, re.S):
        if text in row:
            return row
    raise AssertionError(f"no row holding {text!r}")


class TestWrap:
    def test_live_wrap_marks_the_table(self):
        html = frame_to_html(sales(), parse_rules("wrap"), live=True)
        assert 'class="flograph-table fg-wrap"' in html

    def test_without_wrap_or_on_paper_no_mark(self):
        assert "fg-wrap" not in frame_to_html(sales(), (), live=True)
        assert "fg-wrap" not in frame_to_html(sales(), parse_rules("wrap"))

    def test_live_css_beats_a_themes_cell_rule(self):
        from flograph.ui.report.live import LIVE_CSS
        # more specific than a theme's `.flograph-table > tbody > tr > td`
        assert (".flograph-table.fg-wrap > tbody > tr > td "
                "{ white-space: normal; }") in LIVE_CSS


class TestGroupLabelSpill:
    def test_no_totals_label_spans_the_whole_row(self):
        for live in (False, True):
            html = frame_to_html(sales(), parse_rules("group division"),
                                 live=live)
            row = _row_with(html, LONG)
            # lead + division-less columns: product, units, revenue
            assert 'colspan="4"' in row
            assert row.count("<td") == 1

    def test_label_stops_at_the_first_total(self):
        html = frame_to_html(sales(),
                             parse_rules("group division\ntotal sum"),
                             live=True)
        row = _row_with(html, f"{LONG} (2)")
        # runs over product, stops before units' subtotal
        assert 'colspan="2"' in row
        assert "205" in row and row.count("<td") == 3

    def test_nested_groups_spill_at_every_level(self):
        html = frame_to_html(sales(),
                             parse_rules("group division, product"),
                             live=True)
        assert 'colspan="3"' in _row_with(html, LONG)
        assert 'colspan="3"' in _row_with(html, "Oat milk (1)")

    def test_a_folding_heading_table_does_not_span(self):
        rules = parse_rules('group division\n'
                            'units, revenue  heading "Figures"')
        html = frame_to_html(sales(), rules, live=True)
        assert "data-fg-bands" in html
        assert "colspan" not in _row_with(html, LONG)

    def test_label_stops_at_a_spark_with_no_total(self):
        frame = sales().assign(jan=[1, 2, 3], feb=[2, 3, 1])
        html = frame_to_html(frame, parse_rules(
            "group division\ntrend spark from jan, feb hide totals"))
        row = _row_with(html, LONG)
        assert "<img" in row                 # the spark kept its cell
