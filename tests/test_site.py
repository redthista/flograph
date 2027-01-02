"""flograph.org shows five steps at work and says that they are real. They are
run here, and have to make the figures that the page draws."""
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
    import html
    page = build_site.page()
    for name in build_site.STEPS:
        shown = re.search(rf'<pre data-step="{name}"[^>]*>(.*?)</pre>', page,
                          re.S).group(1)
        source = (ROOT / "site" / "steps" / f"{name}.py").read_text("utf-8")
        assert html.unescape(re.sub("<[^>]+>", "", shown)) == source.rstrip()


def test_nothing_on_the_page_is_missing_or_fetched_from_elsewhere(tmp_path):
    out = build_site.build(tmp_path)
    page = (out / "index.html").read_text("utf-8")
    assert not re.findall(r"%[A-Z]+[:%]", page)
    marks = set(re.findall(r'id="([^"]+)"', page))
    for link in re.findall(r'(?:src|href|srcset)="([^"]+)"', page):
        if link.startswith("#"):
            assert link[1:] in marks, link
        elif not link.startswith("https://") and link != "./":
            assert (out / link).is_file(), link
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
