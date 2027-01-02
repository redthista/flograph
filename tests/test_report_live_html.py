"""The web page's live charts and tables (ui/report/live.py).

A report written out as HTML used to be the PDF's document as Qt writes
it: every Plotly chart a photograph, every table a grid nobody could sort
or search. Rendered `live`, the resolver keeps the figure and the frame
beside each picture and table that asked for it (`|live`, `|search`), and
the HTML puts the live one back. Opt-in: an embed that asks for nothing is
exactly what the PDF has.

The paper half must not move at all, so the first tests are about what
does *not* change.
"""
import json
import re

import pandas as pd
import pytest

from flograph.core.report import parse_options
from flograph.core.table_format import parse_rules
from flograph.core.table_html import frame_to_html
from flograph.ui.report import render as R
from flograph.ui.report.html import report_html
from flograph.ui.report.live import make_live

pytestmark = pytest.mark.usefixtures("plain_chart_pictures")


def sales():
    return pd.DataFrame({
        "region": ["north"] * 3 + ["south"] * 3,
        "product": list("abcabc"),
        "revenue": [30, 50, 20, 10, 90, 40]})


def figure():
    go = pytest.importorskip("plotly.graph_objects")
    return go.Figure(go.Bar(x=["a", "b"], y=[1, 2]),
                     layout={"title": {"text": "Bars</b>"}})


def render(body, values, rules=None, monkeypatch=None, live=True):
    rules = rules or {}
    monkeypatch.setattr(R._Resolver, "_table_style",
                        lambda self, ref: (rules.get(ref, ()), (), ()))
    monkeypatch.setattr(R._Resolver, "_table_totals",
                        lambda self, ref: (None, None))
    return R.render_body(body, lambda ref, port: (values[ref], None, None),
                         live=live)


def _plain(rendered) -> str:
    return re.sub("[⁠​]", "", rendered.document.toPlainText())


class TestPaperIsUntouched:
    def test_not_live_keeps_nothing(self, qapp, monkeypatch):
        # asked for, but this render is for paper
        rendered = render("![[T|live]]", {"T": sales()},
                          monkeypatch=monkeypatch, live=False)
        assert rendered.live_charts == {} and rendered.live_tables == []
        assert "fg-table" not in report_html(rendered)

    def test_live_lays_out_the_same_document(self, qapp, monkeypatch):
        body = "# Head\n\n![[T|live]]\n\ntext"
        paper = render(body, {"T": sales()}, monkeypatch=monkeypatch,
                       live=False)
        live = render(body, {"T": sales()}, monkeypatch=monkeypatch)
        assert _plain(paper) == _plain(live)


class TestFlags:
    def test_live_and_search_are_known_flags(self):
        _, options, unknown = parse_options("live|search")
        assert options == {"live": True, "search": True}
        assert unknown == []


