"""What tells one state of a project's file from another (container.Stamp): the
same whether it is taken of what was read, of the file, or of what was written.
"""
import os
import zipfile

import pytest

from flograph.core import Graph, NodeRegistry, container, serialization
from flograph.core.container import ProjectFile, content_of, stamp
from flograph.engine import cache_persistence as cp
from flograph.engine.cache import OutputCache


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def graph(registry):
    graph = Graph()
    graph.add_node(registry.instantiate("flograph.io.table"))
    return graph


@pytest.fixture
def save(graph, tmp_path):
    def save(name="flow.flograph", value=None, **options):
        cache = OutputCache()
        if value is not None:
            cache.set(next(iter(graph.nodes)), {"table": value}, 0.0)
        cp.write_project(tmp_path / name, cp.plan_project_save(graph, cache),
                         **options)
        return tmp_path / name
    return save


def test_it_is_the_file_s_own(save):
    path = save()
    of_file, info = stamp(path), os.stat(path)
    assert (of_file.size, of_file.mtime_ns) == (info.st_size, info.st_mtime_ns)
    with zipfile.ZipFile(path) as bundle:
        assert of_file.content == content_of(
            bundle.read(container.PROJECT_MEMBER),
            bundle.read(container.MANIFEST_MEMBER))


def test_what_was_read_is_not_read_again(save, monkeypatch):
    path = save()
    held, told = ProjectFile(path), stamp(path)
    monkeypatch.setattr(container, "open_to_read",
                        lambda *_: pytest.fail("looked at the disk"))
    assert stamp(held) == told


def test_a_save_knows_what_it_wrote(save):
    stamps = []
    path = save(value=[1, 2], stamps=stamps)
    assert stamps == [stamp(path)]


def test_the_settings_can_be_told_from_the_results(save, graph):
    first = stamp(save("a.flograph", [1]))
    other = stamp(save("b.flograph", [1, 2]))
    assert first.content != other.content
    assert first.settings == other.settings != ""
    graph.set_label(next(iter(graph.nodes)), "Renamed")
    assert stamp(save("c.flograph", [1])).settings != first.settings


def test_a_flow_without_results(graph, tmp_path):
    path = tmp_path / "steps.flowf"
    serialization.save(graph, path)
    assert stamp(path).content == content_of(path.read_bytes())


@pytest.mark.parametrize("keep", [0.9, 0.3])
def test_a_damaged_file_says_nothing(save, keep):
    path = save()
    whole = path.read_bytes()
    path.write_bytes(whole[:int(len(whole) * keep)])
    assert (stamp(path).content, stamp(path).settings) == ("", "")
    assert stamp(path).size == os.stat(path).st_size


def test_a_file_that_is_not_there(tmp_path):
    with pytest.raises(OSError):
        stamp(tmp_path / "gone.flograph")
