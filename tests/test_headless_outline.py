"""`engine.outline` says what `flograph run` will make of a flow before it
does. Somebody goes by it when a schedule is made, so what it promises is
compared here with what a run then does, over the ways in which a flow can
leave a step out.
"""
import json
import os
from datetime import datetime

import pytest

from flograph.core import NodeRegistry, serialization
from flograph.engine import ExecutionEngine, cache_persistence, runlog
from flograph.engine.outline import outline, products
from tests.headless_runs import STEP, Flow, ran_by_the_log

FRIDAY = datetime(2026, 12, 25, 7, 2)


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def flow(registry, tmp_path):
    (tmp_path / "work").mkdir()
    return Flow(registry, tmp_path / "work")


def of(flow, values=None, save=True, when=FRIDAY):
    if save:
        flow.save()
    return outline(serialization.load(flow.path, flow.registry), flow.path,
                   values, when)


def only(found):
    [one] = found
    return one


# ---------------------------------------------------- what it says is what is done

def results_of(flow, qtbot, change=lambda graph: None):
    """The project with its results in it, as the window saves one."""
    engine = ExecutionEngine(flow.graph)
    folder = os.getcwd()
    os.chdir(flow.folder)
    try:
        with qtbot.waitSignal(engine.run_finished, timeout=30000):
            engine.run_all()
    finally:
        os.chdir(folder)
    for made in flow.folder.glob("*.txt"):
        made.unlink()
    change(flow.graph)
    cache_persistence.write_project(
        flow.path, cache_persistence.plan_project_save(
            flow.graph, engine.cache, engine.history))


BOTH = STEP.replace('"inputs": [', '"inputs": [("other", "any"), ').replace(
    "run(ctx, value", "run(ctx, other, value")


def branches(flow):
    """Two files, each from a chain of its own, and one from both."""
    left = flow.step("Left", text="l")
    right = flow.step("Right", text="r")
    both = flow.step("Both", left, script=BOTH)
    flow.graph.connect(right.id, "out", both.id, "value")
    nodes = {"Left": left, "Right": right, "Both": both}
    for label in list(nodes):
        name = f"{label} file"
        nodes[name] = flow.add("flograph.io.write_text", name, nodes[label],
                               path=f"{label.lower()}.txt")
    return nodes


def with_results(change):
    return lambda flow, nodes, qtbot: results_of(
        flow, qtbot, lambda graph: change(graph, nodes))


def without(change):
    def apply(flow, nodes, _qtbot):
        change(flow.graph, nodes)
        flow.save()
    return apply


def off(graph, nodes):
    graph.set_active(nodes["Left"].id, False)


def asked(graph, nodes):
    graph.set_manual(nodes["Left"].id, True)


def frozen(graph, nodes):
    graph.set_frozen(nodes["Right"].id, True)


def frozen_and_moved_on(graph, nodes):
    graph.set_frozen(nodes["Both"].id, True)
    graph.set_param(nodes["Right"].id, "text", "other")


def bypassed(graph, nodes):
    graph.set_bypassed(nodes["Left file"].id, True)


def the_file_itself(graph, nodes):
    graph.set_manual(nodes["Left file"].id, True)


def off_below_asked(graph, nodes):
    graph.set_manual(nodes["Left"].id, True)
    graph.set_active(nodes["Both"].id, False)


def dropped(graph, nodes):
    graph.set_drop_output(nodes["Left"].id, True)


CASES = [off, asked, frozen, frozen_and_moved_on, bypassed, the_file_itself,
         off_below_asked, dropped]


@pytest.mark.parametrize("saved", [False, True], ids=["bare", "with results"])
@pytest.mark.parametrize("change", CASES, ids=lambda case: case.__name__)
def test_it_promises_what_is_made(flow, qtbot, change, saved):
    nodes = branches(flow)
    (with_results if saved else without)(change)(flow, nodes, qtbot)
    plan = of(flow, save=False)
    assert not plan.refused
    result = flow.run("--record", str(flow.record), save=False)
    record = runlog.read(flow.record)
    assert not record.failed, result.stderr

    made = {str(path) for path in flow.folder.glob("*.txt")}
    assert {one.path for one in plan.makes} == made
    assert {e.path for e in record.wrote} == made
    assert {one.label for one in plan.own_code} == set(
        ran_by_the_log(record))
    stopped = {held.label for held in plan.held
               if held.saved_from is None and held.why != "bypassed"}
    assert {e.label for e in record.left_out} == stopped
    # each one it names as used is named by the run, with the same day
    assert {(h.label, f"{h.saved_from:%d %H:%M:%S}") for h in plan.held
            if h.saved_from} == {
        (e.label, f"{e.when:%d %H:%M:%S}") for e in record.saved}
    missing = {label for held in plan.held for label in held.makes}
    assert missing == {label for _id, label in record.not_made}