class TestLiveTables:
    def test_a_table_becomes_the_browser_table(self, qapp, monkeypatch):
        rendered = render("![[T|search|rows=4]]", {"T": sales()},
                          monkeypatch=monkeypatch)
        html = report_html(rendered)
        assert html.count('class="fg-table"') == 1
        assert 'data-fg-search="1"' in html and "--fg-rows:4" in html
        # the browser table keeps what Qt would have dropped
        assert "<th" in html and "<tbody>" in html
        assert "<script>" in html

    def test_a_live_table_carries_every_row(self, qapp, monkeypatch):
        big = pd.DataFrame({"n": range(120)})
        html = report_html(render("![[T|live]]", {"T": big},
                                  monkeypatch=monkeypatch))
        # paper would cut at 30 with a note; the page scrolls instead
        assert ">119<" in html
        assert "Showing" not in html

    def test_rows_sets_the_height_of_the_scroll_box(self, qapp, monkeypatch):
        big = pd.DataFrame({"n": range(120)})
        html = report_html(render("![[T|live|rows=12]]", {"T": big},
                                  monkeypatch=monkeypatch))
        assert "--fg-rows:12" in html
        assert 'class="fg-table fg-whole"' not in html
        assert ">119<" in html          # every row is there, in the box

    def test_rows_all_is_the_whole_table_with_no_scroll_box(
            self, qapp, monkeypatch):
        big = pd.DataFrame({"n": range(120)})
        rendered = render("![[T|live|rows=all]]", {"T": big},
                          monkeypatch=monkeypatch)
        assert rendered.problems == []
        html = report_html(rendered)
        assert 'class="fg-table fg-whole"' in html
        assert "--fg-rows" not in html.split('class="fg-table')[1][:80]
        assert ">119<" in html

    def test_rows_all_on_paper_is_every_row_not_thirty(
            self, qapp, monkeypatch):
        big = pd.DataFrame({"n": range(120)})
        rendered = render("![[T|rows=all]]", {"T": big},
                          monkeypatch=monkeypatch, live=False)
        text = rendered.document.toPlainText()
        assert "119" in text and "Showing" not in text

    def test_totals_are_pinned_while_the_box_scrolls(self):
        """Measured in QtWebEngine on the demo: scrolled 281px, a top total
        sits flush under the headings; scrolled 182px, a bottom total
        flush on the box's bottom edge (see the commit)."""
        from flograph.ui.report.live import LIVE_CSS, LIVE_JS
        assert "function pinTotals" in LIVE_JS and "pinTotals(table)" in LIVE_JS
        assert "tr.fg-pin-bottom > td { bottom: 0; }" in LIVE_CSS
        assert "top: var(--fg-head-h, 0px);" in LIVE_CSS

    def test_a_row_count_that_is_neither_says_so(self, qapp, monkeypatch):
        rendered = render("![[T|live|rows=lots]]", {"T": sales()},
                          monkeypatch=monkeypatch)
        assert any("or all" in p for p in rendered.problems)

    def test_a_plain_embed_keeps_the_paper_table(self, qapp, monkeypatch):
        html = report_html(render("![[T]]", {"T": sales()},
                                  monkeypatch=monkeypatch))
        assert 'class="fg-table"' not in html
        assert "<script>" not in html

    def test_groups_are_tagged_and_folded_ones_kept(self):
        rules = parse_rules("total sum\ngroup region closed\n"
                            "subtotal below")
        html = frame_to_html(sales(), rules, live=True)
        assert html.count('data-fg-kind="group"') == 2
        assert html.count('data-fg-folded="1"') == 2
        # folded on the card, but the page needs the rows to unfold them
        assert ">90<" in html
        assert 'data-fg-kind="total"' in html
        assert 'data-fg-kind="subtotal" data-fg-level="0"' in html

    def test_a_styled_cell_is_not_boxed_in_the_browser(self):
        """Paper restates the grid line on a styled cell because Qt drops
        it; the browser has no grid, so the line would box only the cells a
        rule touched."""
        rules = parse_rules("revenue < 25 => fg red, icon ▼ red right")
        live = frame_to_html(sales(), rules, live=True)
        paper = frame_to_html(sales(), rules)
        assert "color:" in live and "1px solid #999" not in live
        assert "1px solid #999" in paper

    def test_paper_table_is_unchanged_by_the_live_option(self):
        rules = parse_rules("total sum\ngroup region")
        assert "data-fg" not in frame_to_html(sales(), rules)

    def test_a_table_in_columns_replaces_only_itself(self, qapp,
                                                     monkeypatch):
        body = "```columns\n![[T|live]]\n---\nbeside\n```\n"
        html = report_html(render(body, {"T": sales()},
                                  monkeypatch=monkeypatch))
        assert html.count('class="fg-table"') == 1
        assert "beside" in html     # the column layout survived


HEADED = '''jan, feb, mar heading "2024 › Q1" sum
apr, q2_total heading "2024 › Q2" folded keep q2_total'''


def months():
    return pd.DataFrame({"region": ["N", "S"], "jan": [1, 2], "feb": [3, 4],
                         "mar": [5, 6], "apr": [7, 8], "q2_total": [7, 8]})


