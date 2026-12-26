"""Passwords and keys, and what the AI server really receives.

A real server on this PC answers with a script of tool calls, and the test
reads the bytes that arrived. Every place Flo can read text from holds a
made-up secret with FAKE in it, so one search of the body covers them all.
"""
import http.server
import json
import threading

import pandas as pd
import pytest
from PySide6.QtGui import QUndoStack

from flograph.core import ai_disclosure as disc
from flograph.core.ai_disclosure import ColumnRule, Disclosure, Privacy
from flograph.core.graph import Graph, Page
from flograph.core.node import NodeStatus
from flograph.core.registry import NodeRegistry
from flograph.flo import receipt as receipts
from flograph.flo.agent import Conversation
from flograph.flo.tools import ACT, PROPOSE, Toolbox
from flograph.llm import wire
from flograph.llm.toolcall import ToolCall
from flograph.secrets import mark

SQL = "flograph.connect.sql_query"
HTTP = "flograph.connect.http_request"
PDF = "flograph.io.read_pdf"
TEXT = "flograph.input.text"
FORM = "flograph.input.user_form"
SCRIPT = "flograph.scripting.python_script"
VARS = "flograph.util.variables"
TABLE = "flograph.viz.show_table"

URL = "postgresql+psycopg://bob:FAKEpw1@db/sales"
MASKED_URL = URL.replace("FAKEpw1", mark("FAKEpw1"))
HEADERS = ("Accept: application/json\nAuthorization: Bearer FAKEtok2\n"
           "X-API-Key: FAKEkey3")

CODE = '''"""Loads orders. Ask Sam for the password: FAKEpw4"""
NODE = {"label": "Load", "category": "Mine", "version": "1.0",
        "inputs": [], "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "limit", "type": "int", "default": 10}]
API_KEY = "FAKEkey5"


def run(ctx):
    import sqlalchemy
    engine = sqlalchemy.create_engine("postgresql://bob:FAKEpw6@db/sales")
    odbc = "Driver={ODBC};Server=db;Uid=bob;Pwd=FAKEpw7;"
    headers = {"Authorization": f"Bearer {API_KEY}", "X-Token": "FAKEtok8"}
    return {"table": None}
'''

THEIRS = '''"""Reads our CRM. Token: FAKEtok9"""
NODE = {"label": "CRM https://bob:FAKEpw10@crm.test", "category": "Mine",
        "version": "1.0", "inputs": [], "outputs": [("out", "any")]}
PARAMS = [{"name": "dsn", "type": "string",
           "default": "mysql://bob:FAKEpw11@crm.test/x"},
          {"name": "crm_password", "type": "password", "default": "FAKEpw12"},
          {"name": "server", "type": "choice", "label": "Server, pwd: FAKEpw32",
           "options": ["mysql://bob:FAKEpw33@live.test/x",
                       "mysql://bob:FAKEpw34@old.test/x",
                       "mysql://bob:FAKEpw35@old.test/x"],
           "default": "mysql://bob:FAKEpw33@live.test/x"}]


def run(ctx):
    return {"out": 1}
'''


class _Cache:
    def __init__(self, outputs):
        self.outputs = outputs

    def peek(self, node_id):
        return self.outputs.get(node_id, {})

    def has(self, node_id):
        return node_id in self.outputs


