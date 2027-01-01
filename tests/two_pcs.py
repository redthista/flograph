"""One flow, open on two PCs at once: a flow with a step of every kind that a
save has to mind, what a PC does with it, and in `Rules` what must hold after
each save, whatever came before it. For the tests of `engine.take_over`."""
import time
from dataclasses import dataclass, field
from pathlib import Path

from flograph.core import Graph, NodeInstance, Page, Tile, container, parse_spec
from flograph.core import serialization
from flograph.engine import ExecutionEngine, meanwhile, take_over
from flograph.engine import cache_persistence as cp
from flograph.engine.cache import OutputCache

#: Each result says when it was made, and of which others.
_MADE = '''
def made(**of):
    import time
    return {"made": time.time_ns(), "of": {
        port: {"made": value["made"], "of": value["of"]}
        if isinstance(value, dict) else value for port, value in of.items()}}
'''
_SOURCE = '''
NODE = {"label": "Sales", "category": "Test", "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_open", "default": ""}]
def run(ctx):
    from pathlib import Path
    return {"value": made(file=Path(ctx.params["path"]).read_text())}
''' + _MADE
_STEP = '''
NODE = {"label": "Step", "category": "Test", "outputs": [("value", "any")],
        "inputs": [("a", "any", {"optional": True}),
                   ("b", "any", {"optional": True})]}
PARAMS = [{"name": "value", "type": "string", "default": "1"}]
def run(ctx, a=None, b=None):
    return {"value": made(a=a, b=b)}
''' + _MADE
#: It reads a password, so nothing of it goes into a file, and nobody can tell
#: from one when it was run.
_KEY = _STEP.replace("made(a=a, b=b)", "made(from_nowhere=True)")
#: its result can't be put into any file
_CONNECTION = _STEP.replace("return {\"value\": made(a=a, b=b)}", '''
    import threading
    return {"value": {**made(a=a, b=b), "open": threading.Lock()}}''')
#: it notes in the file each time it is run
_WRITER = _STEP.replace('PARAMS = [', '''PARAMS = [
    {"name": "to", "type": "file_save", "default": ""},''').replace(
    "    return", '''    with open(ctx.params["to"], "a") as file:
        file.write("written\\n")
    return''', 1)

#: What stands above each step, by its inputs. Report and Total are on pages.
#: Five plain steps in a row: Sales, Order, Total, Share, Rank.
WIRES = {
    "Order": {"a": "Sales"}, "Total": {"a": "Order", "b": "Budget"},
    "Slim": {"a": "Order"}, "Report": {"a": "Slim"},
    "Asked": {"a": "Key", "b": "Order"}, "Link": {"a": "Sales"},
    "Drawn": {"a": "Link", "b": "Budget"}, "Copy": {"a": "Total"},
    "Out": {"a": "Order"}, "Next": {"a": "Copy", "b": "Out"},
    "Share": {"a": "Total"}, "Rank": {"a": "Share"}}
NAMES = ("Sales", "Budget", "Key", *WIRES)
SHOWN = ("Total", "Report", "Drawn", "Next")


def make(folder: Path) -> Path:
    """The flow in a file, without any results. The variable KEY is to be
    set, or Key has nothing to read."""
    (folder / "sales.txt").write_text("1")
    graph, steps = Graph(), {}
    graph.date_order = "day"
    for name in NAMES:
        code = {"Sales": _SOURCE, "Key": _KEY, "Link": _CONNECTION,
                "Out": _WRITER}.get(name, _STEP)
        node = steps[name] = graph.add_node(NodeInstance.create(
            parse_spec(code, f"user.{name.lower()}")))
        graph.set_label(node.id, name)
    graph.set_param(steps["Sales"].id, "path", str(folder / "sales.txt"))
    graph.set_param(steps["Out"].id, "to", str(folder / "out.txt"))
    graph.set_param(steps["Key"].id, "value", "${env:KEY}")
    for name, above in WIRES.items():
        for port, source in above.items():
            graph.connect(steps[source].id, "value", steps[name].id, port)
    graph.set_drop_output(steps["Slim"].id, True)
    graph.set_bypassed(steps["Copy"].id, True)
    graph.add_page(Page(id="page", title="Sales"))
    for n, name in enumerate(SHOWN):
        graph.add_tile("page", Tile(id=name, node_id=steps[name].id,
                                    rect=(0, 110 * n, 200, 100)))
    path = folder / "Monthly sales.flograph"
    cp.write_project(path, cp.plan_project_save(graph, OutputCache()))
    return path


def by_name(graph: Graph) -> dict[str, NodeInstance]:
    return {node.label: node for node in graph.nodes.values()}


def moment() -> None:
    """Two PCs never work out a step in the same instant. Some clocks only go
    on every few milliseconds."""
    now = time.time()
    while time.time() == now:
        time.sleep(0.001)


# ----------------------------------------------------------------- the rules

