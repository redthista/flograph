"""A flow with a page, in a real window, as a colleague has it: a slicer, a
number, a choice and a table on the page, a total that goes by all of them,
and a form. For the tests of what is kept (ui.keeping)."""
import json

from flograph.core import Graph, NodeInstance, Page, Tile, parse_spec
from flograph.core import serialization
from flograph.engine import ExecutionEngine
from flograph.engine import cache_persistence as cp
from flograph.engine.cache import OutputCache
from flograph.ui import control_binding
from flograph.ui.commands import ChooseFileCommand, SetParamCommand
from flograph.ui.spreadsheet import binding

WAIT = 30_000

#: It waits while there is a file "wait" beside the data, and fails while
#: there is one called "down".
TOTAL = '''
NODE = {"label": "Total", "category": "Test", "outputs": [("value", "any")],
        "inputs": [("rows", "any"), ("target", "any"), ("goals", "any"),
                   ("where", "any", {"optional": True})]}
PARAMS = [{"name": "folder", "type": "string", "default": ""}]
def run(ctx, rows, target, goals, where=None):
    import time
    from pathlib import Path
    folder = Path(ctx.params["folder"])
    while (folder / "wait").exists():
        ctx.check_cancelled()
        time.sleep(0.01)
    if (folder / "down").exists():
        raise ValueError("it is down")
    if where:
        ctx.log(where)
    return {"value": int(rows["n"].sum()) * 1000 + int(target) * 10
            + int(goals["goal"].astype(int).sum())}
'''


class Shop:
    """The flow, open in a window."""

    def __init__(self, qtbot, window, path):
        self.qtbot, self.window, self.path = qtbot, window, str(path)
        self.folder = path.parent
        self.ran = []
        window.engine.node_started.connect(lambda node_id, *_: self.ran.append(
            self.graph.nodes[node_id].label))

    @property
    def graph(self):
        return self.window.graph

    @property
    def stack(self):
        return self.window.page_stack

    @property
    def keeping(self):
        return self.window.keeping

    def step(self, name):
        return next(n for n in self.graph.nodes.values() if n.label == name)

    def value(self, name, setting="value"):
        return self.step(name).params.get(setting)

    def total(self):
        """What the page shows, None for a tile with nothing in it."""
        entry = self.window.engine.cache.get(self.step("Total").id)
        return entry.outputs.get("value") if entry is not None else None

    # ............................................................ a reader

    def pick(self, *regions):
        """Ticks in the slicer, and none for all of them."""
        step = self.step("Region")
        self.stack.push(SetParamCommand(
            self.graph, step.id, "selected",
            json.dumps(regions) if regions else "", merge=False))
        self.window._on_slicer_changed(step.id)

    def enter(self, name, value):
        step = self.step(name)
        control_binding.commit_value(self.graph, self.stack, step.id, value)
        self.window._on_control_changed(step.id)

    def goal(self, *goals):
        """Type these into the table on the page."""
        step = self.step("Goals")
        if binding.commit_edit(self.graph, self.stack, step.id,
                               sheet(goals)):
            self.window._on_dashboard_sheet_edited(step.id)

    def read(self, path):
        """Choose another file for the sales."""
        step = self.step("Sales")
        self.stack.push(ChooseFileCommand(
            self.graph, {(step.id, "path"): str(path)}, "read another"))
        self.window._run_after(step.id)

    def form(self):
        """The form on the page, to type in."""
        page = self.window._dashboard_pages["costs"]
        return next(tile._control_widget for tile
                    in page.scene.tile_items.values()
                    if tile.tile.node_id == self.step("Order").id)

    def refresh(self):
        self.window.app_view.refresh()

    def opened(self):
        """Until the page shows what was saved: that is read on a thread, and
        on the canvas not at all."""
        self.qtbot.waitUntil(
            lambda: not self.graph.opens_as_app or self.total() is not None,
            timeout=WAIT)
        self.idle()

    def idle(self):
        """Until nothing runs, and what is looked at after that is done."""
        window = self.window
        self.qtbot.waitUntil(lambda: not (
            window.engine.active or window.engine.pending_request
            or window.engine._warming       # a saved result is being read
            or window.app_view.fresh.running
            or window._cache_save_signals is not None), timeout=WAIT)
        self.qtbot.wait(20)

    def ran_since(self):
        self.idle()
        ran, self.ran[:] = list(self.ran), []
        return ran

    # ............................................................. the file

    def on_file(self, registry):
        """The flow in the file, and its results: as on another PC."""
        return Filed(*opened(self.path, registry))

    def make(self, name):
        (self.folder / name).write_text("")

    def unmake(self, name):
        (self.folder / name).unlink()


