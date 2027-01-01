"""When the data behind a report was read (engine.data_read), and the line that
says so at the end of a report page. It may never say later than the truth: a
report with last week's figures under today's date is worse than no date."""
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import replace
from datetime import datetime

import pandas as pd
import pytest

from flograph import folders, sources
from flograph.core import Graph, NodeInstance, parse_spec
from flograph.core.graph import Page
from flograph.core.node import NodeStatus
from flograph.core.page_setup import PageSetup, expand, shows_date
from flograph.engine import ExecutionEngine, cache_persistence, data_read
from flograph.engine.cache import OutputCache
from flograph.engine.data_read import DataRead
from flograph.ui.report import export, preview
from flograph.ui.report.html import report_html
from flograph.ui.report.preview import (
    PagedPreview, paginate, paginate_in_background)
from flograph.ui.report.render import (
    finish_body, render_card, render_report, stage_report)


def at(month, day, hour=7, minute=2):
    return datetime(2026, month, day, hour, minute).timestamp()


NOV, OLD, NEW = at(11, 28), at(12, 22, 10, 42), at(12, 26)
TODAY = "Data read on 26 December 2026 at 07:02."

OWN = """
NODE = {"label": "Own", "category": "Test", "inputs": [("a", "any",
        {"optional": True})], "outputs": [("value", "any")]}
def run(ctx, a=None):
    return {"value": a}
"""


def file(saved=NEW - 3600, path="C:/x/sales.csv"):
    return {"kind": "file", "path": path, "sig": [10, int(saved * 1e9)]}


class Flow:
    """A graph and its results, with times of our own."""

    def __init__(self, registry):
        self.registry = registry
        self.graph, self.cache = Graph(), OutputCache()

    def add(self, kind, label, made=NEW, *, above=(), reads=None, when=None,
            result=True, **settings):
        node = self.graph.add_node(
            NodeInstance.create(parse_spec(OWN, "test.own"))
            if kind == "own" else self.registry.instantiate("flograph." + kind))
        self.graph.set_label(node.id, label)
        for name, value in settings.items():
            self.graph.set_param(node.id, name, value)
        for source in above:
            self.graph.connect(source.id, source.spec.outputs[0].name,
                               node.id, node.spec.inputs[0].name)
        if result:
            self.cache.set(node.id, {
                port.name: pd.DataFrame({"n": [1]}) if port.name == "table"
                else 1 for port in node.spec.outputs}, 0.0)
            self.cache.get(node.id).timestamp = made
        if reads is not None:
            self.cache.reads[node.id] = {
                "when": made - 5 if when is None else when, "reads": reads}
        for each in self.graph.nodes.values():
            self.graph.mark_clean(each.id)
            self.graph.set_status(each.id, NodeStatus.DONE)
        return node

    def engine(self):
        engine = ExecutionEngine(self.graph)
        engine.cache = self.cache
        return engine

    def behind(self, *nodes):
        def of(ids):
            return data_read.behind(self.graph, self.cache, ids)
        # asked for all steps in one go, it is the same for each of them
        assert data_read.last_reads(self.graph, self.cache) == {
            nid: of([nid]).last for nid in self.graph.nodes
            if of([nid]).last is not None}
        return of([n.id for n in nodes])

    def page(self, body, setup=None, **options):
        return render_report(body, self.graph, self.cache,
                             setup=setup or PageSetup(), **options)


@pytest.fixture
def flow(registry, qapp):
    return Flow(registry)


@pytest.fixture
def sales(flow):
    """A CSV read on the 26th, and a table of it called Sales."""
    read = flow.add("io.read_csv", "CSV", reads=[file()], when=NEW)
    return flow.add("viz.show_table", "Sales", NEW + 60, above=[read])


def text_of(rendered):
    return rendered.document.toPlainText().strip()


def seen_on(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(
        r"<(style|script|title).*?</\1>", "", html, flags=re.S)))


# ---------------------------------------------- what each kind of step says