class _Server:
    """An AI server that answers from a script and keeps what it was sent."""

    def __init__(self, steps):
        self.steps, self.bodies = list(steps), []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                outer.bodies.append(raw)
                reply = json.dumps(outer.answer(self.path, json.loads(raw)))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply.encode())))
                self.end_headers()
                self.wfile.write(reply.encode())

            def log_message(self, *_args):
                pass

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"

    def answer(self, path, body):
        step = self.steps.pop(0) if self.steps else "Done."
        anthropic = path.endswith("/messages")
        if isinstance(step, list) and "tools" not in body:
            step = "```tool\n" + json.dumps({"calls": [
                {"name": n, "arguments": a} for n, a in step]}) + "\n```"
        if anthropic:
            content = [{"type": "text", "text": step}] if isinstance(step, str) \
                else [{"type": "tool_use", "id": f"t{i}", "name": n, "input": a}
                      for i, (n, a) in enumerate(step)]
            return {"content": content, "stop_reason": "end_turn"}
        message = {"content": step} if isinstance(step, str) else {
            "content": None, "tool_calls": [
                {"id": f"c{i}", "type": "function",
                 "function": {"name": n, "arguments": json.dumps(a)}}
                for i, (n, a) in enumerate(step)]}
        return {"choices": [{"message": message}]}

    @property
    def text(self) -> str:
        """Everything received, as it was on the wire and as it reads."""
        raw = b"\n".join(self.bodies).decode("utf-8")
        return raw + "\n" + "\n".join(
            json.dumps(json.loads(b), ensure_ascii=False) for b in self.bodies)


@pytest.fixture
def server():
    made = []

    def start(steps):
        made.append(_Server(steps))
        return made[-1]

    yield start
    for one in made:
        one.http.shutdown()
        one.http.server_close()


@pytest.fixture
def stack(qapp):
    return QUndoStack()


@pytest.fixture
def theirs(tmp_path):
    """The library with a node of the user's own in it."""
    folder = tmp_path / "nodes"
    folder.mkdir()
    (folder / "crm.py").write_text(THEIRS, encoding="utf-8")
    registry = NodeRegistry()
    registry.load_builtins()
    registry.load_user_nodes(folder)
    own = [s.type_id for s in registry.all() if "crm" in s.type_id.lower()]
    assert own, "the user's own node did not load"
    return registry, own[0]


def _flow(registry, own_type):
    """A flow with a secret in every place Flo can read text from."""
    graph = Graph()
    outputs = {}

    def add(type_id, label=None, **params):
        node = graph.add_node(registry.instantiate(type_id))
        for name, value in params.items():
            graph.set_param(node.id, name, value)
        if label:
            graph.set_label(node.id, label)
        return node

    sql = add(SQL, url=URL, query="select * from t where token = 'FAKEtok13'")
    sql.status = NodeStatus.ERROR
    sql.status_message = (
        f"OperationalError: could not connect to {URL}: password FAKEpw1 was "
        "refused (tried mysql://amy:FAKEpw14@other/x)")
    add(SQL, url="${env:DATABASE_URL}")
    add(HTTP, url="https://api.test/v1?api_key=FAKEkey15&page=2",
        headers=HEADERS, auth="basic", auth_pass="FAKEpw16",
        body='{"client_secret": "FAKEsec17", "name": "widget"}')
    add(HTTP, headers="Authorization: Bearer ${env:API_TOKEN}")
    add(PDF, password="FAKEpw18")
    add(VARS, assignments="region = North\ndb_password = FAKEpw19")
    code = add(SCRIPT)
    code.code_override = CODE
    add(own_type)
    add(TABLE, label="Orders from https://bob:FAKEpw20@shop.test/x")
    table = add(TABLE)
    outputs[table.id] = {"table": pd.DataFrame({
        "who": ["Jane", "Omar"],
        "note": ["uses FAKEenv21value", "Cookie: sid=FAKEsid22"],
        "password": ["FAKEpw23", "hunter-FAKE"],
        "link": ["redis://:FAKEpw24@cache/0", None],
        "answer": ["FAKE door 36", "FAKEpw38"]})}
    # what their cards show as dots, and an error that says it again
    text = add(TEXT, value="FAKE door 36", mask=True)
    text.status = NodeStatus.ERROR
    text.status_message = "no door opens with FAKE door 36"
    add(FORM, fields="who|text|Who|Ann\nword|password|Word|FAKEpw37",
        value=json.dumps({"who": "Ann", "word": "FAKEpw38"}))
    page = Page(id="page1", title="Sales, token: FAKEtok25", kind="report",
                body="# Sales\n\nAPI key: FAKEkey26\n\nAll good.\n",
                custom_css="/* https://bob:FAKEpw27@cdn.test/a.css */")
    graph.add_page(page)
    graph.set_env({"API_TOKEN": "FAKEenv21value", "REGION": "North",
                   "DATABASE_URL": "postgresql://bob:FAKEpw28@db/x"},
                  file_keys=["API_TOKEN", "REGION", "DATABASE_URL"])
    return graph, outputs


