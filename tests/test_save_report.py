"""Save Report: a node that writes a report page to a file when it runs.

Three halves. The derived report edges (core.reportlinks) that make the node
wait for, and re-run with, what its page embeds; the file naming
(engine.report_export) — tokens and the if-exists rule; and the round trip
through the window's exporter that does the render.
"""
import contextlib
import os
import re
import subprocess
import sys
import time
from datetime import datetime

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFontDatabase, QTextDocument

from flograph.core import Graph, NodeInstance, app_facts, parse_spec
from flograph.core.container import FileInUse
from flograph.core.graph import Page
from flograph.core.node import NodeStatus
from flograph.core.reportlinks import link_id, report_problem
from flograph.engine import ExecutionEngine, NodeCancelled, report_export
from flograph.engine.cache_persistence import node_fingerprint
from flograph.engine.report_export import (
    ReportExportError, expand_name, put_in_place, target_path,
)

SAVE = "flograph.io.save_report"

ECHO = """
NODE = {"label": "Echo", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "text", "type": "string", "default": ""}]
def run(ctx):
    return {"value": ctx.params["text"]}
"""


def echo(label, text=""):
    node = NodeInstance.create(parse_spec(ECHO, "test.echo"))
    node.label_override = label
    node.params["text"] = text
    return node


def wait_run(qtbot, engine, trigger, timeout=60000):
    with qtbot.waitSignal(engine.run_finished, timeout=timeout) as blocker:
        trigger()
    return blocker.args[0]


@pytest.fixture
def flow(registry):
    """An Echo called Headline, a report page embedding it, and a Save
    Report set to that page."""
    graph = Graph()
    headline = graph.add_node(echo("Headline", "Sales are **up**"))
    graph.add_page(Page(id="r1", title="Weekly", kind="report",
                        body="# Weekly\n\n![[Headline]]\n"))
    saver = graph.add_node(registry.instantiate(SAVE))
    graph.set_param(saver.id, "page", "r1")
    return graph, headline, saver


# ----------------------------------------------------------- the edges

class TestReportEdges:

    def test_an_embed_is_an_edge_into_the_saver(self, flow):
        graph, headline, saver = flow
        assert link_id(saver.id, headline.id) in graph.report_links
        assert graph.report_sources(saver.id) == [headline.id]
        assert saver.id in graph.downstream(headline.id)

    def test_no_page_no_edge_and_a_problem(self, registry):
        graph = Graph()
        saver = graph.add_node(registry.instantiate(SAVE))
        assert graph.report_links == {}
        assert "choose the report page" in report_problem(graph, saver.id)

    def test_editing_the_page_moves_the_edges_and_dirties_the_saver(self, flow):
        graph, headline, saver = flow
        other = graph.add_node(echo("Footer", "bye"))
        saver.dirty = False
        graph.set_page_body("r1", "![[Footer]]")
        assert graph.report_sources(saver.id) == [other.id]
        assert saver.dirty

    def test_renaming_a_node_follows_the_label(self, flow):
        graph, headline, saver = flow
        graph.set_label(headline.id, "Renamed")
        assert graph.report_sources(saver.id) == []
        graph.set_label(headline.id, "Headline")
        assert graph.report_sources(saver.id) == [headline.id]

    def test_a_report_card_on_the_page_brings_what_it_shows(
            self, flow, registry):
        """Its text is set on the page too: the nodes that names, the ones
        wired to it, and the same of a card shown in it."""
        graph, headline, saver = flow
        costs = graph.add_node(echo("Costs"))
        rate = graph.add_node(echo("Rate"))
        graph.add_node(echo("a"))       # an input's name is its wire
        outer, inner = (graph.add_node(registry.instantiate(
            "flograph.viz.report_card")) for _ in range(2))
        graph.set_label(outer.id, "Summary")
        graph.connect(inner.id, "text", outer.id, "a")
        graph.connect(rate.id, "value", inner.id, "a")
        graph.set_param(outer.id, "text", "![[a]] and ![[costs]]")
        # each shows the other: that has to end somewhere
        graph.set_param(inner.id, "text", "![[Headline]] ![[a]] ![[Summary]]")
        graph.set_page_body("r1", "![[Summary]]")
        assert set(graph.report_sources(saver.id)) == {
            outer.id, inner.id, headline.id, costs.id, rate.id}

        graph.mark_clean(saver.id)
        graph.set_param(inner.id, "text", "Nothing here")
        assert set(graph.report_sources(saver.id)) == {
            outer.id, inner.id, costs.id}
        assert saver.dirty

    def test_a_page_embedding_something_downstream_is_a_loop(self, flow):
        graph, headline, saver = flow
        after = graph.add_node(echo("After"))
        graph.connect(saver.id, "flow", after.id, "flow")
        graph.set_page_body("r1", "![[After]]")
        assert graph.report_sources(saver.id) == []
        assert "loop" in report_problem(graph, saver.id)

    def test_the_page_text_is_in_the_fingerprint(self, flow):
        """Or a reopened project would restore the file path of a report
        whose text has since been rewritten, and not save it again."""
        graph, _headline, saver = flow
        before = node_fingerprint(graph, saver.id, {})
        graph.set_page_body("r1", "# Weekly\n\nnew words ![[Headline]]")
        assert node_fingerprint(graph, saver.id, {}) != before

    def test_a_dashboard_page_is_not_offered(self, registry):
        spec = registry.get(SAVE).param("page")
        assert spec.type == "page_ref" and spec.ref_kind == "report"