class TestTheTime:
    def test_a_file_is_dated_by_its_record(self, flow, sales):
        assert flow.behind(sales) == DataRead(NEW, NEW)

    def test_never_later_than_the_step_s_own_result(self, flow):
        """A file's record may say now where nobody knew: see
        `sources.from_before`."""
        read = flow.add("io.read_csv", "CSV", OLD, reads=[file()], when=NEW)
        assert flow.behind(read).last == OLD

    @pytest.mark.parametrize("kind", [
        "connect.sql_query", "connect.rest_paginate", "connect.http_request",
        "io.watch_folder", "io.read_html"])
    def test_what_leaves_no_file_is_dated_by_its_result(self, flow, kind):
        assert flow.behind(flow.add(kind, "Q", OLD)) == DataRead(OLD, OLD)

    def test_so_is_a_question_with_a_variable_or_a_wire_in_it(self, flow):
        body = flow.add("util.constant", "Body")
        asks = flow.add("connect.http_request", "Web", OLD, above=[body])
        flow.graph.add_node(flow.registry.instantiate("flograph.input.text"))
        name, = flow.graph.nodes.keys() - {body.id, asks.id}
        flow.graph.set_param(name, "variable", "region")
        query = flow.add("connect.sql_query", "Q", OLD,
                         query="select '${region}'")
        assert flow.graph.var_sources(query.id) == [name]
        assert flow.behind(asks) == flow.behind(query) == DataRead(OLD, OLD)

    def test_a_folder_looked_at_on_every_run_with_its_name_wired_in(
            self, flow):
        name = flow.add("util.constant", "Name")
        assert flow.behind(flow.add("io.watch_folder", "W", OLD,
                                    above=[name])) == DataRead(OLD, OLD)

    def test_code_of_your_own_may_have_read_anything(self, flow):
        assert flow.behind(flow.add("own", "Mine", OLD)) == DataRead(OLD, OLD)
        shell = flow.add("automation.shell_command", "Export", OLD)
        assert flow.behind(shell) == DataRead(OLD, OLD)

    def test_but_with_something_wired_in_it_works_on_that(self, flow):
        read = flow.add("io.read_csv", "CSV", OLD, reads=[file()], when=OLD)
        mine = flow.add("own", "Mine", NEW, above=[read])
        assert flow.behind(mine) == DataRead(OLD, OLD)

    @pytest.mark.parametrize("kind", [
        "io.table", "input.slider", "io.managed_folder", "util.constant",
        "ai.llm_config", "io.write_csv"])
    def test_what_was_typed_was_not_read(self, flow, kind):
        assert flow.behind(flow.add(kind, "Typed")) == DataRead()

    def test_nor_is_a_picture(self, flow, sales):
        logo = flow.add("viz.image", "Logo", OLD, when=OLD,
                        reads=[file(NOV, "C:/x/logo.png")])
        assert flow.behind(sales, logo) == DataRead(NEW, NEW)

    def test_a_step_let_go_of_is_dated_by_the_one_it_fed(self, flow):
        """Drop Output, and no file to go by."""
        query = flow.add("connect.sql_query", "Q", result=False)
        shown = flow.add("viz.show_table", "T", OLD, above=[query])
        assert flow.behind(shown) == DataRead(OLD, OLD)

    def test_one_that_has_no_record_yet_is_dated_by_its_result(self, flow):
        """As in a project an older flograph saved."""
        read = flow.add("io.read_csv_folder", "All", OLD, path="C:/x")
        assert flow.behind(read) == DataRead(OLD, OLD)

    def test_the_file_a_control_names_is_read_by_the_step_below(self, flow):
        """The control was set in November."""
        pick = flow.add("input.file_pick", "File", NOV, reads=[file(NOV)],
                        when=NOV)
        mine = flow.add("own", "Mine", NEW, above=[pick])
        assert flow.behind(mine) == DataRead(NEW, NEW, newest_file=NOV)
        assert flow.behind(pick) == DataRead()

    def test_a_step_without_a_result_shows_nothing(self, flow, sales):
        flow.cache.evict(sales.id)
        assert flow.behind(sales) == DataRead()

    def test_a_bypassed_step_reads_nothing(self, flow, sales):
        read, = flow.graph.predecessors(sales.id)
        flow.graph.nodes[read].bypassed = True
        assert flow.behind(sales) == DataRead()

    def test_what_only_had_to_run_first_is_not_on_the_page(self, flow, sales):
        other = flow.add("connect.sql_query", "Q", OLD)
        flow.graph.connect(other.id, "flow", sales.id, "flow")
        assert other.id in flow.graph.predecessors(sales.id)
        assert flow.behind(sales) == DataRead(NEW, NEW)


