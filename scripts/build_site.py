"""Puts flograph.org together from site/, docs/images/ and the made-up coffee
shops of the readme's pictures.

    python scripts/build_site.py              # into build/site/

It needs markdown-it-py (the `dev` extra) for the docs, which site_docs.py
makes from the handbook and the node library. What the page shows of flograph is taken from
where it is true: the scripts are site/steps/, which tests/test_site.py runs,
and the figures are readme_shots.orders(). site/sample-report.html is a report
that flograph saved, and so is site/sample-detail.html (scripts/site_report.py).
"""
from __future__ import annotations

import csv
import html
import io
import json
import keyword
import re
import shutil
import struct
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
OUT = ROOT / "build" / "site"
STEPS = ("orders", "shops", "month", "total", "chart")
COLOURS = {"Harbour": "#2a74c9", "Old Town": "#c23f57", "Station": "#a86a00",
           "University": "#1c7c4a"}
IMAGES = ("canvas.png", "code.png", "dashboard.png", "build.gif",
          "report.gif", "report-studio.png", "report-detail.png")


def figures() -> dict:
    """Each shop's revenue by month, as steps/month.py adds it up."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from readme_shots import orders
    found = {shop: {"revenue": [0] * 12, "colour": colour}
             for shop, colour in COLOURS.items()}
    for row in csv.DictReader(io.StringIO(orders())):
        month = int(row["month"][5:7]) - 1
        found[row["shop"]]["revenue"][month] += int(row["revenue"])
    return found


def coloured(source: str) -> str:
    """Python as HTML, its words in spans: k, s, n and c."""
    lines = source.splitlines(keepends=True)
    out, at = [], (1, 0)

    def upto(end):
        nonlocal at
        (row, col), (to, stop) = at, end
        while row < to:
            out.append(html.escape(lines[row - 1][col:], quote=False))
            row, col = row + 1, 0
        if row <= len(lines):
            out.append(html.escape(lines[row - 1][col:stop], quote=False))
        at = end

    kinds = {tokenize.STRING: "s", tokenize.NUMBER: "n", tokenize.COMMENT: "c"}
    strings = [getattr(tokenize, name) for name in
               ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END")
               if hasattr(tokenize, name)]
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        kind = kinds.get(token.type) or ("s" if token.type in strings else "")
        if token.type == tokenize.NAME and keyword.iskeyword(token.string):
            kind = "k"
        if not kind:
            continue
        upto(token.start)
        out.append(f'<span class="{kind}">')
        upto(token.end)
        out.append("</span>")
    upto((len(lines) + 1, 0))
    return "".join(out).rstrip()


def size(path: Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    if head.startswith(b"GIF8"):
        return struct.unpack("<HH", head[6:10])
    return struct.unpack(">II", head[16:24])


def page() -> str:
    shops = figures()
    text = (SITE / "index.html").read_text(encoding="utf-8")
    # only the chart has colours: a Slicer can't show them yet (issue #271)
    ticks = "\n        ".join(
        f'<label><input type="checkbox" value="{shop}" checked>{shop}</label>'
        for shop in shops)
    code = "\n      ".join(
        f'<pre data-step="{step}" tabindex="0" '
        f'aria-label="The Python in this step">'
        + coloured((SITE / "steps" / f"{step}.py").read_text(encoding="utf-8"))
        + "</pre>" for step in STEPS)
    total = sum(sum(shop["revenue"]) for shop in shops.values())
    put = {"%TICKS%": ticks, "%CODE%": code, "%TOTAL%": f"{total:,}",
           "%FIGURES%": json.dumps(shops, separators=(",", ":"))}
    put["%PAGES%"] = str(len(re.findall(r'<h[1-3] id=', (
        SITE / "sample-detail.html").read_text(encoding="utf-8"))))
    for name in IMAGES:
        wide, high = size(ROOT / "docs" / "images" / name)
        put[f"%W:{name}%"], put[f"%H:{name}%"] = str(wide), str(high)
    for mark, value in put.items():
        text = text.replace(mark, value)
    return text


def build(out: Path = OUT) -> Path:
    (out / "images").mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(page(), encoding="utf-8", newline="\n")
    for name in ("style.css", "site.js", "logo.svg", "sample-report.html",
                 "sample-detail.html"):
        shutil.copyfile(SITE / name, out / name)
    for name in IMAGES:
        shutil.copyfile(ROOT / "docs" / "images" / name, out / "images" / name)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import site_docs
    pages = ["", *site_docs.write(out, coloured)]
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"<url><loc>https://flograph.org/{page}</loc></url>\n"
                  for page in pages) + "</urlset>\n",
        encoding="utf-8", newline="\n")
    return out


if __name__ == "__main__":
    print(build())
