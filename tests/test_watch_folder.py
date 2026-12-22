"""Watch Folder (flograph issue #77) and the NODE["always_run"] flag it
needs: a node whose result lives on disk has to be asked again every run.
And that it never loses a file (flograph issue #147): one counts as seen
once every step below has finished, not when the node itself has run."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from flograph import sources
from flograph.core import Graph, NodeInstance, parse_spec, serialization
from flograph.core.script import NodeScriptError, compile_run
from flograph.engine import ExecutionEngine
from flograph.engine.scheduler import touch_always_run
from flograph.sources import Reading
from tests.conftest import FakeContext

TYPE = "flograph.io.watch_folder"


@pytest.fixture
def watch(registry, tmp_path, monkeypatch):
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    spec = registry.get(TYPE)
    run = compile_run(spec.source, "test-watch")

    def go(**params):
        values = spec.default_params()
        values.update({"folder": str(inbox), "settle_s": 0.0})
        values.update(params)
        ctx = FakeContext(params=values, node_id="w1")
        return run(ctx), ctx
    return inbox, go


def drop(folder, name, text="a,b\n1,2\n", age=0.0):
    path = folder / name
    path.write_text(text)
    if age:
        then = time.time() - age
        os.utime(path, (then, then))
    return path


class TestWatchFolder:
    def test_each_file_is_handed_over_once(self, watch):
        inbox, go = watch
        drop(inbox, "a.csv")
        out, _ = go()
        assert out["count"] == 1
        assert list(out["files"]["name"]) == ["a.csv"]
        assert list(out["files"]["change"]) == ["new"]
        assert go()[0]["count"] == 0          # already seen
        drop(inbox, "b.csv")
        out, _ = go()
        assert out["paths"] == [str(inbox / "b.csv")]

    def test_the_pattern_filters(self, watch):
        inbox, go = watch
        drop(inbox, "a.csv")
        drop(inbox, "notes.txt")
        assert go(pattern="*.csv")[0]["count"] == 1

    def test_subfolders_only_when_asked(self, watch):
        inbox, go = watch
        (inbox / "sub").mkdir()
        drop(inbox / "sub", "deep.csv")
        assert go()[0]["count"] == 0
        assert go(include_subdirs=True)[0]["count"] == 1

    def test_a_rewritten_file_counts_only_in_changed_mode(self, watch):
        inbox, go = watch
        path = drop(inbox, "a.csv", age=60)
        go()
        path.write_text("a,b\n1,2\n3,4\n")
        then = time.time() - 30
        os.utime(path, (then, then))
        assert go(remember=False)[0]["count"] == 0
        out, _ = go(mode="New or changed files")
        assert list(out["files"]["change"]) == ["changed"]

    def test_skipping_the_backlog(self, watch):
        inbox, go = watch
        drop(inbox, "old.csv")
        out, ctx = go(first_run="Skip them")
        assert out["count"] == 0
        assert any("already in" in line for line in ctx.logs)
        drop(inbox, "new.csv")
        assert go(first_run="Skip them")[0]["paths"] == [str(inbox / "new.csv")]

    def test_not_remembering_uses_nothing_up(self, watch):
        inbox, go = watch
        drop(inbox, "a.csv")
        assert go(remember=False)[0]["count"] == 1
        assert go(remember=False)[0]["count"] == 1
        assert go()[0]["count"] == 1

    def test_a_file_still_being_written_waits_for_a_later_look(self, watch):
        inbox, go = watch
        drop(inbox, "busy.csv")                       # touched just now
        assert go(settle_s=60.0)[0]["count"] == 0
        then = time.time() - 120
        os.utime(inbox / "busy.csv", (then, then))
        assert go(settle_s=60.0)[0]["count"] == 1

    def test_a_deleted_file_that_comes_back_is_new_again(self, watch):
        inbox, go = watch
        drop(inbox, "a.csv")
        go()
        (inbox / "a.csv").unlink()
        go()
        drop(inbox, "a.csv")
        assert go()[0]["count"] == 1

    def test_waiting_gives_up_empty(self, watch):
        inbox, go = watch
        out, ctx = go(wait="Wait for a new file", timeout_s=1.0,
                      poll_interval_s=0.2)
        assert out["count"] == 0
        assert any("nothing new" in line for line in ctx.logs)
        assert ctx.fractions                       # the ring moved

    def test_waiting_picks_up_a_file_that_arrives(self, watch):
        inbox, go = watch
        timer = threading.Timer(0.4, drop, (inbox, "late.csv"))
        timer.start()
        try:
            out, _ = go(wait="Wait for a new file", timeout_s=20.0,
                        poll_interval_s=0.2)
        finally:
            timer.cancel()
        assert out["paths"] == [str(inbox / "late.csv")]

    def test_a_named_seen_list_is_shared(self, watch, tmp_path):
        inbox, go = watch
        seen = tmp_path / "seen.json"
        drop(inbox, "a.csv")
        go(seen_file=str(seen))
        data = json.loads(seen.read_text())
        assert data["version"] == 1
        [entries] = data["watches"].values()
        assert str(inbox / "a.csv") in entries
        assert go(seen_file=str(seen))[0]["count"] == 0
        # flograph's own list for this node never heard of it
        assert go()[0]["count"] == 1

    def test_another_folder_starts_afresh(self, watch, tmp_path):
        inbox, go = watch
        other = tmp_path / "other"
        other.mkdir()
        drop(inbox, "a.csv")
        drop(other, "a.csv")
        go()
        assert go(folder=str(other))[0]["count"] == 1
        assert go()[0]["count"] == 0

    def test_errors_say_what_to_set(self, watch, tmp_path):
        _inbox, go = watch
        with pytest.raises(ValueError, match="no folder"):
            go(folder="")
        with pytest.raises(ValueError, match="not a folder"):
            go(folder=str(tmp_path / "missing"))
        bad = tmp_path / "bad.json"
        bad.write_text("{not json")
        with pytest.raises(ValueError, match="delete it to start over"):
            go(seen_file=str(bad))

    def test_it_declares_always_run(self, registry):
        assert registry.get(TYPE).always_run


SKIP = "Skip them"
WAIT = "Wait for a new file"


@pytest.fixture
def pending(watch):
    """`go` as the engine runs it: `(out, ctx, confirm)`, where nothing is
    counted as seen until the test says the steps below have finished."""
    inbox, go = watch

    def look(**params):
        reading = Reading([])
        with reading:
            out, ctx = go(**params)

        def confirm():
            for each in reading.confirmations:
                each()
        return out, ctx, confirm
    return inbox, look


class TestNothingIsLost:
    """What becomes of the seen list when the steps below don't finish."""

    def test_a_file_is_handed_over_until_it_is_confirmed(self, pending):
        inbox, look = pending
        a = str(drop(inbox, "a.csv"))
        out, ctx, _failed = look()
        assert out["paths"] == [a]
        assert any("counted as seen once the steps below have finished"
                   in line for line in ctx.logs)
        b = str(drop(inbox, "b.csv"))
        out, _ctx, confirm = look()
        assert sorted(out["paths"]) == [a, b]
        confirm()
        out, ctx, _ = look()
        assert out["count"] == 0
        assert not any("counted as seen" in line for line in ctx.logs)

    def test_skipping_the_backlog_does_not_skip_what_came_after(self, pending):
        # The first look is the first look, whatever happened below it. Kept
        # back with the rest, a failed first run would leave the next one
        # taking its own, and b.csv would be "already there" and skipped.
        inbox, look = pending
        drop(inbox, "a.csv")
        assert look(first_run=SKIP)[0]["count"] == 0      # and it failed
        b = str(drop(inbox, "b.csv"))
        out, _ctx, confirm = look(first_run=SKIP)
        assert out["paths"] == [b]
        assert look(first_run=SKIP)[0]["paths"] == [b]    # still not seen
        confirm()
        assert look(first_run=SKIP)[0]["count"] == 0

    def test_skipping_an_empty_backlog_is_a_first_look_too(self, pending):
        inbox, look = pending
        assert look(first_run=SKIP)[0]["count"] == 0
        a = str(drop(inbox, "a.csv"))
        assert look(first_run=SKIP)[0]["paths"] == [a]

    def test_one_that_arrives_while_the_first_look_waits(self, pending):
        inbox, look = pending
        drop(inbox, "old.csv")
        timer = threading.Timer(0.4, drop, (inbox, "late.csv"))
        timer.start()
        try:
            out, _ctx, _failed = look(first_run=SKIP, wait=WAIT,
                                      timeout_s=20.0, poll_interval_s=0.2)
        finally:
            timer.join()
        assert out["paths"] == [str(inbox / "late.csv")]
        assert look(first_run=SKIP)[0]["paths"] == [str(inbox / "late.csv")]

    def test_choosing_to_skip_after_a_failed_first_run(self, pending):
        # Nothing was used up, so it is still the first run.
        inbox, look = pending
        drop(inbox, "a.csv")
        assert look()[0]["count"] == 1
        assert look(first_run=SKIP)[0]["count"] == 0

    def test_a_file_that_went_is_forgotten_even_if_the_run_fails(
            self, pending):
        inbox, look = pending
        a = drop(inbox, "daily.csv")
        look()[2]()
        a.unlink()
        drop(inbox, "other.csv")
        look()                                            # fails below
        drop(inbox, "daily.csv")
        assert sorted(look()[0]["files"]["name"]) == ["daily.csv", "other.csv"]

    @pytest.mark.parametrize("backlog", [1, 60])
    def test_a_file_the_flow_moved_away_can_come_again(self, pending, backlog):
        # Loaded, archived by a step below, and tomorrow's has the same name.
        inbox, look = pending
        kept = [drop(inbox, f"kept{n}.csv") for n in range(backlog)]
        drop(inbox, "daily.csv")
        out, _ctx, confirm = look()
        assert out["count"] == backlog + 1
        (inbox / "daily.csv").unlink()
        confirm()
        drop(inbox, "daily.csv", "a,b\n5,6\n")
        assert look()[0]["paths"] == [str(inbox / "daily.csv")]
        assert all(path.exists() for path in kept)

    def test_a_seen_file_caught_mid_write_is_not_new_again(self, pending):
        inbox, look = pending
        path = drop(inbox, "log.csv", age=300)
        look(settle_s=60.0)[2]()
        path.write_text("a,b\n1,2\n3,4\n")
        look(settle_s=60.0)[2]()                          # still being written
        then = time.time() - 120
        os.utime(path, (then, then))
        # not a new file, and a mode that counts rewritten ones says so
        assert look(settle_s=60.0, remember=False)[0]["count"] == 0
        out, _ctx, _ = look(settle_s=60.0, mode="New or changed files")
        assert list(out["files"]["change"]) == ["changed"]

    def test_two_watches_confirm_into_one_list(self, pending, tmp_path):
        # Each read the list before the other had written to it.
        inbox, look = pending
        other = tmp_path / "other"
        other.mkdir()
        drop(inbox, "a.csv")
        drop(other, "b.csv")
        seen = str(tmp_path / "seen.json")
        _, _, confirm_a = look(seen_file=seen)
        _, _, confirm_b = look(seen_file=seen, folder=str(other))
        confirm_b()
        confirm_a()
        assert look(seen_file=seen)[0]["count"] == 0
        assert look(seen_file=seen, folder=str(other))[0]["count"] == 0

    def test_a_slow_run_does_not_undo_a_quicker_one(self, pending, tmp_path):
        # The app is still loading a.csv when a scheduled run with the same
        # list has been and gone, and counted b.csv as well.
        inbox, look = pending
        drop(inbox, "a.csv")
        _, _, slow = look()
        drop(inbox, "b.csv")
        look()[2]()
        slow()
        assert look()[0]["count"] == 0

    def test_writing_one_list_from_several_places_loses_nothing(
            self, registry, tmp_path):
        scope: dict = {}
        exec(registry.get(TYPE).source, scope)
        seen = str(tmp_path / "seen.json")
        failed = []

        def write(key):
            try:
                for n in range(15):
                    scope["_update"](seen, key, add={f"{n}.csv": [1, n]})
                    scope["_load"](seen)
            except Exception as exc:
                failed.append(exc)
        threads = [threading.Thread(target=write, args=(f"w{n}",))
                   for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not failed
        watches = scope["_load"](seen)
        assert {key: len(files) for key, files in watches.items()} == {
            f"w{n}": 15 for n in range(4)}
        assert [f.name for f in tmp_path.iterdir()] == ["seen.json"]

    def test_a_list_that_cannot_be_written_stops_the_run(
            self, pending, tmp_path):
        # Before anything is handed on: nothing below could ever finish the
        # job, so every run would load the whole folder again.
        inbox, look = pending
        drop(inbox, "a.csv")
        (tmp_path / "file").write_text("")
        # Linux already finds out when it goes to read the list. Either way
        # the error says where.
        with pytest.raises((OSError, ValueError), match=tmp_path.name):
            look(seen_file=str(tmp_path / "file" / "seen.json"))

    def test_a_confirmation_that_fails_only_says_so(self, pending, tmp_path):
        inbox, look = pending
        seen = tmp_path / "share" / "seen.json"
        drop(inbox, "a.csv")
        _, ctx, confirm = look(seen_file=str(seen))
        seen.unlink()
        seen.parent.rmdir()
        seen.parent.write_text("the network folder has gone")
        confirm()
        assert any("hand these files over again" in line for line in ctx.logs)
        seen.parent.unlink()
        assert look(seen_file=str(seen))[0]["count"] == 1

    def test_a_folder_that_drops_out_is_not_an_empty_one(
            self, pending, monkeypatch):
        inbox, look = pending
        drop(inbox, "a.csv")
        look()[2]()
        scandir, looks = os.scandir, []

        def flaky(path="."):
            if str(path) == str(inbox):
                looks.append(path)
                if len(looks) == 2:
                    raise OSError("the network name is no longer available")
            return scandir(path)
        with monkeypatch.context() as patch:
            patch.setattr(os, "scandir", flaky)
            out, ctx, _ = look(wait=WAIT, timeout_s=1.0, poll_interval_s=0.2)
        assert len(looks) > 2
        assert out["count"] == 0
        assert any("still looking" in line for line in ctx.logs)
        assert look()[0]["count"] == 0

    def test_a_subfolder_that_cannot_be_read_is_not_forgotten(
            self, pending, monkeypatch):
        inbox, look = pending
        sub = inbox / "sub"
        sub.mkdir()
        drop(sub, "a.csv")
        look(include_subdirs=True)[2]()
        scandir = os.scandir

        def refused(path="."):
            if str(path) == str(sub):
                raise PermissionError("not just now")
            return scandir(path)
        with monkeypatch.context() as patch:
            patch.setattr(os, "scandir", refused)
            assert look(include_subdirs=True)[0]["count"] == 0
        assert look(include_subdirs=True)[0]["count"] == 0


class TestAFileThatIsNotWhatItSeems:
    def test_one_still_being_written_is_not_taken_for_finished(
            self, pending, monkeypatch):
        # Windows' folder listing shows it as it was when it was opened.
        inbox, look = pending
        path = drop(inbox, "export.csv")
        scandir = os.scandir

        class Listed:
            def __init__(self, entry):
                self.entry = entry

            def __getattr__(self, name):
                return getattr(self.entry, name)

            def stat(self):
                then = time.time() - 3600
                return os.stat_result((0o100644, 0, 0, 1, 0, 0, 3,
                                       then, then, then))

        class Listing:
            def __init__(self, folder):
                self.entries = scandir(folder)

            def __enter__(self):
                return self

            def __iter__(self):
                return (Listed(entry) for entry in self.entries)

            def __exit__(self, *exc):
                self.entries.close()
        monkeypatch.setattr(os, "scandir", Listing)
        assert look(settle_s=60.0)[0]["count"] == 0
        # nor counted as one that was there to be skipped
        assert look(settle_s=60.0, first_run=SKIP)[0]["count"] == 0
        then = time.time() - 120
        os.utime(path, (then, then))
        out, _ctx, _ = look(settle_s=60.0, first_run=SKIP)
        assert out["files"]["size_bytes"].tolist() == [path.stat().st_size]

    def test_the_next_one_of_that_name_before_the_run_is_over(self, pending):
        inbox, look = pending
        path = drop(inbox, "export.csv", "monday")
        _, _, confirm = look()
        path.rename(inbox.parent / "monday.csv")
        drop(inbox, "export.csv", "tuesday and more")
        confirm()
        assert look()[0]["paths"] == [str(path)]

    @pytest.mark.skipif(sys.platform.startswith("linux"),
                        reason="can't tell the two apart, so it is new again")
    def test_one_a_step_below_wrote_to_is_the_same_file(self, pending):
        inbox, look = pending
        path = drop(inbox, "orders.csv", age=60)
        _, _, confirm = look()
        with open(path, "a") as fh:
            fh.write("loaded\n")
        confirm()
        assert look()[0]["count"] == 0
        out, _ctx, _ = look(mode="New or changed files")
        assert list(out["files"]["change"]) == ["changed"]


def seen_list(tmp_path):
    [path] = (tmp_path / "user" / "watch_folder").glob("*.json")
    return path


class TestTwoRunsAtOnce:
    """The app and a scheduled run, or two of those, with one list."""

    @pytest.fixture
    def claimed(self, pending, tmp_path):
        """`claimed(**who)`: a.csv, held by another run that `who` tells."""
        import psutil

        inbox, look = pending
        parent = psutil.Process(os.getppid())       # a run that is going on
        drop(inbox, "a.csv")

        def claim(**who):
            kept = look()               # writes a list, and a claim of ours
            path = seen_list(tmp_path)
            data = json.loads(path.read_text())
            [[held]] = data["claims"].values()
            held.update({"pid": parent.pid, "started": parent.create_time(),
                         "id": "theirs", **who})
            del kept
            assert sources.settle(timeout=20)
            path.write_text(json.dumps(data))
            return look
        return claim

    def test_what_another_run_has_is_left_to_it(self, claimed, tmp_path):
        look = claimed()
        out, ctx, confirm = look()
        assert out["count"] == 0
        assert any("left to another run" in line for line in ctx.logs)
        b = str(drop(tmp_path / "inbox", "b.csv"))
        out, _ctx, confirm = look()
        assert out["paths"] == [b]
        confirm()
        # b.csv is seen, a.csv is still the other's to load or to give back
        data = json.loads(seen_list(tmp_path).read_text())
        assert [list(files) for files in data["watches"].values()] == [[b]]
        assert len(data["claims"]) == 1

    @pytest.mark.parametrize("who", [
        {"pid": 0x7FFFFFF0},                            # it has gone
        {"started": 12345.0},                           # so has this one
        {"host": "another-pc/linux", "at": 0.0},        # for ages now
        {"files": None}, {"pid": "x"},                  # makes no sense
    ])
    def test_a_claim_nobody_stands_by_holds_nothing_back(self, claimed, who):
        look = claimed(**who)
        assert look()[0]["count"] == 1

    def test_another_pc_is_believed_for_a_while(self, claimed):
        look = claimed(host="another-pc/linux")
        assert look()[0]["count"] == 0

    def test_a_run_that_waits_gets_what_is_given_back(
            self, claimed, tmp_path):
        look = claimed()
        path = seen_list(tmp_path)

        def give_back():
            data = json.loads(path.read_text())
            path.write_text(json.dumps({**data, "claims": {}}))
        timer = threading.Timer(0.6, give_back)
        timer.start()
        try:
            out, _ctx, _ = look(wait=WAIT, timeout_s=20.0, poll_interval_s=0.2)
        finally:
            timer.join()
        assert out["count"] == 1

    def test_a_run_that_fails_gives_its_files_back(self, pending, tmp_path):
        inbox, look = pending
        drop(inbox, "a.csv")

        def claims():
            assert sources.settle(timeout=20)
            data = json.loads(seen_list(tmp_path).read_text())
            assert data["watches"] == {} or not any(data["watches"].values())
            return data.get("claims", {})
        out, _ctx, confirm = look()
        assert out["count"] == 1 and claims()
        del confirm                                     # it failed below
        assert not claims()

    def test_a_run_that_works_leaves_no_claim(self, pending, tmp_path):
        inbox, look = pending
        drop(inbox, "a.csv")
        _out, _ctx, confirm = look()
        confirm()
        del confirm
        assert sources.settle(timeout=20)
        data = json.loads(seen_list(tmp_path).read_text())
        assert "claims" not in data
        assert len(data["watches"]) == 1

    def test_an_older_flograph_never_takes_a_claim_for_a_seen_file(
            self, pending, tmp_path):
        inbox, look = pending
        drop(inbox, "a.csv")
        look()[2]()
        b = str(drop(inbox, "b.csv"))
        _out, _ctx, confirm = look()
        path = seen_list(tmp_path)
        data = json.loads(path.read_text())
        assert data["version"] == 1 and data["claims"]
        [files] = data["watches"].values()              # all it looks at
        assert b not in files
        # and it writes the list back without what it doesn't know
        path.write_text(json.dumps({"version": 1, "watches": data["watches"]}))
        confirm()
        assert look()[0]["count"] == 0

    def test_two_scheduled_runs_that_overlap(self, flow, registry, tmp_path):
        script = flow.graph.add_node(
            registry.instantiate("flograph.scripting.python_script"))
        flow.graph.set_code(script.id, LOADER.replace(
            'ctx.params["hold"]', repr(str(flow.hold))).replace(
            'ctx.params["broken"]', repr(str(flow.broken))).replace(
            'ctx.params["loaded"]', repr(str(tmp_path / "loaded.txt"))))
        flow.graph.connect(flow.watch.id, "paths", script.id, "paths")
        flow.graph.remove_node(flow.load.id)
        project = tmp_path / "watch.flograph"
        serialization.save(flow.graph, project)
        command = [sys.executable, "-m", "flograph", "run", str(project)]
        drop(flow.inbox, "a.csv")
        flow.hold.write_text("")
        first = subprocess.Popen(command, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        second = None
        try:
            until = time.time() + 40
            folder = tmp_path / "user" / "watch_folder"
            while not any('"claims"' in p.read_text()
                          for p in folder.glob("[!.]*.json")):
                assert time.time() < until and first.poll() is None
                time.sleep(0.05)
            second = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
            while "0 new file(s)" not in (line := second.stdout.readline()):
                assert line, "the second run never got to the folder"
            flow.hold.unlink()
            assert first.wait(40) == 0
            second.communicate(timeout=40)
            assert second.returncode == 0
        finally:
            flow.hold.unlink(missing_ok=True)       # or they wait for ever
            for process in filter(None, (first, second)):
                process.communicate(timeout=40)
        assert flow.loaded() == ["a.csv"]


def test_it_waits_for_what_the_last_run_still_has_to_write_down(watch):
    inbox, go = watch
    drop(inbox, "a.csv")
    written = []

    def slow():
        time.sleep(0.4)
        written.append(1)
    sources.confirm([("w1", slow)], print)
    go()
    assert written


# -- the engine side --------------------------------------------------------

COUNTER = """
NODE = {"label": "Counter", "category": "Test", "always_run": %s,
        "inputs": [], "outputs": [("n", "number")]}
def run(ctx):
    import os
    path = ctx.params["file"]
    n = (int(open(path).read()) if os.path.exists(path) else 0) + 1
    open(path, "w").write(str(n))
    return {"n": n}
"""

READER = """
NODE = {"label": "Read", "category": "Test",
        "inputs": [("n", "number")], "outputs": [("n", "number")]}
def run(ctx, n):
    return {"n": n}
"""


def _add(graph, source, type_id, **params):
    node = NodeInstance.create(parse_spec(source, type_id))
    node.params.update(params)
    graph.add_node(node)
    return node


def _run(qtbot, engine):
    with qtbot.waitSignal(engine.run_finished, timeout=30000) as blocker:
        engine.run_all()
    return blocker.args[0]


class TestAlwaysRun:
    def test_the_flag_must_be_a_bool(self):
        with pytest.raises(NodeScriptError, match="always_run"):
            parse_spec(COUNTER % '"yes"', "test.counter")

    def test_a_clean_always_run_node_runs_again_and_so_does_below(
            self, qtbot, tmp_path):
        graph = Graph()
        watch = _add(graph, COUNTER % "True", "test.watch",
                     file=str(tmp_path / "w"))
        plain = _add(graph, COUNTER % "False", "test.plain",
                     file=str(tmp_path / "p"))
        reader = _add(graph, READER, "test.read")
        graph.connect(watch.id, "n", reader.id, "n")
        engine = ExecutionEngine(graph)
        assert _run(qtbot, engine)
        assert _run(qtbot, engine)
        assert (tmp_path / "w").read_text() == "2"
        assert (tmp_path / "p").read_text() == "1"       # cached as before
        assert engine.cache.get(reader.id).outputs["n"] == 2

    def test_a_frozen_one_stays_pinned(self, qtbot, tmp_path):
        graph = Graph()
        watch = _add(graph, COUNTER % "True", "test.watch",
                     file=str(tmp_path / "w"))
        engine = ExecutionEngine(graph)
        assert _run(qtbot, engine)
        graph.set_frozen(watch.id, True)
        assert touch_always_run(graph, list(graph.nodes), engine.cache,
                                asked=()) == []
        assert not graph.nodes[watch.id].dirty

    def test_only_nodes_the_run_reaches(self, tmp_path):
        graph = Graph()
        watch = _add(graph, COUNTER % "True", "test.watch",
                     file=str(tmp_path / "w"))
        other = _add(graph, READER, "test.read")
        for node in graph.nodes.values():
            node.dirty = False
        assert touch_always_run(graph, [other.id]) == []
        assert touch_always_run(graph, [watch.id]) == [watch.id]


LOADER = """
NODE = {"label": "Load", "category": "Test",
        "inputs": [("paths", "object")], "outputs": [("paths", "object")]}
def run(ctx, paths):
    import os, time
    while os.path.exists(ctx.params["hold"]):
        ctx.check_cancelled()
        time.sleep(0.02)
    if os.path.exists(ctx.params["broken"]):
        raise RuntimeError("the database is away")
    with open(ctx.params["loaded"], "a") as fh:
        fh.write("".join(os.path.basename(p) + "\\n" for p in paths))
    return {"paths": paths}
"""


class Flow:
    """Watch Folder, then a step that loads what it is handed."""

    def __init__(self, registry, tmp_path):
        self.inbox = tmp_path / "inbox"
        self.inbox.mkdir()
        self.broken = tmp_path / "broken"
        self.hold = tmp_path / "hold"
        self.graph = Graph()
        self.watch = self.graph.add_node(registry.instantiate(TYPE))
        self.watch.params.update(folder=str(self.inbox), settle_s=0.0)
        self.folder = tmp_path
        self.load = self.add_loader("loaded.txt")
        self.engine = ExecutionEngine(self.graph)
        self.lines = []
        self.engine.node_log.connect(
            lambda _node, line, _stream: self.lines.append(line))

    def add_loader(self, name):
        node = NodeInstance.create(parse_spec(LOADER, "test.load"))
        node.params.update(broken=str(self.broken), hold=str(self.hold),
                           loaded=str(self.folder / name))
        self.graph.add_node(node)
        self.graph.connect(self.watch.id, "paths", node.id, "paths")
        return node

    def loaded(self, name="loaded.txt"):
        path = self.folder / name
        return path.read_text().split() if path.exists() else []


@pytest.fixture
def flow(registry, tmp_path, monkeypatch):
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    return Flow(registry, tmp_path)


class TestWhenAStepBelowFails:
    def test_the_file_is_loaded_by_the_run_that_works(self, qtbot, flow):
        drop(flow.inbox, "a.csv")
        flow.broken.write_text("")
        assert not _run(qtbot, flow.engine)
        flow.broken.unlink()
        drop(flow.inbox, "b.csv")
        assert _run(qtbot, flow.engine)
        assert sorted(flow.loaded()) == ["a.csv", "b.csv"]
        assert _run(qtbot, flow.engine)                   # and once only
        assert len(flow.loaded()) == 2

    def test_nothing_is_held_back_from_a_scheduled_run_after_that(
            self, qtbot, flow, tmp_path):
        # The window stays open on the failure, perhaps all night.
        drop(flow.inbox, "a.csv")
        flow.broken.write_text("")
        assert not _run(qtbot, flow.engine)
        assert sources.settle(timeout=20)
        data = json.loads(seen_list(tmp_path).read_text())
        assert "claims" not in data
        # and once its last step has run after all, it counts as seen
        flow.broken.unlink()
        with qtbot.waitSignal(flow.engine.run_finished, timeout=30000):
            flow.engine.run_to(flow.load.id)
        assert _run(qtbot, flow.engine)
        assert flow.loaded() == ["a.csv"]

    def test_steps_that_had_finished_are_handed_it_again(self, qtbot, flow):
        # At least once, never "at most": the other branch loads it twice.
        flow.add_loader("other.txt").params["broken"] = "no such file"
        drop(flow.inbox, "a.csv")
        flow.broken.write_text("")
        assert not _run(qtbot, flow.engine)
        flow.broken.unlink()
        assert _run(qtbot, flow.engine)
        assert flow.loaded() == ["a.csv"]
        assert flow.loaded("other.txt") == ["a.csv", "a.csv"]

    def test_stop_half_way_uses_nothing_up(self, qtbot, flow):
        drop(flow.inbox, "a.csv")
        flow.hold.write_text("")
        engine = flow.engine
        with qtbot.waitSignal(engine.run_finished, timeout=30000):
            engine.run_all()
            qtbot.waitUntil(lambda: flow.load.id in engine.running_nodes,
                            timeout=30000)
            engine.cancel()
        qtbot.waitUntil(lambda: not engine.abandoned_nodes, timeout=30000)
        flow.hold.unlink()
        assert flow.loaded() == []
        assert _run(qtbot, engine)
        assert flow.loaded() == ["a.csv"]

    def test_a_step_switched_off_holds_nothing_up(self, qtbot, flow):
        off = flow.add_loader("off.txt")
        flow.graph.set_active(off.id, False)
        drop(flow.inbox, "a.csv")
        assert _run(qtbot, flow.engine)
        assert _run(qtbot, flow.engine)
        assert flow.loaded() == ["a.csv"]
        assert flow.loaded("off.txt") == []

    def test_running_the_watch_alone_uses_nothing_up(self, qtbot, flow):
        drop(flow.inbox, "a.csv")
        with qtbot.waitSignal(flow.engine.run_finished, timeout=30000):
            flow.engine.run_to(flow.watch.id)
        assert flow.engine.cache.get(flow.watch.id).outputs["count"] == 1
        assert _run(qtbot, flow.engine)
        assert flow.loaded() == ["a.csv"]

    def test_a_list_that_goes_away_does_not_fail_the_run(
            self, qtbot, flow, tmp_path):
        seen = tmp_path / "share" / "seen.json"
        flow.watch.params["seen_file"] = str(seen)
        drop(flow.inbox, "a.csv")
        flow.hold.write_text("")
        with qtbot.waitSignal(flow.engine.run_finished,
                              timeout=30000) as blocker:
            flow.engine.run_all()
            qtbot.waitUntil(
                lambda: flow.load.id in flow.engine.running_nodes,
                timeout=30000)
            seen.unlink()
            seen.parent.rmdir()
            seen.parent.write_text("the network folder has gone")
            flow.hold.unlink()
        assert blocker.args[0]
        qtbot.waitUntil(lambda: any("hand these files over again" in line
                                    for line in flow.lines), timeout=20000)
        seen.parent.unlink()
        assert _run(qtbot, flow.engine)
        assert flow.loaded() == ["a.csv", "a.csv"]

    def test_a_scheduled_run_keeps_the_same_promise(
            self, flow, registry, tmp_path):
        # `flograph run` ends with the run, so the list has to be written
        # before the process goes.
        script = flow.graph.add_node(
            registry.instantiate("flograph.scripting.python_script"))
        flow.graph.set_code(script.id, LOADER.replace(
            'ctx.params["hold"]', repr(str(flow.hold))).replace(
            'ctx.params["broken"]', repr(str(flow.broken))).replace(
            'ctx.params["loaded"]', repr(str(tmp_path / "loaded.txt"))))
        flow.graph.connect(flow.watch.id, "paths", script.id, "paths")
        flow.graph.remove_node(flow.load.id)
        project = tmp_path / "watch.flograph"
        serialization.save(flow.graph, project)
        drop(flow.inbox, "a.csv")

        def scheduled():
            return subprocess.run(
                [sys.executable, "-m", "flograph", "run", str(project)],
                capture_output=True, text=True, timeout=60).returncode
        flow.broken.write_text("")
        assert scheduled() == 1
        flow.broken.unlink()
        assert scheduled() == 0
        assert scheduled() == 0
        assert flow.loaded() == ["a.csv"]
