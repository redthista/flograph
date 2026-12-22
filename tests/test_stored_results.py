"""What a save does with results the file already holds, and with a file that
is busy or damaged (stage 1 of notes/ideas/save-and-cache-formats.md):
unchanged results are copied rather than pickled again, a changed one never
is, a reader does not cost a save, one bad result does not cost the rest, and
a bundle that lost its end still gives its graph back."""
import threading
import time
import zipfile

import pandas as pd
import pytest

from flograph.core import Graph, NodeRegistry, container, serialization
from flograph.core.managed_folder import FILES_PARAM, ManagedFolder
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
    real = cp._dump
    monkeypatch.setattr(cp, "_dump",
                        lambda obj, fh: (seen.append(1), real(obj, fh))[1])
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
    import json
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

    def test_reading_it_back_raises_rather_than_returning_rubbish(
            self, tmp_path, registry):
        graph, cache, ids = _flow(registry)
        path = tmp_path / "p.flograph"
        _save(graph, cache, path, compress=False)
        _spoil(path, ids[1])
        with pytest.raises(container.DamagedBlob):
            cp.load_blob(path, ids[1])
        assert cp.load_blob(path, ids[0])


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
        assert len(opened) == 1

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