class TestWhatIsShownIsOlder:
    def test_a_frozen_table_says_when_its_rows_were_read(self, flow, sales):
        """Its CSV has been read again since."""
        flow.graph.set_frozen(sales.id, True)
        flow.cache.get(sales.id).timestamp = OLD
        assert flow.behind(sales).last == OLD

    def test_so_does_what_was_made_of_it_today(self, flow, sales):
        flow.cache.get(sales.id).timestamp = OLD
        again = flow.add("viz.show_table", "Again", NEW + 90, above=[sales])
        assert flow.behind(again).last == OLD

    def test_both_are_told_when_both_are_shown(self, flow, sales):
        """The same CSV by two ways, whichever is looked at first."""
        read, = flow.graph.predecessors(sales.id)
        flow.cache.get(sales.id).timestamp = OLD
        live = flow.add("viz.show_table", "Live", NEW + 60,
                        above=[flow.graph.nodes[read]])
        for shown in ([sales, live], [live, sales]):
            assert flow.behind(*shown) == DataRead(OLD, NEW)

    def test_two_sources(self, flow, sales):
        query = flow.add("connect.sql_query", "Q", OLD)
        assert flow.behind(sales, query) == DataRead(OLD, NEW)


class TestTheNewestFile:
    def test_a_feed_that_has_stopped(self, flow, sales):
        read, = flow.graph.predecessors(sales.id)
        flow.cache.reads[read]["reads"] = [file(NOV)]
        assert flow.behind(sales) == DataRead(NEW, NEW, newest_file=NOV)

    def test_the_newest_and_not_an_old_list_beside_it(self, flow, sales):
        prices = flow.add("io.read_csv", "Prices", when=NEW,
                          reads=[file(NOV, "C:/x/prices.csv")])
        assert flow.behind(sales, prices).newest_file is None

    @pytest.mark.parametrize("read, told", [
        ({"kind": "folder", "path": "C:/x", "sig": [2, "ab"],
          "newest": int(NOV * 1e9)}, True),
        ({"kind": "newest", "path": "C:/x/*.csv",
          "sig": [9, int(NOV * 1e9), "C:/x/a.csv"]}, True),
        # a database, with rows still in the log beside it
        ({"kind": "file", "path": "C:/x/a.db",
          "sig": [9, int(at(3, 1) * 1e9), 4, int(NOV * 1e9)]}, True),
        # noted by a flograph that did not know the date
        ({"kind": "folder", "path": "C:/x", "sig": [2, "ab"]}, False),
        # replaced since what is shown was made of it
        (file(NEW + 9999), False),
        # not there, and a folder with nothing in it
        ({"kind": "file", "path": "C:/x/b.csv", "sig": []}, False),
        ({"kind": "folder", "path": "C:/x", "sig": [0, "ab"]}, False),
        # the flow that Run Flow runs is not data, however old it is
        (file(NOV, "C:/x/child.flograph"), False)])
    def test_what_can_be_told_of_each_kind_of_read(self, flow, read, told):
        step = flow.add("io.read_csv", "CSV", reads=[read], when=NEW)
        assert flow.behind(step).newest_file == (NOV if told else None)

    def test_one_that_can_t_be_told_may_be_the_newest(self, flow):
        folder = {"kind": "folder", "path": "C:/x", "sig": [2, "ab"]}
        step = flow.add("io.read_csv", "CSV", reads=[file(NOV), folder])
        assert flow.behind(step).newest_file is None


