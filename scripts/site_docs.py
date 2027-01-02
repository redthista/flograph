"""The website's docs, made from what flograph itself says: the handbook that
opens with F1 (src/flograph/docs/) and, for each node of the library, its own
script's description and settings. Nothing here is written twice, so a page is
put right in the handbook or in the node, never in the website.

build_site.py calls write(). It needs markdown-it-py (the `dev` extra), and
neither Qt nor pandas.
"""
from __future__ import annotations

import html
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.token import Token

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
sys.path.insert(0, str(ROOT / "src"))

from flograph.core.docpages import (  # noqa: E402
    catalog, parse_sidebar, render_links)
from flograph.core.node_words import WORDS  # noqa: E402
from flograph.core.script import parse_spec  # noqa: E402

HANDBOOK = ROOT / "src" / "flograph" / "docs"
NODES = ROOT / "src" / "flograph" / "nodes"
CODE = "https://github.com/redthista/flograph/blob/master/"

#: the library's sections in the order most people need them, and what for
SECTIONS = {
    "IO": "Read files and folders, and write the result.",
    "Connect": "Databases, web addresses and other systems.",
    "Input": "Sliders, lists, dates and forms that people set.",
    "Transform": "Filter, join, group and clean tables.",
    "Viz": "Charts, tables, figures and pages to look at.",
    "ML": "Forecasts, groups and other models.",
    "AI": "Ask a language model about your data.",
    "Automation": "Send, save and start things.",
    "Scripting": "Your own Python, as a node.",
    "Util": "Variables, notes and tools for the flow itself.",
}
#: how a node looks on the canvas: site_marks.py takes it from flograph
MARKS = json.loads((SITE / "marks.json").read_text(encoding="utf-8"))
#: the kinds of card that stand on the canvas as a plain square all the same
SQUARE = (None, "vars")
#: and those with a shape of their own: its name in docs.css, and its height
SHAPES = {"goto": ("pill", 26), "from": ("pill", 26), "reroute": ("pill", 26),
          "note": ("paper", 56), "pagelinks": ("paper", 44),
          "button": ("push", 50)}
#: the kinds of card that no dashboard takes (tile_item.TILE_ABLE_KINDS)
NO_TILE = ("goto", "from", "reroute", "vars", "managed_folder",
           "managed_reader")
PORTS = {"dataframe": "table", "series": "column", "string": "text",
         "bool": "yes or no", "figure": "chart"}
ENTRY = {"string": "text", "text": "text, on several lines",
         "int": "whole number", "float": "number", "bool": "on or off",
         "color": "colour", "file_open": "file to read",
         "file_save": "file to write", "folder_open": "folder",
         "page_ref": "page of the flow", "node_ref": "node of the flow"}


def mark(text: str) -> str:
    """The #name of a heading, from its words or from a link's."""
    return re.sub(r"[\W_]+", "-", text.lower().replace("'", "")).strip("-")


def plain(tokens) -> str:
    """The words of some inline tokens."""
    return "".join(" " if t.type in ("softbreak", "hardbreak") else t.content
                   for t in tokens or ())


def short(text: str, most: int = 155) -> str:
    """Whole sentences of it while they fit, else as many words as do."""
    found = re.match(rf"(?s)(.{{20,{most}}}[.!?])(?=\s|$)", text)
    if found:
        return found.group(1)
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0] + " …"


@dataclass
class Page:
    """One page of the docs, `url` seen from docs/."""
    url: str
    title: str
    source: str                     # its file, seen from the repository
    text: str                       # Markdown, without the title
    words: tuple[str, ...] = ()     # what else people call it
    node: object = None
    body: str = ""
    about: str = ""
    marks: list = field(default_factory=list)       # (level, name, heading)
    parts: list = field(default_factory=list)       # (name, heading, words)


def handbook() -> dict[str, Page]:
    found = {}
    for slug, entry in catalog(HANDBOOK).items():
        text = entry.path.read_text(encoding="utf-8")
        found[slug] = Page(
            "index.html" if slug == "home" else f"{slug}.html", entry.title,
            entry.path.relative_to(ROOT).as_posix(),
            re.sub(r"\A#[^\n]*\n", "", text.lstrip()))
    return found