class TestLiveHeadings:
    """Column headings fold in the page: every column any fold state shows
    is written, with a description the script lays out (measured in
    QtWebEngine on the demo's tables — see the commit)."""

    def meta(self, html):
        import html as h
        found = re.search(r'data-fg-bands="([^"]*)"', html)
        return json.loads(h.unescape(found.group(1))) if found else None

    def test_every_column_any_fold_shows_is_written(self):
        live = frame_to_html(months(), parse_rules(HEADED), live=True)
        heads = re.findall(r"<th[^>]*>([^<]*)</th>", live)
        # 2024's stub, Q1's sum, then the members; q2_total is Q2's face
        assert heads == ["region", "⋯", "sum", "jan", "feb", "mar", "apr",
                         "q2_total"]
        # Q1's sum is worked out: 1 + 3 + 5
        assert ">9<" in live

    def test_the_headings_are_described_for_the_page(self):
        meta = self.meta(frame_to_html(months(), parse_rules(HEADED),
                                       live=True))
        assert [h["label"] for h in meta["heads"]] == ["2024", "Q1", "Q2"]
        assert [h["folded"] for h in meta["heads"]] == [False, False, True]
        assert [h["parent"] for h in meta["heads"]] == [-1, 0, 0]
        cols = meta["cols"]
        assert cols[0] == {"chain": [], "face": -1, "pure": False}
        assert cols[1] == {"chain": [0], "face": 0, "pure": True}   # stub
        assert cols[2] == {"chain": [0, 1], "face": 1, "pure": True}  # sum
        # the kept column is both a member and the folded face
        assert cols[-1] == {"chain": [0, 2], "face": 2, "pure": False}

    def test_paper_keeps_its_one_laid_out_state(self):
        paper = frame_to_html(months(), parse_rules(HEADED))
        assert "data-fg-bands" not in paper
        assert re.findall(r"<th[^>]*>([^<]*)</th>", paper) == [
            "region", "2024", "Q1", "Q2", "jan", "feb", "mar", "q2_total"]

    def test_the_page_script_lays_the_headings_out(self):
        from flograph.ui.report.live import LIVE_CSS, LIVE_JS
        assert "function setupBands" in LIVE_JS
        assert "fgFoldColumns" in LIVE_JS
        assert "th.fg-band" in LIVE_CSS


class TestTableSpan:
    def test_innermost_table_around_the_marker(self):
        marker = R.table_marker(0)
        inner = f"<table><tr><td>{marker}x</td></tr></table>"
        html = f"<table><tr><td>{inner}</td><td>y</td></tr></table>"
        start, end = R._table_span(html, marker)
        assert html[start:end] == inner

    def test_a_bar_inside_the_table_does_not_end_it(self):
        marker = R.table_marker(0)
        html = (f"<table><tr><th>{marker}h</th></tr><tr><td>"
                "<table><tr><td>bar</td></tr></table></td></tr></table>")
        assert R._table_span(html, marker) == (0, len(html))

    def test_no_marker(self):
        assert R._table_span("<table></table>", R.table_marker(3)) is None


