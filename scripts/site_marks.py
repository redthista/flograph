"""What a node looks like on the canvas, for the website's docs: each
category's colours and its icon, as flograph draws them in its Light theme.

    python scripts/site_marks.py              # into site/marks.json

site_docs.py draws the nodes with it, and needs no Qt for that. Run this again
when a category, its colour or its icon has changed: tests/test_site.py says so.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "marks.json"
SIDE = 28               # the icon of a node's square, in canvas units


def icon(name: str) -> str:
    """One icon as SVG, without what Qt writes round it."""
    from PySide6.QtCore import QBuffer, QRect, QRectF, QSize
    from PySide6.QtGui import QColor, QPainter
    from PySide6.QtSvg import QSvgGenerator

    from flograph.ui.canvas import marks
    written, drawing = QBuffer(), QSvgGenerator()
    written.open(QBuffer.OpenModeFlag.WriteOnly)
    drawing.setOutputDevice(written)
    drawing.setSize(QSize(SIDE, SIDE))
    drawing.setViewBox(QRect(0, 0, SIDE, SIDE))
    painter = QPainter(drawing)
    marks.draw(name, painter, QRectF(0, 0, SIDE, SIDE), QColor("#1b1726"))
    painter.end()
    out = []
    for style, shapes in re.findall(r"<g ([^>]*)>([^g]*?)</g>",
                                    bytes(written.data()).decode()):
        if not shapes.strip():
            continue
        kept = "".join(f' {key}="{value}"' for key, value in re.findall(
            r'([\w-]+)="([^"]*)"', style) if key in (
                "fill", "stroke", "stroke-width", "stroke-linecap",
                "stroke-linejoin") or key.endswith("-opacity") and value != "1"
            or key == "transform" and value != "matrix(1,0,0,1,0,0)")
        shapes = re.sub(r' (?:vector-effect|fill-rule)="[^"]*"', "", shapes)
        out.append(f"<g{kept}>" + re.sub(r"\s*\n\s*", "", shapes) + "</g>")
    return "".join(out).replace("#1b1726", "currentColor")


def looks() -> dict[str, dict[str, str]]:
    """By category: the colour of a node's square, that of a card's title
    strip and of the words on it, and the name of the icon."""
    from PySide6.QtGui import QColor

    from flograph.ui import theme
    from flograph.ui.canvas import marks
    return {name: {"square": QColor(theme.category_tint(name, .34)).name(),
                   "strip": QColor(theme.category_edge(name)).name(),
                   "ink": QColor(theme.header_ink(
                       theme.category_edge(name))).name(),
                   "icon": marks.mark_for_category(name)}
            for name in marks.CATEGORY_MARKS}


def main() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(ROOT / "src"))
    from PySide6.QtWidgets import QApplication

    from flograph.ui import theme
    app = QApplication(sys.argv[:1])
    theme.apply_theme(app, "studio")
    found = looks()
    if "--looks" in sys.argv:
        print(json.dumps(found))
        return
    icons = {name: icon(name)
             for name in sorted({look["icon"] for look in found.values()})}
    OUT.write_text(json.dumps({"looks": found, "icons": icons}, indent=1)
                   + "\n", encoding="utf-8", newline="\n")
    print(OUT)


if __name__ == "__main__":
    main()
