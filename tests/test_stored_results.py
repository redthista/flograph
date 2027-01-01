"""What a save does with results the file already holds, and with a file that
is busy or damaged (stage 1 of notes/ideas/save-and-cache-formats.md):
unchanged results are copied rather than pickled again, a changed one never
is, a reader does not cost a save, one bad result does not cost the rest, and
a bundle that lost its end still gives its graph back."""
import errno
import json
import threading
import time
import zipfile

import numpy as np
import pandas as pd
import pytest

from flograph.core import Graph, NodeRegistry, container, serialization
from flograph.core.managed_folder import FILES_PARAM, ManagedFolder
from flograph.engine import blobs
from flograph.engine import cache_persistence as cp
from flograph.engine.cache import OutputCache
from flograph.engine.runstats import RunHistory


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def pickled(monkeypatch):
    """How many results get pickled, as a list that grows by one each."""
    seen = []
    real = cp._store
    monkeypatch.setattr(cp, "_store",
                        lambda *args: (seen.append(1), real(*args))[1])
    return seen


def _flow(registry, count=3):
    graph, cache = Graph(), OutputCache()
    ids = []
    for i in range(count):
        node = graph.add_node(registry.instantiate("flograph.util.constant"))
        graph.set_param(node.id, "value", str(i))
        cache.set(node.id, {"value": pd.DataFrame({"a": range(i, i + 50)})}, 0.1)
        ids.append(node.id)
    return graph, cache, ids


def _save(graph, cache, path, prev=None, **options):
    return cp.write_project(path, cp.plan_project_save(graph, cache, RunHistory()),
                            prev_path=prev, **options)


def _open(path, registry):
    graph, cache = serialization.load(path, registry), OutputCache()
    return graph, cache, cp.register_cache(graph, cache, path)


def _values(path, registry):
    _, cache, ids = _open(path, registry)
    return {i: list(cache.outputs_for(i)["value"]["a"]) for i in ids}


def _spoil(path, node_id):
    """Damage one stored result, leaving the zip around it sound."""
    with zipfile.ZipFile(path) as archive:
        info = archive.getinfo(container.blob_member(node_id))
    data = bytearray(path.read_bytes())
    data[info.header_offset + 30 + len(info.filename) + 20 + 10] ^= 0xFF
    path.write_bytes(data)


class TestUnchangedResults:
    def test_second_save_pickles_nothing(self, tmp_path, registry, pickled):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        before = _values(path, registry)
        assert len(pickled) == 3
        pickled.clear()

        assert _save(graph, cache, path, path) == 3
        assert pickled == []
        assert _values(path, registry) == before

    def test_only_the_result_that_changed_is_pickled(self, tmp_path, registry,
                                                     pickled):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        pickled.clear()
        # the same node, params and fingerprint, a different value: a re-run
        # over a source that moved on. Copying here was issue 8.
        cache.set(ids[1], {"value": pd.DataFrame({"a": [99]})}, 0.1)

        _save(graph, cache, path, path)
        assert len(pickled) == 1
        assert _values(path, registry)[ids[1]] == [99]

    def test_a_result_loaded_after_opening_is_copied(self, tmp_path, registry,
                                                     pickled):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        graph, cache, _ = _open(path, registry)
        for node_id in ids:
            assert cache.materialize(node_id)
        pickled.clear()

        _save(graph, cache, path, path)
        assert pickled == []

    def test_save_as_copies_from_the_old_file(self, tmp_path, registry, pickled):
        graph, cache, ids = _flow(registry)
        old, new = tmp_path / "old.flograph", tmp_path / "new.flograph"
        _save(graph, cache, old)
        pickled.clear()

        _save(graph, cache, new, old)
        assert pickled == []
        assert _values(new, registry) == _values(old, registry)

    def test_switching_compression_reaches_unchanged_results(
            self, tmp_path, registry, pickled):
        graph, cache, _ = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path, compress=True)
        pickled.clear()

        _save(graph, cache, path, path, compress=False)
        assert len(pickled) == 3
        pickled.clear()
        _save(graph, cache, path, path, compress=False)
        assert pickled == []

    def test_a_file_from_before_stamps(self, tmp_path, registry, pickled):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        _strip_stamps(path)
        graph, cache, _ = _open(path, registry)
        pickled.clear()

        _save(graph, cache, path, path)         # nothing loaded: copied
        assert pickled == []
        for node_id in ids:                     # and stamped on the way past
            cache.materialize(node_id)
        _save(graph, cache, path, path)
        assert pickled == []
        assert len(_values(path, registry)) == 3

    @pytest.mark.parametrize("before_stamps", [False, True])
    def test_another_windows_result_is_not_passed_off_as_ours(
            self, tmp_path, registry, before_stamps):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        if before_stamps:
            _strip_stamps(path)
        mine, my_cache, _ = _open(path, registry)       # nothing loaded
        graph.set_param(ids[0], "value", "other settings")
        cache.set(ids[0], {"value": pd.DataFrame({"a": [-1]})}, 0.1)
        _save(graph, cache, path, path)                 # the other window

        skipped = []
        _save(mine, my_cache, path, path, skipped=skipped)
        assert skipped == [ids[0]]
        assert ids[0] not in _values(path, registry)


