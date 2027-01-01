"""Qt's HTML said in fewer bytes (ui/report/compact.py).

A report's web page is Qt's toHtml, and Qt spells out every declaration on
every element: a table cell came to ~480 bytes of style for a word of text.
The pass that shortens it may only drop what a browser ignores and fold
what it reads the same either way — and must leave the text the themes'
`[style*=…]` selectors look for. (Checked against Chromium's computed
styles for every element, under every theme, when it was written; these
pin the rules that made that true.)
"""
import re

import pandas as pd
import pytest

from flograph.ui.report.compact import compact_qt_html

QT_CELL = (
    '<td style=" padding-left:7; padding-right:7; padding-top:3; '
    'padding-bottom:3; border-top:1px; border-right:1px; border-bottom:1px; '
    'border-left:1px; border-top-color:#999999; border-right-color:#999999; '
    'border-bottom-color:#999999; border-left-color:#999999; '
    'border-top-style:solid; border-right-style:solid; '
    'border-bottom-style:solid; border-left-style:solid;">'
    '<p style=" margin-top:0px; margin-bottom:0px; margin-left:0px; '
    'margin-right:0px; -qt-block-indent:0; text-indent:0px;">'
    "<span style=\" font-family:'sans-serif'; font-size:11pt;\">west</span>"
    "</p></td>")


def styles(html):
    return re.findall(r'style="([^"]*)"', html)


class TestACell:
    def test_a_qt_cell_shrinks_to_what_a_browser_reads(self):
        out = compact_qt_html(QT_CELL)
        assert styles(out) == [" padding:3px 7px; border:1px solid #999999;",
                               " margin:0px;",
                               " font-family:'sans-serif'; font-size:11pt;"]
        assert len(out) < len(QT_CELL) / 2.5
        assert "west" in out

    def test_a_padding_without_a_unit_gets_one(self):
        # standards mode throws `6` away, and a data bar's value touched its
        # track; Qt (and so the PDF) reads it as pixels
        out = compact_qt_html('<td style=" padding-left:0; padding-right:6; '
                              'padding-top:0; padding-bottom:0;">x</td>')
        assert styles(out) == [" padding:0 6px 0 0;"]

    def test_three_and_two_value_paddings(self):
        def pad(t, r, b, l):
            return styles(compact_qt_html(
                f'<td style=" padding-left:{l}; padding-right:{r}; '
                f'padding-top:{t}; padding-bottom:{b};">'))[0]
        assert pad(3, 7, 3, 7) == " padding:3px 7px;"
        assert pad(1, 7, 3, 7) == " padding:1px 7px 3px;"

    def test_four_equal_paddings_fold(self):
        out = compact_qt_html('<td style=" padding-left:0; padding-right:0; '
                              'padding-top:0; padding-bottom:0;">x</td>')
        assert styles(out) == [" padding:0;"]

    def test_four_equal_border_colours_fold(self):
        out = compact_qt_html(
            '<td style=" border-top-color:#000000; border-right-color:#000000;'
            ' border-bottom-color:#000000; border-left-color:#000000;">x</td>')
        assert styles(out) == [" border-color:#000000;"]

    def test_a_style_left_empty_is_dropped(self):
        out = compact_qt_html('<p style=" -qt-block-indent:0;">x</p>')
        assert out == "<p>x</p>"


class TestWhatAThemeReads:
    def test_a_quote_keeps_its_margins_as_written(self):
        quote = ('<p style=" margin-top:12px; margin-bottom:12px; '
                 'margin-left:40px; margin-right:40px; -qt-block-indent:0;">')
        out = compact_qt_html(quote)
        assert "margin-left:40px; margin-right:40px" in out

    def test_a_span_s_own_colour_keeps_its_leading_space(self):
        out = compact_qt_html('<span style=" font-weight:700; '
                              'color:#ff0000;">x</span>')
        assert '[style*=" color:"]' and " color:#ff0000;" in out

    def test_a_columns_block_keeps_border_style_none(self):
        table = ('<table style=" border-style:none; margin-top:0px; '
                 'margin-bottom:0px; margin-left:0px; margin-right:0px;">')
        out = compact_qt_html(table)
        assert "border-style:none" in out and "margin:0px" in out


class TestWhenNotToFold:
    def test_unequal_sides_stay(self):
        style = (' margin-top:12px; margin-bottom:0px; margin-left:0px; '
                 'margin-right:0px;')
        assert styles(compact_qt_html(f'<p style="{style}">')) == [style]

    def test_a_shorthand_among_the_sides_blocks_the_fold(self):
        # border-right:1px resets the right colour: moving the colours
        # together past it would change what wins
        style = (' border-top-color:red; border-right:1px; '
                 'border-right-color:red; border-bottom-color:red; '
                 'border-left-color:red;')
        assert styles(compact_qt_html(f'<td style="{style}">')) == [style]

    def test_a_colour_before_its_width_blocks_the_border_fold(self):
        style = (' border-top-color:red; border-top:1px; border-right:1px; '
                 'border-bottom:1px; border-left:1px; border-right-color:red;'
                 ' border-bottom-color:red; border-left-color:red; '
                 'border-top-style:solid; border-right-style:solid; '
                 'border-bottom-style:solid; border-left-style:solid;')
        out = styles(compact_qt_html(f'<td style="{style}">'))[0]
        assert "border:" not in out

    def test_text_indent_stays_when_the_document_indents(self):
        html = ('<p style=" text-indent:20px;">a</p>'
                '<p style=" text-indent:0px;">b</p>')
        assert "text-indent:0px" in compact_qt_html(html)

    def test_text_indent_zero_goes_when_nothing_indents(self):
        assert "text-indent" not in compact_qt_html(
            '<p style=" text-indent:0px;">b</p>')

    def test_a_data_uri_is_not_cut_at_its_semicolon(self):
        style = (' background-image:url(data:image/png;base64,AAAA); '
                 '-qt-x:1;')
        out = compact_qt_html(f'<td style="{style}">')
        assert styles(out) == [" background-image:url("
                               "data:image/png;base64,AAAA);"]

    def test_text_that_looks_like_a_style_is_not_touched(self):
        # Qt writes `"` in text as &quot; — but a style= in an attribute
        # other than a tag's own is not a style either
        html = '<p title="x style=&quot;a&quot;">style="-qt-x:1;"</p>'
        assert compact_qt_html(html) == html


