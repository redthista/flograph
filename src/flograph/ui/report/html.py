"""A rendered report as one self-contained HTML file.

What this is for: a report *card* has no page, so it has no toolbar, so
until now there was no way to get one in front of anyone who isn't looking
at the canvas. "Open in Browser" is that way, and it is the same deal
webview nodes already get (ui/browser.py) — a full screen, find-in-page,
zoom, print, and a URL you can leave open beside the app.

The one thing that has to happen here is the pictures. A rendered report
holds its images as *document resources* under an "embed:N" URL, which
means nothing at all outside this process: written out as-is, every chart
in the file would be a broken-image icon. So they are inlined as data URIs,
which also makes the file one thing you can mail rather than a page plus a
folder.

This is not the Jinja/CSS export shelved as flograph issue #23. That
one owns the *layout* — real page rules, running elements. This
takes Qt's own HTML as it comes and only fixes the images, which is why it
fits in a page and needs no template. The one piece of item 8 that did not
need the template — live Plotly, and tables that sort, fold and search — is
live.py, spliced in afterwards.
"""
from __future__ import annotations

import base64
import re

from .export import READ_ANCHOR
from .render import PAPER_LINK

#: Qt writes its images as <img src="embed:0" ...>. Matched with the quotes
#: so that replacing index 1 cannot also hit the start of index 10.
_SRC = 'src="{}"'


