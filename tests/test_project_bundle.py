"""The single-file .flograph bundle: a zip holding project.json plus a
cache/ tree. Covers the sniff, the reader/writer, and the save/open flow
through cache_persistence — carry-over of unloaded blobs, Save As, a save
made during a run, save-without-cache, results a save could not store, what
a reopen could not restore, and folding in a legacy side-car folder.
"""
import json
import os
import threading
import zipfile

import pandas as pd
import pytest

from flograph.core import Graph, NodeRegistry, container, serialization
from flograph.engine import ExecutionEngine
from flograph.engine.cache import OutputCache
from flograph.engine.runstats import RunHistory
from flograph.engine import cache_persistence as cp


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


def _two_node_graph(registry):
    graph = Graph()
    src = registry.instantiate("flograph.util.constant", pos=(0, 0))
    dst = registry.instantiate("flograph.util.constant", pos=(200, 0))
    graph.add_node(src)
    graph.add_node(dst)
    return graph, src, dst


def _plan_and_write(graph, cache, path, *, prev_path=None, history=None):
    plan = cp.plan_project_save(graph, cache, history or RunHistory())
    return cp.write_project(path, plan, prev_path=prev_path)


def _chain(registry, length=3):
    """constant -> reroute -> reroute ..., every link wired `value`."""
    graph = Graph()
    nodes = [graph.add_node(registry.instantiate("flograph.util.constant"))]
    for i in range(1, length):
        node = graph.add_node(registry.instantiate(
            "flograph.util.reroute", pos=(200 * i, 0)))
        graph.connect(nodes[-1].id, "value", node.id, "value")
        nodes.append(node)
    return graph, nodes


def _rewrite_manifest(path, change):
    """Rewrite the test's own bundle with its manifest passed through
    `change` — the one way to fake a file some other flograph wrote."""
    with zipfile.ZipFile(path) as zin:
        members = [(info, zin.read(info.filename)) for info in zin.infolist()]
    with zipfile.ZipFile(path, "w") as zout:
        for info, data in members:
            if info.filename == container.MANIFEST_MEMBER:
                data = json.dumps(change(json.loads(data))).encode()
            zout.writestr(info, data)


class TestSniff:
    def test_bundle_vs_json_vs_missing(self, tmp_path, registry):
        graph, src, _ = _two_node_graph(registry)

        bundle = tmp_path / "b.flograph"
        _plan_and_write(graph, OutputCache(), bundle)
        assert container.is_bundle(bundle)

        plain = tmp_path / "p.flograph"
        serialization.save(graph, plain)
        assert not container.is_bundle(plain)

        assert not container.is_bundle(tmp_path / "nope.flograph")


class TestRoundTrip:
    def test_graph_and_cache_come_back(self, tmp_path, registry):
        graph, src, dst = _two_node_graph(registry)
        cache = OutputCache()
        df = pd.DataFrame({"a": [1, 2, 3]})
        cache.set(src.id, {"value": df}, wall_time=0.02)
        path = tmp_path / "proj.flograph"

        assert _plan_and_write(graph, cache, path) == 1

        reloaded = serialization.load(path, registry)
        assert set(reloaded.nodes) == {src.id, dst.id}

        fresh = OutputCache()
        registered = cp.register_cache(reloaded, fresh, path)
        assert registered == [src.id]
        assert not fresh.is_resident(src.id), "opening loads no blob"
        pd.testing.assert_frame_equal(fresh.outputs_for(src.id)["value"], df)

    def test_run_history_rides_along(self, tmp_path, registry):
        from flograph.engine.runstats import RunRecord
        graph, src, _ = _two_node_graph(registry)
        history = RunHistory()
        history.add(RunRecord(wall_time=1.5))
        path = tmp_path / "proj.flograph"
        _plan_and_write(graph, OutputCache(), path, history=history)

        loaded = cp.load_run_history(path)
        assert [r.wall_time for r in loaded] == [1.5]

    def test_reset_cache_still_writes_an_openable_bundle(self, tmp_path,
                                                        registry):
        graph, src, _ = _two_node_graph(registry)
        path = tmp_path / "proj.flograph"
        _plan_and_write(graph, OutputCache(), path)   # nothing cached
        assert container.is_bundle(path)
        assert serialization.load(path, registry).nodes
        assert cp.register_cache(graph, OutputCache(), path) == []