def _strip_stamps(path):
    with zipfile.ZipFile(path) as zin:
        members = [(info, zin.read(info.filename)) for info in zin.infolist()]
    with zipfile.ZipFile(path, "w") as zout:
        for info, data in members:
            if info.filename == container.MANIFEST_MEMBER:
                manifest = json.loads(data)
                for meta in manifest["nodes"].values():
                    del meta["blob_id"]
                data = json.dumps(manifest).encode()
            zout.writestr(info, data)


class TestDamagedResult:
    def test_in_memory_it_is_written_afresh(self, tmp_path, registry):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        good = _values(path, registry)
        _spoil(path, ids[1])

        skipped = []
        assert _save(graph, cache, path, path, skipped=skipped) == 3
        assert skipped == []
        assert _values(path, registry) == good
        with zipfile.ZipFile(path) as archive:
            assert archive.testzip() is None
            assert len(archive.namelist()) == len(set(archive.namelist()))

    def test_on_disk_only_it_is_left_out_and_the_save_succeeds(
            self, tmp_path, registry):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        graph, cache, _ = _open(path, registry)
        _spoil(path, ids[1])

        skipped = []
        assert _save(graph, cache, path, path, skipped=skipped) == 2
        assert skipped == [ids[1]]
        assert set(_values(path, registry)) == {ids[0], ids[2]}

    def test_so_does_one_damaged_where_it_begins(self, tmp_path, registry):
        """A bad sector read as zeros. It stopped every save, Save As too."""
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        data = bytearray(path.read_bytes())
        with zipfile.ZipFile(path) as archive:
            at = archive.getinfo(container.blob_member(ids[1])).header_offset
        data[at:at + 60] = bytes(60)
        path.write_bytes(data)
        graph, cache, _ = _open(path, registry)

        for place in (tmp_path / "elsewhere.flograph", path):
            skipped = []
            plan = cp.plan_project_save(graph, cache)
            assert cp.write_project(place, plan, skipped=skipped) == 2
            assert skipped == [ids[1]]
            assert set(_values(place, registry)) == {ids[0], ids[2]}

    def test_one_that_can_still_be_read_is_kept(self, tmp_path, registry):
        """A letter of its name is wrong in front of it, and Python's zip
        reader will not have it. The window shows it, so a save keeps it."""
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        before = _values(path, registry)
        data = bytearray(path.read_bytes())
        data[data.index(container.blob_member(ids[1]).encode()) + 3] ^= 1
        path.write_bytes(data)
        assert _values(path, registry) == before
        graph, cache, _ = _open(path, registry)

        skipped = []
        assert _save(graph, cache, path, skipped=skipped) == 3
        assert skipped == []
        assert _values(path, registry) == before
        with zipfile.ZipFile(path) as archive:
            assert archive.testzip() is None

    def test_reading_it_back_raises_rather_than_returning_rubbish(
            self, tmp_path, registry):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path, compress=False)
        _spoil(path, ids[1])
        with pytest.raises(container.DamagedBlob):
            cp.load_blob(path, ids[1])
        assert cp.load_blob(path, ids[0])


def _large(first=0):
    rows = 60_000
    return pd.DataFrame({
        "a": range(first, first + rows), "b": np.random.default_rng(0).random(rows),
        "t": pd.Series([f"Row {i}" for i in range(rows)], dtype="str")})


