"""Which steps a Refresh asks again although nothing says that there is
anything new (engine.data_read.asks_again): a database looks the same from
here whether it holds last month's rows or this month's."""
import dataclasses
import sqlite3

import pytest

from flograph import places, sources
from flograph.core import Graph, NodeInstance, parse_spec, serialization
from flograph.core.graph import Frame
from flograph.engine import asking, cache_persistence, data_read
from flograph.engine.cache import OutputCache
from flograph.engine.scheduler import ExecutionEngine, RunFlags


def _ids(category, names):
    return [f"flograph.{category}.{name}" for name in names.split()]


#: Every step that comes with flograph, and what a Refresh does about it.
ASKED = {
    "flograph.connect.dataiku_source": "a Dataiku server",
    "flograph.connect.http_request": "the web, unless it sends something",
    "flograph.connect.rest_paginate": "the web",
    "flograph.connect.sql_query": "a database",
    "flograph.io.watch_folder": "looks at its folder on every Run anyway",
}
AS_ITS_CHILD_DOES = "flograph.scripting.run_flow"
LOOKED_AT = {
    **dict.fromkeys(
        _ids("io", "read_csv read_csv_dict read_csv_folder read_excel "
             "read_excel_folder read_file read_html read_json read_parquet "
             "read_parquet_folder read_pdf read_pdf_folder read_sqlite "
             "list_files upload_managed_file"),
        "reads files. Its file may be an address: then it is asked"),
    "flograph.automation.wait_for_file": "waits for a file",
    "flograph.connect.duckdb_query":
        "reads the files it names. It is asked where its SQL reads others",
    "flograph.input.file_pick": "names a file",
    **dict.fromkeys(
        _ids("viz", "image pdf_viewer svg_template"),
        "shows a file. Only its looks are in it, not data"),
    "flograph.io.write_icon": "makes one of a picture",
    "flograph.scripting.node_template": "has two files among its examples",
}
NEITHER = {
    **dict.fromkeys(
        _ids("ai", "llm_classify llm_enrich llm_extract"),
        "answers for the rows it is given, and each answer is paid for"),
    "flograph.ai.llm_config": "is only set, and reads a key",
    **dict.fromkeys(
        _ids("automation", "draft_emails file_operations notify "
             "shell_command")
        + _ids("connect", "dataiku_action dataiku_upload sql_write"),
        "sends or changes something outside the flow"),
    **dict.fromkeys(
        _ids("io", "save_report save_report_markdown write_csv write_excel "
             "write_excel_sheets write_json write_parquet "
             "write_sqlite write_text"),
        "writes what it is given"),
    **dict.fromkeys(
        _ids("io", "managed_folder read_managed_file table"),
        "has what is stored in the flow itself"),
    **dict.fromkeys(
        _ids("input", "between_slider checklist choice colour date "
             "date_range date_time form_from_table input_panel multi_choice "
             "number slider text time toggle user_form"),
        "is set on the page. A Run sees by itself that the day has changed"),
    **dict.fromkeys(
        _ids("ml", "correlation_matrix cross_validation feature_scaler "
             "kmeans_clustering label_encode model_evaluation "
             "one_hot_encode outlier_detection predict train_model "
             "train_test_split")
        + _ids("transform", "apply_filters asof_join cohort_analysis "
               "complete_date_range concatenate conditional_column "
               "convert_types crosstab data_profile data_quality_gate "
               "date_arithmetic date_part diff_tables duplicate_filter "
               "explode_column expression fill filter_rows fuzzy_join "
               "group_by index_column join lookup_chooser merge_columns "
               "missing_values numeric_binning period_comparison pii_scan "
               "pivot promote_headers rename_columns replace_values "
               "row_sampling sanitise_columns select_columns sort "
               "split_column statistics string_manipulation text_extract "
               "transpose unpivot window_function"),
        "works out what it is given. A Run sees that the day has changed"),
    **dict.fromkeys(
        _ids("scripting", "control_template flow_output python_script "
             "webview_template"),
        "does nothing by itself until somebody types code into it"),
    **dict.fromkeys(
        _ids("util", "action_button as_of_stamp constant goto goto_from "
             "note page_links reroute variables"),
        "gives what it is set to, or the time of what is above it"),
    **dict.fromkeys(
        _ids("viz", "alert_list bump_chart calendar_heatmap card "
             "chart_per_value chart_per_value_plotly circle_pack "
             "filter_page gantt goal_card html_template markdown_wiki "
             "mermaid network_graph plain_english_summary "
             "plotly_style plotly_table report_card sankey_flow show_plot "
             "show_plotly show_table show_web slicer slope_chart "
             "sparkline_card status_light story table_spec "
             "table_style tile_map visual_style waffle"),
        "draws what it is given"),
}