# Starter styles are deliberately ordinary browser CSS. They are inserted
# into the page's custom stylesheet, so a user can edit the result rather
# than being locked into a theme.
CSS_TEMPLATES = {
    "Clean": """body {
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  line-height: 1.5;
  color: #1f2937;
  background: #f3f4f6;
}
:root { --fg-accent: #2563eb; }
body > * { max-width: 100%; }
h1, h2, h3 { color: #111827; }
h1 { border-bottom: 2px solid #2563eb; padding-bottom: 0.3em; }
h2 { margin-top: 1.6em; color: #1d4ed8; }
table { width: 100%; margin: 1.2em 0; }
table thead,
table thead tr,
table thead th,
table thead td {
  background-color: #1d4ed8 !important;
  color: #ffffff !important;
}
.flograph-table thead th *, .flograph-table thead td *,
table thead td p, table thead td span {
  color: #ffffff !important;
  background-color: #1d4ed8 !important;
}
.flograph-table tr:nth-child(even) { background: #eff6ff; }
.flograph-table > thead > tr > th, .flograph-table > tbody > tr > td {
  padding: 3px 9px;
}
/* a plain table keeps Qt's own spacing between cells: little padding */
table[cellspacing="2"] > thead > tr > td, table[cellspacing="2"] > tbody > tr > td {
  padding: 1px 6px;
}
img { display: block; margin: 1.5em auto; }
/* an icon in a table cell stays on its value's line */
td img, th img { display: inline; margin: 0; }
/* the web layout: sidebar, top bar, tabs, sections that fold */
:root {
  --fg-nav-line: #e5e7eb; --fg-nav-hover: #eff6ff; --fg-nav-bg: #ffffff;
}
.fg-side { background: #f9fafb; }
.fg-top { border-bottom: 2px solid #2563eb; }
details.fg-details { background: #ffffff; }
details.fg-details > summary { color: #1d4ed8; }
.fg-tabbar > button.fg-on { color: #1d4ed8; }
""",
    "Editorial": """body {
  font-family: Georgia, "Times New Roman", serif;
  line-height: 1.65;
  color: #292524;
  background: #fafaf9;
}
:root { --fg-accent: #a16207; }
h1, h2, h3 { font-family: system-ui, sans-serif; color: #292524; }
h1 { font-size: 2.2em; letter-spacing: -0.02em; }
h2 { margin-top: 2em; border-bottom: 1px solid #d6d3d1; padding-bottom: 0.2em; }
blockquote { border-left: 4px solid #a16207; background: #fefce8; padding: 0.7em 1em; }
table { width: 100%; margin: 1.5em 0; }
table thead,
table thead tr,
table thead th,
table thead td {
  background-color: #44403c !important;
  color: #ffffff !important;
}
.flograph-table thead th *, .flograph-table thead td *,
table thead td p, table thead td span {
  color: #ffffff !important;
  background-color: #44403c !important;
}
.flograph-table tr:nth-child(even) { background: #f5f5f4; }
.flograph-table > thead > tr > th, .flograph-table > tbody > tr > td {
  padding: 3px 10px;
}
/* a plain table keeps Qt's own spacing between cells: little padding */
table[cellspacing="2"] > thead > tr > td, table[cellspacing="2"] > tbody > tr > td {
  padding: 1px 6px;
}
img { display: block; margin: 2em auto; }
/* an icon in a table cell stays on its value's line */
td img, th img { display: inline; margin: 0; }
/* the web layout: warm bars, sections as margin notes, small-caps tabs */
:root {
  --fg-nav-bg: #fafaf9; --fg-nav-ink: #292524; --fg-nav-muted: #78716c;
  --fg-nav-line: #e7e5e4; --fg-nav-hover: #fef9c3;
}
.fg-top-title { font-family: Georgia, "Times New Roman", serif; font-size: 16px; }
.fg-tabbar > button { font-variant: small-caps; letter-spacing: 0.05em; }
.fg-tabbar > button.fg-on { color: #a16207; }
details.fg-details {
  border: 0; border-left: 3px solid #a16207; border-radius: 0; background: #fefce8;
}
details.fg-details > summary { font-family: system-ui, sans-serif; }
details.fg-details[open] > summary { border-bottom: 0; }
.fg-pager a { border-radius: 0; border-width: 0 0 2px; border-color: #a16207; }
""",
    "Slate": """body {
  font-family: Inter, system-ui, sans-serif;
  line-height: 1.5;
  color: #e2e8f0;
  background: #0f172a;
}
:root {
  --fg-accent: #38bdf8; --fg-nav-bg: #111c33; --fg-nav-ink: #e2e8f0;
  --fg-nav-muted: #94a3b8; --fg-nav-line: #1e293b;
  --fg-nav-hover: rgba(56, 189, 248, 0.1);
}
h1, h2, h3 { color: #f8fafc; }
h1 { border-bottom: 2px solid #38bdf8; padding-bottom: 0.3em; }
h2 { color: #7dd3fc; margin-top: 1.6em; }
a { color: #67e8f9; }
blockquote { color: #fde68a; border-left-color: #f59e0b; }
table { width: 100%; margin: 1.2em 0; }
.flograph-table { background: #1e293b; }
table thead,
table thead tr,
table thead th,
table thead td {
  background-color: #0369a1 !important;
  color: #ffffff !important;
}
.flograph-table thead th *, .flograph-table thead td *,
table thead td p, table thead td span {
  color: #ffffff !important;
  background-color: #0369a1 !important;
}
/* Body cells are white with dark words, striped — except where a rule
   coloured the cell: a scale, a highlight, a group or total row (a
   `bgcolor` from Qt, an inline background in a live table), or `fg red`
   (`color:` inline in a live table, on the cell's span from Qt). */
table > tbody > tr > td:not([bgcolor]):not([style*="background"]) {
  background-color: #ffffff !important;
}
table > tbody > tr:nth-child(even) > td:not([bgcolor]):not([style*="background"]) {
  background-color: #f1f5f9 !important;
}
table tbody td:not([style^="color:"]):not([style*=";color:"]):not([style*=" color:"]),
table tbody td:not([style^="color:"]):not([style*=";color:"]):not([style*=" color:"])
  *:not([style*="color:"]) {
  color: #1f2937 !important;
}
/* A plain table's data bar is a small table in the cell: its cells take
   the row's colour; only the track itself has a light background. */
table table > tbody > tr > td:not([bgcolor]):not([style*="background"]) {
  background-color: transparent !important;
}
.flograph-table tr:nth-child(even) { background: #273449; }
.flograph-table > thead > tr > th, .flograph-table > tbody > tr > td {
  padding: 3px 9px;
}
/* a plain table keeps Qt's own spacing between cells: little padding */
table[cellspacing="2"] > thead > tr > td, table[cellspacing="2"] > tbody > tr > td {
  padding: 1px 6px;
}
/* a ```columns block is layout, not a table of data: no white cells */
table[style*="border-style:none"] > tbody > tr > td {
  background-color: transparent !important;
}
table[style*="border-style:none"] > tbody > tr > td > p,
table[style*="border-style:none"] > tbody > tr > td > p *,
table[style*="border-style:none"] > tbody > tr > td > h1 *,
table[style*="border-style:none"] > tbody > tr > td > h2 *,
table[style*="border-style:none"] > tbody > tr > td > h3 * {
  color: #e2e8f0 !important;
}
/* the web layout: panels in the page's own blues */
details.fg-details { background: #111c33; }
details.fg-details[open] > summary { background: #16233f; }
.fg-tabbar > button.fg-on { color: #7dd3fc; }
.fg-drop { box-shadow: 0 16px 40px rgba(0, 0, 0, 0.5); }
""",
}