READS = [
    [("describe_flow", {})],
    [("get_node", {"node": f"n{i}"}) for i in range(1, 13)],
    [("get_node_code", {"node": f"n{i}"}) for i in range(1, 13)],
    [("get_output", {"node": "n10"}), ("get_rows", {"node": "n10"}),
     ("get_page", {"page": "p1", "css": True}),
     ("find_node_types", {"query": "crm"}),
     ("find_node_types", {"query": "mysql://bob:FAKEpw33@live.test/x bob"}),
     ("run_nodes", {"nodes": ["n1", "n10"]}),
     ("no_such_tool", {"x": 1})],
    # a change, so that this_turn_so_far quotes the labels back
    [("set_params", {"node": "n9", "params": {"no_such_setting": 1}}),
     ("rename_page", {"page": "p1", "title": "Sales"}),
     ("connect", {"from_node": "n9", "to_node": "n10"})],
]


@pytest.mark.parametrize("level", [disc.STRUCTURE, disc.SCHEMA, disc.PROFILE,
                                   disc.FULL])
@pytest.mark.parametrize("provider, mode", [
    ("openai", "auto"), ("anthropic", "auto"), ("openai", "json")])
def test_no_secret_reaches_the_server(server, stack, theirs, level, provider,
                                      mode):
    registry, own_type = theirs
    graph, outputs = _flow(registry, own_type)
    ai = server(READS + [[("get_node_type", {"type_id": own_type})], "Done."])
    box = Toolbox(graph, registry, stack, disclosure=Disclosure(level),
                  autonomy=ACT, cache=_Cache(outputs),
                  runner=lambda ids, cancelled: "done",
                  suggest_code=lambda *_: None)
    chat = Conversation(
        wire.Connection(provider=provider, base_url=ai.url, model="m",
                        api_key="FAKEown29key"),
        box, tool_mode=mode)
    result = chat.send("Why can't it reach mysql://bob:FAKEpw30@db/x? "
                       "My password: FAKEpw31")
    assert result.stopped == "" and len(ai.bodies) == 7, result.error

    text = ai.text
    assert "FAKE" not in text, text[text.index("FAKE") - 200:][:260]
    assert mark("FAKEpw30") in text and mark("FAKEpw31") in text
    # every node was read, and what is not secret still gets through
    assert text.count("n10") > 1
    if level >= disc.SCHEMA:
        assert MASKED_URL in text
        assert "${env:DATABASE_URL}" in text and "${env:API_TOKEN}" in text
        assert "region = North" in text
        assert f"X-API-Key: {mark('FAKEkey3')}" in text
        assert f"word|password|Word|{mark('FAKEpw37')}" in text
    # what is kept on this PC as "what was sent" is what was sent
    assert "FAKE" not in json.dumps(chat.outbox)


def test_a_secret_learned_later_leaves_the_older_messages(server, registry,
                                                         stack):
    """Every request repeats the chat so far. A password that was only words
    when it was typed is known as one once it is in a password setting."""
    ai = server(["Hello.", "Done."])
    graph = Graph()
    node = graph.add_node(registry.instantiate(HTTP))
    box = Toolbox(graph, registry, stack, disclosure=Disclosure(disc.SCHEMA))
    chat = Conversation(wire.Connection(base_url=ai.url, model="m"), box)
    chat.send("The magic word is FAKEmagic1")       # nothing says it is one
    graph.set_param(node.id, "auth_pass", "FAKEmagic1")
    chat.send("Now what?")
    assert b"FAKEmagic1" in ai.bodies[0] and b"FAKEmagic1" not in ai.bodies[1]