class TestTheWords:
    @pytest.mark.parametrize("read, sentence, in_words", [
        (DataRead(), "", ""),
        (DataRead(NEW, NEW), TODAY, "26 December 2026 at 07:02"),
        # the same day: the older time, as it may not be too late
        (DataRead(NEW, NEW + 3600), TODAY, "26 December 2026 at 07:02"),
        (DataRead(OLD, NEW),
         "Data read between 22 December 2026 at 10:42 and 26 December 2026 "
         "at 07:02.",
         "22 December 2026 at 10:42 to 26 December 2026 at 07:02"),
        (DataRead(NEW, NEW, NOV),
         TODAY + " Newest file saved 28 November 2026.",
         "26 December 2026 at 07:02 (newest file saved 28 November 2026)")])
    def test_in_full_and_for_a_sentence_of_your_own(
            self, read, sentence, in_words):
        assert read.sentence() == sentence
        assert read.in_words() == in_words


# ---------------------------------------------------- what a step writes down

class TestTheRecord:
    @pytest.fixture
    def folder(self, tmp_path):
        for name, saved in (("a.csv", NOV), ("b.csv", OLD), ("c.txt", NEW)):
            (tmp_path / name).write_text("n\n1\n")
            os.utime(tmp_path / name, (saved, saved))
        return tmp_path

    def test_a_folder_read_file_by_file(self, folder):
        with sources.Reading([]) as reading:
            folders.discover(str(folder), [".csv"])
        assert sources.saved_at(reading.record()) == [OLD]

    @pytest.mark.parametrize("path, saved", [("", NEW), ("*.csv", OLD)])
    def test_a_folder_or_a_pattern_looked_at(self, folder, path, saved):
        record = (sources.look(str(folder / path)) if path else
                  sources.Reading([{"kind": "folder", "path": str(folder)}]))
        if not path:
            with record:
                pass
            record = record.record()
        assert sources.saved_at(record) == [saved]
        # and it says the same of whether anything has changed as ever
        assert sources.compare(record) == (sources.SAME, [])
        for read in record["reads"]:
            del read["newest"]
        assert sources.compare(record) == (sources.SAME, [])

    @pytest.mark.parametrize("when, kept", [
        (OLD, OLD), (4e9, None), (0.0, None), (None, None), ("x", None)])
    def test_run_flow_hands_on_how_long_ago_its_child_read(self, when, kept):
        with sources.Reading([]) as reading:
            sources.note_reads({"when": when, "reads": [file()]})
        said = reading.record()["when"]
        assert said == kept if kept else abs(said - time.time()) < 60


def test_a_saved_answer_of_a_child_flow_is_as_old_as_it_was(
        qtbot, tmp_path, registry, monkeypatch):
    """The child reads a database, which nothing in the parent could tell. It
    asked nine days ago, and hands back the answer in its project."""
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    child = Flow(registry)
    asked = time.time() - 9 * 86400
    query = child.add("connect.sql_query", "Q", asked)
    child.add("scripting.flow_output", "Answer", asked + 5, above=[query],
              name="answer")
    project = tmp_path / "child.flograph"
    cache_persistence.write_project(project, cache_persistence
                                    .plan_project_save(child.graph, child.cache))
    parent = Flow(registry)
    runs = parent.add("scripting.run_flow", "Child", result=False,
                      project=str(project), output="answer")
    engine = parent.engine()
    parent.graph.mark_dirty(runs.id)
    with qtbot.waitSignal(engine.run_finished, timeout=90000) as over:
        engine.run_all()
    assert over.args == [True]
    assert parent.behind(runs).last == pytest.approx(asked, abs=1)


def test_a_child_that_runs_says_when_its_oldest_file_was_read(
        tmp_path, registry):
    """One of the two is frozen, so only the other is read."""
    child = Flow(registry)
    record = {}
    for name in ("old", "new"):
        path = tmp_path / f"{name}.csv"
        path.write_text("n\n1\n")
        record[name] = {**sources.look(str(path)), "when": OLD}
    old, new = (child.add("io.read_csv", name, OLD + 5, path=str(
        tmp_path / f"{name}.csv"), when=OLD, reads=record[name]["reads"])
        for name in ("old", "new"))
    both = child.add("transform.concatenate", "Both", OLD + 9, above=[old])
    child.graph.connect(new.id, "table", both.id, both.spec.inputs[1].name)
    child.graph.set_frozen(old.id, True)
    child.add("scripting.flow_output", "Answer", OLD + 9, above=[both],
              name="answer")
    project = tmp_path / "child.flograph"
    cache_persistence.write_project(project, cache_persistence
                                    .plan_project_save(child.graph, child.cache))
    (tmp_path / "new.csv").write_text("n\n1\n2\n")
    answer = tmp_path / "answer"
    done = subprocess.run(
        [sys.executable, "-m", "flograph", "run", str(project),
         "--capture-output", "answer", "--capture-file", str(answer)],
        capture_output=True, text=True, timeout=90, cwd=tmp_path,
        env={**os.environ, "FLOGRAPH_USER_DIR": str(tmp_path / "user")})
    assert done.returncode == 0, done.stderr
    said = json.loads((tmp_path / "answer.reads").read_text())
    assert said["when"] == OLD