# The themes made for live pages — compact, and aware of the live charts
# and tables. Kept in their own module: they are long, and they are about
# Qt's markup in a way the three above are not.
from .css_themes import COMPACT_CELLS, LIVE_THEMES, on_paper  # noqa: E402
for _name in ("Clean", "Editorial", "Slate"):
    CSS_TEMPLATES[_name] += COMPACT_CELLS
CSS_TEMPLATES.update(LIVE_THEMES)


def _data_uri(payload: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(payload).decode('ascii')}"


def _animation_mime(payload: bytes) -> "str | None":
    """The type of an encoded animation, from its first bytes.

    Only the two formats the Image node treats as animated, because those
    are the only ones that reach here — anything else was rasterised to a
    QImage long before this point.
    """
    if payload[:3] == b"GIF":
        return "image/gif"
    if payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "image/webp"
    return None


def _image_uri(image) -> "str | None":
    """One QImage as a PNG data URI. PNG rather than JPEG: a report's
    pictures are charts and tables, where a compression artefact around a
    thin line is exactly what you would notice."""
    from PySide6.QtCore import QBuffer

    # QBuffer's *own* byte array, not one passed to the constructor: a
    # QByteArray handed in is a Python temporary, and the buffer keeps a
    # pointer to it after it has been collected — which segfaults rather
    # than failing.
    buffer = QBuffer()
    buffer.open(QBuffer.WriteOnly)
    try:
        if not image.save(buffer, "PNG"):
            return None
        return _data_uri(bytes(buffer.data()), "image/png")
    finally:
        buffer.close()


def page_style(setup) -> str:
    """CSS that puts the report on the paper it was set up for.

    Not the Jinja/CSS export shelved as flograph issue #23 — that
    one owns the layout and can do running headers and counters.
    This is the cheap half: the same page size and margins, so what the
    browser prints lands on the paper the PDF does, with a chart sized for
    the page the same fraction of the width in both.

    `@page` also makes the browser's own Print produce the right paper,
    which is the one thing this export can offer that the PDF cannot: a
    page break that avoids splitting a chart (`break-inside: avoid`), the
    half of A3 Qt has no answer for.

    On screen the body fills the window. Held to the paper's text column it
    sat as a narrow strip in the middle of a wide preview, and the Web
    preview exists to be the other target — the Pages preview is the one
    that looks like paper. Printed, it is the paper's width again: `@page`
    sets the margins and the body takes what is between them.
    """
    from flograph.core.page_setup import page_css
    return f"""
{page_css(setup)}
/* the paper between its margins (WIDE_JS) */
:root {{ --fg-paper: {setup.body_mm()[0] * 96 / 25.4:.0f}px; }}
body {{
  margin: 0;
  padding: var(--fg-pad, 24px 32px);
  background: #ffffff;
  color: #111111;
}}
img {{ max-width: 100%; height: auto; }}
table {{ border-collapse: collapse; }}
@media print {{
  body {{ padding: 0; }}
  /* What the Qt export cannot express: keep a chart whole. */
  img, table, pre, blockquote {{ break-inside: avoid; page-break-inside: avoid; }}
  h1, h2, h3 {{ break-after: avoid; page-break-after: avoid; }}
}}
"""