class Filed:
    """The flow as it is in the file."""

    def __init__(self, graph, cache):
        self.graph, self.cache = graph, cache

    def step(self, name):
        return next(n for n in self.graph.nodes.values() if n.label == name)

    def value(self, name, setting="value"):
        return self.step(name).params.get(setting)

    def total(self):
        """(what the page shows, whether that is up to date)."""
        step = self.step("Total").id
        outputs = (self.cache.outputs_for(step)
                   if self.cache.get(step) else {})
        return outputs.get("value"), step not in self.cache.behind


def opened(path, registry):
    """The flow in a file and its results, as opening it leaves them."""
    graph, cache = serialization.load(path, registry), OutputCache()
    for step in cp.up_to_date(
            graph, cache, cp.register_cache(graph, cache, path)):
        graph.mark_clean(step)
    return graph, cache


def sheet(goals) -> dict:
    return {"columns": [{"name": "goal", "type": "integer"}],
            "rows": [[str(goal)] for goal in goals]}


def write(path, registry, qtbot, app=True, submit=False):
    """The flow with its results, in a file. North has 1 and South 2, the
    target is 3 and the goals are 4 and 5: the total is 3039."""
    graph = Graph()
    graph.date_order = "day"
    graph.opens_as_app = app
    sales = path.parent / "sales.csv"
    sales.write_text("region,n\nNorth,1\nSouth,2\n")

    def add(label, what, **settings):
        node = graph.add_node(
            registry.instantiate(what) if what.startswith("flograph.")
            else NodeInstance.create(parse_spec(what, "user.test")))
        graph.set_label(node.id, label)
        for name, value in settings.items():
            graph.set_param(node.id, name, value)
        return node

    source = add("Sales", "flograph.io.read_csv", path=str(sales))
    region = add("Region", "flograph.viz.slicer", column="region")
    target = add("Target", "flograph.input.number", value=3)
    goals = add("Goals", "flograph.io.table", data=json.dumps(sheet((4, 5))),
                apply="submit" if submit else "live")
    where = add("Where", "flograph.input.choice", items="Here\nThere",
                value="Here")
    order = add("Order", "flograph.input.user_form",
                fields="who|text*|Who|\nword|password|Word|")
    total = add("Total", TOTAL, folder=str(path.parent))
    for node, port, into in ((source, "table", (region, "table")),
                             (region, "table", (total, "rows")),
                             (target, "value", (total, "target")),
                             (goals, "table", (total, "goals")),
                             (where, "value", (total, "where"))):
        graph.connect(node.id, port, into[0].id, into[1])
    graph.add_page(Page(id="costs", title="Costs"))
    for n, node in enumerate((region, target, goals, where, total, order)):
        graph.add_tile("costs", Tile(id=f"t{n}", node_id=node.id,
                                     rect=(0, 160 * n, 300, 150)))
    engine = ExecutionEngine(graph)
    engine.run_all()
    qtbot.waitUntil(lambda: not engine.active, timeout=WAIT)
    assert not [n.label for n in graph.nodes.values() if n.dirty]
    cp.write_project(path, cp.plan_project_save(graph, engine.cache))
    return path