class Flow:
    def __init__(self, registry):
        self.registry, self.graph, self.reads = registry, Graph(), {}

    def add(self, kind, *above, **settings):
        node = self.graph.add_node(
            self.registry.instantiate(
                "flograph." + kind.removeprefix("flograph.")))
        return self._set_up(node, above, settings)

    def own(self, body, *above, type_id="user.own", imports=""):
        source = (
            'NODE = {"label": "Own", "category": "Test", "inputs": '
            '[("a", "any", {"optional": True})], '
            '"outputs": [("value", "any")]}\n'
            f"def run(ctx, a=None):\n    {imports or 'pass'}\n    {body}\n")
        node = self.graph.add_node(
            NodeInstance.create(parse_spec(source, type_id)))
        return self._set_up(node, above, {})

    def _set_up(self, node, above, settings):
        for name, value in settings.items():
            self.graph.set_param(node.id, name, value)
        for source in above:
            self.graph.connect(source.id, source.spec.outputs[0].name,
                               node.id, node.spec.inputs[0].name)
        return node

    def asked(self, *nodes, members=None):
        """Whether this one is, or a list for several."""
        ids = [node.id for node in nodes]
        said = data_read.asks_again(self.graph, self.reads, ids,
                                    RunFlags(self.graph, members))
        assert said == [nid for nid in ids if nid in said]
        return (said == ids if len(nodes) == 1
                else [self.graph.nodes[nid].label for nid in said])


@pytest.fixture
def flow(registry):
    return Flow(registry)


def _file(path="C:/x/sales.csv"):
    return {"when": 1.0, "reads": [
        {"kind": "file", "path": path, "sig": [1, 1]}]}


# ------------------------------------------------ every step of flograph's

def test_every_step_has_been_decided(registry):
    """A new step stands in one of the lists above, with the reason. Asked is
    one that reads something no file can show has changed. Leaving out such a
    one leaves an old number on a page that says it was refreshed."""
    built_in = {spec.type_id for spec in registry.all()
                if spec.type_id.startswith("flograph.")}
    listed = [*ASKED, AS_ITS_CHILD_DOES, *LOOKED_AT, *NEITHER]
    assert sorted(listed) == sorted(set(listed)), "in two lists"
    assert not built_in - set(listed), "decide what a Refresh does with these"
    assert not set(listed) - built_in, "no such step"
    looked_at = {spec.type_id for spec in registry.all()
                 if spec.type_id in built_in
                 and sources.tracks(NodeInstance.create(spec))}
    # the file of one that uploads is looked at too, and so it sends a new one
    assert looked_at == {*LOOKED_AT, AS_ITS_CHILD_DOES,
                         "flograph.connect.dataiku_upload"}


@pytest.mark.parametrize("kind", sorted(ASKED))
def test_these_are_asked(flow, kind):
    assert flow.asked(flow.add(kind))


@pytest.mark.parametrize("kind", sorted([*LOOKED_AT, *NEITHER]))
def test_these_are_not(flow, kind):
    node = flow.add(kind)
    assert not flow.asked(node)
    flow.reads[node.id] = _file()
    assert not flow.asked(node)


@pytest.mark.parametrize("kind", sorted(
    kind for kind in LOOKED_AT if kind == "flograph.connect.duckdb_query"
    or kind.startswith(("flograph.io.read_", "flograph.io.upload_"))))
def test_but_one_whose_file_is_an_address_is(flow, kind):
    """What a web address gives leaves no file."""
    node = flow.add(kind)
    name = {"flograph.io.read_html": "url",
            "flograph.connect.duckdb_query": "files"}.get(kind, "path")
    flow.graph.set_param(node.id, name, (
        "a = " if name == "files" else "") + "https://a.example/sales.csv")
    assert flow.asked(node)


def test_a_step_that_ran_and_left_no_file_is_asked(flow):
    """Its address came out of a variable, so the setting doesn't show it."""
    read = flow.add("io.read_csv", path="${where}")
    flow.reads[read.id] = {"when": 1.0, "reads": [
        {"kind": "order", "path": "dates", "sig": ["day"]}]}
    assert flow.asked(read)