# -------------------------------------------------------- file names

NOW = datetime(2026, 9, 24, 14, 5, 9)


class TestNames:

    def test_tokens(self):
        assert (expand_name("out/{page} {date} {time}.html", "Q3: Sales", NOW)
                == "out/Q3- Sales 2026-09-24 14-05-09.html")
        assert expand_name("{datetime}", "", NOW) == "2026-09-24 14-05-09"

    def test_an_unknown_token_is_an_error(self):
        with pytest.raises(ReportExportError, match="{dte}"):
            expand_name("{dte}.html", "x", NOW)

    def test_the_extension_is_added(self, tmp_path):
        assert target_path(str(tmp_path / "r"), "PDF", "", "Overwrite",
                           NOW).endswith("r.pdf")
        assert target_path(str(tmp_path / "r.htm"), "HTML", "", "Overwrite",
                           NOW).endswith("r.htm")

    def test_if_exists(self, tmp_path):
        (tmp_path / "r.html").write_text("old")
        (tmp_path / "r (2).html").write_text("old")
        name = str(tmp_path / "r.html")
        assert target_path(name, "HTML", "", "Overwrite", NOW) == name
        assert target_path(name, "HTML", "", "Add a number",
                           NOW) == str(tmp_path / "r (3).html")
        with pytest.raises(ReportExportError, match="already exists"):
            target_path(name, "HTML", "", "Fail", NOW)

    def test_empty(self):
        with pytest.raises(ReportExportError, match="no file set"):
            target_path("  ", "HTML", "", "Overwrite", NOW)


# ------------------------------------------------------- the round trip

@pytest.fixture
def exporting(qapp, flow):
    from flograph.ui.report.node_export import ReportNodeExporter
    graph, headline, saver = flow
    engine = ExecutionEngine(graph)
    exporter = ReportNodeExporter(engine)
    yield graph, engine, headline, saver
    exporter.close()