def _put(path, node_id, bytes_there):
    """Other bytes for one stored result, in a zip with nothing wrong with it."""
    with zipfile.ZipFile(path) as zin:
        members = [(info, zin.read(info.filename)) for info in zin.infolist()]
    with zipfile.ZipFile(path, "w") as zout:
        for info, data in members:
            if info.filename == container.blob_member(node_id):
                data = bytes_there(data)
            zout.writestr(info, data)


def _bytes_of(path, node_id):
    return container.read_blob(path, node_id)


class TestLargeResults:
    """Packed in pieces (engine.blobs), and in every other way like the rest."""

    @pytest.fixture
    def flow(self, registry, tmp_path):
        graph, cache, ids = _flow(registry)
        cache.set(ids[1], {"value": _large()}, 0.1)
        for node_id in ids:
            graph.mark_clean(node_id)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        return graph, cache, ids, path

    def test_only_a_large_one_is_packed_in_pieces(self, flow, registry):
        graph, cache, ids, path = flow
        assert [_bytes_of(path, i).startswith(blobs.MAGIC) for i in ids] == [
            False, True, False]
        pd.testing.assert_frame_equal(
            cp.load_blob(path, ids[1])["value"], _large())
        with zipfile.ZipFile(path) as archive:
            meta = json.loads(archive.read(container.MANIFEST_MEMBER))["nodes"]
        assert meta[ids[1]]["codec"] == meta[ids[0]]["codec"] == "zlib"
        assert meta[ids[1]]["disk_bytes"] == len(_bytes_of(path, ids[1]))
        assert meta[ids[1]]["raw_bytes"] > meta[ids[1]]["disk_bytes"]

    def test_with_compression_off_it_is_a_plain_pickle(self, flow):
        graph, cache, ids, path = flow
        _save(graph, cache, path, path, compress=False)
        assert _bytes_of(path, ids[1])[:1] == b"\x80"
        pd.testing.assert_frame_equal(
            cp.load_blob(path, ids[1])["value"], _large())

    @pytest.mark.parametrize("loaded", [True, False])
    def test_saved_again_it_is_copied(self, flow, registry, pickled, loaded):
        graph, cache, ids, path = flow
        before = _bytes_of(path, ids[1])
        if not loaded:
            graph, cache, _ = _open(path, registry)
        _save(graph, cache, path, path)
        assert pickled == []
        assert _bytes_of(path, ids[1]) == before

    def test_what_an_older_flograph_stored_is_not_rewritten(
            self, flow, registry, pickled, monkeypatch, tmp_path):
        graph, cache, ids, _ = flow
        old = tmp_path / "old.flograph"
        for node_id in ids:             # nothing of it is in a file yet
            cache.set(node_id, cache.outputs_for(node_id), 0.1)
        with monkeypatch.context() as patch:
            patch.setattr(cp, "_store", _as_before)
            _save(graph, cache, old)
        before = _bytes_of(old, ids[1])
        assert before[:1] == b"x"
        graph, cache, _ = _open(old, registry)
        pd.testing.assert_frame_equal(
            cache.outputs_for(ids[1])["value"], _large())

        _save(graph, cache, old, old)
        assert pickled == []
        assert _bytes_of(old, ids[1]) == before

    def test_one_that_is_damaged_does_not_cost_the_others(self, flow, registry):
        graph, cache, ids, path = flow
        _spoil(path, ids[1])
        with pytest.raises(container.DamagedBlob):
            cp.load_blob(path, ids[1])
        _, cache, _ = _open(path, registry)
        assert cache.materialize(ids[0]) and not cache.materialize(ids[1])

    @pytest.mark.parametrize("bytes_there", [
        lambda data: data[:-20], lambda data: data[:len(data) // 2],
        lambda data: b"FLOGBLB9" + data[8:], lambda data: b"",
        lambda data: b"\0" * 100],
        ids=["no end", "half", "a newer form", "empty", "zeros"])
    def test_one_that_cannot_be_read_makes_its_step_run_again(
            self, flow, registry, qtbot, bytes_there):
        from flograph.engine.scheduler import ExecutionEngine
        _, _, ids, path = flow
        _put(path, ids[1], bytes_there)
        graph = serialization.load(path, registry)
        engine = ExecutionEngine(graph)
        for node_id in cp.register_cache(graph, engine.cache, path):
            graph.mark_clean(node_id)

        assert engine.cache.outputs_for(ids[1]) == {}
        qtbot.waitUntil(lambda: graph.node(ids[1]).dirty, timeout=5000)
        assert not engine.cache.has(ids[1])
        assert not graph.node(ids[0]).dirty
        with qtbot.waitSignal(engine.run_finished, timeout=5000):
            engine.run_all()
        assert engine.cache.outputs_for(ids[1]) == {"value": "1"}

    def test_a_disk_that_fills_up_part_way_keeps_the_last_save(
            self, flow, monkeypatch):
        graph, cache, ids, path = flow
        before = path.read_bytes()
        cache.set(ids[1], {"value": _large(1)}, 0.1)
        real, written = blobs._Pieces._write_one, []

        def write_one(pieces):
            written.append(1)
            if len(written) == 3:
                raise OSError(errno.ENOSPC, "No space left on device")
            real(pieces)
        monkeypatch.setattr(blobs._Pieces, "_write_one", write_one)
        with pytest.raises(OSError, match="No space left"):
            _save(graph, cache, path, path)
        assert len(written) == 3
        assert path.read_bytes() == before
        assert [p.name for p in path.parent.iterdir()] == [path.name]
        assert not [t for t in threading.enumerate()
                    if t.name.startswith("flograph-save")]

    def test_a_damaged_one_is_reported_when_there_are_keys_to_look_for(
            self, flow, registry):
        """It is read through then, before it is copied."""
        _, _, ids, path = flow
        graph, cache, _ = _open(path, registry)
        graph.env = {"MY_API_KEY": "made-up-key-0123456789"}
        for name in (ids[0], ids[1]):
            _spoil(path, name)
        skipped = []
        assert _save(graph, cache, path, path, skipped=skipped) == 1
        assert skipped == [ids[0], ids[1]]


def _as_before(outputs, fh, compress, large, watch=None):
    """How flograph wrote every result before large ones went in pieces."""
    sink = cp._ZlibSink(fh, watch)
    cp._dump(outputs, sink)
    fh.write(sink.finish())
    return sink.raw_bytes, sink.out_bytes


class TestStoredSize:
    def test_a_result_past_zips_2gb_mark_is_saved(self, tmp_path, registry,
                                                  monkeypatch):
        # the mark itself brought down, not a 2 GB result
        monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 100)
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        skipped = []
        assert _save(graph, cache, path, skipped=skipped) == 3
        assert skipped == []
        assert len(_values(path, registry)) == 3


