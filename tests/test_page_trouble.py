"""What keeps a page from being up to date: which step or file it is, and how
much of the page waits for it."""
from __future__ import annotations

import pytest

from flograph.core import Graph, NodeStatus, Page, Tile
from flograph.engine.errors import NodeError
from flograph.places import Place
from flograph.ui.stopped import KINDS, page_trouble
from tests.conftest import make_node

STEP = '''
NODE = {"label": "S", "category": "T", "version": "1.0",
        "inputs": [("a", "any", {"optional": True}),
                   ("b", "any", {"optional": True})],
        "outputs": [("out", "any")]}

def run(ctx, a, b):
    return {"out": 1}
'''
#: The same, and it reads or writes a file.
FILE_STEP = STEP.replace("def run", """PARAMS = [
    {"name": "file", "type": "file_open", "default": ""},
    {"name": "out", "type": "file_save", "default": ""}]

def run""")
SALES = {"kind": "file", "name": "sales.csv", "path": "/there/sales.csv"}


class Flow:

    def __init__(self):
        self.graph = Graph()
        self.page = self.graph.add_page(Page(id="p", title="P"))
        self.missing, self.reads = {}, {}

    def step(self, name, *above, dirty=False, shown=True, **files):
        node = make_node(FILE_STEP if files else STEP, "user.step")
        node.id = name
        node.params.update(files)
        self.graph.add_node(node)
        self.graph.set_label(name, name)
        for wire, port in zip(above, "ab"):
            self.graph.connect(wire, "out", name, port)
        node.dirty = dirty
        self.graph.set_status(name, NodeStatus.IDLE if dirty
                              else NodeStatus.DONE)
        if shown:
            self.graph.add_tile("p", Tile(id=f"t{name}", node_id=name,
                                          port="out", rect=(0, 0, 9, 9)))
        return name

    def stop(self, step, **about):
        self.graph.nodes[step].dirty = True
        self.graph.set_status(step, NodeStatus.ERROR, "no", NodeError(
            node_id=step, message="no", exc_type="E", formatted_tb="",
            about=about))

    @property
    def found(self):
        return [(t.kind, t.steps, sorted(t.parts))
                for t in page_trouble(self.graph, self.page, self.missing,
                                      self.reads)]


@pytest.fixture
def flow():
    return Flow()


def test_a_page_that_is_fine_has_none(flow):
    flow.step("read")
    flow.step("chart", "read")
    assert flow.found == []


def test_what_only_needs_a_run_is_none(flow):
    flow.step("read", dirty=True)
    flow.step("chart", "read", dirty=True)
    assert flow.found == []


def test_a_step_that_stopped_and_all_that_wait_for_it(flow):
    flow.step("read", shown=False)
    flow.step("sum", "read", dirty=True)
    flow.step("chart", "sum", dirty=True)
    flow.step("other")
    flow.stop("read", kind="held", name="a.xlsx", path="/x/a.xlsx")
    assert flow.found == [("held", ("read",), [0, 1])]


def test_one_that_stopped_on_the_way_to_have_its_result_back(flow):
    """It had let go of it, and isn't out of date itself."""
    flow.step("read", shown=False)
    flow.step("chart", "read", dirty=True)
    flow.stop("read", **SALES)
    flow.graph.nodes["read"].dirty = False
    assert flow.found == [("file", ("read",), [0])]


def test_nothing_of_a_failure_that_no_tile_shows(flow):
    flow.step("chart")
    flow.step("mail", shown=False)
    flow.stop("mail", kind="server", why="silent", name="mail.example")
    assert flow.found == []


def test_a_file_that_is_gone_is_one_however_many_read_it(flow):
    """Two went on with what they had, and a third never had anything."""
    for name in ("one", "two", "three"):
        flow.step(name)
    flow.step("chart", "one", shown=True)
    flow.stop("three", **SALES)
    flow.missing = {"one": SALES, "two": SALES}
    assert flow.found == [("file", ("one", "two", "three"), [0, 1, 2, 3])]