class TestSaving:

    def test_saves_html_and_hands_it_on(self, qtbot, exporting, tmp_path):
        graph, engine, _headline, saver = exporting
        graph.set_param(saver.id, "path", str(tmp_path / "out" / "{page}"))
        graph.set_param(saver.id, "output_html", True)
        assert wait_run(qtbot, engine, engine.run_all)
        written = tmp_path / "out" / "Weekly.html"
        outputs = engine.cache.outputs_for(saver.id)
        assert outputs["path"] == str(written)
        text = written.read_text(encoding="utf-8")
        assert "Sales are" in text and "<title>Weekly</title>" in text
        assert outputs["html"] == text

    def test_saves_a_pdf(self, qtbot, exporting, tmp_path):
        graph, engine, _headline, saver = exporting
        graph.set_param(saver.id, "format", "PDF")
        graph.set_param(saver.id, "path", str(tmp_path / "weekly"))
        assert wait_run(qtbot, engine, engine.run_all)
        assert (tmp_path / "weekly.pdf").read_bytes()[:5] == b"%PDF-"
        assert engine.cache.outputs_for(saver.id)["html"] == ""

    def test_html_only_writes_nothing(self, qtbot, exporting, tmp_path):
        graph, engine, _headline, saver = exporting
        graph.set_param(saver.id, "output_html", True)
        assert wait_run(qtbot, engine, engine.run_all)
        outputs = engine.cache.outputs_for(saver.id)
        assert outputs["path"] == "" and "Sales are" in outputs["html"]

    def test_fail_if_it_exists(self, qtbot, exporting, tmp_path):
        graph, engine, _headline, saver = exporting
        (tmp_path / "r.html").write_text("keep me")
        graph.set_param(saver.id, "path", str(tmp_path / "r.html"))
        graph.set_param(saver.id, "if_exists", "Fail")
        assert not wait_run(qtbot, engine, engine.run_all)
        assert (tmp_path / "r.html").read_text() == "keep me"
        assert "already exists" in saver.status_message

    def test_a_changed_embed_saves_again(self, qtbot, exporting, tmp_path):
        graph, engine, headline, saver = exporting
        target = tmp_path / "r.html"
        graph.set_param(saver.id, "path", str(target))
        assert wait_run(qtbot, engine, engine.run_all)
        graph.set_param(headline.id, "text", "Sales are flat")
        assert saver.dirty
        assert wait_run(qtbot, engine, engine.run_all)
        assert "flat" in target.read_text(encoding="utf-8")

    def test_so_does_one_in_a_column(self, qtbot, exporting, tmp_path):
        """The file kept the old figure: what stands in columns wasn't seen."""
        graph, engine, headline, saver = exporting
        graph.set_page_body(
            "r1", "```columns\nThis week\n---\n![[Headline]]\n```\n")
        target = tmp_path / "r.html"
        graph.set_param(saver.id, "path", str(target))
        assert wait_run(qtbot, engine, engine.run_all)
        assert "Sales are" in target.read_text(encoding="utf-8")
        graph.set_param(headline.id, "text", "Sales are flat")
        assert saver.dirty
        assert wait_run(qtbot, engine, engine.run_all)
        assert "flat" in target.read_text(encoding="utf-8")

    @pytest.mark.parametrize("wired", [False, True])
    def test_so_does_one_inside_a_report_card(self, qtbot, exporting, registry,
                                              tmp_path, wired):
        """The file kept the old figure, and Save Report stayed green. One
        wired to the card, with Drop Output on, had gone before the page was
        drawn."""
        graph, engine, headline, saver = exporting
        card = graph.add_node(registry.instantiate("flograph.viz.report_card"))
        graph.set_label(card.id, "Summary")
        graph.set_param(card.id, "text",
                        "So: ![[a]]" if wired else "So: ![[Headline]]")
        if wired:
            graph.connect(headline.id, "value", card.id, "a")
            graph.set_drop_output(headline.id, True)
        graph.set_page_body("r1", "![[Summary]]")
        target = tmp_path / "r.html"
        graph.set_param(saver.id, "path", str(target))
        assert wait_run(qtbot, engine, engine.run_all)
        assert "Sales are" in target.read_text(encoding="utf-8")
        graph.set_param(headline.id, "text", "Sales are flat")
        assert saver.dirty
        assert wait_run(qtbot, engine, engine.run_all)
        assert "flat" in target.read_text(encoding="utf-8")


@pytest.mark.parametrize("where", ["page", "card", "card in a card"])
def test_a_page_with_the_date_on_it_is_saved_again_the_next_day(
        qtbot, exporting, registry, tmp_path, where):
    from flograph import sources
    graph, engine, _headline, saver = exporting
    text = "As of ![[Flograph.date]]"
    for label in {"page": [], "card": ["A"], "card in a card": ["A", "B"]}[
            where]:
        card = graph.add_node(registry.instantiate("flograph.viz.report_card"))
        graph.set_label(card.id, label)
        graph.set_param(card.id, "text", text)
        text = f"![[{label}]]"
    graph.set_page_body("r1", text)
    graph.set_param(saver.id, "path", str(tmp_path / "r.html"))
    assert wait_run(qtbot, engine, engine.run_all)
    assert [r["path"] for r in engine.cache.reads[saver.id]["reads"]
            if r["kind"] == sources.CLOCK] == ["day"]


def test_with_nothing_to_draw_it_says_why(qtbot, flow, tmp_path):
    """Nothing registered: the node fails at once and says so, rather than
    waiting for a render nobody will do."""
    graph, _headline, saver = flow
    graph.set_param(saver.id, "path", str(tmp_path / "r.html"))
    engine = ExecutionEngine(graph)
    assert not wait_run(qtbot, engine, engine.run_all)
    assert "nothing here can draw a report" in saver.status_message


def test_without_a_font_nothing_is_saved(qtbot, exporting, tmp_path,
                                         monkeypatch):
    """Every letter would have been a black box, and the run a success."""
    graph, engine, _headline, saver = exporting
    monkeypatch.setattr(QFontDatabase, "families", lambda *args: [])
    target = tmp_path / "r.pdf"
    graph.set_param(saver.id, "format", "PDF")
    graph.set_param(saver.id, "path", str(target))
    assert not wait_run(qtbot, engine, engine.run_all)
    assert "no fonts" in saver.status_message and not target.exists()


# ------------------------------------------------- in the old one's place

IN_USE = "If it is open in another program"


