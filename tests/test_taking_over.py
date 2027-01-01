"""A save takes over what somebody else has worked out meanwhile
(engine.take_over): after any order of what two PCs do with one flow, the
rules in `two_pcs.Rules` hold."""
import random

import pytest

from flograph.core import NodeRegistry
from flograph.engine import cache_persistence as cp

from .two_pcs import NAMES, Pc, Rules, by_name, look, make, opened


def order(folder, registry, qtbot, seed, log=None):
    """One random order. Returns which of the rules were broken."""
    chance, rules = random.Random(seed), Rules()
    log = [] if log is None else log
    path = make(folder)
    first = Pc(path, registry, qtbot)
    first.run()
    first.save()
    pcs = [first, Pc(path, registry, qtbot)]
    sales = folder / "sales.txt"

    def save(pc):
        mine = look(*pc.flow)
        theirs = look(*opened(path, registry)) if pc.is_theirs() else None
        replace = chance.random() < 0.6
        failing = chance.random() < 0.2
        written = cp._write_planned_blobs
        if failing:
            cp._write_planned_blobs = _full_disk
        try:
            saved = pc.save(replace)
        except OSError:
            saved = False
        finally:
            cp._write_planned_blobs = written
        log.append("  saved" if saved else "  not")
        if saved:
            rules.after_a_save(mine, theirs, pc.flow, opened(path, registry))
        else:
            rules.unchanged(mine, pc.flow)

    def flip(pc, name, what):
        getattr(pc.graph, f"set_{what}")(
            pc.step(name).id, not getattr(pc.step(name), what))

    def wait(pc, name):
        flip(pc, name, "manual")
        if not pc.step(name).manual:
            rules.no_longer.add(name)

    def drop(pc):
        name = chance.choice(("Slim", "Order", "Total"))
        rules.run_to_look.add(name)
        flip(pc, name, "drop_output")

    acts = {
        "types": lambda pc, name: pc.type(
            chance.choice(("Budget", "Order", "Total")),
            str(chance.randint(1, 3))),
        "runs": lambda pc, name: pc.run(),
        "runs one": lambda pc, name: pc.run(name),
        "refreshes": lambda pc, name: pc.run(name, refresh=True),
        "resets": lambda pc, name: pc.reset(),
        "looks at": lambda pc, name: pc.look_at(name),
        "looks at all": lambda pc, name: pc.look_at(),
        "opens": lambda pc, name: pc.open(),
        "freezes": lambda pc, name: flip(pc, name, "frozen"),
        "waits": wait,
        "drops": lambda pc, name: drop(pc),
        "file changes": lambda pc, name: sales.write_text(
            str(chance.random())),
        "file is away": lambda pc, name: sales.unlink(missing_ok=True),
        "saves": lambda pc, name: save(pc)}
    often = [*acts, "saves", "saves", "saves", "saves", "runs", "runs",
             "runs one", "refreshes", "refreshes", "file changes"]
    for _ in range(chance.randint(4, 14)):
        pc, act = chance.choice(pcs), chance.choice(often)
        name = chance.choice(NAMES)
        log.append(f"{'AB'[pcs.index(pc)]} {act} {name}")
        acts[act](pc, name)
        if rules.broken:
            break
    return rules.broken


def _full_disk(*_args, **_options):
    raise OSError(28, "No space left on device")


@pytest.fixture(scope="module")
def registry():
    registry = NodeRegistry()
    registry.load_builtins()
    return registry


#: all that stands below Order, down to the last step
BELOW = {"Total", "Slim", "Report", "Asked", "Copy", "Out", "Next", "Share",
         "Rank"}


def _current(graph):
    return {name for name, node in by_name(graph).items() if not node.dirty}