def report_html(rendered, title: str = "", setup=None,
                auto_refresh: bool = False, custom_css: str = "",
                plotly_src: "str | None" = None, web=None) -> str:
    """`rendered` as a standalone HTML document.

    An animation is written out as the file it arrived as, so a GIF that
    moves on the canvas moves in the browser too — the QImage beside it is
    only ever the poster frame, which is all paper can take.

    `setup` puts it on the same paper as the PDF (see page_style); without
    one the page is Qt's own HTML at whatever width the window is.
    `auto_refresh` is for the throwaway copy behind Open in Browser only.

    A report rendered `live` gets its live charts and tables back here
    (see live.py) — before the pictures are inlined, since a chart's
    picture is found by its `embed:N` address and stays as its fallback.
    `plotly_src` is live.make_live's: None inlines Plotly.

    `web` is the page's WebSettings (core.web_layout): its sidebar, top bar
    and width, and the `:::` blocks built — see web_layout.py. Laid on
    after the paper's styles and before the page's own CSS, so a theme can
    restyle all of it.
    """
    from .compact import compact_qt_html
    from .live import make_live, size_tables
    from .settle import hold
    html = hold(compact_qt_html(rendered.document.toHtml()))
    html = make_live(html, rendered, plotly_src)
    html = size_tables(html, rendered)
    html = web_buttons(html)
    html = _links_as_styled(html)
    html = _ending_with(html, getattr(rendered, "read_line", ""))
    for index, image in enumerate(rendered.images):
        payload = rendered.animations.get(index)
        mime = _animation_mime(payload) if payload else None
        uri = _data_uri(payload, mime) if mime else _image_uri(image)
        if uri is None:
            continue
        html = html.replace(_SRC.format(f"embed:{index}"), _SRC.format(uri))
    if setup is not None:
        html = _styled(html, page_style(setup))
        if "<table" in html:
            html = _styled(html, WIDE_CSS, f"<script>{WIDE_JS}</script>")
    from flograph.core.web_layout import WebSettings
    from .web_layout import apply_layout, icon_link
    # the page's front matter wins over its Web Layout settings
    web = (web or WebSettings()).with_front_matter(
        getattr(rendered, "front_matter", None) or {})
    html = apply_layout(html, rendered, web, web.heading or web.title or title)
    if web.icon:
        html = _styled(html, "", head_extra=icon_link(web.icon))
    title = web.title or title
    html = _styled(html, PHONE_CSS, head_extra=VIEWPORT)
    if custom_css:
        html = _styled(html, custom_css + on_paper(custom_css))
    if auto_refresh:
        html = _styled(html, "", head_extra=_AUTO_REFRESH)
    return _titled(html, title)


#: A table wider than the paper is printed smaller, its words wrapped; it was
#: cut off at the paper's edge. Measured as the page goes to the printer, in
#: the page's own letters, whatever theme it has. `--fg-paper` is page_style's.
WIDE_CSS = """
.fg-printed .flograph-table > thead > tr > th,
.fg-printed .flograph-table > tbody > tr > td { white-space: normal; }
.fg-printed .flograph-table > tbody > tr > td[nowrap] { white-space: nowrap; }
.fg-printed .fg-tab, .fg-printed .fg-page { display: block !important; }
.fg-printed { --fg-pad: 0px; }                   /* as page_style prints */
"""

WIDE_JS = r"""
(function () {
  "use strict";
  var LAYOUT = '[style*="border-style:none"]';     // a ```columns block
  var root = document.documentElement;
  function boxes() {
    return Array.prototype.filter.call(
      document.querySelectorAll("table:not(" + LAYOUT + ")"),
      function (t) { return !t.parentElement.closest("table:not(" + LAYOUT + ")"); }
    ).map(function (t) { return t.closest(".fg-table") || t; });
  }
  function inside(el) {
    var css = getComputedStyle(el);
    return el.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight);
  }
  function room(box) {
    var cell = box.parentElement.closest("td");
    if (!cell) return inside(box.parentElement);
    var columns = cell.closest("table");
    return inside(columns.parentElement) * cell.offsetWidth / columns.offsetWidth
           - cell.offsetWidth + inside(cell);
  }
  function need(box) {
    var table = box.matches("table") ? box : box.querySelector("table");
    var was = table.style.width;
    var round = box === table ? 0
                : box.offsetWidth - box.querySelector(".fg-scroll").offsetWidth;
    table.style.width = "min-content";
    var width = table.offsetWidth + round;
    table.style.width = was;
    return width;
  }
  addEventListener("beforeprint", function () {
    var paper = getComputedStyle(root).getPropertyValue("--fg-paper").trim();
    var body = document.body, was = body.style.cssText, all = boxes();
    root.classList.add("fg-printed");
    // the page as wide as the paper, and its tables out of the way
    body.style.cssText += ";box-sizing:border-box!important;width:" + paper
      + "!important;min-width:0!important;max-width:none!important";
    all.forEach(function (box) { box.style.display = "none"; });
    var rooms = all.map(room);
    all.forEach(function (box) { box.style.display = ""; });
    var needs = all.map(need);
    body.style.cssText = was;
    all.forEach(function (box, i) {
      if (rooms[i] > 0 && needs[i] > rooms[i]) box.style.zoom = rooms[i] / needs[i];
    });
  });
  addEventListener("afterprint", function () {
    root.classList.remove("fg-printed");
    boxes().forEach(function (box) { box.style.zoom = ""; });
  });
})();
"""