@contextlib.contextmanager
def takes_no_new_file(folder):
    """What is in this folder may be changed, and nothing added to it."""
    def allow(*rule):
        subprocess.run(["icacls", str(folder), *rule], check=True,
                       stdout=subprocess.DEVNULL)
    if sys.platform == "win32":
        everyone = "*S-1-1-0"           # whatever its name is on this PC
        allow("/deny", f"{everyone}:(WD)")
    else:
        folder.chmod(0o555)
    try:
        try:
            (folder / "probe").touch()
        except PermissionError:
            yield
        else:
            (folder / "probe").unlink()
            pytest.skip("this user may add a file anywhere")
    finally:
        if sys.platform == "win32":
            allow("/remove:d", everyone)
        else:
            folder.chmod(0o755)


class TestTheOldReport:
    """It stays whole until the new one is finished, and there is never a
    second file left beside it."""

    @pytest.fixture
    def old(self, tmp_path):
        target = tmp_path / "Weekly.pdf"
        target.write_bytes(b"last week's")
        yield target
        assert [p.name for p in tmp_path.iterdir()] == [target.name]

    def test_is_replaced(self, old):
        put_in_place(str(old), b"new")
        assert old.read_bytes() == b"new"

    def test_stop_leaves_it(self, old):
        def stopped():
            raise NodeCancelled()
        with pytest.raises(NodeCancelled):
            put_in_place(str(old), b"new", stopped=stopped)
        assert old.read_bytes() == b"last week's"

    def test_so_does_a_full_disk(self, old, monkeypatch):
        def full(path):
            raise OSError(28, "No space left on device", path)
        monkeypatch.setattr(report_export, "flush_to_disk", full)
        with pytest.raises(OSError, match="No space left") as failure:
            put_in_place(str(old), b"new")
        # what somebody looks for is the report, not the file beside it
        assert failure.value.filename == str(old)
        assert old.read_bytes() == b"last week's"

    def test_so_does_one_that_may_not_be_changed(self, old):
        old.chmod(0o444)
        try:
            if os.access(old, os.W_OK):
                pytest.skip("this user may change any file")
            with pytest.raises(PermissionError):
                put_in_place(str(old), b"new")
            assert old.read_bytes() == b"last week's"
        finally:
            old.chmod(0o644)

    @pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses "
                        "to replace a file that is open")
    def test_so_does_one_that_is_open(self, old):
        with open(old, "rb"), pytest.raises(PermissionError):
            put_in_place(str(old), b"new", patience=0)
        assert old.read_bytes() == b"last week's"

    @pytest.mark.parametrize("fmt", ["HTML", "PDF"])
    def test_a_run_says_so_in_words(self, qtbot, exporting, old, monkeypatch,
                                    fmt):
        def in_use(part, target, patience):
            raise FileInUse(13, "Permission denied", str(target))
        monkeypatch.setattr(report_export, "replace_file", in_use)
        graph, engine, _headline, saver = exporting
        graph.set_param(saver.id, "format", fmt)
        name = target_path(str(old), fmt, "", "Overwrite")
        graph.set_param(saver.id, "path", name)
        assert not wait_run(qtbot, engine, engine.run_all)
        assert IN_USE in saver.status_message
        assert name in saver.status_message
        assert "Errno" not in saver.status_message
        assert old.read_bytes() == b"last week's"

    def test_a_folder_that_takes_no_new_file(self, old, closed):
        """There the old report was always written over, which somebody may
        be allowed to who may not add a file."""
        said = put_in_place(str(old), b"new")
        assert old.read_bytes() == b"new"
        assert "No new file may be made" in said
        with pytest.raises(PermissionError):    # and here nothing can be
            put_in_place(str(old.with_name("other.pdf")), b"new")

    def test_stop_leaves_it_there_as_well(self, old, closed):
        def stopped():
            raise NodeCancelled()
        with pytest.raises(NodeCancelled):
            put_in_place(str(old), b"new", stopped=stopped)
        assert old.read_bytes() == b"last week's"

    def test_the_step_says_that_it_was_written_over(self, qtbot, exporting,
                                                    old, closed):
        graph, engine, _headline, saver = exporting
        graph.set_param(saver.id, "path", str(old.with_name("Weekly.pdf")))
        graph.set_param(saver.id, "format", "PDF")
        said = []
        engine.node_log.connect(lambda _id, line, _stream: said.append(line))
        assert wait_run(qtbot, engine, engine.run_all)
        assert old.read_bytes().startswith(b"%PDF")
        assert sum("No new file may be made" in line for line in said) == 1

    @pytest.fixture
    def closed(self, old):
        """The folder of the old report, where nobody may add a file."""
        with takes_no_new_file(old.parent):
            yield

    def test_a_link_goes_on_pointing_where_it_did(self, tmp_path):
        target, link = tmp_path / "there.pdf", tmp_path / "here.pdf"
        target.write_bytes(b"old")
        try:
            link.symlink_to(target)
        except OSError:
            pytest.skip("no links for this user")
        put_in_place(str(link), b"new")
        assert link.is_symlink() and target.read_bytes() == b"new"


