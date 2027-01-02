"""flograph.org shows five steps at work and says that they are real. They are
run here, and have to make the figures that the page draws."""
import html
import re
import sys
from pathlib import Path

import pytest

from flograph.core.script import parse_spec

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

build_site = pytest.importorskip("build_site")      # not in the sdist


class Ctx:
    def __init__(self, **params):
        self.params = params

    def log(self, message):
        pass


def step(name):
    source = (ROOT / "site" / "steps" / f"{name}.py").read_text("utf-8")
    spec, space = parse_spec(source, name), {}
    exec(source, space)
    return spec, space["run"]


@pytest.fixture()
def table(tmp_path):
    from readme_shots import orders
    (tmp_path / "orders.csv").write_text(orders(), "utf-8")
    return step("orders")[1](Ctx(path=str(tmp_path / "orders.csv")))["table"]


def test_the_steps_on_the_page_make_the_figures_it_draws(table):
    spec, shops = step("shops")
    everything = spec.params[0].default
    picked = shops(Ctx(ticked=everything), table)["table"]
    months = step("month")[1](Ctx(), picked)["table"]
    drawn = build_site.figures()
    assert everything.splitlines() == list(drawn)
    for shop, line in months.groupby("shop"):
        assert line["revenue"].tolist() == drawn[shop]["revenue"]
    total = step("total")[1](Ctx(), picked)["total"]
    assert f"£{total:,}" in build_site.page()
    two = shops(Ctx(ticked="Harbour\nStation"), table)["table"]
    assert set(two["shop"]) == {"Harbour", "Station"}


def test_the_chart_step_draws_a_line_for_each_shop(table):
    pytest.importorskip("plotly")
    months = step("month")[1](Ctx(), table)["table"]
    figure = step("chart")[1](Ctx(), months)["figure"]
    assert [line.name for line in figure.data] == list(build_site.figures())


def test_the_page_shows_each_script_as_it_is():
    page = build_site.page()
    for name in build_site.STEPS:
        shown = re.search(rf'<pre data-step="{name}"[^>]*>(.*?)</pre>', page,
                          re.S).group(1)
        source = (ROOT / "site" / "steps" / f"{name}.py").read_text("utf-8")
        assert html.unescape(re.sub("<[^>]+>", "", shown)) == source.rstrip()


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    pytest.importorskip("markdown_it")      # the docs are Markdown
    return build_site.build(tmp_path_factory.mktemp("site"))


def test_nothing_on_the_page_is_missing_or_fetched_from_elsewhere(built):
    out = built
    page = (out / "index.html").read_text("utf-8")
    assert not re.findall(r"%[A-Z]+[:%]", page)
    marks = set(re.findall(r'id="([^"]+)"', page))
    for link in re.findall(r'(?:src|href|srcset)="([^"]+)"', page):
        if link.startswith("#"):
            assert link[1:] in marks, link
        elif not link.startswith("https://") and link != "./":
            file = out / link / "index.html" if link[-1] == "/" else out / link
            assert file.is_file(), link
    fetched = re.findall(r'<(?:img|script|source|iframe)[^>]+(?:src|srcset)='
                         r'"(https?:[^"]+)', page)
    assert not fetched
    assert "url(" not in (out / "style.css").read_text("utf-8")


def test_the_busy_report_tells_the_same_year_as_the_page():
    """Its six files are made up, and have to add up to the orders that the
    page and the simple report show."""
    import io

    import pandas as pd
    from readme_shots import orders
    import site_report
    simple = pd.read_csv(io.StringIO(orders()))
    sold = pd.read_csv(io.StringIO(site_report.files()["sold"]))
    assert sold["revenue"].sum() == simple["revenue"].sum()
    assert (sold.groupby("shop")["revenue"].sum()
            == simple.groupby("shop")["revenue"].sum()).all()
    saved = (ROOT / "site" / "sample-detail.html").read_text("utf-8")
    assert f"£{simple['revenue'].sum():,}" in saved


def test_the_busy_report_is_one_file_that_fetches_nothing():
    saved = (ROOT / "site" / "sample-detail.html").read_text("utf-8")
    saved = re.sub(r"<script\b.*?</script>", "", saved, flags=re.S)
    assert not re.findall(r'<(?:img|link|iframe|source)[^>]+(?:src|href)='
                          r'"(?!data:)[^"]+', saved)