class TestReadingBack:
    def test_the_directory_is_parsed_once_for_the_whole_flow(
            self, tmp_path, registry, monkeypatch):
        graph, cache, ids = _flow(registry, 12)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        opened = []
        real = zipfile.ZipFile
        monkeypatch.setattr(
            container.zipfile, "ZipFile",
            lambda *a, **k: (opened.append(1), real(*a, **k))[1])
        for node_id in ids:
            cp.load_blob(path, node_id)
        assert len(opened) == 2         # and once for the list of the results

    def test_a_file_saved_since_is_read_afresh(self, tmp_path, registry):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        cp.load_blob(path, ids[2])
        cache.set(ids[0], {"value": pd.DataFrame({"a": range(9000)})}, 0.1)
        _save(graph, cache, path, path)
        assert len(cp.load_blob(path, ids[0])["value"]) == 9000
        assert len(cp.load_blob(path, ids[2])["value"]) == 50


class TestBusyFile:
    @pytest.fixture
    def refusing(self, monkeypatch):
        """Make os.replace refuse, as Windows does over an open file, until
        `.clear()`ed — so every system runs this."""
        blocked = threading.Event()
        blocked.set()
        real = container.os.replace

        def replace(src, dst):
            if blocked.is_set():
                raise PermissionError(13, "Access is denied")
            real(src, dst)
        monkeypatch.setattr(container.os, "replace", replace)
        monkeypatch.setattr(container, "_READERS_BLOCK_SWAP", True)
        return blocked

    def test_a_save_waits_for_a_reader_to_finish(self, tmp_path, registry,
                                                 refusing):
        graph, cache, _ = _flow(registry)
        path = tmp_path / "p.flograph"
        path.write_text("{}")
        threading.Timer(0.2, refusing.clear).start()
        _save(graph, cache, path, patience=10)
        assert len(_values(path, registry)) == 3

    def test_giving_up_keeps_the_old_file_and_no_leftovers(
            self, tmp_path, registry, refusing):
        graph, cache, _ = _flow(registry)
        path = tmp_path / "p.flograph"
        path.write_text("{}")
        with pytest.raises(container.FileInUse) as caught:
            _save(graph, cache, path, patience=0.05)
        assert path.read_text() == "{}"
        assert [p.name for p in tmp_path.iterdir()] == ["p.flograph"]
        assert "Another program is using" in cp.save_failure_text(
            "the project file", caught.value)

    def test_a_read_only_file_is_not_waited_for(self, tmp_path, registry,
                                                refusing):
        path = tmp_path / "p.flograph"
        path.write_text("{}")
        path.chmod(0o444)
        try:
            began = time.monotonic()
            with pytest.raises(PermissionError) as caught:
                container.replace_file(tmp_path / "x", path, patience=10)
            assert not isinstance(caught.value, container.FileInUse)
            assert time.monotonic() - began < 5
        finally:
            path.chmod(0o644)

    def test_a_real_reader(self, tmp_path, registry):
        """Not simulated: on Windows this is the refusal itself."""
        graph, cache, _ = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        reader = open(path, "rb")
        threading.Timer(0.2, reader.close).start()
        _save(graph, cache, path, path, patience=10)
        assert len(_values(path, registry)) == 3