def test_what_a_run_that_was_ended_left_is_cleared_up(qtbot, exporting,
                                                      tmp_path):
    """By the next report into that folder: only what is certainly ours, and
    old enough not to be one that is being written just now."""
    ours, young = ".~0123456789.tmp", ".~aaaaaaaaaa.tmp"
    not_ours = [".~lock.tmp", "x.~0123456789.tmp", ".~0123456789.tmp.pdf",
                "~0123456789.tmp"]
    day_ago = time.time() - 25 * 60 * 60
    for name in (ours, young, *not_ours):
        (tmp_path / name).write_text("half")
        if name != young:
            os.utime(tmp_path / name, (day_ago, day_ago))
    graph, engine, _headline, saver = exporting
    graph.set_param(saver.id, "path", str(tmp_path / "Weekly.html"))
    assert wait_run(qtbot, engine, engine.run_all)
    left = {path.name for path in tmp_path.iterdir()}
    assert left == {"Weekly.html", young, *not_ours}


def test_stop_reaches_a_report_that_is_drawn_already(fake_ctx, tmp_path):
    """Between the last look at Stop and the swap."""
    target = tmp_path / "r.html"
    target.write_text("old")
    ctx = fake_ctx()

    def drawn(request):
        request.path, request.content = str(target), b"new"
        request.done()
        ctx.check_cancelled = stop
        return True

    def stop():
        raise NodeCancelled()
    report_export.register(drawn)
    try:
        with pytest.raises(NodeCancelled):
            report_export.export(ctx, "r1", "HTML", str(target), "Overwrite",
                                 False, False)
    finally:
        report_export.unregister(drawn)
    assert target.read_text() == "old"


def test_a_name_is_given_to_one_report_at_a_time(fake_ctx, tmp_path):
    """Two branches of a flow save at the same moment. The second has its
    name before the first is on the disk."""
    order = []

    def drawn(request):
        report_export.prepare_path(request, "x")
        request.content = request.page_id.encode()
        if request.page_id == "first":
            save("second", "Add a number")
            with pytest.raises(ReportExportError, match="already exists"):
                save("third", "Fail")
        order.append(request.page_id)
        request.done()
        return True

    def save(page_id, if_exists):
        report_export.export(fake_ctx(), page_id, "HTML",
                             str(tmp_path / "r"), if_exists, False, False)
    report_export.register(drawn)
    try:
        save("first", "Add a number")
        assert order == ["second", "first"]
        assert {p.name: p.read_text() for p in tmp_path.iterdir()} \
            == {"r.html": "first", "r (2).html": "second"}
        # and one that is no longer wanted keeps none
        (tmp_path / "r.html").unlink()
        save("fourth", "Fail")
    finally:
        report_export.unregister(drawn)
    assert (tmp_path / "r.html").read_text() == "fourth"


def test_a_saved_pdf_leaves_no_document_behind(qtbot, exporting, tmp_path,
                                               monkeypatch):
    """The copy it is printed from stayed in memory until flograph closed:
    about 12 MB for a page with one chart, and a report for every customer
    came to half a gigabyte."""
    made, gone, clone = [], [], QTextDocument.clone

    def counted(document, *args):
        copy = clone(document, *args)
        made.append(1)
        # Not `shiboken6.isValid`: PySide forgets a copy with its original,
        # and that is when it is left behind.
        copy.destroyed.connect(lambda *_: gone.append(1), Qt.DirectConnection)
        return copy
    monkeypatch.setattr(QTextDocument, "clone", counted)
    graph, engine, headline, saver = exporting
    graph.set_param(saver.id, "format", "PDF")
    graph.set_param(saver.id, "path", str(tmp_path / "r.pdf"))
    for number in range(5):
        graph.set_param(headline.id, "text", f"Report {number}")
        assert wait_run(qtbot, engine, engine.run_all)
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert len(made) == len(gone) >= 5


# ------------------------------------------------ what it says of the run

def words_of(path):
    html = path.read_text(encoding="utf-8")
    text = re.sub(r"<style.*?</style>|<[^>]+>", " ", html, flags=re.DOTALL)
    return re.sub(r"(\s|&nbsp;|\xa0)+", " ", text)