class TestLiveCharts:
    def test_a_plotly_chart_is_kept_beside_its_picture(self, qapp,
                                                       monkeypatch):
        rendered = render("![[C|live]]", {"C": figure()},
                          monkeypatch=monkeypatch)
        assert list(rendered.live_charts) == [0]
        html = report_html(rendered, plotly_src="plotly.js")
        assert 'class="fg-chart"' in html
        # the picture is still there, inlined, as the fallback
        box = re.search(r'<div class="fg-chart".*?</div>', html, re.S).group(0)
        assert 'src="data:image/png' in box
        assert '<script src="plotly.js"></script>' in html
        # a "</b>" in a title must not end the script element
        data = re.search(r'id="fg-fig-0">(.*?)</script>', html, re.S).group(1)
        assert json.loads(data)["layout"]["title"]["text"] == "Bars</b>"

    @pytest.mark.parametrize("trace", ["Scattermap", "Densitymap"])
    def test_a_tile_map_stays_a_picture(self, qapp, monkeypatch, trace):
        """Tiles come from a tile server; the page may fetch nothing."""
        go = pytest.importorskip("plotly.graph_objects")
        rendered = render("![[M|live]]", {"M": go.Figure(getattr(go, trace)())},
                          monkeypatch=monkeypatch)
        assert rendered.live_charts == {}

    def test_a_geo_map_is_live_with_its_outlines_in_the_page(
            self, qapp, monkeypatch):
        go = pytest.importorskip("plotly.graph_objects")
        fig = go.Figure(go.Choropleth(locations=["FRA", "DEU"], z=[1, 2]))
        rendered = render("![[M|live]]", {"M": fig}, monkeypatch=monkeypatch)
        assert rendered.live_charts[0]["outlines"] == ["world_110m"]
        html = report_html(rendered, plotly_src="plotly.js")
        assert 'G["world_110m"]=' in html
        assert "flograph-map-outlines/" in html

    def test_outlines_not_installed_is_a_problem_naming_the_fix(
            self, qapp, monkeypatch, tmp_path):
        go = pytest.importorskip("plotly.graph_objects")
        from flograph import weblibs
        monkeypatch.setattr(weblibs, "store_dir", lambda: tmp_path)
        fig = go.Figure(go.Choropleth(locations=["FRA"], z=[1]),
                        layout={"geo": {"resolution": 50}})
        rendered = render("![[M|live]]", {"M": fig}, monkeypatch=monkeypatch)
        assert rendered.live_charts == {}
        assert any("Web Libraries" in p for p in rendered.problems)

    def test_a_saved_live_page_references_nothing_outside_itself(
            self, qapp, monkeypatch):
        html = report_html(render("![[C|live]]\n\n![[T|search]]",
                                  {"C": figure(), "T": sales()},
                                  monkeypatch=monkeypatch))
        page = re.sub(r"<script>/\*\*.*?</script>", "", html, flags=re.S)
        assert "fg-chart" in page
        assert not re.search(r'(?:src|href)="(?:https?:)?//', page)
        assert "@import" not in page and "url(http" not in page

    @pytest.mark.parametrize("option", ["height=150", "ratio=4:1"])
    def test_an_asked_for_shape_outranks_the_theme(self, qapp, monkeypatch,
                                                   option):
        # every starter theme forces `aspect-ratio: var(--chart-shape)
        # !important` on a chart box, which undid `height=` on a live one
        rendered = render(f"![[C|{option}|live]]", {"C": figure()},
                          monkeypatch=monkeypatch)
        html = report_html(rendered, plotly_src="plotly.js")
        box = re.search(r'<div class="fg-chart fg-shaped"[^>]*>', html).group(0)
        w, h = map(int, re.search(r"--fg-shape:(\d+) / (\d+)", box).groups())
        image = rendered.images[0]
        assert (w, h) == (image.width(), image.height())
        assert w / h > 3        # letterbox, not the default shape
        assert ".fg-chart.fg-shaped.fg-shaped:not(.fg-full)" in html

    def test_a_chart_with_no_shape_takes_the_theme_s(self, qapp,
                                                     monkeypatch):
        rendered = render("![[C|live]]", {"C": figure()},
                          monkeypatch=monkeypatch)
        html = report_html(rendered, plotly_src="plotly.js")
        assert "fg-shaped\"" not in html and "--fg-shape:" not in html

    def test_a_plain_chart_stays_a_picture(self, qapp, monkeypatch):
        rendered = render("![[C]]", {"C": figure()},
                          monkeypatch=monkeypatch)
        assert rendered.live_charts == {}
        # and nothing live on the page means no Plotly in the file
        html = report_html(rendered)
        assert "fg-chart" not in html and len(html) < 1_000_000

    def test_plotly_is_inlined_once_for_a_file_you_keep(self, qapp,
                                                        monkeypatch):
        html = report_html(render("![[C|live]]\n\n![[C|live]]",
                                  {"C": figure()},
                                  monkeypatch=monkeypatch))
        assert html.count('class="fg-chart"') == 2
        # one copy of plotly.js, not one per chart
        assert html.count("Plotly.newPlot") <= 2
        assert len(html) < 2 * 4_000_000 + 500_000


class TestLiveThemes:
    def test_the_live_themes_are_offered(self):
        from flograph.ui.report.html import CSS_TEMPLATES
        for name in ("Compact", "Dashboard", "Midnight"):
            assert name in CSS_TEMPLATES
        # the old three are still there, in their old order, first
        assert list(CSS_TEMPLATES)[:3] == ["Clean", "Editorial", "Slate"]

    @pytest.mark.parametrize("name", ["Compact", "Dashboard", "Midnight"])
    def test_a_live_theme_themes_the_charts_too(self, name):
        from flograph.ui.report.css_themes import LIVE_THEMES
        css = LIVE_THEMES[name]
        for var in ("--fg-chart-paper", "--fg-chart-ink", "--fg-chart-grid",
                    "--fg-chart-font", "--chart-shape"):
            assert var + ":" in css
        # a data bar is a table inside a cell: only the outer cells are styled
        assert ".flograph-table > tbody > tr > td" in css
        assert css.count("{") == css.count("}")

    def test_a_grouped_table_has_expand_and_collapse_all(self):
        """Clicked in QtWebEngine on the demo's nested table: 21 of 57 rows
        at the start, 57 expanded, 5 collapsed (see the commit); here,
        only that the pieces are wired."""
        from flograph.ui.report.live import LIVE_CSS, LIVE_JS
        assert '"Expand all"' in LIVE_JS and '"Collapse all"' in LIVE_JS
        # grouped rows, folding column headings, or both
        assert "if (grouped || banded) {" in LIVE_JS
        assert ".fg-bar .fg-tools" in LIVE_CSS

    def test_a_live_chart_has_a_full_screen_button(self):
        """Clicked in a real browser engine it was measured filling the
        viewport and redrawing to it, and Esc put it back (see the commit);
        here, only that the pieces are wired."""
        from flograph.ui.report.live import LIVE_CSS, LIVE_JS
        assert "modeBarButtonsToAdd" in LIVE_JS and "toggleFull(box)" in LIVE_JS
        assert "requestFullscreen" in LIVE_JS and '"Escape"' in LIVE_JS
        assert ".fg-chart.fg-full" in LIVE_CSS

    def test_the_page_script_reads_the_chart_variables(self):
        from flograph.ui.report.live import LIVE_JS
        for var in ("--fg-chart-paper", "--fg-chart-plot", "--fg-chart-ink",
                    "--fg-chart-grid", "--fg-chart-font"):
            assert var in LIVE_JS