@pytest.mark.parametrize("sql, outside", [
    ("SELECT * FROM a", False),
    ("SELECT upper(name) AS spread FROM a", False),
    ("SELECT * FROM 'C:/data/sales.parquet'", True),
    ("SELECT * FROM read_csv_auto('sales.csv')", True),
    ("SELECT * FROM sqlite_scan('x.db', 'orders')", True),
    ("ATTACH 'x.db' AS x; SELECT * FROM x.orders", True),
    ("SELECT * FROM a JOIN \"s3://bucket/x.parquet\" b USING (id)", True)])
def test_duckdb_is_asked_where_its_sql_reads_by_itself(flow, sql, outside):
    table = flow.add("io.table")
    query = flow.add("connect.duckdb_query", table, query=sql)
    assert flow.asked(query) is outside


def test_a_wire_into_it_makes_no_difference_to_a_database(flow):
    """Only part of the question comes in by it."""
    body = flow.add("util.constant")
    web = flow.add("connect.http_request", body)
    assert flow.asked(web)


@pytest.mark.parametrize("kind, settings", [
    ("connect.http_request", {"method": "POST"}),
    ("connect.sql_write", {}), ("connect.dataiku_upload", {}),
    ("automation.notify", {}), ("automation.shell_command", {})])
def test_what_sends_something_is_never_asked(flow, kind, settings):
    assert not flow.asked(flow.add(kind, **settings))


@pytest.mark.parametrize("how", ["frozen", "bypassed", "active", "manual"])
def test_what_a_run_leaves_alone_is_left_alone(flow, how):
    query = flow.add("connect.sql_query")
    assert flow.asked(query)
    setattr(query, how, how != "active")
    assert not flow.asked(query)


@pytest.mark.parametrize("how", ["active", "manual"])
def test_the_frame_around_it_can_say_so(flow, how):
    query = flow.add("connect.sql_query")
    frame = flow.graph.add_frame(Frame(id="f", title="F",
                                       rect=(0, 0, 10, 10)))
    setattr(frame, how, how == "manual")
    assert not flow.asked(query, members={"f": [query.id]})


# ----------------------------------------------------------- own code

@pytest.mark.parametrize("body", [
    "return {'value': pd.read_csv('C:/x/sales.csv')}",
    "return {'value': open('x.txt').read()}",
    "return {'value': pd.read_sql('select 1', a)}",
    "return {'value': requests.get('https://a.example').json()}",
    "return {'value': urlopen('https://a.example').read()}",
    "return {'value': Path('x.txt').read_text()}",
    "return {'value': helper.rates()}",
    "return {'value': np.loadtxt('x.txt')}",
    "return {'value': datetime.now()}",
    "return {'value': pd.Timestamp('today')}",
])
def test_own_code_that_may_read_something_is_asked(flow, body):
    """Whether a wire goes into it or not: that can be the name of a table."""
    imports = ("import pandas as pd, numpy as np, requests, helper; "
               "from pathlib import Path; from urllib.request import urlopen; "
               "from datetime import datetime")
    needed = [name for name in ("requests", "helper", "Path", "urlopen")
              if name in body]
    if not needed:
        imports = ("import pandas as pd, numpy as np; "
                   "from datetime import datetime")
    table = flow.add("io.table")
    assert flow.asked(flow.own(body, imports=imports))
    assert flow.asked(flow.own(body, table, imports=imports))


@pytest.mark.parametrize("body, imports", [
    ("return {'value': a}", ""),
    ("return {'value': a.groupby('region').sum()}", "import pandas as pd"),
    ("return {'value': re.compile('x').sub('', json.dumps(a))}",
     "import re, json, math; from datetime import date, timedelta"),
    ("return {'value': json.loads(a)}", "import json"),
    ("return {'value': go.Figure(px.bar(a))}",
     "import plotly.express as px; import plotly.graph_objects as go"),
])
def test_own_code_that_plainly_reads_nothing_is_not(flow, body, imports):
    assert not flow.asked(flow.own(body, imports=imports))


def test_a_file_among_what_own_code_read_is_no_reason_not_to_ask(flow):
    """Its record has the file of its setting. It may read a second one, or
    a database, that no setting names."""
    own = flow.own("return {'value': pd.read_csv('x.csv')}",
                   imports="import pandas as pd")
    flow.reads[own.id] = _file()
    assert flow.asked(own)


def test_a_step_of_flograph_with_its_code_changed_is_own_code(flow):
    node = flow.add("transform.sort")
    node.code_override = "import requests\n" + node.spec.source
    assert flow.asked(node)


@pytest.mark.parametrize("body", [
    "a.to_sql('t', con=c)", "smtplib.SMTP('mail').sendmail('a', 'b', 'c')",
    "requests.post('https://a.example', json=a)"])