class TestTheStateOfTheRun:
    """A report is saved in the middle of a run, and is read long after it:
    it said "Running…" for good."""

    FACTS = ("Now ![[flograph.status]]. Went ![[flograph.run_result]], left "
             "![[flograph.out_of_date]], last ![[flograph.last_run]].")

    @pytest.fixture
    def saved(self, qtbot, exporting, tmp_path):
        graph, engine, _headline, saver = exporting
        app_facts.set_provider(graph, lambda: app_facts.of_engine(
            engine, "C:/flows/sales.flograph"))
        graph.set_param(saver.id, "path", str(tmp_path / "r.html"))
        graph.set_param(saver.id, "if_errors", "Save anyway")

        def save(more=""):
            graph.set_page_body("r1", self.FACTS + more)
            wait_run(qtbot, engine, engine.run_all)
            return words_of(tmp_path / "r.html")
        return graph, engine, saver, save

    def test_all_well_so_far(self, saved):
        graph, engine, saver, save = saved
        after = graph.add_node(echo("After"))       # and this is yet to run
        graph.connect(saver.id, "flow", after.id, "flow")
        said = save(" In ![[flograph.file]].")
        assert "Up to date · last run" in said and "Running" not in said
        assert "Went OK, left 0, last " in said and "not run yet" not in said
        assert "In sales.flograph." in said
        # the page in the window goes by the window again
        assert app_facts.state_for(graph).to_come == frozenset()
        assert app_facts.state_for(graph).last_run.ok

    def test_a_step_that_failed(self, saved):
        graph, _engine, _saver, save = saved
        graph.add_node(boom("Chart"))
        said = save("\n\n![[Chart]]")
        assert "1 node failed" in said and "Went failed" in said

    def test_a_step_that_was_left_out(self, saved):
        """It waits to be asked, so this run will not get to it."""
        graph, _engine, _saver, save = saved
        waits = graph.add_node(echo("Waits"))
        graph.set_manual(waits.id, True)
        assert "1 node out of date" in save()


# ---------------------------------------------------- a report with errors

BOOM = """
NODE = {"label": "Boom", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "fail", "type": "bool", "default": True}]
def run(ctx):
    if ctx.params["fail"]:
        raise RuntimeError("no data today")
    return {"value": "the chart"}
"""


def boom(label):
    node = NodeInstance.create(parse_spec(BOOM, "test.boom"))
    node.label_override = label
    return node


class TestErrors:

    def test_a_failed_embed_is_not_saved(self, qtbot, exporting, tmp_path):
        graph, engine, _headline, saver = exporting
        graph.add_node(boom("Chart"))
        graph.set_page_body("r1", "![[Headline]]\n\n![[Chart]]")
        graph.set_param(saver.id, "path", str(tmp_path / "r.html"))
        assert not wait_run(qtbot, engine, engine.run_all)
        assert not (tmp_path / "r.html").exists()
        # taken down quietly with it, like anything below a failure
        assert saver.status == NodeStatus.IDLE and saver.dirty

    def test_an_embed_of_nothing_is_not_saved(self, qtbot, exporting,
                                              tmp_path):
        graph, engine, _headline, saver = exporting
        graph.set_page_body("r1", "![[Headline]]\n\n![[Typo]]")
        graph.set_param(saver.id, "path", str(tmp_path / "r.html"))
        assert not wait_run(qtbot, engine, engine.run_all)
        assert not (tmp_path / "r.html").exists()
        assert "Typo" in saver.status_message
        assert "Save anyway" in saver.status_message

    def test_save_anyway_saves_round_a_failure(self, qtbot, exporting,
                                               tmp_path):
        """The chart fails in the same run: the saver is not taken down
        with it, and the file has everything else in it."""
        graph, engine, _headline, saver = exporting
        graph.add_node(boom("Chart"))
        graph.set_page_body("r1", "![[Headline]]\n\n![[Chart]]")
        graph.set_param(saver.id, "path", str(tmp_path / "r.html"))
        graph.set_param(saver.id, "if_errors", "Save anyway")
        wait_run(qtbot, engine, engine.run_all)
        assert "Sales are" in (tmp_path / "r.html").read_text(encoding="utf-8")
        assert engine.cache.outputs_for(saver.id)["path"]

    def test_a_failure_with_an_old_output_is_not_saved(self, qtbot,
                                                        exporting, tmp_path):
        """It ran once, then failed: its old chart is still cached, which
        must not pass for this run's."""
        graph, engine, _headline, saver = exporting
        chart = graph.add_node(boom("Chart"))
        graph.set_param(chart.id, "fail", False)
        graph.set_page_body("r1", "![[Chart]]")
        target = tmp_path / "r.html"
        graph.set_param(saver.id, "path", str(target))
        assert wait_run(qtbot, engine, engine.run_all)
        target.unlink()
        graph.set_param(chart.id, "fail", True)
        assert not wait_run(qtbot, engine, engine.run_all)
        assert not target.exists()