def library() -> dict[str, Page]:
    """Each node of the library by its label."""
    found = {}
    for path in sorted(NODES.glob("*/*.py")):
        if path.name.startswith("_"):
            continue
        type_id = f"flograph.{path.parent.name}.{path.stem}"
        spec = parse_spec(path.read_text(encoding="utf-8"), type_id)
        # the first line is the label again; its bullets are a card's, not
        # Markdown's
        text = (spec.doc or "").strip().partition("\n")[2]
        text = re.sub(r"(?m)^( *)• ", r"\1- ", text)
        text = re.sub(r"(?m)^(?! *- )(.+)\n(?=- )", "\\1\n\n", text)
        found[spec.label] = Page(f"nodes/{mark(spec.label)}.html", spec.label,
                                 path.relative_to(ROOT).as_posix(), text,
                                 tuple(WORDS.get(type_id, ())), spec)
    return dict(sorted(found.items(), key=lambda item: item[0].lower()))


class Docs:
    def __init__(self, coloured):
        self.coloured = coloured            # Python as HTML: build_site's
        self.guide, self.nodes = handbook(), library()
        self.nav = [(entry.title, [self.guide[page.slug]
                                   for page in entry.children])
                    for entry in parse_sidebar(
                        (HANDBOOK / "_Sidebar.md").read_text(encoding="utf-8"),
                        catalog(HANDBOOK)) if entry.children]
        self.missing: list[str] = []
        self.md = MarkdownIt("commonmark", {"html": False}).enable("table")
        # not add_render_rule: some Pythons bind a method to the renderer there
        self.md.renderer.rules.update(fence=self._code, code_block=self._code)
        for page in self.pages():
            self._read(page)
        self.more = self._where_to_read_more()

    def pages(self) -> list[Page]:
        return [*(p for p in self.guide.values() if p.url != "index.html"),
                *self.nodes.values()]

    # -- a page's Markdown --------------------------------------------------

    def _code(self, tokens, at, options, env) -> str:
        source, kind = tokens[at].content, tokens[at].info.strip()
        shown = html.escape(source.rstrip(), quote=False)
        if kind == "python":
            try:
                shown = self.coloured(source)
            except (SyntaxError, ValueError):
                pass                        # a piece of a script, shown plain
        return f'<div class="code"><pre tabindex="0">{shown}</pre></div>\n'

    def _read(self, page: Page) -> None:
        text = page.text
        if not page.node:       # there [[…]] is the handbook's way to link
            text, missing = render_links(text, catalog(HANDBOOK))
            self.missing += [f"{page.source}: {name}" for name in missing]
        tokens = self.md.parse(text)
        taken, linked = set(), set()
        name = heading = ""
        words: list[str] = []
        for at, token in enumerate(tokens):
            if token.type == "heading_open":
                page.parts.append((name, heading, " ".join(words)))
                words, linked = [], set()
                heading = plain(tokens[at + 1].children)
                name = first = mark(heading)
                count = 2
                while name in taken:
                    name, count = f"{first}-{count}", count + 1
                taken.add(name)
                token.attrSet("id", name)
                page.marks.append((int(token.tag[1]), name, heading))
            elif token.type == "inline":
                if tokens[at - 1].type != "heading_open":
                    words.append(plain(token.children))
                    token.children = self._with_links(
                        token.children, page, linked)
                self._send_on(token.children, page)
            elif token.type in ("fence", "code_block"):
                words.append(token.content)
        page.parts.append((name, heading, " ".join(words)))
        page.parts = [(n, h, re.sub(r"\s+", " ", w).strip())
                      for n, h, w in page.parts if h or w.strip()]
        page.about = short(next((plain(t.children) for t in tokens
                                 if t.type == "inline"), page.title))
        page.body = self.md.renderer.render(tokens, self.md.options, {})
        page.body = page.body.replace(
            "<table>", '<div class="scroll" tabindex="0"><table>').replace(
            "</table>", "</table></div>")

    def _send_on(self, children, page: Page) -> None:
        """A link to `page.md#heading` leads to the website's page."""
        up = "../" if page.node else ""
        for token in children or ():
            if token.type != "link_open":
                continue
            to, _, anchor = str(token.attrGet("href")).partition("#")
            if to.endswith(".md"):
                to = up + self.guide[to[:-3]].url
            elif to:
                continue
            token.attrSet("href", to + (f"#{mark(anchor)}" if anchor else ""))

    def _with_links(self, children, page: Page, linked: set):
        """A node's name in bold leads to its page, once in each section. A
        name of one word is left alone: bold **Table** may mean any table."""
        out, inside = [], 0
        for at, token in enumerate(children or ()):
            inside += (token.type == "link_open") - (token.type == "link_close")
            bold = (token.type == "text" and not inside and at
                    and children[at - 1].type == "strong_open"
                    and at + 1 < len(children)
                    and children[at + 1].type == "strong_close")
            node = self.nodes.get(token.content) if bold else None
            if (node and " " in node.title and node is not page
                    and node.title not in linked):
                linked.add(node.title)
                to = node.url if not page.node else node.url.split("/")[1]
                opened = Token("link_open", "a", 1)
                opened.attrSet("href", to)
                out += [opened, token, Token("link_close", "a", -1)]
            else:
                out.append(token)
        return out

    def _where_to_read_more(self) -> dict[str, list]:
        """For each node, the sections of the handbook that say most of it."""
        found = {}
        for label in self.nodes:
            name = re.compile(rf"(?<!\w){re.escape(label)}(?!\w)")
            sections = []
            for page in self.guide.values():
                if page.url == "index.html":
                    continue
                for to, heading, words in page.parts:
                    said = 10 * len(name.findall(heading or page.title))
                    if " " in label:
                        said += len(name.findall(words))
                    if said > 1:
                        sections.append((-said, page, to, heading))
            sections.sort(key=lambda s: s[0])
            found[label] = [s[1:] for s in sections[:3]]
        return found

    # -- what stands around it ----------------------------------------------

    def side(self, here: Page | None, up: str = "") -> str:
        """The list of all pages, the one being read marked in it."""
        def item(page: Page) -> str:
            now = ' aria-current="page"' if page is here else ""
            return f'<li><a href="{up}{page.url}"{now}>{page.title}</a></li>'

        out = []
        for title, pages in self.nav:
            out.append(f"<h2>{title}</h2>\n<ul>"
                       + "".join(map(item, pages)) + "</ul>")
        out.append(f'<h2><a href="{up}nodes.html">Node library</a></h2>\n<ul>')
        for section in SECTIONS:
            inside = ""
            if here and here.node and here.node.category == section:
                inside = "<ul>" + "".join(
                    item(p) for p in self.nodes.values()
                    if p.node.category == section) + "</ul>"
            out.append(f'<li><a href="{up}nodes.html#{mark(section)}">'
                       f"{section}</a>{inside}</li>")
        return "\n".join(out) + "</ul>"

    @staticmethod
    def contents(marks) -> str:
        if len(marks) < 2:
            return ""
        return ('<nav class="toc" aria-label="On this page"><h2>On this page'
                "</h2>\n<ul>" + "".join(
                    f'<li class="l{level}"><a href="#{name}">'
                    f"{html.escape(text, quote=False)}</a></li>"
                    for level, name, text in marks if level < 4)
                + "</ul></nav>")

    def frame(self, title: str, about: str, main: str, *, side: str = "",
              toc: str = "", up: str = "", kind: str = "", url: str = "") -> str:
        text = (SITE / "docs.html").read_text(encoding="utf-8")
        if side:
            side = ('<details class="side"><summary>All pages</summary>'
                    f'<nav aria-label="All pages">\n{side}\n</nav></details>')
        intro = ""
        if kind == "front":
            intro = (f'<div class="hello">\n  <h1>{title}</h1>\n  <p>{about}</p>'
                     '\n  <p><a class="button" href="getting-started.html">'
                     "Getting Started</a></p>\n</div>")
        for key, value in {
                "%INTRO%": intro,
                "%TITLE%": html.escape(title), "%ABOUT%": html.escape(about),
                "%KIND%": kind, "%SIDE%": side, "%TOC%": toc, "%UP%": up,
                "%URL%": url, "%MAIN%": main}.items():
            text = text.replace(key, value)
        return text

    # -- the pages ----------------------------------------------------------

    def guide_page(self, page: Page) -> str:
        order = [p for _, pages in self.nav for p in pages]
        at = order.index(page)
        ways = []
        if at:
            ways.append(f'<a rel="prev" href="{order[at - 1].url}">'
                        f"<span>Before this</span>{order[at - 1].title}</a>")
        if at + 1 < len(order):
            ways.append(f'<a rel="next" href="{order[at + 1].url}">'
                        f"<span>Next</span>{order[at + 1].title}</a>")
        main = (f"<h1>{page.title}</h1>\n{page.body}\n"
                f'<p class="note"><a href="{CODE.replace("blob", "edit")}'
                f'{page.source}">Suggest a change to this page</a> on GitHub.'
                f'</p>\n<nav class="ways" aria-label="More pages">'
                f'{"".join(ways)}</nav>')
        return self.frame(page.title, page.about, main, side=self.side(page),
                          toc=self.contents(page.marks), url=page.url)

    def node_page(self, page: Page) -> str:
        spec, notes = page.node, []
        if page.words:
            notes.append("Also found as: " + ", ".join(page.words) + ".")
        if spec.card and spec.card not in NO_TILE:
            notes.append("It has a card, which can go on a dashboard.")
        main = (f"<h1>{page.title}</h1>\n{self.drawn(spec)}\n{page.body}\n"
                + "".join(f'<p class="note">{note}</p>' for note in notes))
        marks = list(page.marks)
        settings = self.settings(spec)
        if settings:
            marks.append((2, "settings", "Settings"))
            marks += [(3, f"settings-{mark(name)}", name) for name in
                      dict.fromkeys(p.section for p in spec.params
                                    if p.section and not p.hidden)]
            main += f'\n<h2 id="settings">Settings</h2>\n{settings}'
        marks.append((2, "more", "Read more"))
        main += '\n<h2 id="more">Read more</h2>\n<ul>' + "".join(
            f'<li><a href="../{to.url}{"#" + name if name else ""}">{to.title}'
            f'{": " + html.escape(heading, quote=False) if heading else ""}'
            "</a></li>" for to, name, heading in self.more[page.title])
        main += (f'<li><a href="{CODE}{page.source}">Its Python, on GitHub</a>'
                 "</li></ul>")
        return self.frame(page.title, page.about, main, up="../",
                          side=self.side(page, "../"),
                          toc=self.contents(marks), url=page.url)

    @staticmethod
    def icon(section: str) -> str:
        name = MARKS["looks"][section.lower()]["icon"]
        return ('<svg viewBox="0 0 28 28" aria-hidden="true">'
                f'{MARKS["icons"][name]}</svg>')

    def drawn(self, spec) -> str:
        """The node as it stands on the canvas, measured in the canvas's own
        units, with its ports named, and a button that copies it."""
        look = MARKS["looks"][spec.category.lower()]
        sides = [[p for p in ports if not p.spare and spec.card != without]
                 for ports, without in ((spec.inputs, "from"),
                                        (spec.outputs, "goto"))]
        most = max(map(len, sides))
        kind, high = SHAPES.get(spec.card, (
            ("square", 60) if spec.card in SQUARE
            else ("card", max(90, 20 * most + 20))))

        def ports(items, way: str, name: str) -> str:
            # NodeItem._stack_ports; a card has its first beside its title
            top = (10 if kind == "card"
                   else max(10, high // 2 - 10 * (len(items) - 1)))
            return (f'<ul class="{way}" aria-label="{name}">' + "".join(
                f'<li class="t-{p.type.value}" style="--at:{top + 20 * i}">'
                f'<b>{p.name.replace("_", " ")}</b>'
                f"<span>{PORTS.get(p.type.value, p.type.value)}"
                f'{", optional" if p.optional else ""}</span></li>'
                for i, p in enumerate(items)) + "</ul>") if items else ""

        name, icon = spec.label, self.icon(spec.category)
        shape = {
            "square": f'<div class="name">{name}</div>{icon}'
                      '<i class="lamp"></i>',
            "card": f'<div class="strip">{name}<i class="lamp"></i></div>'
                    f"{icon}"}.get(kind, f'<div class="only">{name}</div>')
        copied = json.dumps({"flograph_clipboard": 1, "connections": [],
                             "nodes": [{"id": "1", "type": spec.type_id,
                                        "pos": [0, 0]}]})
        return (
            f'<div class="canvas" style="--high:{max(high, 20 * most + 10)}">'
            f'<div class="node {kind}" draggable="true" title="Drag it onto '
            f'your canvas" style="--high:{high};--square:{look["square"]};'
            f'--strip:{look["strip"]};'
            f'--ink:{look["ink"]}">{shape}{ports(sides[0], "in", "Goes in")}'
            f'{ports(sides[1], "out", "Comes out")}</div></div>\n'
            '<p class="take"><button type="button" class="button" data-copy="'
            f'{html.escape(copied)}">Copy this node</button> <span>Then click '
            "your canvas in flograph and press <b>Ctrl+V</b>.<span "
            'class="drag"> From flograph 0.1.33, you can also drag the picture '
            "onto it.</span></span></p>")

    @staticmethod
    def settings(spec) -> str:
        names = {p.name: p.label for p in spec.params}

        def starts(p) -> str:
            if p.type == "bool":
                return "on" if p.default else "off"
            if p.default in ("", None, [], {}):
                return "empty"
            value = str(p.default)
            if p.unset_label and p.options and value == p.options[0]:
                value = p.unset_label
            return html.escape(value if len(value) < 60 else
                               value[:50].rstrip() + " …", quote=False)

        def entry(p) -> str:
            kind = ENTRY.get(p.type, p.type)
            if p.type == "columns":
                kind = "columns" if p.multi else "one column"
            if p.type == "choice":
                kind = "one of: " + ", ".join(
                    html.escape(str(p.unset_label if not i and p.unset_label
                                    else o) or "(none)", quote=False)
                    for i, o in enumerate(p.options))
            out = [kind]
            if p.placeholder:
                out.append("<small>The box says: "
                           + html.escape(p.placeholder.replace("\n", " / "),
                                         quote=False) + "</small>")
            for name, values in p.visible_when.items():
                values = [values] if isinstance(values, str) else list(values)
                label = html.escape(names.get(name, name), quote=False)
                if values == [""]:
                    when = f"while {label} is empty"
                elif len(values) > 3:
                    when = f"for some choices of {label}"
                else:
                    when = f"when {label} is " + " or ".join(
                        {"True": "on", "False": "off"}.get(
                            str(v), html.escape(str(v), quote=False))
                        for v in values)
                out.append(f"<small>Shown {when}</small>")
            return "".join(out)

        groups: dict[str, list] = {}
        for p in spec.params:
            if not p.hidden:
                groups.setdefault(p.section, []).append(p)
        out = []
        for section, params in groups.items():
            if section:
                out.append(f'<h3 id="settings-{mark(section)}">'
                           f"{html.escape(section, quote=False)}</h3>")
            out.append(
                '<div class="scroll" tabindex="0"><table class="settings">'
                "<thead><tr><th>Setting</th><th>What goes in</th>"
                "<th>Starts as</th></tr></thead><tbody>" + "".join(
                    f"<tr><th>{html.escape(p.label, quote=False)}</th>"
                    f"<td>{entry(p)}</td><td>{starts(p)}</td></tr>"
                    for p in params) + "</tbody></table></div>")
        return "\n".join(out)

    def library_page(self) -> str:
        out = ["<h1>Node library</h1>",
               f"<p>A node is one step of a flow. These {len(self.nodes)} come "
               "with flograph, and each is a Python script that you can open "
               "and change.</p>"]
        for section, about in SECTIONS.items():
            colour = MARKS["looks"][section.lower()]["square"]
            rows = "".join(
                f'<div><dt><a href="{p.url}">{p.title}</a></dt>'
                f"<dd>{html.escape(p.about, quote=False)}</dd></div>"
                for p in self.nodes.values() if p.node.category == section)
            out.append(f'<h2 id="{mark(section)}"><i style="--square:{colour}">'
                       f"{self.icon(section)}</i>{section}</h2>\n<p>{about}</p>"
                       f"\n<dl>{rows}</dl>")
        marks = [(2, mark(s), s) for s in SECTIONS]
        return self.frame(
            "Node library", f"The {len(self.nodes)} nodes that come with "
            "flograph, with what each one does and its settings.",
            "\n".join(out), side=self.side(None), toc=self.contents(marks),
            kind="library", url="nodes.html")

    def told(self) -> dict[str, str]:
        """What the handbook's first page says of each page."""
        text = self.guide["home"].text.split("## Pages")[1].split("\n## ")[0]
        found = {}
        for item in re.split(r"\n- ", text)[1:]:
            name, _, about = re.sub(r"\s+", " ", item).partition(" — ")
            name = re.sub(r"[\[\]*]", "", name).split("|")[0].strip()
            about = about.replace("`", "").strip()
            found[mark(name)] = about[:1].upper() + about[1:]
        return found

    def front(self) -> str:
        told, out = self.told(), []
        for title, pages in self.nav:
            rows = "".join(
                f'<div><dt><a href="{p.url}">{p.title}</a></dt><dd>'
                f"{html.escape(told[mark(p.title)], quote=False)}</dd></div>"
                for p in pages)
            out.append(f"<section><h2>{title}</h2>\n<dl>{rows}</dl></section>")
        count = Counter(p.node.category for p in self.nodes.values())
        rows = "".join(
            f'<div><dt><a href="nodes.html#{mark(s)}">{s}</a> '
            f"<span>{count[s]} nodes</span></dt><dd>{about}</dd></div>"
            for s, about in SECTIONS.items())
        out.append('<section><h2><a href="nodes.html">Node library</a></h2>\n'
                   f"<dl>{rows}</dl></section>")
        return self.frame(
            "Documentation", "How to build flows with flograph, make "
            "dashboards and web reports, and write your own nodes.",
            "\n".join(out), kind="front", url="")

    def search(self) -> str:
        """Every section, as [page's address, its title, #name, heading,
        words, what else people call it, its place among the nodes]. The place
        decides between two that share a word, as it does in flograph."""
        rows, order = [], {words: at for at, words in enumerate(WORDS.values())}
        for page in self.pages():
            for name, heading, words in page.parts:
                rows.append([page.url, page.title, name, heading, words,
                             "" if heading else ", ".join(page.words),
                             order.get(page.words, 0)])
            if page.node:
                labels = ", ".join(p.label for p in page.node.params
                                   if not p.hidden)
                if labels:
                    rows.append([page.url, page.title, "settings", "Settings",
                                 labels, "", 0])
        return "window.flographDocs=" + json.dumps(
            rows, ensure_ascii=False, separators=(",", ":")).replace(
                "</", "<\\/") + ";\n"


def write(out: Path, coloured) -> list[str]:
    """All of it into `out`/docs, and the addresses it can be read at."""
    docs, folder = Docs(coloured), out / "docs"
    (folder / "nodes").mkdir(parents=True, exist_ok=True)
    files = {"index.html": docs.front(), "nodes.html": docs.library_page(),
             "search.js": docs.search()}
    for page in docs.pages():
        files[page.url] = (docs.node_page if page.node
                           else docs.guide_page)(page)
    for name in ("docs.css", "docs.js"):
        files[name] = (SITE / name).read_text(encoding="utf-8")
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
    if docs.missing:
        raise SystemExit("links to no page: " + ", ".join(docs.missing))
    return ["docs/", *(f"docs/{name}" for name in files
                       if name.endswith(".html") and name != "index.html")]
