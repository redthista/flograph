"""Save Report Markdown: a report page's text, as written, to a file.

It shares Save Report's way to the window (engine.report_export), so only
what differs is tested here: nothing is rendered, the embeds stay as
written, and a failed embed does not stop the save.
"""
import pytest

from flograph.core import Graph, NodeInstance, parse_spec
from flograph.core.graph import Page
from flograph.engine import ExecutionEngine

SAVE_MD = "flograph.io.save_report_markdown"
BODY = "---\ntitle: Weekly\n---\n# Weekly\n\n![[Headline]]\n\nSee **this**.\n"

ECHO = """
NODE = {"label": "Echo", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "text", "type": "string", "default": ""},
          {"name": "fail", "type": "bool", "default": False}]
def run(ctx):
    if ctx.params["fail"]:
        raise RuntimeError("no data today")
    return {"value": ctx.params["text"]}
"""


def wait_run(qtbot, engine, trigger, timeout=15000):
    with qtbot.waitSignal(engine.run_finished, timeout=timeout) as blocker:
        trigger()
    return blocker.args[0]


@pytest.fixture
def flow(registry):
    graph = Graph()
    headline = NodeInstance.create(parse_spec(ECHO, "test.echo"))
    headline.label_override = "Headline"
    headline.params["text"] = "Sales are up"
    graph.add_node(headline)
    graph.add_page(Page(id="r1", title="Weekly", kind="report", body=BODY))
    saver = graph.add_node(registry.instantiate(SAVE_MD))
    graph.set_param(saver.id, "page", "r1")
    return graph, headline, saver


@pytest.fixture
def exporting(qapp, flow):
    from flograph.ui.report.node_export import ReportNodeExporter
    graph, headline, saver = flow
    engine = ExecutionEngine(graph)
    exporter = ReportNodeExporter(engine)
    yield graph, engine, headline, saver
    exporter.close()


def test_saves_the_text_as_written(qtbot, exporting, tmp_path):
    graph, engine, _headline, saver = exporting
    graph.set_param(saver.id, "path", str(tmp_path / "out" / "{page}"))
    assert wait_run(qtbot, engine, engine.run_all)
    written = tmp_path / "out" / "Weekly.md"
    assert written.read_text(encoding="utf-8") == BODY
    outputs = engine.cache.outputs_for(saver.id)
    assert outputs == {"path": str(written), "markdown": BODY}


def test_keeps_a_txt_extension(qtbot, exporting, tmp_path):
    graph, engine, _headline, saver = exporting
    graph.set_param(saver.id, "path", str(tmp_path / "notes.txt"))
    assert wait_run(qtbot, engine, engine.run_all)
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == BODY


def test_editing_the_page_saves_again(qtbot, exporting, tmp_path):
    graph, engine, _headline, saver = exporting
    target = tmp_path / "r.md"
    graph.set_param(saver.id, "path", str(target))
    assert wait_run(qtbot, engine, engine.run_all)
    graph.set_page_body("r1", "# Rewritten")
    assert saver.dirty
    assert wait_run(qtbot, engine, engine.run_all)
    assert target.read_text(encoding="utf-8") == "# Rewritten"


def test_a_failed_embed_does_not_stop_it(qtbot, exporting, tmp_path):
    graph, engine, headline, saver = exporting
    graph.set_param(headline.id, "fail", True)
    graph.set_param(saver.id, "path", str(tmp_path / "r.md"))
    wait_run(qtbot, engine, engine.run_all)
    assert (tmp_path / "r.md").read_text(encoding="utf-8") == BODY


def test_no_file_set_fails(qtbot, exporting):
    _graph, engine, _headline, saver = exporting
    assert not wait_run(qtbot, engine, engine.run_all)
    assert "no file set" in saver.status_message


def test_fail_if_it_exists(qtbot, exporting, tmp_path):
    graph, engine, _headline, saver = exporting
    (tmp_path / "r.md").write_text("keep me")
    graph.set_param(saver.id, "path", str(tmp_path / "r.md"))
    graph.set_param(saver.id, "if_exists", "Fail")
    assert not wait_run(qtbot, engine, engine.run_all)
    assert (tmp_path / "r.md").read_text() == "keep me"


def test_errors_setting_is_hidden(registry):
    assert registry.get(SAVE_MD).param("if_errors").hidden


def test_headless_says_why(qtbot, flow, tmp_path):
    graph, _headline, saver = flow
    graph.set_param(saver.id, "path", str(tmp_path / "r.md"))
    engine = ExecutionEngine(graph)
    assert not wait_run(qtbot, engine, engine.run_all)
    assert "needs the flograph window" in saver.status_message