class TestCarryOver:
    def test_unloaded_blob_survives_a_resave_without_being_read(
            self, tmp_path, registry, monkeypatch):
        graph, src, dst = _two_node_graph(registry)
        cache = OutputCache()
        cache.set(src.id, {"value": "kept"}, wall_time=0.01)
        path = tmp_path / "proj.flograph"
        _plan_and_write(graph, cache, path)

        # reopen lazily: the entry is spilled, not resident
        fresh = OutputCache()
        cp.register_cache(graph, fresh, path)
        assert not fresh.is_resident(src.id)

        def boom(*a, **k):
            raise AssertionError("a carry-over save must not unpickle a blob")

        monkeypatch.setattr(cp, "load_blob", boom)
        _plan_and_write(graph, fresh, path, prev_path=path)

        monkeypatch.undo()
        again = OutputCache()
        cp.register_cache(graph, again, path)
        assert again.outputs_for(src.id) == {"value": "kept"}

    def test_save_as_copies_the_cache_to_the_new_file(self, tmp_path,
                                                      registry):
        graph, src, _ = _two_node_graph(registry)
        cache = OutputCache()
        cache.set(src.id, {"value": "here"}, wall_time=0.01)
        first = tmp_path / "first.flograph"
        _plan_and_write(graph, cache, first)

        fresh = OutputCache()
        cp.register_cache(graph, fresh, first)          # spilled
        second = tmp_path / "second.flograph"
        _plan_and_write(graph, fresh, second, prev_path=first)

        moved = OutputCache()
        assert cp.register_cache(graph, moved, second) == [src.id]
        assert moved.outputs_for(src.id) == {"value": "here"}
        # the original is untouched
        assert cp.register_cache(graph, OutputCache(), first) == [src.id]


def _open(graph, path):
    cache = OutputCache()
    for node_id in cp.register_cache(graph, cache, path):
        if node_id not in cache.behind:
            graph.mark_clean(node_id)
    return cache


