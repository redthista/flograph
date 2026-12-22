"""A key read from the .env file or the environment does not end up in the
project file by way of a step's result."""
import base64
import json
import pickle
import zipfile
import zlib
from urllib.parse import quote, quote_plus

import numpy as np
import pandas as pd
import pytest

from flograph import secrets
from flograph.core import Graph, NodeInstance, container, parse_spec
from flograph.engine import OutputCache, cache_persistence

KEY = "made-up-key-0123456789"
OTHER = "somebody-elses-key-9876"

STEP = """
NODE = {"label": "Step", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
def run(ctx):
    return None
"""
CONFIG = """
NODE = {"label": "LLM Config", "category": "AI", "inputs": [],
        "outputs": [("llm", "object")]}
PARAMS = [{"name": "provider", "type": "string", "default": "anthropic"},
          {"name": "api_key", "type": "password", "default": ""}]
def run(ctx):
    return None
"""


@pytest.fixture
def flow(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    graph = Graph()
    graph.env = {"MY_API_KEY": KEY, "REGION": "North-of-the-river"}
    cache = OutputCache()

    def add(node_id, outputs, script=STEP, type_id="test.step"):
        node = NodeInstance.create(parse_spec(script, type_id))
        node.id = node_id
        graph.add_node(node)
        cache.set(node_id, outputs, 0.1)
        graph.mark_clean(node_id)
        return node
    return graph, cache, add, tmp_path / "p.flograph"


def save(graph, cache, path, prev=None, old=False, compress=True, told=()):
    plan = cache_persistence.plan_project_save(graph, cache)
    if old:         # as a version from before it searched would have
        plan.keep_out = cache_persistence.KeepOut()
    skipped = []
    cache_persistence.write_project(path, plan, prev_path=prev,
                                    compress=compress, skipped=skipped)
    assert skipped == list(told)


def holds(path, text):
    """Whether the file holds `text` anywhere: in a member or, for one that
    is not on the zip's list, in the bytes of the file."""
    raw = path.read_bytes()
    needle = text.encode()
    if needle in raw:
        return True
    at = raw.find(b"\x78\x01")
    while at >= 0:
        try:
            if needle in zlib.decompressobj().decompress(raw[at:]):
                return True
        except zlib.error:
            pass
        at = raw.find(b"\x78\x01", at + 1)
    return False


def stored(graph, path):
    cache = OutputCache()
    return set(cache_persistence.register_cache(graph, cache, path))


@pytest.mark.parametrize("compress", [True, False])
def test_a_result_holding_a_key_is_left_out_and_its_neighbours_are_not(
        flow, compress):
    graph, cache, add, path = flow
    add("before", {"value": "x" * 5000})
    add("holds", {"value": {"api_key": KEY, "model": "m"}})
    add("after", {"value": {"region": "North-of-the-river"}})
    save(graph, cache, path, compress=compress)
    assert not holds(path, KEY)
    assert stored(graph, path) == {"before", "after"}
    assert cache_persistence.load_blob(path, "after") == {
        "value": {"region": "North-of-the-river"}}


def test_the_search_would_find_one(flow):
    """The two helpers above see what they are meant to."""
    graph, cache, add, path = flow
    add("holds", {"value": KEY})
    save(graph, cache, path, old=True)
    assert holds(path, KEY) and stored(graph, path) == {"holds"}


@pytest.mark.parametrize("loaded", [True, False])
def test_one_already_in_the_file_is_not_copied_on(flow, loaded):
    graph, cache, add, path = flow
    add("holds", {"value": [KEY]})
    add("fine", {"value": [1]})
    save(graph, cache, path, old=True)
    if not loaded:              # opened again, nothing read back yet
        cache = OutputCache()
        cache_persistence.register_cache(graph, cache, path)
    save(graph, cache, path, prev=path)
    assert not holds(path, KEY)
    assert stored(graph, path) == {"fine"}
    # a save takes nothing away from the window, whatever it leaves out
    assert cache.outputs_for("holds") == {"value": [KEY]}


def test_nor_is_one_that_only_a_reroute_still_holds(flow):
    """It is in the file under the name of the step above, which has run
    again since. Its own copy is made in this save, and searched."""
    graph, cache, add, path = flow
    add("above", {"value": [KEY]})
    dot = add("dot", {"value": [KEY]}, STEP.replace(
        '"inputs": []', '"inputs": [("value", "any")]'))
    graph.connect("above", "value", "dot", "value")
    graph.mark_clean("dot")
    cache.set("dot", {"value": [KEY]}, 0.1, "above", "value")
    save(graph, cache, path, old=True)
    cache = OutputCache()
    cache_persistence.register_cache(graph, cache, path)
    graph.set_frozen(dot.id, True)
    cache.set("above", {"value": [1]}, 0.1)
    save(graph, cache, path, prev=path, told=["dot"])
    assert not holds(path, KEY)
    assert stored(graph, path) == {"above"}
    assert cache.outputs_for("dot") == {"value": [KEY]}


def test_the_files_a_step_with_a_password_read_are_not_listed(flow):
    """Its result is never saved, and the path may be the secret."""
    graph, cache, add, path = flow
    script = STEP.replace('def run', 'PARAMS = [{"name": "path", "type": '
                          '"file_open", "default": "${env:MY_API_KEY}"}]\n'
                          'def run')
    add("reads", {"value": 1}, script)
    cache.reads["reads"] = {"when": 1.0, "reads": [
        {"kind": "file", "path": KEY, "sig": [1, 2]}]}
    save(graph, cache, path)
    assert not holds(path, KEY)
    assert cache_persistence.saved_reads(path) == {}


def test_a_blob_is_searched_once(flow, monkeypatch):
    graph, cache, add, path = flow
    add("fine", {"value": [1]})
    save(graph, cache, path, old=True)
    asked = []
    real = cache_persistence.KeepOut.passes
    monkeypatch.setattr(
        cache_persistence.KeepOut, "passes",
        lambda self, prev, node_id: (asked.append(node_id),
                                     real(self, prev, node_id))[1])
    for _ in range(3):
        save(graph, cache, path, prev=path)
    assert asked == ["fine"]


@pytest.mark.parametrize("name", ["MY_API_KEY", "ANOTHER_API_KEY"])
@pytest.mark.parametrize("reopened", [True, False])
def test_a_key_that_was_typed_and_then_moved_to_the_env_file(flow, name,
                                                             reopened):
    """What was made with it was saved while nobody knew it for a secret."""
    graph, cache, add, path = flow
    add("holds", {"value": [OTHER]})
    graph.set_frozen("holds", True)
    add("fine", {"value": [1]})
    save(graph, cache, path)
    assert holds(path, OTHER)
    if reopened:
        cache_persistence._SEARCHED_FOR.clear()
        cache = OutputCache()
        cache_persistence.register_cache(graph, cache, path)
    graph.env[name] = OTHER
    save(graph, cache, path, told=["holds"])
    assert not holds(path, OTHER) and stored(graph, path) == {"fine"}


@pytest.mark.parametrize("env", [{}, {"MY_API_KEY": OTHER}])
def test_a_key_taken_out_of_the_env_file_may_still_work(flow, env):
    """It is taken out so that the project can be sent to somebody."""
    graph, cache, add, path = flow
    add("pinned", {"value": [KEY]})
    graph.set_frozen("pinned", True)
    save(graph, cache, path, told=["pinned"])
    graph.set_env(env)
    save(graph, cache, path, told=["pinned"])
    assert not holds(path, KEY)


@pytest.mark.parametrize("odd", [
    {"searched": [{}]}, {"searched": [[1], None]}, {"searched": 7},
    {"searched": True}, {"blob_id": [1]}, {"blob_id": {"a": 1}}])
def test_a_list_of_results_that_says_something_odd(flow, odd):
    """A project somebody edited by hand can still be saved."""
    graph, cache, add, path = flow
    add("fine", {"value": [1]})
    save(graph, cache, path)
    with zipfile.ZipFile(path) as z:
        members = {name: z.read(name) for name in z.namelist()}
    manifest = json.loads(members["cache/manifest.json"])
    manifest["nodes"]["fine"].update(odd)
    members["cache/manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    cache = OutputCache()
    cache_persistence.register_cache(graph, cache, path)
    for _ in range(2):
        save(graph, cache, path)
    assert stored(graph, path) == {"fine"}


@pytest.mark.parametrize("key", ["ollama", "not-needed", "unused"])
def test_a_word_in_place_of_a_key_is_not_looked_for(flow, monkeypatch, key):
    """A model server on this PC takes any."""
    monkeypatch.setenv("OPENAI_API_KEY", key)
    graph, cache, add, path = flow
    add("fine", {"value": f"an {key} column was dropped"})
    save(graph, cache, path)
    assert stored(graph, path) == {"fine"}


def test_the_file_does_not_say_what_the_secrets_are_called(flow):
    graph, cache, add, path = flow
    add("fine", {"value": [1]})
    save(graph, cache, path)
    assert "MY_API_KEY" not in str(graph.nodes["fine"].params)
    assert not holds(path, "MY_API_KEY")


@pytest.mark.parametrize("loaded", [True, False])
def test_somebody_is_told_when_it_is_a_frozen_one(flow, loaded):
    """It is frozen for the sake of the result it has."""
    graph, cache, add, path = flow
    add("pinned", {"value": [KEY]})
    graph.set_frozen("pinned", True)
    save(graph, cache, path, old=True)
    if not loaded:
        cache = OutputCache()
        cache_persistence.register_cache(graph, cache, path)
    save(graph, cache, path, told=["pinned"])
    assert not holds(path, KEY)


PASSWORD = "made-up p@ss/w0rd#77"


@pytest.mark.parametrize("value", [
    np.array([PASSWORD, "x"]), np.array([PASSWORD.encode()]),
    pd.DataFrame({"a": [1]}, index=[PASSWORD]),
    f"postgresql://bob:{quote_plus(PASSWORD)}@db/x",
    f"postgresql://bob:{quote(PASSWORD, safe='')}@db/x",
    *({"Authorization": "Basic " + base64.b64encode(
        f"{user}:{PASSWORD}".encode()).decode()} for user in ("a", "ab", "bob")),
], ids=str)
def test_however_it_is_written(flow, value):
    graph, cache, add, path = flow
    graph.env["DB_PASSWORD"] = PASSWORD
    add("holds", {"value": value})
    save(graph, cache, path)
    assert stored(graph, path) == set()


def test_a_private_key_out_of_a_json_credential(flow):
    graph, cache, add, path = flow
    key = "-----BEGIN PRIVATE KEY-----\nMIIEmadeup0123456789abcdef\n" \
        "-----END PRIVATE KEY-----\n"
    graph.env["GOOGLE_KEY"] = json.dumps({"private_key": key})
    add("holds", {"value": {"key": key}})
    save(graph, cache, path)
    assert stored(graph, path) == set()


@pytest.mark.parametrize("said", [
    f"Authorization: Bearer key={KEY}", KEY, f"Bearer {KEY}{KEY}",
    "Basic " + base64.b64encode(f"b:{KEY[:16]}".encode()).decode()])
def test_nor_the_beginning_of_one_in_the_history(flow, said):
    from flograph.engine.cache import summarize
    from flograph.engine.runstats import NodeRun, RunHistory, RunRecord
    graph, cache, _add, _path = flow
    history = RunHistory()
    history.add(RunRecord(when=1.0, nodes=[
        NodeRun("n", "N", summary=summarize(said))]))
    plan = cache_persistence.plan_project_save(graph, cache, history)
    assert plan.runs["runs"][0]["nodes"][0]["summary"] == "str"


def test_an_old_llm_config_loses_the_key_and_keeps_the_rest(flow):
    """The key is not one this PC knows: it came with the file."""
    graph, cache, add, path = flow
    config = {"kind": "llm_connection", "provider": "anthropic",
              "api_key": OTHER, "model": "m"}
    add("config", {"llm": config}, CONFIG, "flograph.ai.llm_config")
    save(graph, cache, path, old=True)
    assert holds(path, OTHER)
    cache = OutputCache()
    cache_persistence.register_cache(graph, cache, path)
    save(graph, cache, path, prev=path)
    assert not holds(path, OTHER)
    # what the window has goes on working until the node next runs
    assert cache.outputs_for("config")["llm"]["api_key"] == OTHER
    back = cache_persistence.load_blob(path, "config")["llm"]
    assert back["model"] == "m"
    assert isinstance(back["api_key"], secrets.FromEnvironment)


def test_a_result_that_fails_half_way_leaves_nothing_behind(flow):
    graph, cache, add, path = flow
    add("half", {"value": ["a-piece-of-it" * 10, lambda: None]})
    add("fine", {"value": [1]})
    plan = cache_persistence.plan_project_save(graph, cache)
    skipped = []
    cache_persistence.write_project(path, plan, skipped=skipped)
    assert skipped == ["half"]
    with container.BundleReader(path) as reader:
        assert not reader.has(container.blob_member("half"))
    assert stored(graph, path) == {"fine"}


@pytest.mark.parametrize("key", [KEY, "made-up-" + "0123456789" * 6])
def test_the_run_history_does_not_quote_one(flow, key):
    from flograph.engine.runstats import NodeRun, RunHistory, RunRecord
    graph, cache, add, path = flow
    graph.env["MY_API_KEY"] = key
    add("fine", {"value": "North"})
    history = RunHistory()
    history.add(RunRecord(when=1.0, nodes=[
        NodeRun("reads", "Reads it", summary=described(key)),
        NodeRun("fine", "Fine", summary=described("North"))]))
    cache_persistence.write_project(
        path, cache_persistence.plan_project_save(graph, cache, history))
    (run,) = cache_persistence.load_run_history(path)
    assert [n.summary for n in run.nodes] == ["str", "str · 'North'"]
    assert not holds(path, key[:20])


def described(value):
    from flograph.engine.cache import summarize
    return summarize(value)