def test_every_link_in_the_docs_leads_somewhere(built):
    """To a page, and to the heading on it. A picture, a style or a script
    from another address would be fetched from a stranger."""
    pages = {p.resolve(): p.read_text("utf-8")
             for p in [built / "index.html", *(built / "docs").rglob("*.html")]}
    marks = {p: set(map(html.unescape, re.findall(r' id="([^"]+)"', text)))
             for p, text in pages.items()}
    wrong = []
    for page, text in pages.items():
        text = re.sub(r"<(pre|code)\b.*?</\1>", "", text, flags=re.S)
        assert not re.findall(r'<(?:img|script|iframe)[^>]+src="https?:', text)
        assert len(re.findall(r"<h1", text)) == 1, page
        for link in map(html.unescape, re.findall(r'(?:src|href)="([^"]+)"',
                                                  text)):
            if link.startswith("https://"):
                continue
            to, _, mark = link.partition("#")
            file = (page.parent / to).resolve() if to else page
            file = file / "index.html" if file.is_dir() else file
            if not file.is_file() or mark and mark not in marks.get(file, ()):
                wrong.append((page.name, link))
    assert not wrong


def test_the_docs_hold_the_whole_handbook_and_every_node(built):
    import json

    import site_docs
    docs = site_docs.Docs(build_site.coloured)
    listed = {page.url for _, pages in docs.nav for page in pages}
    assert listed == {p.url for p in docs.guide.values()} - {"index.html"}
    told = docs.told()
    assert {site_docs.mark(p.title) for p in docs.guide.values()
            if p.url in listed} == set(told)        # the first page has them all
    scripts = [p for p in (ROOT / "src/flograph/nodes").glob("*/*.py")
               if p.name[0] != "_"]
    assert len(docs.nodes) == len(scripts)
    assert {p.node.category for p in docs.nodes.values()} == set(
        site_docs.SECTIONS)
    found = (built / "docs" / "search.js").read_text("utf-8")
    rows = json.loads(found.partition("=")[2].rstrip(";\n"))
    assert {row[0] for row in rows} == {p.url for p in docs.pages()}
    for page in docs.guide.values():
        words = re.sub(r"<(pre|code)\b.*?</\1>", "", page.body, flags=re.S)
        assert "[[" not in words, f"{page.source}: a link that isn't one"


def test_a_node_copied_from_the_docs_is_one_that_flograph_pastes(built):
    """The button copies the text that Ctrl+C in flograph would, without any
    settings or code: only a built-in step, as it comes out of the library."""
    import json

    from flograph.ui.mainwindow import _CLIPBOARD_KEY
    copied = set()
    for page in (built / "docs" / "nodes").glob("*.html"):
        text = re.search(r'data-copy="([^"]+)"', page.read_text("utf-8"))
        payload = json.loads(html.unescape(text.group(1)))
        node, = payload["nodes"]
        assert payload == {_CLIPBOARD_KEY: 1, "connections": [], "nodes": [
            {"id": "1", "type": node["type"], "pos": [0, 0]}]}
        copied.add(node["type"])
    nodes = ROOT / "src/flograph/nodes"
    assert copied == {f"flograph.{p.parent.name}.{p.stem}"
                      for p in nodes.glob("*/*.py") if p.name[0] != "_"}


def test_the_docs_draw_a_node_in_its_colours_on_the_canvas():
    """site/marks.json is made by scripts/site_marks.py, which asks flograph."""
    import json
    import subprocess
    asked = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "site_marks.py"), "--looks"],
        capture_output=True, text=True, timeout=120)
    assert asked.returncode == 0, asked.stderr
    saved = json.loads((ROOT / "site" / "marks.json").read_text("utf-8"))
    assert json.loads(asked.stdout.splitlines()[-1]) == saved["looks"]
    assert {look["icon"] for look in saved["looks"].values()} == set(
        saved["icons"])


def test_the_docs_say_which_nodes_a_dashboard_takes():
    import site_docs

    from flograph.ui.dashboard.tile_item import TILE_ABLE_KINDS
    kinds = {page.node.card for page in
             site_docs.Docs(build_site.coloured).nodes.values()}
    assert kinds - {None} - set(site_docs.NO_TILE) == kinds & TILE_ABLE_KINDS