def test_own_code_that_looks_as_if_it_sends_is_not_asked(flow, body):
    """Each press of Refresh would send it once more."""
    assert not flow.asked(flow.own(
        body, imports="import requests, smtplib, pandas as pd"))


def test_a_step_that_can_t_be_loaded_here_is_not_asked(flow):
    """It would only stop, and what is below it would lose its last result."""
    own = flow.own("return {'value': requests.get('x')}",
                   imports="import requests")
    own.spec = dataclasses.replace(own.spec, broken=True)
    assert not flow.asked(own)


# ------------------------------------------------------ another flow inside

@pytest.fixture
def child(tmp_path):
    """Write a flow to a file, and give the Run Flow step that runs it."""
    def write(flow, inside, name="child.flograph", **settings):
        path = tmp_path / name
        cache_persistence.write_project(
            path, cache_persistence.plan_project_save(inside.graph,
                                                      OutputCache()))
        return flow.add("scripting.run_flow", project=str(path), **settings)
    return write


def test_a_child_that_asks_a_database_is_asked(flow, registry, child):
    inside = Flow(registry)
    inside.add("connect.sql_query")
    assert flow.asked(child(flow, inside))


def test_one_that_reads_files_is_not(flow, registry, child):
    """What it read is on the record of the Run Flow step, to be looked at."""
    inside = Flow(registry)
    inside.add("io.read_csv", path="C:/x/sales.csv")
    inside.own("return {'value': a}")
    run = child(flow, inside)
    assert not flow.asked(run)
    assert flow.asked(flow.graph.nodes[run.id],
                      flow.add("connect.sql_query")) == ["SQL Query"]


@pytest.mark.parametrize("kind", ["connect.rest_paginate", "own", "address"])
def test_nor_do_these_leave_a_file_in_a_child(flow, registry, child, kind):
    inside = Flow(registry)
    if kind == "own":
        inside.own("return {'value': requests.get('x')}",
                   imports="import requests")
    elif kind == "address":
        inside.add("io.read_csv", path="https://a.example/sales.csv")
    else:
        inside.add(kind)
    assert flow.asked(child(flow, inside))


@pytest.mark.parametrize("how", ["frozen", "bypassed", "active", "manual"])
def test_a_child_that_leaves_it_alone_has_nothing_to_ask(
        flow, registry, child, how):
    inside = Flow(registry)
    setattr(inside.add("connect.sql_query"), how, how != "active")
    assert not flow.asked(child(flow, inside))


@pytest.mark.parametrize("kind, settings", [
    ("automation.notify", {}), ("connect.sql_write", {"table": "t"}),
    ("connect.http_request", {"method": "POST"}),
    ("own", {"body": "requests.post('https://a.example', json=a)"})])
def test_a_child_that_sends_is_not_asked(flow, registry, child, kind,
                                         settings):
    """All of a child runs, so the mail in it would go out at each Refresh."""
    inside = Flow(registry)
    inside.add("connect.sql_query")
    if kind == "own":
        inside.own(settings["body"], imports="import requests")
    else:
        inside.add(kind, **settings)
    run = child(flow, inside)
    assert not flow.asked(run)
    assert asking.inside(run.params["project"]) == asking.Inside(
        asks=True, sends=True, writes=True)


def test_one_that_writes_a_file_is(flow, registry, child):
    """As a step of this flow is that a page shows what comes after."""
    inside = Flow(registry)
    inside.add("connect.sql_query")
    inside.add("io.write_csv", path="x.csv")
    run = child(flow, inside)
    assert flow.asked(run)
    assert asking.inside(run.params["project"]) == asking.Inside(
        asks=True, writes=True)


def test_a_child_of_a_child(flow, registry, child):
    innermost, middle = Flow(registry), Flow(registry)
    innermost.add("connect.sql_query")
    child(flow, innermost, "innermost.flograph")
    # by a name beside it, which is how a flow is handed on
    middle.add("scripting.run_flow", project="innermost.flograph")
    assert flow.asked(child(flow, middle, "middle.flograph"))


def test_a_child_that_came_along_with_the_flow_is_found_beside_it(
        flow, registry, child, tmp_path):
    """On another PC there is nothing at the path that the step has."""
    inside = Flow(registry)
    inside.add("connect.sql_query")
    run = child(flow, inside)
    flow.graph.set_param(run.id, "project", "child.flograph")
    assert not flow.asked(run)
    flow.graph.place = places.Place(str(tmp_path / "flow.flograph"))
    assert flow.asked(run)