# ----------------------------------------------------------- in a real run

class TestARun:
    @pytest.fixture
    def flow(self, qtbot, tmp_path, registry):
        flow = Flow(registry)
        flow.path = tmp_path / "sales.csv"
        flow.path.write_text("n\n1\n")
        flow.read = flow.add("io.read_csv", "CSV", result=False,
                             path=str(flow.path))
        flow.shown = flow.add("viz.show_table", "Sales", result=False,
                              above=[flow.read])
        engine = flow.engine()
        flow.nothing = []
        engine.nothing_to_run.connect(flow.nothing.append)

        def press():
            flow.nothing.clear()
            engine.run_all()
            qtbot.waitUntil(lambda: not engine.active, timeout=30000)
        flow.press = press
        flow.graph.mark_dirty(flow.read.id)
        press()
        return flow

    def test_a_run_that_finds_nothing_new_leaves_the_time_alone(self, flow):
        before = flow.behind(flow.shown)
        assert abs(before.last - time.time()) < 60
        flow.press()
        assert flow.behind(flow.shown) == before
        # and the status bar goes by the same rule
        assert flow.nothing[0].last_read == before.first

    def test_a_frozen_table_keeps_the_time_of_its_rows(self, flow):
        made = flow.cache.get(flow.shown.id).timestamp
        flow.graph.set_frozen(flow.shown.id, True)
        time.sleep(0.05)
        flow.path.write_text("n\n1\n2\n")
        flow.press()
        assert flow.cache.reads[flow.read.id]["when"] > made
        assert flow.behind(flow.shown).last == made


# ------------------------------------------------------------- on the page