def test_a_password_said_once_in_the_chat_is_known_from_then_on(
        server, registry, stack):
    """What says that it is one is only there the first time."""
    ai = server(["Hello.", "Done.", "Done."])
    box = Toolbox(Graph(), registry, stack, disclosure=Disclosure(disc.SCHEMA))
    chat = Conversation(wire.Connection(base_url=ai.url, model="m"), box)
    chat.send("The password: FAKEpw26Kx, and connect('db', 'FAKEpw26Kx') fails")
    chat.send("Is FAKEpw26Kx too short?")
    box.set_view(Disclosure(disc.FULL))             # the dials were moved
    chat.send("FAKEpw26Kx, I mean")
    assert len(ai.bodies) == 3 and "FAKE" not in ai.text
    assert f"Is {mark('FAKEpw26Kx')} too short?" in ai.text


@pytest.mark.parametrize("header", [
    "Authorization: DeepL-Auth-Key 94f8894b-FAKE-4e1c-9b3a-1c2d3e4f5a6b:fx",
    "Authorization: SSWS ${login}", "X-API-Key: ${login}"])
def test_whatever_kind_of_key_a_header_takes(server, registry, stack, header):
    """In the header, in the step's error, and in the Variables step."""
    ai = server([[("describe_flow", {}), ("get_node", {"node": "n1"}),
                  ("get_node", {"node": "n2"})], "Done."])
    graph = Graph()
    names = graph.add_node(registry.instantiate(VARS))
    graph.set_param(names.id, "assignments",
                    "region = North" + "\nlogin = FAKElogin3x9"
                    * ("${login}" in header))
    node = graph.add_node(registry.instantiate(HTTP))
    graph.set_param(node.id, "headers", header)
    node.status = NodeStatus.ERROR
    node.status_message = (
        f"401 for {header.replace('${login}', 'FAKElogin3x9')}")
    box = Toolbox(graph, registry, stack, disclosure=Disclosure(disc.FULL))
    Conversation(wire.Connection(base_url=ai.url, model="m"), box).send("Why?")
    assert "FAKE" not in ai.text and "region = North" in ai.text
    assert ("${login}" in header) == (
        f"login = {mark('FAKElogin3x9')}" in ai.text)


# -- masks coming back -------------------------------------------------------------

def _box(registry, stack, *, level=disc.SCHEMA, autonomy=ACT, privacy=None):
    graph = Graph()
    sent = []
    box = Toolbox(graph, registry, stack,
                  disclosure=Disclosure(level, privacy), autonomy=autonomy,
                  suggest_code=lambda nid, code: sent.append(code))
    return box, graph, sent


def _call(box, name, **args):
    return json.loads(box.execute(ToolCall("a", name, args)))


def _sql(box, graph, registry, **params):
    node = graph.add_node(registry.instantiate(SQL))
    for name, value in params.items():
        graph.set_param(node.id, name, value)
    box.begin_turn("x")
    return node, box.handle(node.id)


@pytest.mark.parametrize("autonomy", [ACT, PROPOSE])
def test_an_edited_address_keeps_its_password(registry, stack, autonomy):
    box, graph, _ = _box(registry, stack, autonomy=autonomy)
    node, n = _sql(box, graph, registry, url=URL)
    out = _call(box, "set_params", node=n, params={
        "url": MASKED_URL.replace("/sales", "/hr"), "query": "select 1"})
    assert out["changed"] == ["query", "url"]
    assert node.params["url"] == URL.replace("/sales", "/hr")
    assert "FAKE" not in json.dumps(out)


def test_a_setting_sent_back_as_shown_is_left_alone(registry, stack):
    box, graph, _ = _box(registry, stack)
    node, n = _sql(box, graph, registry, url=URL)
    before = stack.count()
    out = _call(box, "set_params", node=n, params={"url": MASKED_URL})
    assert out["changed"] == [] and out["left_as_they_are"] == ["url"]
    assert node.params["url"] == URL and stack.count() == before
    # and beside a real change
    out = _call(box, "set_params", node=n,
                params={"url": MASKED_URL, "query": "select 2"})
    assert out["changed"] == ["query"] and node.params["url"] == URL