# ------------------------------------------- a table wider than its paper

WIDE = """
NODE = {"label": "Months", "category": "Test", "inputs": [],
        "outputs": [("table", "dataframe"), ("style", "any")]}
PARAMS = [{"name": "rules", "type": "text", "default": ""}]
def run(ctx):
    import pandas as pd
    from flograph.core.table_format import style_payload
    return {"table": pd.DataFrame([[1240311.25] * 25] * 3, columns=[
                "Region", *(f"Month {n}" for n in range(24))]),
            "style": style_payload({"format_rules": ctx.params["rules"],
                                    "hide": ""})}
"""


class TestATableTooWideForThePaper:
    @pytest.fixture
    def save(self, qtbot, exporting, tmp_path):
        """`(the table's rules, Save Report's settings) -> (did it go well,
        what the step logged, the step, the file)`."""
        graph, engine, _headline, saver = exporting
        table = graph.add_node(NodeInstance.create(
            parse_spec(WIDE, "test.months")))
        graph.set_page_body("r1", "![[Headline]]\n\n![[Months]]")
        target = tmp_path / "r.pdf"
        logged = []
        engine.node_log.connect(
            lambda nid, line: nid == saver.id and logged.append(line))

        def run(rules="", **settings):
            graph.set_param(table.id, "rules", rules)
            for name, value in {"format": "PDF", "path": str(target),
                                **settings}.items():
                graph.set_param(saver.id, name, value)
            went_well = wait_run(qtbot, engine, engine.run_all)
            return went_well, "\n".join(logged), saver, target
        return run

    def test_the_log_says_that_it_is_in_parts(self, save):
        went_well, log, saver, target = save()
        assert went_well and target.exists() and saver.lost == ()
        assert "“Months” is too wide for its place on the paper" in log
        assert "one under the other" in log

    def test_handing_on_the_web_page_as_well_changes_nothing(self, save):
        """It is drawn in another way, and once was what got printed."""
        from PySide6.QtPdf import QPdfDocument

        def words(path):
            document = QPdfDocument()
            document.load(str(path))
            said = "".join(document.getAllText(n).text()
                           for n in range(document.pageCount()))
            document.close()
            return said

        _went_well, _log, _saver, target = save()
        alone = words(target)
        assert alone.count("1,240,311.25") >= 3 * 25
        went_well, _log, _saver, target = save(output_html=True)
        assert went_well and words(target) == alone

    def test_letters_nobody_can_read_are_told(self, save):
        """Under a heading of its own a table can't be set in parts. With
        nobody there to look at the page, the step's light says it."""
        went_well, _log, saver, target = save(
            '"Month *" heading "This year"')
        assert went_well and target.exists()
        (said,) = saver.lost
        assert re.search(r"“Months” is too wide .* letters of [\d.]+ pt, too "
                         r"small to read", said)

    def test_one_that_is_cut_off_is_not_saved(self, save, monkeypatch):
        from flograph.ui.report import settle
        monkeypatch.setattr(settle.Settler, "_width", lambda *_: 1.0)
        # and nothing that could still be broken
        monkeypatch.setattr(settle, "_too_wide", lambda *_: [])
        went_well, _log, saver, target = save()
        assert not went_well and not target.exists()
        assert ("The table “Region…” is wider than the paper"
                in saver.status_message)
        went_well, log, saver, target = save(if_errors="Save anyway")
        assert went_well and target.exists()
        assert "warning: The table “Region…” is wider than the paper" in log


# ------------------------------------------- a chart that is not drawn

PLOTLY = """
NODE = {"label": "Chart", "category": "Test", "inputs": [],
        "outputs": [("chart", "any")]}
def run(ctx):
    import plotly.graph_objects as go
    one = go.Figure(go.Bar(x=["a", "b"], y=[1, 2]))
    return {"chart": %s}
"""

WEB = """
NODE = {"label": "Chart", "category": "Test", "inputs": [],
        "outputs": [("html", "string")], "card": "webview"}
def run(ctx):
    return {"html": "<h1>One</h1>"}
"""


@pytest.fixture
def charting(exporting, tmp_path):
    """Save Report on a page with a chart: `(chart's script, how it is
    embedded, format) -> (engine, saver, where it is saved)`."""
    pytest.importorskip("PySide6.QtWebEngineWidgets")
    pytest.importorskip("plotly")
    graph, engine, _headline, saver = exporting

    def make(script=PLOTLY % "one", embed="![[Chart]]", form="HTML"):
        graph.add_node(NodeInstance.create(parse_spec(script, "test.chart")))
        graph.set_page_body("r1", f"![[Headline]]\n\n{embed}")
        graph.set_param(saver.id, "format", form)
        target = tmp_path / f"r.{form.lower()}"
        graph.set_param(saver.id, "path", str(target))
        return engine, saver, target
    return make