class TestTheLine:
    def test_it_is_the_last_thing_on_paper_and_on_the_web(self, flow, sales):
        rendered = flow.page("# Weekly\n\n![[Sales]]\n\nThe end.", live=True)
        assert text_of(rendered).endswith("The end.\n" + TODAY)
        html = report_html(rendered, "Weekly", setup=PageSetup())
        assert seen_on(html).strip().endswith("The end. " + TODAY)
        assert html.count(TODAY) == 1

    @pytest.mark.parametrize("body", [
        "![[Sales]]", "- one\n- ![[Sales]]", "```columns\n![[Sales]]\n---\nB\n```",
        "![[Sales]]\n\n```\ncode that was never closed", "> ![[Sales]]",
        "::: details More\n![[Sales]]\n:::", "![[Sales]]\n\n---",
        "![[Sales|rows=1 height=40]]"])
    @pytest.mark.parametrize("live", [False, True])
    def test_whatever_the_page_ends_with(self, flow, sales, body, live):
        rendered = flow.page(body, live=live)
        document = rendered.document
        assert document.lastBlock().text() == TODAY
        cursor = document.rootFrame().lastCursorPosition()
        assert cursor.currentTable() is None and cursor.currentList() is None

    def test_small_and_grey_and_nothing_else_is(self, flow, sales):
        document = flow.page("Words.\n\n![[Sales]]").document
        piece = document.lastBlock().begin().fragment().charFormat()
        words = document.begin().begin().fragment().charFormat()
        assert piece.fontPointSize() == 8
        assert piece.foreground().color().name() == "#666666"
        assert words.fontPointSize() != 8

    def test_the_text_above_is_as_it_was(self, flow, sales):
        body = "# Weekly\n\nWords.\n\n![[Sales]]\n\nThe end."
        without = flow.page(body, PageSetup(data_read=False))
        assert text_of(flow.page(body)) == text_of(without) + "\n" + TODAY
        assert text_of(without).endswith("The end.")
        assert "Data read" not in report_html(without, setup=PageSetup())

    def test_a_page_of_words_has_none(self, flow, sales):
        flow.add("io.table", "Typed")
        for body in ("Just words.", "![[Typed]]", "", "![[No such step]]"):
            assert "Data read" not in text_of(flow.page(body))

    @pytest.mark.parametrize("setup", [
        PageSetup(), PageSetup(margin_bottom=0.0)], ids=["margin", "none"])
    def test_and_no_empty_page_for_it(self, flow, setup):
        """Where the text just fills a page, the line that says nothing was
        an empty one, on an empty page of its own."""
        flow.add("io.table", "Typed")
        off = replace(setup, data_read=False)
        for paragraphs in range(1, 40):
            body = "![[Typed]]" + "\n\nword" * paragraphs
            document, without = (flow.page(body, each).document
                                 for each in (setup, off))
            assert document.toPlainText() == without.toPlainText()
            assert (export.page_count(document, setup)
                    == export.page_count(without, off))

    def test_a_break_at_the_end_gets_no_page_of_its_own(self, flow, sales):
        without = flow.page("![[Sales]]\n\n\\pagebreak\n",
                            PageSetup(data_read=False))
        document = flow.page("![[Sales]]\n\n\\pagebreak\n").document
        assert paginate(document, PageSetup()) == paginate(
            without.document, PageSetup())
        lines = document.toPlainText().split("\n")
        assert TODAY in lines and not any(lines[lines.index(TODAY) + 1:])

    def test_a_report_card_speaks_for_what_is_on_it(self, flow, sales):
        card = flow.add("viz.report_card", "Card", NEW + 99,
                        text="From ![[Sales]]")
        assert text_of(flow.page("![[Card]]")).endswith(TODAY)
        assert "Data read" not in text_of(render_card(
            card.params["text"], flow.graph, flow.cache, card.id))

    @pytest.mark.parametrize("on_a_card", [False, True])
    def test_columns_are_part_of_the_page(self, flow, sales, on_a_card):
        """They are written like code, and a Save Report didn't wait for what
        was in them either."""
        body = "```columns\n![[Sales]]\n---\n`![[Example]]`\n```"
        example = flow.add("connect.sql_query", "Example", OLD)
        if on_a_card:
            flow.add("viz.report_card", "Card", NEW + 99, text=body)
            body = "![[Card]]"
        assert text_of(flow.page(body)).endswith(TODAY)
        flow.graph.add_page(Page(id="r", title="R", kind="report", body=body))
        saver = flow.add("io.save_report", "Save", result=False, page="r")
        waits_for = set(flow.graph.predecessors(saver.id))
        assert sales.id in waits_for and example.id not in waits_for

    def test_out_of_date_is_still_said_beside_the_table(self, flow, sales):
        flow.cache.get(sales.id).timestamp = OLD
        flow.graph.mark_dirty(sales.id)
        text = text_of(flow.page("![[Sales]]")).replace("\xa0", " ")
        assert "Out of date, from" in text
        assert text.endswith("Data read on 22 December 2026 at 10:42.")