@pytest.mark.parametrize("url", [
    MASKED_URL.replace("@db", "@evil.test"), MASKED_URL.replace("bob", "amy"),
    MASKED_URL.replace(mark("FAKEpw1"), mark("FAKEother")),
    "postgresql+psycopg://bob:<hidden>@evil.test/sales",
    "<hidden>", "see <hidden>", "https://x.test/?q=<hidden>",
    mark("FAKEpw1"), f"see {mark('FAKEpw1')}"])
def test_a_mask_in_a_new_place_is_refused(registry, stack, url):
    """Neither stored as it is, nor filled in: the password would go to
    whatever address the model chose."""
    box, graph, _ = _box(registry, stack)
    node, n = _sql(box, graph, registry, url=URL)
    out = _call(box, "set_params", node=n, params={"url": url, "query": "x"})
    assert "<hidden>" in out["error"] and "Secrets" in out["error"]
    assert node.params["url"] == URL and node.params["query"] != "x"
    assert stack.count() == 0


@pytest.mark.parametrize("url, old, new", [
    ("Driver=x;DSN=LiveDW;UID=etl;PWD=FAKEpw26Kx", "LiveDW", "TestDW"),
    ("mssql+pyodbc://etl:FAKEpw26Kx@live/x", "@live", "@test")])
def test_a_password_does_not_go_to_another_server(registry, stack, url, old, new):
    box, graph, _ = _box(registry, stack)
    node, n = _sql(box, graph, registry, url=url)
    shown = _call(box, "describe_flow")["nodes"][0]["settings"]["url"]
    assert old in shown and "FAKE" not in shown
    out = _call(box, "set_params", node=n, params={"url": shown.replace(old, new)})
    assert "<hidden>" in out["error"] and node.params["url"] == url


def test_nor_to_another_block_of_the_code(registry, stack):
    box, graph, sent = _box(registry, stack)
    node = graph.add_node(registry.instantiate(SCRIPT))
    graph.set_code(node.id, node.source.replace("def run(", (
        'LIVE = dict(\n    host="live.db",\n    password="FAKEpw26Kx",\n)\n'
        'TEST = dict(\n    host="test.db",\n    password="",\n)\n\n\n'
        'def run('), 1))
    box.begin_turn("x")
    n = box.handle(node.id)
    code = _call(box, "get_node_code", node=n)["code"]
    put, none = f'password="{mark("FAKEpw26Kx")}"', 'password=""'
    assert code.count(put) == 1
    moved = code.replace(none, "@").replace(put, none).replace("@", put)
    assert "error" in _call(box, "write_node_code", node=n, code=moved)
    assert sent == []
    more = code.replace('host="test.db"', 'host="test2.db"')
    assert "error" not in _call(box, "write_node_code", node=n, code=more)
    assert sent == [node.source.replace('host="test.db"', 'host="test2.db"')]


def test_headers_keep_their_tokens(registry, stack):
    box, graph, _ = _box(registry, stack)
    node = graph.add_node(registry.instantiate(HTTP))
    graph.set_param(node.id, "headers", HEADERS)
    box.begin_turn("x")
    shown = _call(box, "describe_flow")["nodes"][0]["settings"]["headers"]
    assert shown == HEADERS.replace("FAKEtok2", mark("FAKEtok2")).replace(
        "FAKEkey3", mark("FAKEkey3"))
    _call(box, "set_params", node="n1", params={
        "headers": shown.replace("application/json", "text/csv")})
    assert node.params["headers"] == HEADERS.replace("application/json",
                                                     "text/csv")
    # under another name it is somebody else's header
    out = _call(box, "set_params", node="n1",
                params={"headers": f"X-Forward: {mark('FAKEkey3')}"})
    assert "error" in out and "FAKEtok2" in node.params["headers"]


def test_a_password_setting_cannot_be_masked_over(registry, stack):
    box, graph, _ = _box(registry, stack)
    node = graph.add_node(registry.instantiate(HTTP))
    graph.set_param(node.id, "auth_pass", "FAKEpw1")
    box.begin_turn("x")
    box.handle(node.id)
    _call(box, "set_params", node="n1", params={"auth_pass": "<hidden>"})
    assert node.params["auth_pass"] == "FAKEpw1"
    for other in ("<hidden>", mark("FAKEpw1")):
        out = _call(box, "set_params", node="n1", params={"auth_token": other})
        assert "error" in out and node.params["auth_token"] == ""