class TestPassThroughs:
    """A reroute has no copy of its own in the file, only the name of the
    step it had its value from. It goes on holding that value when the step
    has another one, or none."""

    @pytest.fixture
    def opened(self, tmp_path, registry):
        """constant -> dot -> last, saved and opened with nothing loaded."""
        graph, (const, dot, last) = _chain(registry)
        cache, frame = OutputCache(), pd.DataFrame({"a": [1, 2]})
        cache.set(const.id, {"value": frame}, 0.1)
        cache.set(dot.id, {"value": frame}, 0.0, const.id, "value")
        cache.set(last.id, {"value": frame}, 0.0, dot.id, "value")
        path = tmp_path / "p.flograph"
        _plan_and_write(graph, cache, path)
        return graph, (const, dot, last), _open(graph, path), path

    @pytest.mark.parametrize("save_as", [False, True])
    @pytest.mark.parametrize("above", ["same", "gone", "new"])
    def test_a_pinned_one_is_saved_with_the_value_it_has(
            self, opened, tmp_path, above, save_as):
        graph, (const, dot, last), cache, path = opened
        graph.set_frozen(last.id, True)
        if above != "same":
            graph.set_param(const.id, "value", "2")
            cache.evict(const.id)
            cache.evict(dot.id)
        if above == "new":
            cache.set(const.id, {"value": "new"}, 0.1)
            cache.set(dot.id, {"value": "new"}, 0.0, const.id, "value")
        target = tmp_path / "copy.flograph" if save_as else path
        skipped = []
        cp.write_project(target, cp.plan_project_save(graph, cache),
                         prev_path=path, skipped=skipped)
        assert skipped == []
        if save_as:
            path.unlink()
        for held in (cache, _open(graph, target)):
            assert list(held.outputs_for(last.id)["value"]["a"]) == [1, 2]
            if above == "new":
                assert held.outputs_for(dot.id) == {"value": "new"}

    @pytest.mark.parametrize("asked", ["pin", "pin's card", "step above"])
    def test_a_pinned_one_does_not_go_with_the_step_above(
            self, qtbot, opened, asked):
        """It has had a copy of its own in the file since it was saved. Then
        another window asked the step above again."""
        graph, (const, dot, last), _cache, path = opened
        engine = ExecutionEngine(graph)
        cache = engine.cache
        cp.register_cache(graph, cache, path)
        graph.set_frozen(last.id, True)
        _plan_and_write(graph, cache, path)
        other = _open(graph, path)
        other.set(const.id, {"value": "theirs"}, 0.1)
        _plan_and_write(graph, other, path)

        if asked == "pin's card":
            engine.warm_entries([last.id])
            qtbot.waitUntil(lambda: cache.is_resident(last.id), timeout=10000)
        else:
            cache.outputs_for((last if asked == "pin" else const).id)
        assert list(cache.outputs_for(last.id)["value"]["a"]) == [1, 2]
        assert not cache.has(const.id) and not cache.has(dot.id)
        _plan_and_write(graph, cache, path)
        held = _open(graph, path).outputs_for(last.id)
        assert list(held["value"]["a"]) == [1, 2]

    def test_two_that_shared_it_are_saved_apart(self, tmp_path, registry):
        """The step above dropped its result, so one of the two has it from
        the other. That is no wire: a change to the one must not reach the
        other by way of the file."""
        graph, (const, one) = _chain(registry, 2)
        two = graph.add_node(registry.instantiate("flograph.util.reroute"))
        graph.connect(const.id, "value", two.id, "value")
        cache = OutputCache()
        cache.set(const.id, {"value": "x"}, 0.1)
        for node in (two, one):
            cache.set(node.id, {"value": "x"}, 0.0, const.id, "value")
        cache.evict(const.id)
        assert cache.get(two.id).alias_of == one.id
        path = tmp_path / "p.flograph"
        _plan_and_write(graph, cache, path)
        assert all("alias" not in meta for _, meta
                   in cp.resolve_entries(graph, path))
        assert _open(graph, path).outputs_for(two.id) == {"value": "x"}

    def test_a_save_while_it_is_being_read(self, opened, monkeypatch):
        """The save gives it a copy of its own, and where it was reading
        from there is the new value now."""
        graph, (const, dot, last), cache, path = opened
        graph.set_manual(dot.id, True)
        cache.set(const.id, {"value": "new"}, 0.1)
        real, saved = cp.load_blob, []

        def load(project, node_id):
            if not saved:
                saved.append(_plan_and_write(graph, cache, path))
            return real(project, node_id)
        monkeypatch.setattr(cp, "load_blob", load)
        cache.could_not_load.connect(cache.lose)
        assert list(cache.outputs_for(dot.id)["value"]["a"]) == [1, 2]
        assert saved == [3]

    def test_a_read_just_as_the_file_is_in_place(self, opened, monkeypatch):
        """The save has not come round to saying where it put it."""
        graph, (const, dot, last), cache, path = opened
        graph.set_manual(dot.id, True)
        cache.set(const.id, {"value": "new"}, 0.1)
        cache.could_not_load.connect(cache.lose)
        read = []
        monkeypatch.setattr(container, "_flush_folder", lambda _folder:
                            read.append(cache.outputs_for(dot.id)))
        _plan_and_write(graph, cache, path)
        assert [list(out["value"]["a"]) for out in read] == [[1, 2]]


