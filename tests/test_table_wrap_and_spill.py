"""A live table's `wrap` beats a theme's nowrap (flograph issue #135)."""
from __future__ import annotations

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