def test_a_flow_that_runs_itself_comes_to_an_end(flow, registry, child):
    inside = Flow(registry)
    inside.add("scripting.run_flow", project="child.flograph")
    assert not flow.asked(child(flow, inside))


@pytest.mark.parametrize("text", [
    "", "not a flow", "[]", '{"graph": {"nodes": 5}}',
    '{"graph": {"nodes": [], "folders": 5}}', "[" * 100_000,
    '{"graph": {"nodes": [{"type": 1}, 2]}}'],
    ids="nothing text list number folders deep steps".split())
def test_a_child_that_can_t_be_read_is_not_asked(flow, tmp_path, text):
    path = tmp_path / "child.flograph"
    path.write_text(text)
    assert asking.inside(str(path)) == asking.UNKNOWN
    assert not flow.asked(flow.add("scripting.run_flow", project=str(path)))


def test_a_child_that_isn_t_there_is_not_asked(flow, tmp_path):
    run = flow.add("scripting.run_flow", project=str(tmp_path / "no.flograph"))
    assert not flow.asked(run)
    assert asking.inside(run.params["project"]) == asking.Inside(
        sends=True, writes=True)


def test_always_run_child_runs_whatever_is_in_it(flow, tmp_path):
    assert flow.asked(flow.add("scripting.run_flow", always_run=True,
                               project=str(tmp_path / "no.flograph")))


def test_the_child_s_name_may_hold_a_variable(flow, registry, child):
    inside = Flow(registry)
    inside.add("connect.sql_query")
    run = child(flow, inside)
    folder = run.params["project"][:-len("child.flograph")]
    flow.add("util.variables", assignments=f"where = {folder}")
    flow.graph.set_param(run.id, "project", "${where}child.flograph")
    assert flow.asked(run)


def test_a_flow_without_results_is_read_as_well(flow, registry, tmp_path):
    """Saved as plain text, which is what Export Workflow makes."""
    inside = Flow(registry)
    inside.add("connect.sql_query")
    serialization.save(inside.graph, tmp_path / "steps.flowf")
    assert flow.asked(flow.add("scripting.run_flow",
                               project=str(tmp_path / "steps.flowf")))


def test_what_is_known_of_a_child_is_not_looked_up_again(flow, tmp_path):
    """Its file is on a disk, where the window's thread never looks."""
    path = str(tmp_path / "not there.flograph")
    run = flow.add("scripting.run_flow", project=path)
    flags = RunFlags(flow.graph)
    assert asking.child_flows(flow.graph, [run.id], flags) == [path]
    assert data_read.asks_again(
        flow.graph, {}, [run.id], flags,
        {path: asking.Inside(asks=True)}) == [run.id]
    assert data_read.asks_again(flow.graph, {}, [run.id], flags, {}) == []


def test_a_child_is_asked_and_not_its_saved_result(flow, registry, tmp_path,
                                                   qapp, qtbot):
    """Its file holds what the database said when it was saved. To have it
    run is not enough: it would hand that back."""
    pytest.importorskip("sqlalchemy")
    path = tmp_path / "shop.db"

    def sell(amount):
        shop = sqlite3.connect(path)
        shop.execute("CREATE TABLE IF NOT EXISTS sold (n)")
        shop.execute("INSERT INTO sold VALUES (?)", (amount,))
        shop.commit()
        shop.close()

    def value(engine, node, port):
        engine.run_all()
        qtbot.waitUntil(lambda: not engine.active, timeout=60000)
        return int(engine.cache.get(node.id).outputs[port]["n"][0])

    sell(30)
    inside = Flow(registry)
    query = inside.add("connect.sql_query", url=f"sqlite:///{path.as_posix()}",
                       query="SELECT sum(n) AS n FROM sold")
    output = inside.add("scripting.flow_output", query, name="result")
    project = tmp_path / "child.flograph"
    engine = ExecutionEngine(inside.graph)
    assert value(engine, query, query.spec.outputs[0].name) == 30
    assert engine.cache.has(output.id)
    cache_persistence.write_project(
        project, cache_persistence.plan_project_save(inside.graph,
                                                     engine.cache))
    run = flow.add("scripting.run_flow", project=str(project))
    engine = ExecutionEngine(flow.graph)
    assert value(engine, run, "value") == 30
    sell(70)
    engine.refresh([run.id])
    assert value(engine, run, "value") == 30, "its saved result, as before"
    engine.anew = {run.id}
    engine.refresh([run.id])
    assert value(engine, run, "value") == 100