class TestTheHelperFile:
    DAY = container.LEFTOVER_AGE_S

    def test_two_saves_at_the_same_moment(self, tmp_path, registry):
        """Two windows, or two PCs on a shared folder. They wrote into one
        file, and the project would not open any more."""
        path = tmp_path / "p.flograph"

        def work_of(who):
            graph, *nodes = _two_node_graph(registry)
            cache = OutputCache()
            for node in nodes:
                graph.set_param(node.id, "value", who)
                cache.set(node.id, {"value": who * 5000}, 0.1)
            return graph, cp.plan_project_save(graph, cache)
        graph, mine = work_of("mine")
        _, theirs = work_of("theirs")

        def meanwhile(done, total):
            if done == 1:
                cp.write_project(path, theirs, patience=0.1)
                assert _said(path, registry) == {"theirs"}
        cp.write_project(path, mine, patience=0.1, progress=meanwhile)
        assert _said(path, registry) == {"mine"}
        back = _open(graph, path)
        assert [back.outputs_for(n) for n in graph.nodes] == [
            {"value": "mine" * 5000}] * 2
        assert os.listdir(tmp_path) == ["p.flograph"]

    def test_a_helper_that_is_there_already_is_somebody_elses(
            self, tmp_path, registry, monkeypatch):
        path, theirs = tmp_path / "p.flograph", tmp_path / "theirs"
        theirs.write_text("half of a save")
        monkeypatch.setattr(container, "_helper_file", lambda _path: theirs)
        with pytest.raises(FileExistsError):
            _plan_and_write(Graph(), OutputCache(), path)
        assert theirs.read_text() == "half of a save"

    def _leave(self, folder, name, age):
        path = folder / name
        path.write_text("x")
        now = path.stat().st_mtime
        os.utime(path, (now - age, now - age))
        return path

    def test_what_a_crash_left_is_cleared_and_nothing_else(self, tmp_path):
        path = tmp_path / "p.flograph"
        (tmp_path / "p.flograph.~00000000aa.tmp").mkdir()
        for name in ("p.flograph.~0123456789.tmp", "p.flograph.tmp"):
            self._leave(tmp_path, name, self.DAY + 60)
        self._leave(tmp_path, "p.flograph.~9876543210.tmp", self.DAY - 600)
        for name in ("p.flograph.20251225.tmp", "p.flograph.~0123456789",
                     "p.flograph.~0123456789.tmp.bak", "q.flograph.tmp",
                     "p.flograph.~012345678.tmp", "p.flograph.~012345678x.tmp",
                     "p-flograph.~0123456789.tmp", "p.flograph.bak",
                     "my p.flograph.~0123456789.tmp", "tmp",
                     "q.flograph.~0123456789.tmp"):
            self._leave(tmp_path, name, 9 * self.DAY)
        before = set(os.listdir(tmp_path))

        plan = cp.plan_project_save(Graph(), OutputCache())
        cp.write_project(path, plan, patience=0)    # the window is waiting
        assert set(os.listdir(tmp_path)) == before | {"p.flograph"}
        cp.write_project(path, plan)
        assert before - set(os.listdir(tmp_path)) == {
            "p.flograph.~0123456789.tmp", "p.flograph.tmp"}

    def test_a_wrong_clock_does_not_make_one_old(self, tmp_path):
        """The folder's own PC dates both files."""
        path = self._leave(tmp_path, "p.flograph", 900 * self.DAY)
        helper = self._leave(tmp_path, "p.flograph.~0123456789.tmp",
                             900 * self.DAY + 60)
        container._clear_leftovers(path)
        assert helper.exists()


def _said(path, registry):
    return {node.params["value"]
            for node in serialization.load(path, registry).nodes.values()}