class TestDamagedProject:
    def _cut(self, path, keep):
        data = path.read_bytes()
        path.write_bytes(data[:int(len(data) * keep)])

    def test_the_graph_outlives_the_end_of_the_file(self, tmp_path, registry):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        self._cut(path, 0.99)
        before = path.read_bytes()

        with pytest.raises(serialization.DamagedProject):
            serialization.load(path, registry)
        found = serialization.salvage(path, registry)
        assert set(found.nodes) == set(ids)
        assert [found.nodes[i].params["value"] for i in ids] == ["0", "1", "2"]
        assert path.read_bytes() == before

    @pytest.mark.parametrize("missing", [True, False])
    def test_everything_seems_to_begin_too_early(self, tmp_path, registry,
                                                 missing):
        """Python looks in front of the file's start then. What the system
        said to that was all the window had to show."""
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        data = bytearray(path.read_bytes())
        if missing:         # a few bytes of the first result
            at = data.index(container.blob_member(ids[0]).encode()) + 80
            del data[at:at + 10]
        else:               # or the end says the list is further on
            data[-4] = 1
        path.write_bytes(data)
        with pytest.raises(serialization.DamagedProject,
                           match="some of its bytes are missing"):
            serialization.load(path, registry)
        assert set(serialization.salvage(path, registry).nodes) == set(ids)

    # where in an entry of the zip's list: the version that is needed, whether
    # it is locked, how it is packed, and the first letter of its name
    @pytest.mark.parametrize("place", [6, 8, 10, 46])
    def test_a_list_that_says_something_odd(self, tmp_path, registry, place):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        whole = path.read_bytes()
        with zipfile.ZipFile(path) as archive:
            start, names = archive.start_dir, archive.namelist()
        assert len(names) == 6
        for name in names:
            data = bytearray(whole)
            data[data.index(name.encode(), start) - 46 + place] ^= 0x41
            path.write_bytes(data)
            if name == container.PROJECT_MEMBER or place == 6:
                with pytest.raises(serialization.DamagedProject):
                    serialization.load(path, registry)
                found = serialization.salvage(path, registry)
                assert set(found.nodes) == set(ids)
                continue
            back, cache, registered = _open(path, registry)
            cp.load_run_history(path)
            assert _save(back, cache, path) >= len(registered) - 1

    def test_managed_files_come_back_too(self, tmp_path, registry):
        graph = Graph()
        node = graph.add_node(registry.instantiate("flograph.io.managed_folder"))
        files = ManagedFolder().with_file("a.bin", b"\0\1" * 5000).to_param()
        graph.set_param(node.id, FILES_PARAM, files)
        path = tmp_path / "p.flograph"
        _save(graph, OutputCache(), path)
        data = path.read_bytes()
        path.write_bytes(data[:data.rindex(b"PK\x01\x02") - 30])

        found = serialization.salvage(path, registry)
        assert found.nodes[node.id].params[FILES_PARAM] == files

    def test_nothing_to_salvage(self, tmp_path, registry):
        graph, cache, _ = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path)
        path.write_bytes(path.read_bytes()[:80])
        with pytest.raises(serialization.DamagedProject):
            serialization.load(path, registry)
        assert serialization.salvage(path, registry) is None