#: Without it a phone lays a page out some 980 px wide and shows it shrunk.
VIEWPORT = '<meta name="viewport" content="width=device-width, initial-scale=1">'

#: A report on a phone, or in a window as narrow. It stands before the page's
#: own CSS, like the rest, but a page's theme is a copy from the day it was
#: picked and most of them know no narrow screen, so `html body` outranks the
#: margins they give the page.
PHONE_CSS = """
@media screen and (max-width: 640px) {
  html body { padding-left: 14px !important; padding-right: 14px !important; }
  body { overflow-wrap: break-word; }
  /* no sidebar's button beside the text: it goes above it */
  html.fg-has-side:not(.fg-has-top):not(.fg-side-on) body {
    padding-left: 14px !important; padding-top: 54px !important;
  }
  /* a ```columns block: one under another */
  table[style*="border-style:none"], table[style*="border-style:none"] > tbody,
  table[style*="border-style:none"] > tbody > tr,
  table[style*="border-style:none"] > tbody > tr > td {
    display: block; width: auto !important; box-sizing: border-box;
  }
  html body table[style*="border-style:none"] > tbody > tr > td {
    padding: 0 !important;
  }
  html body table[style*="border-style:none"] > tbody > tr > td + td {
    padding-top: 12px !important; border-left: 0 !important;
  }
  p[style*="margin-left:40px; margin-right:40px"] {
    margin-left: 10px !important; margin-right: 0 !important;
  }
  /* wider than the screen: it scrolls by itself, not the page with it */
  table[cellspacing="2"]:not([style*="border-style:none"]) {
    display: block; width: fit-content; max-width: 100%; overflow-x: auto;
  }
  pre { overflow-x: auto; }
  .fg-top { gap: 8px; padding: 0 10px; }
  .fg-top-title { max-width: 46vw; }
  .fg-top-links.fg-has-menus { overflow-x: auto; overflow-y: hidden; }
  .fg-drop { position: fixed; top: var(--fg-top-h); left: 8px; right: 8px; }
}
"""


#: An Action Button in a report, as the Web preview draws it. Only the
#: app's preview ever has one (render._Resolver._button), so no file anyone
#: keeps carries it. In the accent a web layout sets, so a theme that
#: recolours the page recolours its buttons too.
BUTTON_CSS = """
a.fg-button {
  display: inline-block; padding: .45em 1.15em; border-radius: 8px;
  background: var(--fg-accent, #7c6cf6); color: #ffffff !important;
  font-weight: 600; text-decoration: none !important; cursor: pointer;
  box-shadow: 0 1px 2px rgba(0, 0, 0, .18); user-select: none;
}
a.fg-button:hover { filter: brightness(1.08); }
a.fg-button:active { transform: translateY(1px); }
@media print { a.fg-button { display: none; } }
"""

_BUTTON_RE = re.compile(r'<a\b[^>]*\bhref="(flograph-button:[^"]*)"[^>]*>(.*?)</a>',
                        re.IGNORECASE | re.DOTALL)