@pytest.mark.parametrize("flags", [{"active": False}, {"manual": True}])
def test_a_frame_holds_what_is_in_it(flow, flags):
    nodes = branches(flow)
    flow.frame("Weekly", nodes["Left"], nodes["Left file"], **flags)
    plan = of(flow)
    result = flow.run(save=False)
    assert result.returncode == 0, result.stderr
    assert {os.path.basename(one.path) for one in plan.makes} == {
        path.name for path in flow.folder.glob("*.txt")} == {"right.txt"}
    held = only(plan.held)
    assert held.label == "Left" and held.why in ("off", "asked")
    assert held.below == 3 and set(held.makes) == {"Left file", "Both file"}
    assert '"Weekly"' in held.words
    assert f"[Left] {held.words}" in result.stderr or held.why == "off"


def test_a_frame_nobody_can_answer_for_is_refused_as_the_run_does(flow):
    nodes = branches(flow)
    frame = flow.frame("Weekly", nodes["Left"], active=False)
    flow.save()
    project = json.loads(flow.path.read_text(encoding="utf-8"))
    for saved in project["graph"]["frames"]:
        del saved["holds"]          # as a file from before it was kept has it
    flow.path.write_text(json.dumps(project), encoding="utf-8")
    plan = of(flow, save=False)
    result = flow.run(save=False)
    assert result.returncode == 2 and frame.title in result.stderr
    assert plan.refused == " ".join(result.stderr.split())


@pytest.mark.parametrize("name", ["nope", "held"])
def test_a_variable_that_can_not_be_set_is_refused_as_the_run_does(flow, name):
    held = flow.variables("held = 1")
    flow.graph.set_active(held.id, False)
    plan = of(flow, {name: "2"})
    result = flow.run("--var", f"{name}=2")
    assert result.returncode == 2
    assert plan.refused and plan.refused in " ".join(result.stderr.split())


def test_the_flow_is_left_as_it_was(flow):
    flow.variables("region = North")
    flow.text_file(path="${region}.txt")
    flow.save()
    graph = serialization.load(flow.path, flow.registry)
    before = json.dumps(serialization.graph_to_dict(graph), default=str)
    heard = []
    for event in vars(graph.events).values():
        event.connect(lambda *args: heard.append(args))
    plan = outline(graph, flow.path, {"region": "South"}, FRIDAY)
    assert only(plan.makes).path.endswith("South.txt")
    assert not heard
    assert json.dumps(serialization.graph_to_dict(graph), default=str) == before
    assert only(outline(graph, flow.path).makes).path.endswith("North.txt")


# --------------------------------------------------------------- what it calls it

def test_a_report_by_its_name_on_that_day(flow):
    page = flow.page("# Sales", title="Weekly sales")
    flow.variables("region = North")
    flow.report(page, "PDF", path="reports/{page} ${region} {date}")
    flow.report(page, "HTML", path="latest.html")
    flow.report(page, "Markdown", path="text", if_exists="Add a number")
    plan = {one.label: one for one in of(flow, {"region": "South"}).makes}
    pdf = plan["Save PDF"]
    assert pdf.what == "the report page Weekly sales, as PDF"
    assert pdf.path == str(flow.folder / "reports" /
                           "Weekly sales South 2026-12-25.pdf")
    assert pdf.each_time == "new" and pdf.relative
    assert (plan["Save HTML"].each_time, plan["Save HTML"].path) == (
        "over", str(flow.folder / "latest.html"))
    assert plan["Save Markdown"].each_time == "new"
    assert plan["Save Markdown"].path.endswith("text.md")


@pytest.mark.parametrize("columns, what, each_time", [
    ("", "a Parquet file", "over"), (" , ", "a Parquet file", "over"),
    ("month", "a folder of Parquet files", "parts"),
])
def test_a_parquet_file_and_a_folder_of_them(flow, columns, what, each_time):
    flow.add("flograph.io.write_parquet", "Keep", partition_cols=columns,
             path="sales")
    one = only(of(flow).makes)
    assert (one.what, one.each_time) == (what, each_time)