class TestTheRightFile:
    def test_a_save_after_a_save_as_that_failed(self, tmp_path, registry,
                                                monkeypatch):
        """The window is on the new name already, and what it has not read
        yet is in the old file."""
        graph, src, dst = _two_node_graph(registry)
        cache = OutputCache()
        cache.set(src.id, {"value": "kept"}, 0.1)
        old, new = tmp_path / "old.flograph", tmp_path / "new.flograph"
        _plan_and_write(graph, cache, old)
        cache = _open(graph, old)
        with monkeypatch.context() as patch:
            patch.setattr(container.BundleWriter, "commit", _in_use)
            with pytest.raises(container.FileInUse):
                _plan_and_write(graph, cache, new, prev_path=old)
        assert _plan_and_write(graph, cache, new, prev_path=new) == 1
        old.unlink()
        assert _open(graph, new).outputs_for(src.id) == {"value": "kept"}

    @pytest.fixture
    def two_windows(self, tmp_path, registry):
        """src and dst, open in two windows with the same settings in both.
        `ask_again` has the other window ask for src, be given another answer
        and save."""
        graph, src, dst = _two_node_graph(registry)
        path = tmp_path / "p.flograph"
        cache = OutputCache()
        cache.set(src.id, {"value": "mine"}, 0.1)
        cache.set(dst.id, {"value": "made from mine"}, 0.1)
        _plan_and_write(graph, cache, path)

        def ask_again(*nodes):
            for node in nodes:
                other.set(node.id, {"value": "theirs"}, 0.1)
            _plan_and_write(graph, other, path)

        def open_both():
            nonlocal other
            other = _open(graph, path)
            return _open(graph, path)
        other = None
        return graph, (src, dst), path, open_both, ask_again

    @pytest.mark.parametrize("stamped", [True, False])
    def test_another_answer_to_the_same_question_is_not_ours(
            self, two_windows, stamped):
        """Nor in a project last saved by a flograph from before stamps."""
        graph, (src, dst), path, open_both, ask_again = two_windows
        if not stamped:
            _rewrite_manifest(path, _strip_stamps)
        cache = open_both()
        ask_again(src)
        assert cache.outputs_for(src.id) == {}
        assert cache.outputs_for(dst.id) == {"value": "made from mine"}, \
            "that one the other window only copied"

        skipped = []
        cp.write_project(path, cp.plan_project_save(graph, cache),
                         prev_path=path, skipped=skipped)
        assert skipped == [src.id]
        back = _open(graph, path)
        assert not back.has(src.id)
        assert back.outputs_for(dst.id) == {"value": "made from mine"}

    def test_a_file_that_would_not_open_is_not_one_from_before_stamps(
            self, two_windows, monkeypatch):
        """Asked for just as the other window puts its file in place."""
        _graph, (src, dst), path, open_both, ask_again = two_windows
        cache = open_both()
        ask_again(src, dst)
        with monkeypatch.context() as patch:
            _refuse(patch, path)
            assert cache.outputs_for(src.id) == {}
        assert cache.outputs_for(dst.id) == {}

    def test_a_file_that_opens_in_a_moment_is_waited_for(
            self, two_windows, monkeypatch):
        """As when a save is putting its file in place: Windows refuses for a
        few milliseconds, and the results are as good as ever."""
        _graph, (src, dst), path, open_both, _ask_again = two_windows
        cache = open_both()
        cache.could_not_load.connect(cache.lose)
        _refuse(monkeypatch, path, times=1)
        assert cache.outputs_for(src.id) == {"value": "mine"}
        _refuse(monkeypatch, path, times=1)
        assert open_both().has(dst.id)

    def test_a_save_does_not_go_on_without_the_results_it_cannot_read(
            self, two_windows, monkeypatch):
        """Another program has the file to itself. A save that went on would
        put one in its place without them."""
        graph, (src, dst), path, open_both, _ask_again = two_windows
        cache = open_both()
        plan = cp.plan_project_save(graph, cache)
        with monkeypatch.context() as patch:
            _refuse(patch, path)
            with pytest.raises(container.FileInUse):
                cp.write_project(path, plan, patience=0)
        for held in (cache, _open(graph, path)):
            assert held.outputs_for(src.id) == {"value": "mine"}
        with monkeypatch.context() as patch:
            _refuse(patch, path, times=9)       # longer than a read waits
            assert cp.write_project(path, plan) == 2


def _strip_stamps(manifest):
    for meta in manifest["nodes"].values():
        del meta["blob_id"]
    return manifest


def _refuse(monkeypatch, path, times=None):
    """Windows' answer to whoever opens `path`, for good or that often."""
    def refusing(name, *args):
        nonlocal times
        if str(name) == str(path) and times != 0:
            times = times and times - 1
            raise PermissionError(13, "Permission denied")
        return open(name, *args)
    monkeypatch.setattr(container, "open", refusing, raising=False)
    monkeypatch.setattr(container, "_READERS_BLOCK_SWAP", True)


def _in_use(self):
    raise container.FileInUse("somebody has it open")


class TestMadeFromAnOutOfDateResult:
    def test_an_older_flograph_does_not_take_it_for_up_to_date(
            self, tmp_path, registry):
        """paid (out of date, waiting to be asked) -> total -> report. Here
        the last two are as good as the result they were made from, and that
        one is shown as out of date. An older version leaves it out, and has
        to be told not to show the others on their own."""
        graph, (paid, total, report) = _chain(registry)
        alone = graph.add_node(registry.instantiate("flograph.util.constant"))
        graph.set_manual(paid.id, True)
        cache = OutputCache()
        for node in (paid, total, report, alone):
            cache.set(node.id, {"value": node.id}, 0.1)
            graph.mark_clean(node.id)
        path = tmp_path / "p.flograph"
        for _save in range(2):          # the second copies what it has
            graph.mark_dirty(paid.id)
            for node in (total, report):
                graph.mark_clean(node.id)
            _plan_and_write(graph, cache, path, prev_path=path)

            plain = {n: cp.node_fingerprint(graph, n, {}) for n in graph.nodes}
            with zipfile.ZipFile(path) as archive:
                nodes = json.loads(
                    archive.read(container.MANIFEST_MEMBER))["nodes"]
            # all that an older one goes by
            assert [n for n, meta in nodes.items()
                    if meta["fingerprint"] == plain[n]] == [alone.id]
            cache = _open(graph, path)
            assert cache.behind == {paid.id}
            assert all(cache.has(n) for n in graph.nodes)