def web_buttons(html: str) -> str:
    """Each button link Qt wrote — an anchor round a coloured span, padded
    with no-break spaces because rich text has no padding — as a real
    button-shaped link."""
    def face(match: re.Match) -> str:
        text = re.sub(r"<[^>]+>", "", match.group(2)).replace("&nbsp;", " ")
        text = " ".join(text.split())
        return f'<a class="fg-button" href="{match.group(1)}">{text}</a>'

    html, count = _BUTTON_RE.subn(face, html)
    return _styled(html, BUTTON_CSS) if count else html


_LINK_RE = re.compile(
    rf'(<a href="[^"]*"><span style="[^"]*) color:{PAPER_LINK};')


def _links_as_styled(html: str) -> str:
    """The links in the colour of the page's CSS, where that has one. Qt
    writes theirs on each, where it counted for more."""
    html, count = _LINK_RE.subn(r"\1", html)
    return _styled(html, f"a {{ color: {PAPER_LINK}; }}") if count else html


#: The line that says when the data was read. Paler than the page's own words
#: whatever colour a theme gives them, dark ones included.
READ_CSS = """
.fg-read { margin-top: 1.5em; font-size: 12px; opacity: .72; }
"""

_READ_RE = re.compile(rf'<p\b[^>]*><a name="{READ_ANCHOR}"></a>.*?</p>',
                      re.IGNORECASE | re.DOTALL)


def _ending_with(html: str, line: str) -> str:
    """The page with this line at its end, and without the one the paper has,
    which is grey for white paper and may not be there at all."""
    html = _READ_RE.sub("", html)
    if not line:
        return html
    from .web_layout import _before
    return _styled(_before(html, "</body>", f'<footer class="fg-read">'
                                            f"{_escape(line)}</footer>"),
                   READ_CSS)


#: Injected only into the throwaway copy behind Open in Browser, never into
#: a file someone asked to keep. A meta refresh rather than anything
#: cleverer because a file:// page cannot fetch its own directory to poll
#: for changes — Chrome blocks it — so this is the one mechanism that works
#: with no server and no permissions. The script is what stops a reload
#: throwing away where you had scrolled to.
_AUTO_REFRESH = """
<meta http-equiv="refresh" content="2">
<script>
  addEventListener('beforeunload', function () {
    sessionStorage.setItem('flograph-scroll', String(window.scrollY));
  });
  addEventListener('load', function () {
    var at = sessionStorage.getItem('flograph-scroll');
    if (at) { window.scrollTo(0, parseInt(at, 10)); }
  });
</script>
"""


def _styled(html: str, css: str, head_extra: str = "") -> str:
    """Add a stylesheet (and anything else) to the document's head.

    Appended *after* Qt's own <style>, so these rules win on a tie —
    QTextDocument.toHtml writes a stylesheet of its own and this has to sit
    on top of it rather than under it. A page's own CSS stays in there, also
    with a "</style>" in it: "<\\/" says the same in CSS, and ends nothing.
    """
    css = css.replace("</", "<\\/")
    block = (f"<style>{css}</style>" if css else "") + head_extra
    if not block:
        return html
    if re.search(r"</head>", html, re.IGNORECASE):
        # a function, not a string: a replacement string reads backslashes,
        # and CSS is full of them (content: "\25B8", an icon font's "\f101")
        return re.sub(r"</head>", lambda m: block + m.group(0), html, count=1,
                      flags=re.IGNORECASE)
    return block + html


def _titled(html: str, title: str) -> str:
    """Put `title` in the document's head — it is what the browser tab and
    Save As will say, and "Untitled" for every report exported would make a
    row of open tabs useless.

    Only the head is looked at for one that is there already: Plotly's own
    script carries a picture with a <title>, and took it instead (#270)."""
    if not title:
        return html
    tag = f"<title>{_escape(title)}</title>"
    end = re.search(r"</head>", html, re.IGNORECASE)
    head = html[:end.start()] if end else html
    if re.search(r"<title>", head, re.IGNORECASE):
        return re.sub(r"<title>.*?</title>", lambda m: tag, head, count=1,
                      flags=re.IGNORECASE | re.DOTALL) + html[len(head):]
    if re.search(r"<head[^>]*>", html, re.IGNORECASE):
        return re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + tag, html,
                      count=1, flags=re.IGNORECASE)
    return tag + html


def _escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))