@dataclass
class Seen:
    """What there is of one step: in a window, or in the file."""

    fingerprint: str
    current: bool
    when: float                 # 0 without a result
    value: "dict | None"
    dated: float = 0.0          # `when`, also of one that can't be read
    waits: bool = False

    def is_older_than(self, other: "Seen") -> bool:
        """Whether it was made from older data than the other one, and from
        nothing that is newer."""
        if other.value is None:
            return False
        if self.value is None:
            return True
        mine, theirs = _goes_back_to(self.value), _goes_back_to(other.value)
        both = mine.keys() & theirs.keys()
        return any(mine[each] < theirs[each] for each in both) and not any(
            mine[each] > theirs[each] for each in both)


def _goes_back_to(value: dict) -> dict:
    """{one of the steps with nothing above it: when that was made}."""
    if "from_nowhere" in value["of"]:
        return {}
    above = {port: each for port, each in value["of"].items()
             if isinstance(each, dict)}
    if not above:
        return {(): value["made"]}
    return {(port, *way): made for port, each in above.items()
            for way, made in _goes_back_to(each).items()}


def look(graph: Graph, cache: OutputCache) -> dict[str, Seen]:
    """Reads what isn't in memory without leaving it there. A result that
    can't be read any more is none."""
    memo, seen = {}, {}
    for name, node in by_name(graph).items():
        entry = cache.get(node.id)
        value = None
        if entry is not None:
            try:
                value = (entry.outputs if entry.resident
                         else cp.load_stored(entry)).get("value")
            except (OSError, KeyError, cp.AnotherValue):
                pass
        seen[name] = Seen(cp.node_fingerprint(graph, node.id, memo),
                          not node.dirty,
                          entry.timestamp if value is not None else 0.0, value,
                          entry.timestamp if entry is not None else 0.0,
                          node.manual or node.frozen)
    return seen


def opened(path, registry) -> tuple[Graph, OutputCache]:
    """The file as a third PC finds it."""
    graph, cache = serialization.load(path, registry), OutputCache()
    for step in cp.up_to_date(
            graph, cache, cp.register_cache(graph, cache, path)):
        graph.mark_clean(step)
    return graph, cache


#: No file has a result of these, or they have none.
NEVER_KEPT = {"Key", "Link"}


@dataclass
class Rules:
    """What must hold, in one place. `broken` says what didn't."""

    broken: list[str] = field(default_factory=list)
    #: Steps that at some time kept no result (Drop Output). One is run again
    #: for whoever wants to look at it, and that dates nothing below it.
    run_to_look: set[str] = field(default_factory=lambda: {"Slim"})
    #: Steps that have stopped waiting. What was made from the last result of
    #: one stays as it is (`Graph.set_manual`). And those of `NEVER_KEPT` that
    #: waited on the other PC and don't here: no file says what was made from
    #: an old result of one.
    no_longer: set[str] = field(default_factory=set)

    def after_a_save(self, mine: dict[str, Seen],
                     theirs: "dict[str, Seen] | None",
                     window: tuple, file: tuple) -> None:
        """`mine` is what the window had before, and `theirs` what the file
        had if somebody else has saved it: what is only in a file of this
        window's own is its to throw away. `window` and `file` are the flow
        and the results they have now."""
        theirs = theirs or mine
        now, there = look(*window), look(*file)
        steps = by_name(window[0])
        self.no_longer.update(name for name in NEVER_KEPT
                              if theirs[name].waits and not now[name].waits)
        # What waits here hands on what it has, down to the last step. That is
        # the one worked out last, if from older data. And if their file has
        # none of it, nobody can tell whether theirs was another.
        held = {name for name in steps if now[name].waits and (
            theirs[name].value is None
            or mine[name].when > theirs[name].when)}
        for name in WIRES:          # each stands after those above it
            if not held.isdisjoint(WIRES[name].values()):
                held.add(name)
        for name, node in steps.items():
            had = [mine[name]]
            if name not in held and (
                    theirs[name].fingerprint == now[name].fingerprint):
                had.append(theirs[name])
            for where, seen in (("window", now[name]), ("file", there[name])):
                if where == "file" and name in NEVER_KEPT or (
                        seen.value is None
                        and (node.drop_output or seen.current)):
                    continue
                # one that is out of date only says when it was worked out
                if any(seen.is_older_than(each) and (
                        seen.current or seen.when < each.when)
                       for each in had):
                    what = "an older" if seen.value else "no"
                    self._broken(f"{name} has {what} result in the {where}")
        self.consistent(*window, "window")
        self.consistent(*file, "file")
        for name, node in steps.items():
            if there[name].value is None or (
                    now[name].value is None
                    and (node.drop_output or now[name].current)):
                continue
            if (there[name].when, there[name].current) != (
                    now[name].when, now[name].current):
                self._broken(f"{name} is another one in the window")
        self._settings(window[0], file[0])

    def consistent(self, graph: Graph, cache: OutputCache,
                   where: str) -> None:
        """Nothing is up to date that was made from something else than what
        stands above it, or that stands below a step that is out of date.
        That holds down to the last step, with two exceptions. One that waits
        (frozen, or only run when asked) hands on what it has. And one that
        has nothing, or only what is known to be the older one, says nothing:
        then it goes by what is above that one."""
        seen, steps = look(graph, cache), by_name(graph)

        def made_from(name: str, value: dict) -> list:
            of = {"a": value} if steps[name].bypassed else value["of"]
            return [(source, of[port])
                    for port, source in WIRES.get(name, {}).items()]

        def is_one(name: str, value: "dict | None", was: "dict | None"
                   ) -> bool:
            """Whether both are one result, or are made from the same, for a
            step that is run again just to look at it."""
            if None in (value, was):
                return value is was
            if name not in self.run_to_look:
                return value["made"] == was["made"]
            return all(is_one(source, value["of"][port], was["of"][port])
                       for port, source in WIRES[name].items())

        for name in WIRES:
            if (not seen[name].current or seen[name].value is None
                    or steps[name].frozen):
                continue
            above = made_from(name, seen[name].value)
            while above:
                source, was = above.pop()
                value, current = seen[source].value, seen[source].current
                waits = seen[source].waits or source in self.no_longer
                if value is None or not current and (
                        was["made"] > value["made"] or source in NEVER_KEPT):
                    above += () if waits else made_from(source, was)
                elif not (current or waits):
                    self._broken(f"{name} is up to date below {source}, which "
                                 f"isn't, in the {where}")
                elif source not in self.no_longer and (
                        not is_one(source, value, was)):
                    self._broken(f"{name} is not made from the {source} "
                                 f"above it, in the {where}")

    def unchanged(self, before: dict[str, Seen], window: tuple) -> None:
        """After Cancel, or a save that failed. But a result that couldn't be
        read any more may have been found again in their file."""
        for name, seen in look(*window).items():
            was = before[name]
            if (seen.current, seen.dated) != (was.current, was.dated) or (
                    seen.value is None and was.value is not None):
                self._broken(f"{name} is different after no save")

    def _settings(self, window: Graph, file: Graph) -> None:
        here, there = by_name(window), by_name(file)
        for name in NAMES:
            if any(getattr(here[name], what) != getattr(there[name], what)
                   for what in ("params", "frozen", "manual", "drop_output")):
                self._broken(f"{name} has other settings in the file")

    def _broken(self, what: str) -> None:
        self.broken.append(what)