class TestSaveDuringARun:
    """Issue 8: a save made mid-run copied the previous file's blobs *and*
    manifest, so a node re-run since came back with its old value under a
    fingerprint that still matched."""

    def test_the_value_reopened_is_the_one_the_run_made(self, tmp_path,
                                                        registry):
        graph, src, dst = _two_node_graph(registry)
        cache = OutputCache()
        cache.set(src.id, {"value": "before the run"}, wall_time=0.01)
        path = tmp_path / "proj.flograph"
        _plan_and_write(graph, cache, path)

        # re-run with the same params — Reset Caches, or a source that
        # changed: same fingerprint, new value — and saved before it ends
        cache.evict(src.id)
        cache.set(src.id, {"value": "after the run"}, wall_time=0.01)
        graph.set_param(dst.id, "value", "edited during run")
        _plan_and_write(graph, cache, path, prev_path=path)

        reloaded = serialization.load(path, registry)
        assert reloaded.nodes[dst.id].params["value"] == "edited during run"
        fresh = OutputCache()
        assert cp.register_cache(reloaded, fresh, path) == [src.id]
        assert fresh.outputs_for(src.id) == {"value": "after the run"}

    def test_a_node_still_being_worked_out_re_runs_rather_than_goes_stale(
            self, tmp_path, registry):
        graph, src, _ = _two_node_graph(registry)
        cache = OutputCache()
        cache.set(src.id, {"value": "old"}, wall_time=0.01)
        path = tmp_path / "proj.flograph"
        _plan_and_write(graph, cache, path)

        cache.evict(src.id)          # dirtied for its re-run, not back yet
        _plan_and_write(graph, cache, path, prev_path=path)

        assert cp.register_cache(graph, OutputCache(), path) == []


class TestSkippedResults:
    def test_a_result_that_cannot_be_stored_is_named(self, tmp_path,
                                                     registry):
        graph, src, dst = _two_node_graph(registry)
        cache = OutputCache()
        cache.set(src.id, {"value": threading.Lock()}, wall_time=0.01)
        cache.set(dst.id, {"value": "fine"}, wall_time=0.01)
        skipped = []
        plan = cp.plan_project_save(graph, cache, RunHistory())

        recorded = cp.write_project(tmp_path / "p.flograph", plan,
                                    skipped=skipped)

        assert recorded == 1
        assert skipped == [src.id]