def _themed(layout, traces, **variables):
    """The layout a live chart is drawn with, where the page's theme sets
    these --fg-chart- variables: the script's own code, run by Qt."""
    import json

    from PySide6.QtQml import QJSEngine

    from flograph.ui.report.live import LIVE_JS
    start = LIVE_JS.index("  var GROUNDS = ")
    code = LIVE_JS[start:LIVE_JS.index("  // ---- full screen", start)]
    engine = QJSEngine()
    theme = {f"--fg-chart-{name}": value for name, value in variables.items()}
    done = engine.evaluate(
        f"(function () {{ var theme = {json.dumps(theme)};"
        "function getComputedStyle() { return {getPropertyValue:"
        " function (name) { return theme[name] || ''; }}; }"
        f"{code}; return JSON.stringify(themed(null, {json.dumps(layout)},"
        f" {json.dumps(traces)})); }})()")
    assert not done.isError(), done.toString()
    return json.loads(done.toString())


class TestChartsWithAGroundOfTheirOwn:
    """A radar stood on a white disc in a dark theme (#283)."""

    DARK = {"plot": "#111830", "paper": "#111830", "grid": "#1f2a4a",
            "ink": "#b9c4e2"}

    @pytest.mark.parametrize("trace,key,axes", [
        ({"type": "scatterpolar"}, "polar", ("radialaxis", "angularaxis")),
        ({"type": "barpolar", "subplot": "polar2"}, "polar2",
         ("radialaxis", "angularaxis")),
        ({"type": "scatterternary"}, "ternary", ("aaxis", "baxis", "caxis")),
        ({"type": "scatter3d"}, "scene", ("xaxis", "yaxis", "zaxis")),
        ({"type": "surface", "scene": "scene2"}, "scene2",
         ("xaxis", "yaxis", "zaxis")),
    ])
    def test_it_takes_the_theme_s(self, trace, key, axes):
        layout = _themed({}, [trace], **self.DARK)
        assert layout[key]["bgcolor"] == "#111830"
        for axis in axes:
            assert layout[key][axis]["gridcolor"] == "#1f2a4a"
        if key.startswith("scene"):
            assert layout[key]["xaxis"]["backgroundcolor"] == "#111830"

    def test_a_colour_set_in_the_chart_stays(self):
        layout = _themed(
            {"polar": {"bgcolor": "#ffeecc", "radialaxis": {
                "gridcolor": "red", "range": [0, 5]}}},
            [{"type": "scatterpolar"}], **self.DARK)
        assert layout["polar"]["bgcolor"] == "#ffeecc"
        assert layout["polar"]["radialaxis"] == {
            "gridcolor": "red", "linecolor": "#1f2a4a", "range": [0, 5]}
        assert layout["polar"]["angularaxis"]["gridcolor"] == "#1f2a4a"

    def test_no_theme_or_another_kind_of_chart_is_left_alone(self):
        assert "polar" not in _themed({}, [{"type": "scatterpolar"}])
        bars = _themed({}, [{"type": "bar"}, {"type": "choropleth"}, {}],
                       **self.DARK)
        assert not {"polar", "ternary", "scene", "smith"} & set(bars)


def test_make_live_leaves_a_plain_report_alone():
    class Nothing:
        live_charts = {}
        live_tables = []
    assert make_live("<html><body>x</body></html>", Nothing()) \
        == "<html><body>x</body></html>"