# ------------------------------------------------- a PC without its window

class Pc:
    """The flow open somewhere. It saves as `ui.keeping` does."""

    def __init__(self, path, registry, qtbot):
        self.path, self.registry, self.qtbot = str(path), registry, qtbot
        self._engines = []      # not to go on another thread than this one
        self.open()

    def open(self) -> None:
        file = container.ProjectFile(self.path)
        self.graph = serialization.load(file, self.registry)
        self.engine = ExecutionEngine(self.graph)
        self._engines.append(self.engine)
        self.stamp = container.stamp(file)
        registered = cp.register_cache(
            self.graph, self.cache, file, before_update=True)
        for step in cp.up_to_date(self.graph, self.cache, registered):
            self.graph.mark_clean(step)

    @property
    def cache(self) -> OutputCache:
        return self.engine.cache

    @property
    def flow(self) -> tuple[Graph, OutputCache]:
        return self.graph, self.cache

    def step(self, name: str) -> NodeInstance:
        return by_name(self.graph)[name]

    def run(self, *names: str, refresh: bool = False) -> None:
        moment()
        ids = [self.step(name).id for name in names]
        if refresh:
            self.engine.refresh(ids)
        if ids:
            self.engine.run_targets(ids, asked=ids)
        else:
            self.engine.run_all()
        self.qtbot.waitUntil(lambda: not self.engine.active, timeout=30_000)

    def type(self, name: str, value: str) -> None:
        self.graph.set_param(self.step(name).id, "value", value)

    def look_at(self, *names: str) -> None:
        for name in names or NAMES:
            self.cache.outputs_for(self.step(name).id)

    def reset(self) -> None:
        for step in self.graph.nodes:
            self.cache.evict(step)
            self.graph.mark_behind(step)

    def is_theirs(self) -> bool:
        """Whether somebody else has saved the file since."""
        return not container.stamp(self.path).is_same(self.stamp)

    def save(self, replace: bool = False) -> bool:
        """False for Cancel, where the file has other settings."""
        flags, theirs = self.engine.run_flags(), None
        while True:
            flow = take_over.InFile(self.graph, self.cache)
            if theirs is not None:
                there = take_over.in_file(
                    self.graph, theirs.file, flags, theirs.gone)
                flow = take_over.merged(*self.flow, there, flags)
            expected = theirs and theirs.stamp or self.stamp
            try:
                self.stamp = meanwhile.save(
                    self.path, cp.plan_project_save(flow.graph, flow.cache),
                    expected=expected, taken_over=theirs is not None).stamp
            except meanwhile.AlreadyThere as problem:
                self.stamp = problem.stamp
            except meanwhile.TheirResults as problem:
                if isinstance(problem, meanwhile.OtherSettings) and not replace:
                    return False
                theirs = problem
                continue
            if theirs is not None:
                take_over.hang(self.engine, flow)
            return True