class TestAChartThatIsNotDrawn:
    """A hidden browser page draws the charts of a report. One that is slow
    or that doesn't load leaves a gap, and a report with a gap isn't saved."""

    @pytest.fixture(params=["slow", "not loading"], autouse=True)
    def trouble(self, request, monkeypatch, tmp_path):
        from PySide6.QtCore import QUrl

        from flograph.ui import webprofile
        from flograph.ui.report import html_snapshot, plotly_snapshot
        for module in (plotly_snapshot, html_snapshot):
            monkeypatch.setattr(module, "_SNAPSHOTTER", module._Snapshotter())
            module.clear_cache()
        if request.param == "slow":
            monkeypatch.setattr(plotly_snapshot, "LOAD_TIMEOUT_MS", 1)
            monkeypatch.setattr(html_snapshot, "LOAD_TIMEOUT_MS", 1)
            return
        nowhere = tmp_path / "gone" / "page.html"
        monkeypatch.setattr(plotly_snapshot, "LOAD_TIMEOUT_MS", 400)
        monkeypatch.setattr(plotly_snapshot._SNAPSHOTTER, "_shell_url",
                            lambda: QUrl.fromLocalFile(str(nowhere)))
        monkeypatch.setattr(webprofile, "write_page",
                            lambda path, html: QUrl.fromLocalFile(str(nowhere)))

    @pytest.fixture(autouse=True)
    def no_other_way(self, monkeypatch):
        """kaleido would draw it, where that is installed."""
        def refuse(*args, **kwargs):
            raise RuntimeError("no kaleido")
        figures = pytest.importorskip("plotly.basedatatypes")
        monkeypatch.setattr(figures.BaseFigure, "to_image", refuse)

    @pytest.mark.parametrize("form", ["HTML", "PDF"])
    @pytest.mark.parametrize("script, embed", [
        (PLOTLY % "one", "![[Chart]]"),
        (PLOTLY % "one", "![[Chart|live]]"),
        (PLOTLY % "[one, one]", "![[Chart]]"),
        (PLOTLY % "one", "```columns\nLeft\n---\n![[Chart]]\n```"),
        (WEB, "![[Chart]]"),
    ], ids=["chart", "live", "list", "column", "web view"])
    def test_the_report_is_not_saved(self, qtbot, charting, script, embed,
                                     form):
        engine, saver, target = charting(script, embed, form)
        assert not wait_run(qtbot, engine, engine.run_all, timeout=60000)
        assert not target.exists()
        assert saver.status == NodeStatus.ERROR
        assert "“Chart” could not be drawn" in saver.status_message


def test_a_picture_that_cant_be_read_is_a_gap_too(qtbot, charting,
                                                  monkeypatch):
    """Qt refuses one that is too large, and an empty place was saved."""
    from flograph.ui.report import plotly_snapshot
    monkeypatch.setattr(plotly_snapshot, "snapshot",
                        lambda *args: b"\x89PNG and no more")
    engine, saver, target = charting()
    assert not wait_run(qtbot, engine, engine.run_all, timeout=60000)
    assert not target.exists()
    assert "“Chart” could not be drawn" in saver.status_message


def test_a_report_that_is_asked_for_while_another_is_drawn(
        qtbot, charting, monkeypatch, tmp_path):
    """The window was drawing a page and waited for a picture, and the step
    asked just then: its charts were saved as the grey boxes that stand in
    for them until they are drawn."""
    from flograph.ui.report import plotly_snapshot, render
    boxes = []
    a_picture = render.placeholder_png(40, 30)
    monkeypatch.setattr(render, "placeholder_png",
                        lambda *size: boxes.append(size) or a_picture)
    monkeypatch.setattr(plotly_snapshot._Snapshotter, "png",
                        lambda self, *args: a_picture)
    monkeypatch.setattr(plotly_snapshot._Snapshotter, "request",
                        lambda self, *args: None)
    plotly_snapshot.clear_cache()
    engine, saver, target = charting()
    asked = report_export._live()[-1].__self__.asked
    with qtbot.waitSignal(engine.run_finished, timeout=60000) as finished:
        with plotly_snapshot.deferred(None):
            with qtbot.waitSignal(asked, timeout=60000):
                engine.run_all()
            assert not target.exists()
    assert finished.args[0], saver.status_message
    assert target.exists() and not boxes
    plotly_snapshot.clear_cache()