class TestTheWebPage:
    @pytest.fixture(autouse=True)
    def _app(self, qapp):
        pass

    def render(self, monkeypatch, body, frame):
        from flograph.ui.report import render as R
        monkeypatch.setattr(R._Resolver, "_table_style",
                            lambda self, ref: ((), (), ()))
        monkeypatch.setattr(R._Resolver, "_table_totals",
                            lambda self, ref: (None, None))
        return R.render_body(body, lambda ref, port: (frame, None, None),
                             live=True)

    def test_a_report_page_is_much_smaller(self, monkeypatch):
        import flograph.ui.report.compact as C
        from flograph.ui.report.html import report_html
        frame = pd.DataFrame({"a": range(30), "b": list("xyz") * 10})
        rendered = self.render(monkeypatch, "# T\n\n![[T]]\n", frame)
        small = report_html(rendered, "R")
        monkeypatch.setattr(C, "compact_qt_html", lambda html: html)
        big = report_html(rendered, "R")
        assert len(small) < len(big) / 2.5
        assert "-qt-" not in small and "padding-left:7" not in small
        assert "padding:3px 7px" in small

    def test_what_the_themes_select_on_survives(self, monkeypatch):
        from flograph.ui.report.html import report_html
        body = ("> a quote\n\n`code`\n\n```columns\nleft\n---\nright\n"
                "```\n\n![[T]]\n")
        html = report_html(self.render(monkeypatch, body,
                                       pd.DataFrame({"a": [1]})), "R")
        for text in ("margin-left:40px; margin-right:40px",
                     "font-family:'monospace'", "font-family:'sans-serif'",
                     "border-style:none"):
            assert text in html, text


def test_nested_list_does_not_inherit_pre_wrap():
    """Qt's `p, li { white-space: pre-wrap }` inherits into a list nested in
    an item, turning the newlines between its <li> tags into blank lines —
    a nested list's items sat twice as far apart, at any depth. The rule is
    mended where Qt writes it, so no theme has to know."""
    from PySide6.QtGui import QTextDocument
    doc = QTextDocument()
    doc.setMarkdown("- a\n- b\n  - c\n    - d\n")
    out = compact_qt_html(doc.toHtml())
    assert out.count("white-space: pre-wrap") == 1  # Qt's rule, kept
    assert "li > ul, li > ol { white-space: normal; }" in out
    assert out.count("li > ul") == 1  # said once, not once per list


class TestTheFont:
    """Qt writes a general family in quotes, which a browser reads as the
    name of a font nobody has: a page with no theme was in Times New Roman,
    and so was every list under a theme (flograph issue #268)."""

    PAGE = ("<html><head><style type=\"text/css\">\n"
            "p, li { white-space: pre-wrap; }\n</style></head>"
            "<body style=\" font-family:'Segoe UI'; font-size:9pt;\">"
            "<li style=\" font-family:'sans-serif'; font-size:11pt;\">a</li>"
            "</body></html>")

    def test_text_takes_the_pages_font(self):
        out = compact_qt_html(self.PAGE)
        assert (""":where([style*="font-family:'sans-serif'"]) """
                "{ font-family: inherit !important; }") in out
        # what a theme looks for is still there
        assert "<li style=\" font-family:'sans-serif'; font-size:11pt;\">" in out

    def test_the_pages_own_font_gives_way_to_a_users_rule(self):
        # in the body's own style it outranked `body { font-family: … }`
        out = compact_qt_html(self.PAGE)
        assert '<body style=" font-size:9pt;">' in out
        assert "body { font-family: 'Segoe UI', system-ui," in out

    def test_a_page_without_qts_stylesheet_keeps_its_font(self):
        out = compact_qt_html(self.PAGE.replace("pre-wrap", "normal"))
        assert "<body style=\" font-family:'Segoe UI'; font-size:9pt;\">" in out


class TestTheName:
    """What the browser tab says (#270)."""

    LOGO = "<script>var logo = '<svg><title>plotly-logomark</title></svg>'</script>"

    def test_a_title_in_a_script_is_not_the_pages(self):
        from flograph.ui.report.html import _titled
        page = f"<html><head><style></style></head><body>{self.LOGO}</body></html>"
        out = _titled(page, "Sales & costs")
        head, _, body = out.partition("</head>")
        assert "<title>Sales &amp; costs</title>" in head
        assert self.LOGO in body

    def test_a_title_the_page_has_is_replaced(self):
        from flograph.ui.report.html import _titled
        out = _titled("<html><head><title>Old</title></head><body>"
                      f"{self.LOGO}</body></html>", "New")
        assert out.count("<title>New</title>") == 1 and "Old" not in out
        assert self.LOGO in out