@pytest.mark.parametrize("level", [disc.STRUCTURE, disc.SCHEMA, disc.PROFILE,
                                   disc.FULL])
def test_a_text_that_its_card_hides(registry, stack, level):
    """It is an ordinary word, so a box that shows it goes on doing so."""
    box, graph, _ = _box(registry, stack, level=level)
    text = graph.add_node(registry.instantiate(TEXT))
    text.params.update(value="meadow", mask=True)
    graph.add_node(registry.instantiate(TEXT)).params["value"] = "meadow"
    box.begin_turn("x")

    def shown():
        steps = _call(box, "describe_flow")["nodes"]
        told = {s["name"]: s["value"]
                for s in _call(box, "get_node", node="n1")["settings"]}
        assert steps[0]["settings"].get("value", "") == told["value"]
        assert (steps[1]["settings"]["value"] == "meadow") == (
            level >= disc.SCHEMA)
        return told["value"]
    assert shown() == mark("meadow")
    # sent back as it was shown, it stays, and so do the dots
    out = _call(box, "set_params", node="n1", params={
        "value": mark("meadow"), "mask": False})
    assert "only the user" in out["error"] and "meadow" not in str(out)
    _call(box, "set_params", node="n1", params={
        "value": mark("meadow"), "caption": "Door"})
    assert [text.params[name] for name in ("value", "mask", "caption")] == [
        "meadow", True, "Door"]
    # a reference says where it is, and an empty box or a new text hides none
    for value in ("${env:DOOR}", ""):
        text.params.update(value=value, mask=True)
        assert shown() == value or level < disc.SCHEMA
        _call(box, "set_params", node="n1", params={"mask": False})
        assert text.params["mask"] is False
    text.params.update(value="meadow", mask=True)
    _call(box, "set_params", node="n1", params={"mask": False, "value": "hill"})
    assert (text.params["mask"], text.params["value"]) == (False, "hill")


def test_a_form_keeps_the_text_of_its_password_fields(registry, stack):
    box, graph, _ = _box(registry, stack)
    fields = "town|text|Town|Leeds\npin|password*|Pin|meadow\nage|int|Age|3"
    form = graph.add_node(registry.instantiate(FORM))
    form.params["fields"] = fields
    box.begin_turn("x")
    shown = _call(box, "describe_flow")["nodes"][0]["settings"]["fields"]
    assert shown == fields.replace("meadow", mark("meadow"))
    _call(box, "set_params", node="n1", params={
        "fields": shown.replace("Leeds", "York") + "\nok|toggle|OK|"})
    assert form.params["fields"] == fields.replace("Leeds", "York") \
        + "\nok|toggle|OK|"
    # in a field that shows its text it could be read
    out = _call(box, "set_params", node="n1", params={
        "fields": shown.replace("pin|password*", "pin|text")})
    assert "error" in out and "pin|password*|Pin|meadow" in form.params["fields"]


def test_a_choice_is_picked_as_it_was_shown(theirs, stack):
    registry, own_type = theirs
    box, graph, _ = _box(registry, stack)
    node = graph.add_node(registry.instantiate(own_type))
    graph.set_param(node.id, "server", "mysql://bob:FAKEpw35@old.test/x")
    box.begin_turn("x")
    box.handle(node.id)
    told = {s["name"]: s for s in _call(
        box, "get_node_type", type_id=own_type)["settings"]}["server"]
    assert told["label"] == f"Server, pwd: {mark('FAKEpw32')}"
    live, old, older = told["choices"]
    assert live == told["default"] == \
        f"mysql://bob:{mark('FAKEpw33')}@live.test/x"
    _call(box, "set_params", node="n1", params={"server": live})
    assert node.params["server"] == "mysql://bob:FAKEpw33@live.test/x"
    # two that differ in nothing but the password
    for choice, password in ((older, "FAKEpw35"), (old, "FAKEpw34")):
        _call(box, "set_params", node="n1", params={"server": choice})
        assert node.params["server"] == f"mysql://bob:{password}@old.test/x"
    out = _call(box, "set_params", node="n1", params={
        "server": "mysql://bob:<hidden>@old.test/x"})
    assert "must be one of" in out["error"] and "FAKE" not in out["error"]
    assert node.params["server"] == "mysql://bob:FAKEpw34@old.test/x"