class TestAPageThatIsFull:
    """A report that fills its paper to the end is not a page longer for one
    small line."""

    @pytest.fixture
    def pages(self, flow, sales, monkeypatch):
        """`(how many pages it takes without the line, with it, and on which
        of them it is under the text)` for a page of so many paragraphs."""
        below = []
        monkeypatch.setattr(
            export, "paint_line_below",
            lambda painter, document, *_: below.append(document.pageCount()))

        def pages(paragraphs, **setup):
            below.clear()
            body = "![[Sales]]" + "\n\nword" * paragraphs
            off = PageSetup(data_read=False, **setup)
            on = PageSetup(**setup)
            document = flow.page(body, on).document
            export.pdf_bytes(document, setup=on)
            counted = export.page_count(document, on)
            assert paginate(document, on) == counted
            assert paginate_in_background(document, on) == counted
            return (paginate(flow.page(body, off).document, off), counted,
                    list(below))
        return pages

    def full(self, pages, **setup):
        """What `pages` says of the longest text that is still one page."""
        said = pages(1, **setup)
        for paragraphs in range(2, 80):
            before, said = said, pages(paragraphs, **setup)
            if said[0] == 2:
                return before
        raise AssertionError("it never got to a second page")

    def test_the_line_goes_in_the_margin_under_it(self, pages):
        assert self.full(pages) == (1, 1, [2])
        assert self.full(pages, footer_left="Page {page} of {pages}"
                         ) == (1, 1, [2])

    def test_on_a_page_of_its_own_where_there_is_no_margin(self, pages):
        assert self.full(pages, margin_bottom=0.0) == (1, 2, [])

    def test_and_nowhere_else_while_there_is_room(self, pages):
        assert pages(3) == (1, 1, [])

    def just_full(self, flow, setup):
        """The document of a page with no room left for the line."""
        for paragraphs in range(1, 80):
            document = flow.page("![[Sales]]" + "\n\nword" * paragraphs,
                                 setup).document
            if paginate(document, setup) < document.pageCount():
                return document
        raise AssertionError("none of them was")

    def test_the_preview_draws_it_there_too(self, qtbot, flow, sales,
                                            monkeypatch):
        setup = PageSetup()
        document = self.just_full(flow, setup)
        view = PagedPreview()
        qtbot.addWidget(view)
        drawn = []
        # not what it is called with: a painter must not outlive its painting
        monkeypatch.setattr(preview, "paint_line_below",
                            lambda *_: drawn.append(1))
        view.resize(500, 700)
        view.set_report(document, setup, "", paginate(document, setup))
        view.viewport().grab()
        assert len(drawn) == 1 and view.sheet_count() == 1

    def test_it_is_on_the_paper(self, flow, sales):
        """In a real PDF, read back."""
        from PySide6.QtCore import QBuffer, QByteArray
        from PySide6.QtPdf import QPdfDocument
        setup = PageSetup()
        data = QByteArray(export.pdf_bytes(self.just_full(flow, setup),
                                           setup=setup))
        buffer = QBuffer(data)
        buffer.open(QBuffer.ReadOnly)
        pdf = QPdfDocument()
        pdf.load(buffer)
        assert pdf.pageCount() == 1
        words = pdf.getAllText(0)
        assert "".join(TODAY.split()) in "".join(words.text().split())
        # on the sheet, and lower than the page's own text may go
        lowest = max(corner.y() for shape in words.bounds()
                     for corner in shape)
        printable = export.printable_points(setup)
        assert printable.bottom() < lowest < export.sheet_points(
            setup).height()
        pdf.close()