class TestRestoreReport:
    """Issue 8: what a reopen could not restore, and where it starts."""

    def test_nothing_to_say_when_everything_came_back(self, tmp_path,
                                                      registry):
        graph, nodes = _chain(registry)
        cache = OutputCache()
        for node in nodes:
            cache.set(node.id, {"value": 1}, wall_time=0.01)
        path = tmp_path / "chain.flograph"
        _plan_and_write(graph, cache, path)

        restored = cp.register_cache(graph, OutputCache(), path)
        report = cp.restore_report(graph, path, restored)

        assert len(restored) == 3
        assert (report.cached, report.stale, report.starts) == (3, [], [])
        assert not report.unreadable

    def test_an_edit_upstream_is_named_where_it_starts(self, tmp_path,
                                                       registry):
        graph, (const, middle, last) = _chain(registry)
        cache = OutputCache()
        for node in (const, middle, last):
            cache.set(node.id, {"value": 1}, wall_time=0.01)
        path = tmp_path / "chain.flograph"
        _plan_and_write(graph, cache, path)

        graph.set_param(const.id, "value", "changed since the save")
        restored = cp.register_cache(graph, OutputCache(), path)
        report = cp.restore_report(graph, path, restored)

        assert restored == []
        assert report.cached == 3
        assert set(report.stale) == {const.id, middle.id, last.id}
        assert report.starts == [const.id]

    def test_the_start_is_found_through_a_node_that_was_never_cached(
            self, tmp_path, registry):
        graph, (const, middle, last) = _chain(registry)
        cache = OutputCache()
        cache.set(const.id, {"value": 1}, wall_time=0.01)
        cache.set(last.id, {"value": 1}, wall_time=0.01)   # middle: never
        path = tmp_path / "chain.flograph"
        _plan_and_write(graph, cache, path)

        graph.set_param(const.id, "value", "changed since the save")
        report = cp.restore_report(
            graph, path, cp.register_cache(graph, OutputCache(), path))

        assert set(report.stale) == {const.id, last.id}
        assert report.starts == [const.id]

    @pytest.mark.parametrize("spoil", ["bytes", "text", "shape", "nodes"])
    def test_a_damaged_manifest_costs_the_results_and_not_the_flow(
            self, registry, tmp_path, spoil):
        """A copy that went wrong. Opening it used to stop with an error,
        although the flow in it was whole."""
        graph, src, _dst = _two_node_graph(registry)
        cache = OutputCache()
        cache.set(src.id, {"value": 1}, wall_time=0.01)
        graph.mark_clean(src.id)
        path = tmp_path / "p.flograph"
        _plan_and_write(graph, cache, path)
        if spoil == "shape":
            _rewrite_manifest(path, lambda m: [1, 2])
        elif spoil == "nodes":
            _rewrite_manifest(path, lambda m: {**m, "nodes": ["x"]})
        else:
            with zipfile.ZipFile(path) as zin:
                info = zin.getinfo(container.MANIFEST_MEMBER)
                packed = info.header_offset + 30 + len(info.filename)
            raw = bytearray(path.read_bytes())
            if spoil == "bytes":
                raw[packed + 4:packed + 14] = b"\xff" * 10
            else:       # intact as far as the zip can tell, and not text
                raw = bytearray(path.read_bytes().replace(
                    b"cache/manifest.json", b"cache/manifest.jsoX"))
                path.write_bytes(raw)
                with zipfile.ZipFile(path, "a") as zout:
                    zout.writestr(container.MANIFEST_MEMBER, b"\xff\xfe\x00")
                raw = bytearray(path.read_bytes())
            path.write_bytes(raw)
        assert serialization.load(path, registry).nodes.keys() == (
            graph.nodes.keys())
        fresh = OutputCache()
        assert cp.register_cache(graph, fresh, path) == []
        assert cp.restore_report(graph, path, []).unreadable
        assert cp.saved_reads(path) == {}
        assert cp.sidecar_stats(path)[1] == 0

    def test_a_manifest_from_a_newer_flograph_is_unreadable_not_stale(
            self, tmp_path, registry):
        graph, nodes = _chain(registry, length=2)
        cache = OutputCache()
        for node in nodes:
            cache.set(node.id, {"value": 1}, wall_time=0.01)
        path = tmp_path / "chain.flograph"
        _plan_and_write(graph, cache, path)
        _rewrite_manifest(path, lambda m: {**m, "cache_schema": 999})

        restored = cp.register_cache(graph, OutputCache(), path)
        report = cp.restore_report(graph, path, restored)

        assert restored == []
        assert report.unreadable
        assert report.cached == 2 and report.stale == []

    def test_no_cache_in_the_file_is_nothing_to_report(self, tmp_path,
                                                       registry):
        graph, _ = _chain(registry, length=2)
        path = tmp_path / "bare.flograph"
        _plan_and_write(graph, OutputCache(), path)

        report = cp.restore_report(graph, path, [])

        assert report == cp.RestoreReport()


class TestWorkflowExport:
    def test_flowf_is_plain_json_the_graph_loads_from(self, tmp_path,
                                                      registry):
        # Export is a plain serialization.save; a .flowf round-trips the
        # graph and carries no cache.
        graph, src, dst = _two_node_graph(registry)
        p = tmp_path / "wf.flowf"
        serialization.save(graph, p)
        assert not container.is_bundle(p)
        json.loads(p.read_text())
        reloaded = serialization.load(p, registry)
        assert set(reloaded.nodes) == {src.id, dst.id}
        assert cp.register_cache(reloaded, OutputCache(), p) == []