@pytest.mark.parametrize("waits", [False, True])
@pytest.mark.parametrize("ran", ["everything", "a part"])
def test_a_newer_source_than_theirs(tmp_path, registry, qtbot, monkeypatch,
                                    ran, waits):
    """She has refreshed and saved. Then the file changed again, and here only
    Sales was read. What she has below that was made from her older one: out
    of date, down to the last step. Unless Order waits to be asked: then its
    last result stands, and what is made from that."""
    monkeypatch.setenv("KEY", "made-up")
    path, sales = make(tmp_path), tmp_path / "sales.txt"
    mine = Pc(path, registry, qtbot)
    mine.graph.set_manual(mine.step("Order").id, waits)
    mine.run(*NAMES)
    mine.save()
    hers = Pc(path, registry, qtbot)
    if ran == "everything":
        sales.write_text("2")
        hers.run(*NAMES, refresh=True)
    else:
        hers.run("Total", "Next", "Rank", refresh=True)
    hers.save()
    sales.write_text("3")
    mine.run("Sales", refresh=True)

    before, rules = look(*mine.flow), Rules()
    theirs = look(*opened(path, registry))
    assert mine.save()
    filed = opened(path, registry)
    rules.after_a_save(before, theirs, mine.flow, filed)
    assert rules.broken == []
    for flow in (mine.flow, filed):
        assert look(*flow)["Total"].when == theirs["Total"].when
        assert "Sales" in _current(flow[0])
        assert "Order" not in _current(flow[0])
        assert BELOW & _current(flow[0]) == (BELOW if waits else set())


def test_the_same_result_marked_out_of_date(tmp_path, registry, qtbot,
                                            monkeypatch):
    """Copy hands on what Total has, and their file no longer has Total's. So
    Copy's is read from there, the same one as before. Order was run again
    here just to look at it, which makes Copy seem older than what it is made
    from. Then Next, made from Copy, is no better than that."""
    monkeypatch.setenv("KEY", "made-up")
    path = make(tmp_path)
    theirs, rules = Pc(path, registry, qtbot), Rules()
    rules.run_to_look |= {"Order", "Total"}
    theirs.graph.set_drop_output(theirs.step("Order").id, True)
    theirs.run()
    theirs.save()
    mine = Pc(path, registry, qtbot)
    theirs.graph.set_drop_output(theirs.step("Total").id, True)
    theirs.save()
    # as opening does with one that has kept none
    mine.graph.set_released(mine.step("Order").id, True)
    mine.run("Order")

    before, there = look(*mine.flow), look(*opened(path, registry))
    assert before["Copy"].value is None and there["Total"].value is None
    assert before["Copy"].dated == there["Copy"].when < before["Order"].when
    assert mine.save(replace=True)
    rules.after_a_save(before, there, mine.flow, opened(path, registry))
    assert rules.broken == []


def test_a_step_that_waits_only_there(tmp_path, registry, qtbot, monkeypatch):
    """She has set Order to wait to be asked, read a newer Sales and run Total
    from Order's last result: up to date, as she has it. My settings go over
    hers, and Order doesn't wait in those. So Total isn't up to date here."""
    monkeypatch.setenv("KEY", "made-up")
    path = make(tmp_path)
    mine, rules = Pc(path, registry, qtbot), Rules()
    mine.run(*NAMES)
    mine.save()
    hers = Pc(path, registry, qtbot)
    hers.graph.set_manual(hers.step("Order").id, True)
    hers.run("Sales", refresh=True)
    hers.run("Total", refresh=True)
    hers.save()

    before, theirs = look(*mine.flow), look(*opened(path, registry))
    assert theirs["Total"].current and not theirs["Order"].current
    assert mine.save(replace=True)
    filed = opened(path, registry)
    rules.after_a_save(before, theirs, mine.flow, filed)
    assert rules.broken == []
    for flow in (mine.flow, filed):
        assert look(*flow)["Total"].when == theirs["Total"].when
        assert not ({"Order"} | BELOW) & _current(flow[0])


@pytest.mark.parametrize("seed", range(24))
def test_any_order(tmp_path, registry, qtbot, monkeypatch, seed):
    monkeypatch.setenv("KEY", "made-up")
    assert order(tmp_path, registry, qtbot, seed) == []