class TestSayingItYourself:
    MOMENT = "26 December 2026 at 07:02"

    @pytest.mark.parametrize("wired", [False, True])
    def test_in_the_text_it_takes_the_place_of_the_line(
            self, flow, sales, wired):
        body = "Figures from ![[flograph.data_read]].\n\n![[Sales]]"
        if wired:
            flow.add("viz.report_card", "Card", text=body)
            body = "![[Card]]"
        rendered = flow.page(body, live=True)
        said = f"Figures from {self.MOMENT}."
        assert text_of(rendered).startswith(said)
        assert "Data read" not in text_of(rendered)
        html = seen_on(report_html(rendered, setup=PageSetup()))
        assert said in html and "Data read" not in html

    def test_only_where_it_reaches_the_reader(self, flow, sales):
        """An `apponly::` line is not in the file that is saved."""
        body = "apponly:: From ![[flograph.data_read]].\n\n![[Sales]]"
        assert text_of(flow.page(body)).endswith(TODAY)
        assert not text_of(flow.page(body, in_app=True)).endswith(TODAY)

    @pytest.mark.parametrize("field", [
        "header_left", "header_center", "header_right",
        "footer_left", "footer_center", "footer_right", "cover_subtitle"])
    def test_in_a_field_only_paper_has_it(self, flow, sales, field):
        setup = PageSetup(cover=True, cover_date=False,
                          **{field: "As of {read}"})
        rendered = flow.page("![[Sales]]", setup, live=True)
        assert "Data read" not in text_of(rendered)
        assert rendered.document.property("flograph_data_read") == self.MOMENT
        # the web page has no header, footer or cover to say it in
        assert TODAY in report_html(rendered, setup=setup)
        # and it is not today's date, which is saved again tomorrow
        assert not shows_date(setup)

    def test_a_cover_that_is_not_there_says_nothing(self, flow, sales):
        setup = PageSetup(cover=False, cover_subtitle="As of {read}")
        assert text_of(flow.page("![[Sales]]", setup)).endswith(TODAY)

    def test_with_the_line_switched_off_the_words_still_work(
            self, flow, sales):
        setup = PageSetup(data_read=False, footer_left="{read}")
        rendered = flow.page("![[Sales]]\n\n![[flograph.data_read]]", setup)
        assert self.MOMENT in text_of(rendered)
        assert rendered.document.property("flograph_data_read") == self.MOMENT

    def test_the_field_and_the_fact_when_nothing_was_read(self, flow):
        assert text_of(flow.page("From ![[flograph.data_read]]")) == "From —"
        assert expand("From {read}", 1, 1, "", "") == "From —"
        assert expand("From {read}", 1, 1, "", "", "then") == "From then"

    def test_on_a_card_it_speaks_for_the_card(self, flow, sales):
        read, = flow.graph.predecessors(sales.id)
        flow.add("connect.sql_query", "Q", OLD)
        card = flow.add("viz.report_card", "Card", NEW + 99,
                        above=[flow.graph.nodes[read]],
                        text="![[a]] of ![[flograph.data_read]]")
        assert self.MOMENT in text_of(render_card(
            card.params["text"], flow.graph, flow.cache, card.id))


class TestTheSetting:
    def test_it_is_on_and_only_saved_when_it_is_off(self):
        assert PageSetup().data_read and PageSetup().to_dict() == {}
        off = PageSetup(data_read=False)
        assert off.to_dict() == {"data_read": False}
        assert PageSetup.from_dict(off.to_dict()) == off
        assert PageSetup.from_dict({"data_read": 0}).data_read is False

    def test_the_tick_in_page_setup(self, qtbot):
        from flograph.ui.report.page_setup_dialog import PageSetupDialog
        dialog = PageSetupDialog(PageSetup(data_read=False))
        qtbot.addWidget(dialog)
        assert not dialog.data_read_check.isChecked()
        heard = []
        dialog.setup_changed.connect(heard.append)
        dialog.data_read_check.setChecked(True)
        assert heard[-1].data_read and dialog.result_setup() == PageSetup()
        dialog.data_read_check.setChecked(False)
        assert not dialog.result_setup().data_read
        dialog._restore_defaults()
        assert dialog.result_setup().data_read


def test_what_a_saved_report_says_is_no_reason_to_save_it_again(
        qtbot, flow, sales, tmp_path):
    """Unlike today's date."""
    from flograph.ui.report.node_export import ReportNodeExporter
    flow.graph.add_page(Page(id="r", title="R", kind="report", body=(
        "![[Sales]] ![[flograph.data_read]]"),
        setup=PageSetup(footer_left="{read}")))
    saver = flow.add("io.save_report", "Save", result=False, page="r",
                     path=str(tmp_path / "r.html"))
    engine = flow.engine()
    exporter = ReportNodeExporter(engine)
    flow.graph.mark_dirty(saver.id)
    try:
        with qtbot.waitSignal(engine.run_finished, timeout=30000) as over:
            engine.run_to(saver.id)
        assert over.args == [True]
    finally:
        exporter.close()
    assert not any(read["kind"] == sources.CLOCK
                   for read in flow.cache.reads[saver.id]["reads"])


def test_it_asks_no_more_of_a_page_than_one_walk_of_the_flow(
        flow, sales, monkeypatch):
    """However often the page says it."""
    asked = []
    real = data_read.on_page
    monkeypatch.setattr(data_read, "on_page",
                        lambda *args: asked.append(1) or real(*args))
    staged = stage_report("![[Sales]]" + " ![[flograph.data_read]]" * 5,
                          flow.graph, flow.cache,
                          setup=PageSetup(footer_left="{read}"))
    finish_body(staged)
    assert len(asked) == 1