def test_it_is_called_what_the_run_calls_it(flow):
    """Whatever the value does to the name, at its start and at its end."""
    page = flow.page("hello")
    flow.variables("customer = Beta: St.West.")
    flow.text_file(path="${customer}.txt")
    for path in ("${customer}", "out/${customer}/{page}", "index.wiki"):
        flow.report(page, "Markdown", path=path)
    promised = {one.path for one in of(flow).makes}
    result = flow.run(cwd=flow.folder)
    assert result.returncode == 0, result.stderr
    # as the folder has it: Windows also says that a hidden part is there
    assert len(promised) == 4 and promised <= {
        str(path) for path in flow.folder.rglob("*")}


def test_a_report_for_the_next_step_alone_is_no_file(flow):
    saver = flow.report(flow.page("# Sales"), path=" ", output_html=True)
    assert not of(flow).makes and saver.id not in products(flow.graph)


def test_a_full_path_is_not_beside_the_project(flow, tmp_path):
    flow.text_file(path=str(tmp_path / "other" / "a.txt"))
    one = only(of(flow).makes)
    assert one.path == str(tmp_path / "other" / "a.txt") and not one.relative


@pytest.mark.parametrize("beside", [False, True])
def test_a_flow_whose_names_start_from_another_folder(flow, tmp_path, beside):
    """Unless what it reads lies beside it, where a scheduled run starts."""
    start = tmp_path / "start"
    start.mkdir()
    for folder in (start, *([flow.folder] if beside else [])):
        (folder / "in.csv").write_text("n\n1\n")
    read = flow.add("flograph.io.read_csv", "Read", path="in.csv")
    flow.add("flograph.io.write_csv", "Keep", read, path="out.csv")
    flow.graph.starts_from = str(start)
    one = only(of(flow).makes)
    assert flow.run(cwd=flow.folder).returncode == 0
    there = [folder / "out.csv" for folder in (start, flow.folder)
             if (folder / "out.csv").exists()]
    assert [one.path] == [str(path) for path in there]
    assert one.relative == beside


#: a control, what is set in it, and what its value is told to be
CONTROLS = [
    ("time", {"value": "07:30"}, "07:30"), ("time", {"value": "7:30"}, "[v]"),
    ("colour", {"value": "#0000ff"}, "#0000ff"),
    ("colour", {"value": "#00F"}, "[v]"),
    ("date", {"value": "2026-12-24"}, "2026-12-24"),
    ("date", {"value": "today"}, "[v]"),
    ("date", {"value": "2026-12-24", "maximum": "2026-12-01"}, "[v]"),
    ("date_time", {"value": "2026-12-24 07:30"}, "[v]"),
    ("multi_choice", {"value": '["North"]', "items": "North"}, "[v]"),
    ("checklist", {"value": '["North"]', "items": "North"}, "[v]"),
    ("choice", {"value": "North", "items": "North"}, "North"),
    ("choice", {"value": "2026.0", "items": "2026"}, "[v]"),
    ("choice", {"value": "007", "value_type": "number"}, "[v]"),
    ("slider", {"value": 70.4}, "70"), ("slider", {"value": 150.0}, "[v]"),
    ("slider", {"value": -3.0}, "[v]"),
    ("number", {"value": 5, "decimals": 1}, "5.0"),
    ("text", {"value": "a b"}, "a b"), ("toggle", {"value": True}, "True"),
]


def test_what_a_control_makes_of_its_value_is_for_the_run(flow):
    """A Time gives 07:30 for 7:30, and a slider no more than its end."""
    for n, (kind, params, _told) in enumerate(CONTROLS):
        flow.add(f"flograph.input.{kind}", kind, variable=f"v{n}", **params)
        flow.text_file(f"To {n}", path=f"{n} ${{v{n}}}.txt")
    promised = {one.label: os.path.basename(one.path) for one in of(flow).makes}
    result = flow.run(cwd=flow.folder)
    assert result.returncode == 0, result.stderr
    made = {path.name for path in flow.folder.glob("*.txt")}
    assert len(made) == len(CONTROLS)
    for n, (kind, params, told) in enumerate(CONTROLS):
        name = told.replace("[v]", f"[v{n}]")
        if os.name == "nt":
            name = name.replace(":", "-")
        assert promised[f"To {n}"] == f"{n} {name}.txt", (kind, params)
        assert (promised[f"To {n}"] in made) == (told != "[v]"), (kind, params)