def test_a_choice_of_a_step_whose_code_they_wrote(registry, stack):
    """A script written on the canvas goes by the name of flograph's own
    Python Script, and what it says of itself is still theirs."""
    box, graph, _ = _box(registry, stack)
    node = graph.add_node(registry.instantiate(SCRIPT))
    graph.set_code(node.id, THEIRS)
    assert node.forked and node.type_id == SCRIPT
    graph.set_param(node.id, "server", "mysql://bob:FAKEpw34@old.test/x")
    box.begin_turn("x")
    shown = _call(box, "get_node", node=box.handle(node.id))
    assert "FAKE" not in json.dumps(shown)
    server = {s["name"]: s for s in shown["settings"]}["server"]
    assert server["label"] == f"Server, pwd: {mark('FAKEpw32')}"
    out = _call(box, "set_params", node="n1",
                params={"server": server["choices"][0]})
    assert out["changed"] == ["server"]
    assert node.params["server"] == "mysql://bob:FAKEpw33@live.test/x"


@pytest.mark.parametrize("word, learned", [
    ("postgres", False), ("postgresql+psycopg", True)])
def test_a_library_nodes_code_can_be_edited(registry, stack, word, learned):
    """Its code is flograph's own, but a password that is used elsewhere in
    the flow is taken out of it like out of anything else."""
    box, graph, sent = _box(registry, stack)
    node, n = _sql(box, graph, registry, url=f"postgresql://bob:{word}@db/x")
    other = graph.add_node(registry.instantiate(HTTP))
    graph.set_param(other.id, "auth_pass", word)
    box.begin_turn("x")
    code = _call(box, "get_node_code", node=n)["code"]
    assert word in node.source and (mark(word) in code) is learned
    changed = code.replace('"label": "SQL Query"', '"label": "SQL Query 2"')
    assert changed != code
    out = _call(box, "write_node_code", node=n, code=changed)
    assert "error" not in out
    assert sent == [node.source.replace('"label": "SQL Query"',
                                        '"label": "SQL Query 2"')]


def test_an_ordinary_word_as_a_password_hides_nothing_else(registry, stack):
    box, graph, _ = _box(registry, stack)
    pdf = graph.add_node(registry.instantiate(PDF))
    graph.set_param(pdf.id, "password", "invoices")
    node, n = _sql(box, graph, registry, query="select * from invoices",
                   url="postgresql://postgres:postgres@localhost:5432/shop")
    shown = {s["type"]: s["settings"]
             for s in _call(box, "describe_flow")["nodes"]}
    assert shown[SQL]["query"] == "select * from invoices"
    assert shown[SQL]["url"] == \
        f"postgresql://postgres:{mark('postgres')}@localhost:5432/shop"
    _call(box, "set_params", node=n, params={
        "url": "postgresql://postgres:<hidden>@localhost:5432/crm"})
    assert node.params["url"] == \
        "postgresql://postgres:postgres@localhost:5432/crm"


def test_a_new_node_cannot_be_given_a_mask(registry, stack):
    box, graph, _ = _box(registry, stack)
    out = _call(box, "add_node", type_id=SQL, params={"url": MASKED_URL})
    assert "error" in out and not graph.nodes
    ok = _call(box, "add_node", type_id=SQL,
               params={"url": "${env:DATABASE_URL}"})
    assert ok["node"] and "error" not in ok