def test_what_a_reader_can_put_right_comes_first(flow):
    for name in ("own", "filter", "read"):
        flow.step(name)
    flow.stop("own")
    flow.stop("filter", kind="column", name="sold")
    flow.missing = {"read": SALES}
    assert [kind for kind, *_ in flow.found] == ["file", "column", ""]


def test_of_two_alike_the_one_more_of_the_page_waits_for(flow):
    flow.step("few")
    flow.step("many")
    flow.step("chart", "many", dirty=True)
    flow.stop("few")
    flow.stop("many")
    assert [steps for _, steps, _ in flow.found] == [("many",), ("few",)]


def test_a_kind_it_never_heard_of_is_not_known(flow):
    flow.step("a")
    flow.stop("a", kind="weather")
    assert flow.found == [("", ("a",), [0])]
    assert "weather" not in KINDS


def test_a_step_without_the_engines_word_for_it(flow):
    """Set red by something other than a run."""
    flow.step("a")
    flow.graph.set_status("a", NodeStatus.ERROR, "no")
    assert flow.found == [("", ("a",), [0])]


@pytest.mark.parametrize("change", ["active", "frozen", "manual"])
def test_one_that_was_told_to_stay_as_it_is(flow, change):
    """Switched off, frozen, or run only when asked: what comes after it shows
    what somebody chose."""
    flow.step("read", shown=False)
    flow.step("keep", "read")
    flow.step("chart", "keep")
    flow.missing = {"read": SALES}
    assert flow.found == [("file", ("read",), [0, 1])]
    setattr(flow.graph.nodes["keep"], change, change != "active")
    # one that is switched off runs no more, and its last result is still old
    assert flow.found == ([] if change != "active" else
                          [("file", ("read",), [0, 1])])


def test_a_stopped_step_that_is_switched_off_since(flow):
    flow.step("a")
    flow.stop("a")
    flow.graph.set_active("a", False)
    assert flow.found == []


@pytest.mark.parametrize("named", ["totals.csv", "/there/totals.csv"])
def test_one_that_was_to_write_a_file_the_page_reads(flow, named):
    """No wire goes from it to the page, and nothing on the page is red."""
    flow.graph.place = Place("/mine/f.flograph", ("/there",))
    flow.step("keep", shown=False, out=named)
    flow.step("read", shown=False, file=named, dirty=True)
    flow.step("chart", "read", dirty=True)
    flow.step("other")
    flow.reads = {"read": {"when": 1.0, "reads": [
        {"kind": "file", "path": "/mine/totals.csv", "as": named}]}}
    assert flow.found == []                 # it only needs a run
    flow.stop("keep", kind="folder", path="/there")
    assert flow.found == [("folder", ("keep",), [0])]
    # it was read again since, and is still the file from before
    flow.graph.nodes["read"].dirty = flow.graph.nodes["chart"].dirty = False
    assert flow.found == [("folder", ("keep",), [0])]


def test_two_files_further_on(flow):
    flow.step("sum", shown=False)
    flow.step("keep", "sum", shown=False, out="/x/a.csv", dirty=True)
    flow.step("again", shown=False, file="/x/a.csv", dirty=True)
    flow.step("next", "again", shown=False, out="/x/b.csv", dirty=True)
    flow.step("read", file="/x/b.csv", dirty=True)
    flow.stop("sum", **SALES)
    assert flow.found == [("file", ("sum",), [0])]


def test_one_that_was_stopped_by_hand(flow):
    flow.step("a", dirty=True)
    flow.graph.set_status("a", NodeStatus.ERROR, "cancelled")
    assert flow.found == []


def test_on_a_report_each_step_it_shows_is_a_part(flow):
    flow.step("read", shown=False)
    flow.step("sum", "read", shown=False)
    flow.missing = {"read": SALES}
    flow.page = flow.graph.add_page(Page(
        id="r", kind="report", body="![[read]]\n\n![[sum]]\n\n![[sum]]"))
    assert flow.found == [("file", ("read",), [0, 1])]


def test_a_canvas_tab_has_none(flow):
    flow.step("a")
    flow.stop("a")
    flow.page = flow.graph.add_page(Page(id="c", kind="canvas"))
    assert flow.found == []