@pytest.mark.parametrize("params", [
    {}, {"value": "${end}"}, {"maximum": "${end}"}, {"decimals": "${end}"}])
def test_a_control_that_goes_by_another_step_is_for_the_run(flow, params):
    flow.variables("end = 10")
    top = flow.add("flograph.input.slider", "Top", variable="v",
                   **{"value": 50.0, **params})
    if not params:
        end = flow.add("flograph.util.constant", "End", value="10")
        flow.graph.connect(end.id, "value", top.id, "maximum")
    flow.text_file(path="x ${v}.txt")
    assert only(of(flow).makes).path == str(flow.folder / "x [v].txt")


def test_what_only_the_run_knows_stands_there_by_name(flow):
    above = flow.step("From above", script=STEP)
    settings = flow.variables("region = East\nyear = 2026")
    flow.graph.connect(above.id, "out", settings.id, "values")
    flow.text_file(path="${region}.txt")
    plan = of(flow)
    assert only(plan.makes).path == str(flow.folder / "[region].txt")
    assert {(v.name, v.value, v.from_wire) for v in plan.variables} == {
        ("region", "East", "From above"), ("year", "2026", "From above")}


def test_no_key_is_in_a_path(flow):
    key = "ghp_" + "a1B2c3D4e5F6" * 3
    (flow.folder / ".env").write_text(f"API_KEY={key}\n")
    flow.text_file(path="${env:API_KEY}/a.txt")
    plan = of(flow)
    assert key not in repr(plan) and plan.makes[0].path


@pytest.mark.parametrize("value, fixed", [
    ("2026-12-25", True), ("2026-12", True), ("25/12/2026", True),
    ("25.12.26", True), ("2026-12-25 07:00", True), ("North", False),
    ("2026", False), ("1.5", False), ("", False), ("1/2", False)])
def test_a_day_that_will_not_move_is_pointed_out(flow, value, fixed):
    flow.variables(f"day = {value}")
    assert only(of(flow).variables).fixed_date is fixed


def test_controls_are_variables_too(flow):
    flow.add("flograph.input.slider", "Top", variable="top", value=5)
    flow.add("flograph.input.slider", "No name")
    one = only(of(flow).variables)
    assert (one.name, one.from_wire, float(one.value)) == ("top", None, 5)
    assert not of(flow, {"top": "7"}).refused


@pytest.mark.parametrize("type_id, params, says", [
    ("automation.notify", {"channel": "email", "email_to": "a@b.example"},
     "sends an email to a@b.example"),
    ("automation.notify", {"channel": "slack"}, "sends a message to Slack"),
    ("automation.shell_command", {}, "runs a command"),
    ("automation.draft_emails", {"mode": "Preview only"}, ""),
    ("automation.file_operations", {"operation": "move", "dry_run": False},
     "moves files"),
    ("automation.file_operations", {"dry_run": True}, ""),
    ("connect.sql_write", {"table": "sales"},
     "writes to the table sales in a database"),
    ("connect.http_request", {"method": "GET"}, ""),
    ("connect.http_request", {"method": "POST"},
     "sends a POST request to the web"),
    ("scripting.run_flow", {"project": "C:/flows/prices.flograph"},
     "runs the flow prices.flograph"),
])
def test_what_is_sent(flow, type_id, params, says):
    flow.add(f"flograph.{type_id}", "It", **params)
    sends = of(flow).sends
    assert [one.what for one in sends] == ([says] if says else [])


def test_every_step_that_writes_a_file_is_seen(registry):
    """A new one with a file to save to is either named here or a product."""
    from flograph.core import Graph
    not_seen = set()
    for spec in registry.all():
        if any(p.type == "file_save" for p in spec.params):
            graph = Graph()
            node = graph.add_node(registry.instantiate(spec.type_id))
            for param in spec.params:
                if param.type == "file_save":
                    graph.set_param(node.id, param.name, "a.txt")
            if not products(graph):
                not_seen.add(spec.type_id)
    assert not_seen == {"flograph.io.watch_folder"}     # its own notes