class TestUserNodeCache:
    """A project that carries a custom node's script inside it (see
    `serialization._portable_code`) still restores that node's cached
    output — the cache fingerprint is over the node's source, and the
    embedded copy is byte-identical to the library it came from."""

    SAMPLE = (
        'NODE = {"label": "Read CSV", "category": "IO", "inputs": [],\n'
        '        "outputs": [("value", "string")]}\n'
        'PARAMS = [{"name": "value", "type": "string", "default": "x"}]\n'
        'def run(ctx):\n    return ctx.params["value"]\n'
    )

    def _graph_with_cached_user_node(self, reg, type_id):
        graph = Graph()
        node = reg.instantiate(type_id)
        graph.add_node(node)
        cache = OutputCache()
        cache.set(node.id, {"value": "computed once"}, wall_time=0.03)
        return graph, node, cache

    def test_cache_survives_on_a_machine_that_has_the_user_node(
            self, tmp_path, registry):
        from flograph.core import user_nodes
        nodes_dir = tmp_path / "nodes"
        nodes_dir.mkdir()
        type_id = user_nodes.write_user_node(
            nodes_dir, "grp", "My Node", self.SAMPLE)
        reg = NodeRegistry()
        reg.load_builtins()
        reg.load_user_nodes(nodes_dir)

        graph, node, cache = self._graph_with_cached_user_node(reg, type_id)
        path = tmp_path / "proj.flograph"
        assert _plan_and_write(graph, cache, path) == 1

        reloaded = serialization.load(path, reg)
        assert not reloaded.node(node.id).forked  # relinked to the library
        fresh = OutputCache()
        assert cp.register_cache(reloaded, fresh, path) == [node.id]
        assert fresh.outputs_for(node.id) == {"value": "computed once"}

    def test_cache_survives_to_a_machine_without_the_user_node(
            self, tmp_path, registry):
        from flograph.core import user_nodes
        nodes_dir = tmp_path / "nodes"
        nodes_dir.mkdir()
        type_id = user_nodes.write_user_node(
            nodes_dir, "grp", "My Node", self.SAMPLE)
        author = NodeRegistry()
        author.load_builtins()
        author.load_user_nodes(nodes_dir)

        graph, node, cache = self._graph_with_cached_user_node(author, type_id)
        path = tmp_path / "proj.flograph"
        _plan_and_write(graph, cache, path)

        recipient = NodeRegistry()
        recipient.load_builtins()  # no load_user_nodes
        reloaded = serialization.load(path, recipient)
        fresh = OutputCache()
        assert cp.register_cache(reloaded, fresh, path) == [node.id]
        assert fresh.outputs_for(node.id) == {"value": "computed once"}


class TestFoldsInLegacySidecar:
    def test_first_bundled_save_absorbs_and_removes_the_folder(self, tmp_path,
                                                              registry):
        graph, src, _ = _two_node_graph(registry)
        cache = OutputCache()
        cache.set(src.id, {"value": "legacy"}, wall_time=0.01)
        path = tmp_path / "proj.flograph"
        serialization.save(graph, path)
        cp.save_cache(graph, cache, path)               # old folder layout
        folder = tmp_path / "proj.flograph.cache"
        assert folder.is_dir()
        assert cp.has_sidecar(path)

        # a lazy reopen registers the folder's entry as spilled, then a
        # bundled save folds it in
        fresh = OutputCache()
        cp.register_cache(graph, fresh, path)
        _plan_and_write(graph, fresh, path, prev_path=path)

        assert container.is_bundle(path)
        assert not folder.exists()
        restored = OutputCache()
        assert cp.register_cache(graph, restored, path) == [src.id]
        assert restored.outputs_for(src.id) == {"value": "legacy"}


class TestDegrades:
    def test_a_truncated_bundle_opens_to_an_empty_cache(self, tmp_path,
                                                        registry):
        graph, src, _ = _two_node_graph(registry)
        cache = OutputCache()
        cache.set(src.id, {"value": "x"}, wall_time=0.01)
        path = tmp_path / "proj.flograph"
        _plan_and_write(graph, cache, path)

        raw = bytearray(path.read_bytes())
        path.write_bytes(raw[:len(raw) // 2])          # chop it in half

        # not fatal: no entries restored, no exception
        assert cp.resolve_entries(graph, path) == []
        assert cp.sidecar_stats(path) == (0, 0)


class TestContainerPrimitives:
    def test_writer_discards_tmp_when_not_committed(self, tmp_path):
        path = tmp_path / "x.flograph"
        try:
            with container.BundleWriter(path) as w:
                w.write_project({"schema": 1})
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        assert os.listdir(tmp_path) == []

    def test_blobs_are_stored_not_deflated(self, tmp_path, registry):
        graph, src, _ = _two_node_graph(registry)
        cache = OutputCache()
        cache.set(src.id, {"value": "x" * 5000}, wall_time=0.01)
        path = tmp_path / "proj.flograph"
        _plan_and_write(graph, cache, path)
        with zipfile.ZipFile(path) as zf:
            blob = zf.getinfo(container.blob_member(src.id))
            assert blob.compress_type == zipfile.ZIP_STORED
            project = zf.getinfo(container.PROJECT_MEMBER)
            assert project.compress_type == zipfile.ZIP_DEFLATED