def test_code_keeps_its_passwords(registry, stack):
    box, graph, sent = _box(registry, stack)
    node = graph.add_node(registry.instantiate(SCRIPT))
    node.code_override = CODE
    box.begin_turn("x")
    box.handle(node.id)
    code = _call(box, "get_node_code", node="n1")["code"]
    assert "FAKE" not in code and 'f"Bearer {API_KEY}"' in code
    edited = code.replace('"default": 10', '"default": 99').replace(
        "@db/sales", "@db/hr")
    out = _call(box, "write_node_code", node="n1", code=edited)
    assert "error" not in out
    assert sent == [CODE.replace('"default": 10', '"default": 99').replace(
        "@db/sales", "@db/hr")]
    out = _call(box, "write_node_code", node="n1", code=code.replace(
        "return {", 'print("<hidden>")\n    return {'))
    assert "error" in out and len(sent) == 1


def test_a_load_error_does_not_quote_what_was_put_back(registry, stack):
    box, graph, sent = _box(registry, stack)
    node = graph.add_node(registry.instantiate(SCRIPT))
    node.code_override = CODE
    box.begin_turn("x")
    box.handle(node.id)
    code = _call(box, "get_node_code", node="n1")["code"]
    out = _call(box, "write_node_code", node="n1", code=code.replace(
        f'API_KEY = "{mark("FAKEkey5")}"',
        f'API_KEY = "{mark("FAKEkey5")}" oops'))
    assert "does not load" in out["error"] and "FAKE" not in out["error"]


def test_report_text_keeps_its_passwords(registry, stack):
    box, graph, _ = _box(registry, stack)
    body = "# Sales\n\nAPI key: FAKEkey26\n\nAll good.\n"
    graph.add_page(Page(id="p", title="R", kind="report", body=body))
    box.begin_turn("x")
    page = _call(box, "describe_flow")["pages"][0]["page"]
    shown = _call(box, "get_page", page=page)["markdown"]
    assert f"API key: {mark('FAKEkey26')}" in shown
    _call(box, "write_report", page=page,
          markdown=shown.replace("All good", "All bad"))
    assert graph.pages["p"].body == body.replace("All good", "All bad")
    out = _call(box, "write_report", page=page, append=True,
                markdown="Use <hidden>")
    assert "error" in out and "Use" not in graph.pages["p"].body


def test_a_hidden_column_is_not_written_over_either(registry, stack):
    privacy = Privacy(columns={"salary": ColumnRule(disc.HIDDEN)})
    box, graph, _ = _box(registry, stack, privacy=privacy)
    node, n = _sql(box, graph, registry,
                   query="select region\nfrom t\nwhere salary > 10")
    shown = _call(box, "describe_flow")["nodes"][0]["settings"]["query"]
    assert "salary" not in shown and "<column>" in shown
    _call(box, "set_params", node=n,
          params={"query": shown.replace("region", "region, city")})
    assert node.params["query"] == \
        "select region, city\nfrom t\nwhere salary > 10"
    out = _call(box, "set_params", node=n,
                params={"query": "select max(<column>) from t"})
    assert "error" in out and "salary" in node.params["query"]


# -- the receipt -------------------------------------------------------------------

def _receipt(content, level=disc.SCHEMA):
    entry = {"messages": [{"role": "tool", "content": content}]}
    return receipts.build([entry], [], Disclosure(level), destination="x",
                          local=False)


def test_the_receipt_counts_the_masks_and_does_not_say_never():
    made = _receipt(json.dumps({"node": "n1", "settings": {
        "url": MASKED_URL, "auth_pass": mark("FAKEpw2")}}))
    assert made.masked == 2
    said = " ".join(made.details())
    assert "Replaced with <hidden> in 2 places: passwords and keys" in said
    assert "may not be recognised" in said
    assert "Never sent" not in said and "never" not in said.lower()
    assert "none this time" in " ".join(_receipt("{}").details())


def test_the_receipt_does_not_count_flographs_own_words(registry, stack):
    box, graph, _ = _box(registry, stack)
    _node, n = _sql(box, graph, registry, query="select 1")
    refused = _call(box, "set_params", node=n, params={"url": "<hidden>"})
    assert "<hidden>" in refused["error"]
    assert _receipt(json.dumps(refused)).masked == 0
