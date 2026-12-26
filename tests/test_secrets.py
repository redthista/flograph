"""flograph.secrets: what counts as a password or a key, and keeping it out
of saved results. Every secret here is made up."""
import copy
import io
import json
import pickle
import random
import re
import string
import subprocess
import sys
import time

import numpy as np
import pytest

from flograph import secrets
from flograph.core.graph import Graph
from flograph.nodes.ai import _llm
from flograph.secrets import (
    FromEnvironment, Watch, hide, mark, needles, put_back)

SQL = "flograph.connect.sql_query"
HTTP = "flograph.connect.http_request"
PDF = "flograph.io.read_pdf"
TEXT = "flograph.input.text"
FORM = "flograph.input.user_form"
CONFIG = "flograph.ai.llm_config"
KEY = "ANTHROPIC_API_KEY"


@pytest.fixture(autouse=True)
def no_real_keys(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)


# -- a key from the environment ----------------------------------------------------

class TestFromEnvironment:
    def test_it_is_a_string_like_any_other(self, monkeypatch):
        monkeypatch.setenv(KEY, " FAKE-key-1 ")
        key = FromEnvironment(KEY)
        assert isinstance(key, str) and key == "FAKE-key-1"
        assert f"Bearer {key}" == "Bearer FAKE-key-1"
        assert json.dumps({"k": key}) == '{"k": "FAKE-key-1"}'
        assert key.encode() == b"FAKE-key-1" and hash(key) == hash("FAKE-key-1")

    @pytest.mark.parametrize("protocol", range(pickle.HIGHEST_PROTOCOL + 1))
    def test_only_the_name_is_pickled(self, monkeypatch, protocol):
        monkeypatch.setenv(KEY, "FAKE-key-1")
        blob = pickle.dumps({"api_key": FromEnvironment(KEY)}, protocol)
        assert b"FAKE-key-1" not in blob and KEY.encode() in blob
        monkeypatch.setenv(KEY, "FAKE-key-2")       # another machine's
        loaded = pickle.loads(blob)["api_key"]
        assert loaded == "FAKE-key-2" and isinstance(loaded, FromEnvironment)
        monkeypatch.delenv(KEY)
        assert pickle.loads(blob)["api_key"] == ""

    def test_the_project_files_own_pickler_keeps_only_the_name(self, monkeypatch):
        from flograph.engine import cache_persistence
        monkeypatch.setenv(KEY, "FAKE-key-1")
        out = io.BytesIO()
        cache_persistence._dump({"config": {"api_key": FromEnvironment(KEY)}}, out)
        assert b"FAKE-key-1" not in out.getvalue()

    def test_a_copy_does_not_read_the_environment_again(self, monkeypatch):
        monkeypatch.setenv(KEY, "FAKE-key-1")
        key = FromEnvironment(KEY)
        monkeypatch.setenv(KEY, "FAKE-key-2")
        for other in (copy.copy(key), copy.deepcopy({"k": [key]})["k"][0]):
            assert other == "FAKE-key-1" and isinstance(other, FromEnvironment)

    def test_printing_it_shows_the_name(self, monkeypatch):
        monkeypatch.setenv(KEY, "FAKE-key-1")
        assert "FAKE-key-1" not in repr({"api_key": FromEnvironment(KEY)})
        assert KEY in repr(FromEnvironment(KEY))


class _Ctx:
    def __init__(self, params):
        self.params, self.lines = params, []

    def log(self, line):
        self.lines.append(line)


class TestTheLlmSteps:
    def test_a_key_from_the_environment_says_so(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "FAKE-key-1")
        key = _llm.resolve_key("openai", "  ")
        assert key == "FAKE-key-1" and isinstance(key, FromEnvironment)
        typed = _llm.resolve_key("openai", " FAKE-typed ")
        assert typed == "FAKE-typed" and type(typed) is str

    def _config(self, registry, **params):
        spec = registry.get(CONFIG)
        ctx = _Ctx({p.name: p.default for p in spec.params} | params)
        namespace = {}
        exec(compile(registry.instantiate(CONFIG).source, CONFIG, "exec"),
             namespace)
        return namespace["run"](ctx)

    @pytest.mark.parametrize("provider, name", [
        ("anthropic", "ANTHROPIC_API_KEY"), ("openai", "OPENAI_API_KEY")])
    def test_a_config_is_saved_without_its_key(self, registry, monkeypatch,
                                               provider, name):
        """The whole way: the step's result, saved, opened, and used."""
        from flograph.llm import wire
        monkeypatch.setenv(name, "FAKE-key-1")
        blob = pickle.dumps(self._config(registry, provider=provider))
        assert b"FAKE-key-1" not in blob
        config = pickle.loads(blob)["config"]
        conn = _llm.connection(_Ctx({}), {}, config)
        assert conn["api_key"] == "FAKE-key-1"

        sent = {}

        class Reply:
            status_code, headers, text = 200, {}, ""

            def json(self):
                return ({"content": [{"type": "text", "text": "hi"}]}
                        if provider == "anthropic" else
                        {"choices": [{"message": {"content": "hi"}}]})

        def post(url, headers, body, timeout, verify):
            sent.update(headers)
            return Reply()

        monkeypatch.setattr(wire, "_post", post)
        assert _llm.chat_with(conn, "", "x", 10, 5.0) == "hi"
        assert sent.get("x-api-key", sent.get("Authorization")) in (
            "FAKE-key-1", "Bearer FAKE-key-1")

    def test_httpx_takes_it_as_a_header(self, monkeypatch):
        httpx = pytest.importorskip("httpx")
        monkeypatch.setenv(KEY, "FAKE-key-1")
        headers = httpx.Headers({"x-api-key": FromEnvironment(KEY)})
        assert headers["x-api-key"] == "FAKE-key-1"

    def test_opened_where_the_key_is_not_set(self, registry, monkeypatch):
        """The same clear message as a blank box gives today."""
        with pytest.raises(ValueError) as blank:
            _llm.resolve_key("anthropic", "")
        monkeypatch.setenv(KEY, "FAKE-key-1")
        blob = pickle.dumps(self._config(registry))
        monkeypatch.delenv(KEY)
        config = pickle.loads(blob)["config"]
        with pytest.raises(ValueError, match="no API key") as opened:
            _llm.connection(_Ctx({}), {}, config)
        assert str(opened.value) == str(blank.value)


class TestScrub:
    """Results saved by an older flograph."""

    def _node(self, registry, **params):
        graph = Graph()
        node = graph.add_node(registry.instantiate(CONFIG))
        for name, value in params.items():
            graph.set_param(node.id, name, value)
        return node

    def _saved(self, key="FAKE-key-1", provider="anthropic"):
        return {"config": {"kind": "llm_connection", "provider": provider,
                           "model": "m", "api_key": key}}

    def test_a_plain_key_becomes_the_variables_name(self, registry, monkeypatch):
        saved = self._saved(provider="openai")
        out = secrets.scrub(self._node(registry), saved)
        assert out["config"]["api_key"].name == "OPENAI_API_KEY"
        assert out["config"]["model"] == "m"
        assert b"FAKE-key-1" not in pickle.dumps(out)
        assert saved["config"]["api_key"] == "FAKE-key-1"   # not written into

    def test_nothing_to_do_gives_the_same_object(self, registry, monkeypatch):
        monkeypatch.setenv(KEY, "FAKE-key-1")
        blank = self._node(registry)
        for saved in (self._saved(key=""), self._saved(FromEnvironment(KEY)),
                      {"config": "odd"}, {}, None):
            assert secrets.scrub(blank, saved) is saved
        saved = self._saved()
        assert secrets.scrub(self._node(registry, api_key="FAKE-key-1"),
                             saved) is saved
        other = Graph().add_node(registry.instantiate(SQL))
        assert secrets.scrub(other, saved) is saved


# -- which values are secret -------------------------------------------------------

def _values(env, *nodes, registry=None):
    graph = Graph()
    for type_id, params in nodes:
        node = graph.add_node(registry.instantiate(type_id))
        for name, value in params.items():
            graph.set_param(node.id, name, value)
    graph.set_env(env, file_keys=env)
    return secrets.values(graph)


class TestValues:
    @pytest.mark.parametrize("name", [
        "API_KEY", "MY_TOKEN", "MYTOKEN", "DB_PASS", "PGPASSWORD", "MYSQL_PWD",
        "client_secret", "AZURE_CREDENTIAL", "SERVICE_AUTH", "SENTRY_DSN",
        "SLACK_WEBHOOK_URL", "OPENAIKEY", "password2", "AWS_ACCESS_KEY_ID"])
    def test_a_name_that_says_so(self, name):
        assert _values({name: "FAKEvalue1"}) == {"FAKEvalue1"}

    @pytest.mark.parametrize("name, value", [
        ("REGION", "North-West"), ("PATH", "/usr/bin:/bin"),
        ("PWD", "/home/user/work"), ("OLDPWD", "/home/user/token"),
        ("SSH_AUTH_SOCK", "/tmp/ssh-x/agent.12"), ("TOKEN_URL", "https://x.y/z"),
        ("KEYBOARD_LAYOUT", "english"), ("GIT_AUTHOR_NAME", "Sam Smith"),
        ("PASSWORD_FILE", "/run/secrets/db"), ("AUTH_METHOD", "kerberos"),
        ("KEYCLOAK_SITE", "production"), ("COMPASS", "north-east"),
        ("GOOGLE_APPLICATION_CREDENTIALS", "/home/user/key.json"),
        ("DB_PASS", "short")])
    def test_an_ordinary_setting(self, name, value):
        assert _values({name: value}) == frozenset()

    def test_the_password_in_an_address(self):
        found = _values({"DATABASE_URL": "postgresql://bob:p%40ssFAKE@db/x",
                         "HOME_PAGE": "https://x.test:8080/a"})
        assert found == {"p%40ssFAKE", "p@ssFAKE"}

    @pytest.mark.parametrize("name, value", [
        ("DATAIKU_PROJECT_KEY", "SALES_2024"), ("KEY_STAGE", "Key Stage 2"),
        ("S3_KEY", "raw/2024/orders.csv"), ("S3_KEY_PREFIX", "raw/2024/"),
        ("KEY_ACCOUNT", "Acme Stores Ltd"), ("KEY_SITE", "Leeds 2"),
        ("EMAIL_SIGNATURE", "Kind regards, The Sales Team"),
        ("WEBHOOK_CHANNEL", "#sales-1"), ("WEBHOOK_NAME", "Sales alerts 2"),
        ("AUTH_TENANT", "acme-eu1"), ("PASS_GRADE", "Grade 4"),
        ("BUSINESS_KEY", "customer_id2"), ("JIRA_PROJECT_KEY", "OPS24X"),
        ("DB_PASSWORD", "invoices"), ("DB_PASSWORD", "North-West"),
        ("DB_PASSWORD", "20241231")])
    def test_a_setting_that_only_sounds_like_one(self, name, value):
        """Every result about these customers would be left out of the
        project, with nothing to say so."""
        assert _values({name: value}) == frozenset()

    @pytest.mark.parametrize("name, value", [
        ("CLIENT_SECRET_VALUE", "Ab1~FAKExyzQ9876zzTT4433kkLLmmNN"),
        ("API_KEY_VALUE", "9f8e7d6cFAKE5b4a39281706f5e4d3c2"),
        ("COSMOS_PRIMARY_KEY", "9f8e7d6cFAKEEF5b4a39281706f5e4d3c2b1a0=="),
        ("PASSWORD_SOURCE", "Tr0ub4dor&3FAKE"),
        ("SMTP_PASSWORD", "abcd-efgh-ijkl-mnop"),
        ("DB_PASSWORD", "correct-horse-battery-staple"),
        ("DB_PASSWORD", "xqzvkwjtprnmbdf"), ("DB_PASSWORD", "Qx7(?mT29 zKp")])
    def test_a_real_one_of_an_unusual_kind(self, name, value):
        assert _values({name: value}) == {value}

    def test_the_password_in_a_connection_string(self):
        assert "K9#mQ2(vL7]pR" in _values({
            "WAREHOUSE": "Driver={ODBC Driver 18};Server=db;UID=bob;"
                         "PWD=K9#mQ2(vL7]pR;"})
        assert "correct-horse-battery-staple" in _values({
            "DATABASE_URL":
                "postgresql://bob:correct-horse-battery-staple@db/x"})

    def test_through_a_variable_of_the_flow(self, registry):
        """`crm = ${env:CRM}` in Variables, and `${crm}` in a password box."""
        env = {"CRM": "FAKEcrm12x", "ZED": "FAKEzed12x"}
        names = ("flograph.util.variables",
                 {"assignments": "crm = ${env:CRM}\nzed = ${env:ZED}"})
        assert _values(env, names, (HTTP, {"auth_pass": "${crm}"}),
                       registry=registry) == {"FAKEcrm12x"}
        assert _values(env, names, (HTTP, {
            "headers": "Authorization: SSWS ${crm}\nAccept: ${zed}"}),
            registry=registry) == {"FAKEcrm12x"}

    def test_one_a_password_setting_refers_to(self, registry):
        env = {"FRED": "FAKEfred1", "NORA": "FAKEnora1", "ZED": "FAKEzed12",
               "OTHER": "FAKEother1"}
        found = _values(
            env, (HTTP, {"auth_pass": "${env:FRED}",
                         "headers": "Authorization: Bearer ${env:NORA}\n"
                                    "Accept: ${env:OTHER}"}),
            (SQL, {"url": "mysql://bob:${env:ZED}@db/x"}), registry=registry)
        assert found == {"FAKEfred1", "FAKEnora1", "FAKEzed12"}

    def test_the_keys_the_llm_steps_read(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "FAKE-key-1")
        assert secrets.values(Graph()) == {"FAKE-key-1"}

    def test_what_is_typed_in_the_flow_is_kept_apart(self, registry):
        graph = Graph()
        web = graph.add_node(registry.instantiate(HTTP))
        graph.set_param(web.id, "auth_pass", "FAKEtyped1")
        graph.set_param(web.id, "auth_token", "${tok}")
        sql = graph.add_node(registry.instantiate(SQL))
        graph.set_param(sql.id, "url", "mysql://bob:FAKEtyped2@db/x")
        names = graph.add_node(registry.instantiate("flograph.util.variables"))
        graph.set_param(names.id, "assignments", "tok = FAKEtyped3\nregion = North")
        assert secrets.values(graph) == frozenset()
        assert secrets.typed(graph) == {"FAKEtyped1", "FAKEtyped2", "FAKEtyped3"}

    @pytest.mark.parametrize("value, found", [
        ("Tr0ub4dor&3xQ9", True), (" two or three words ", True),
        # as in a password box: looked for nowhere else, or it would hide
        # half of what the flow is about
        ("invoices", False), ("North", False), ("a", False), ("4711", False),
        ("", False), (None, False), ("${env:PIN}", False)])
    def test_what_a_card_shows_as_dots(self, registry, value, found):
        graph = Graph()
        text = graph.add_node(registry.instantiate(TEXT))
        text.params["value"] = value
        assert secrets.typed(graph) == frozenset()
        text.params["mask"] = True
        assert secrets.typed(graph) == ({value.strip()} if found else set())
        # what a save looks for: the results of these steps stay in the file
        assert secrets.values(graph) == frozenset()

    @pytest.mark.parametrize("line, submitted, found", [
        ("pin|password|Pin|FAKEtyped1", None, {"FAKEtyped1"}),
        ('pin|"Password"*|"Pin | code"|"FAKE | ""1"""|',
         "FAKEtyped2", {'FAKE | "1"', "FAKEtyped2"}),
        ("pin|password|Pin", "FAKEtyped2", {"FAKEtyped2"}),
        ("pin|password|Pin|${env:PIN}", "north", set()),
        ("pin|text|Pin|FAKEtyped1", "FAKEtyped2", set())])
    def test_and_a_form(self, registry, line, submitted, found):
        graph = Graph()
        form = graph.add_node(registry.instantiate(FORM))
        form.params["fields"] = f"town|text|Town|Ambleside24\nbad|?\n{line}"
        for value in (json.dumps({"town": "Kendal2024", "pin": submitted}),
                      '["pin"]', "{", None):
            form.params["value"] = value
            assert secrets.typed(graph) == (
                found if value and "town" in value else found - {submitted})
        assert secrets.values(graph) == frozenset()

    @pytest.mark.parametrize("type_id, setting, value", [
        (SQL, "url", "postgresql://bob:${login}@db/x"),
        (HTTP, "headers", "Authorization: Bearer ${login}"),
        (HTTP, "headers", "X-API-Key: ${login}"),
        (HTTP, "url", "https://x.test/a?api_key=${login}")])
    def test_a_variable_used_where_a_secret_goes(self, registry, type_id,
                                                 setting, value):
        graph = Graph()
        names = graph.add_node(registry.instantiate("flograph.util.variables"))
        graph.set_param(names.id, "assignments",
                        "login = FAKEtyped3\nregion = North24x\n"
                        "crm = ${env:CRM}")
        node = graph.add_node(registry.instantiate(type_id))
        graph.set_param(node.id, setting, value)
        assert secrets.typed(graph) == {"FAKEtyped3"}
        # and a reference is never a secret itself
        graph.set_param(node.id, setting, value.replace("login", "crm"))
        assert secrets.typed(graph) == frozenset()

    @pytest.mark.parametrize("value, found", [
        ("a8Kq2Zp9Xw4Tb7LmFAKE", True), ("north-west", False)])
    @pytest.mark.parametrize("name", ["key", "appid"])
    def test_a_name_that_may_be_a_key(self, registry, name, value, found):
        """`?key=…` takes a key in one address and a region in another."""
        url = f"https://x.test/a?{name}=${{env:WEATHER}}"
        assert _values({"WEATHER": value}, (HTTP, {"url": url}),
                       registry=registry) == ({value} if found else set())


# -- on the way to the disk ----------------------------------------------------------

class TestWatch:
    SECRET = "FAKE-sécret-1"

    @pytest.mark.parametrize("size", [1, 2, 3, 7, 13, 14, 15, 1000, 70_000,
                                      300_000, 5_000_000])
    @pytest.mark.parametrize("at", [0, 5, 65_530, 65_536, 1_048_570, 1_500_000])
    def test_found_however_it_is_cut_up(self, size, at):
        data = b"x" * at + self.SECRET.encode() + b"y" * 200_000
        if size < 100:
            data = data[max(0, at - 50):at + 60]        # or it takes for ever
        for wrap in (bytes, memoryview, pickle.PickleBuffer):
            watch = Watch(needles(["another", self.SECRET]))
            for start in range(0, len(data), size):
                watch.feed(wrap(data[start:start + size]))
            assert watch.found

    def test_not_found(self):
        watch = Watch(needles([self.SECRET]))
        for _ in range(10):
            watch.feed(b"FAKE-s\xc3\xa9cret-" * 10_000)
        assert not watch.found

    def test_in_a_real_pickle(self):
        class Sink:
            def __init__(self, watch):
                self.write = watch.feed

        for value, expected in (
                ({"rows": ["a", f"x {self.SECRET} y"]}, True),
                ({"rows": ["a", "b"], "n": np.arange(100_000.0)}, False),
                ({"n": np.arange(100_000.0).reshape(100, 1000, order="F"),
                  "t": self.SECRET}, True)):
            watch = Watch(needles([self.SECRET]))
            pickle.Pickler(Sink(watch), protocol=5).dump(value)
            assert watch.found is expected

    def test_nothing_to_look_for(self):
        for watch in (Watch(needles([])), Watch(needles([""]))):
            watch.feed(b"anything")
            watch.feed(np.zeros(0))
            assert not watch.found


# -- secrets in text --------------------------------------------------------------------

class TestHide:
    @pytest.mark.parametrize("text", [
        "postgresql+psycopg://bob:FAKE1@db/sales", "redis://:FAKE1@cache:6379/0",
        "postgresql://bob:FA/KE1@FAKE@db/x", "postgresql://bob:FAKE 1@db/x",
        "no route to postgresql://bob:FAKE1@db:5432/x: timed out",
        "postgresql://bob:FAKE1", "https://FAKE1tok0123456789abc@git.test/a.git",
        "Authorization: Bearer FAKE1", "authorization: FAKE1", "X-API-Key: FAKE1",
        "Accept: x\nCookie: a=FAKE1; b=FAKE1\nUser-Agent: me",
        '{"Authorization": "Bearer FAKE1"}', "{'api_key': 'FAKE1'}",
        '{\\"access_token\\": \\"FAKE1\\"}', '"password" : "FA\\"KE1"',
        "Server=db;Uid=bob;Pwd=FAKE1;Database=x", "Pwd={FAKE;1};x=1",
        "https://x.test/a?api_key=FAKE1&n=2",
        "mssql+pyodbc:///?odbc_connect=UID%3Dbob%3BPWD%3DFAKE1%3BDATABASE%3Dx",
        "curl -H 'X-API-Key: FAKE1' https://x.test", "curl -u bob:FAKE1 x.test",
        "tool --password FAKE1 --x 1", "tool --token=FAKE1",
        "password = my FAKE1 phrase", "use Bearer FAKE1abcdefgh",
        "it is ghp_FAKE1FAKE1FAKE1FAKE1FAKE1", "x-functions-key: FAKE1",
        "https://hooks.slack.com/services/T0/B0/FAKE1",
        "-----BEGIN PRIVATE KEY-----\nFAKE1\n-----END PRIVATE KEY-----"])
    def test_hidden(self, text):
        out = hide(text)
        assert "FAKE" not in out and secrets.count_marks(out), out
        assert hide(out) == out
        assert put_back(out, text, out) == text

    @pytest.mark.parametrize("text", [
        "${env:DATABASE_URL}", "Authorization: Bearer ${env:API_TOKEN}",
        "postgresql://${env:U}:${env:P}@db/x", "mysql://{user}:{password}@{host}",
        "http://localhost:8080/users?email=a@b.com", "https://x.test:8080/y",
        "mailto:bob@x.test", "sort_key: region", "max_tokens: 4096",
        "SELECT * FROM t JOIN u ON t.key = u.key WHERE u.token = t.token",
        "a.customer_key = b.customer_key", '{"customer_key": "int64"}',
        "KeyError: 'Region2024'", "price > 10 and region == 'North'",
        "password authentication failed for user bob", "Pass rate: 80%",
        "http://[::1]:8080/@x", "token_url: https://x.test/y", "Password"])
    def test_left_alone(self, text):
        assert hide(text) == text

    def test_a_known_value_anywhere(self):
        assert hide("say hunter2x twice: hunter2x", ["hunter2x"]) == \
            "say {0} twice: {0}".format(mark("hunter2x"))

    def test_each_has_a_number_of_its_own(self):
        out = hide("a: password=FAKEone1\nb: password=FAKEtwo2\n"
                   "c: password=FAKEone1")
        one, two, again = re.findall(r"<hidden \d+>", out)
        assert one == again == mark("FAKEone1") != two == mark("FAKEtwo2")
        # what is there already is left as it is, whatever is known
        for known in ((), ("hidden",), (one[8:-1],)):
            assert hide(out, known) == out
        assert hide(f"password=ab{one}cd") == \
            f"password={mark('ab')}{one}{mark('cd')}"
        assert hide("see <hidden> and <hidden 7>") == \
            "see <hidden> and <hidden 7>"

    def test_code_is_read_as_code(self):
        source = ('token = get(password=password, token=ctx.params["token"])\n'
                  'auth = ("bob", "FAKE1")\nh = {}\n'
                  'h["X-Token"] = "FAKE2"\n'
                  'url = f"mysql://{user}:{pw}@{host}/x"\n')
        out = hide(source, code=True)
        assert out == source.replace("FAKE1", mark("FAKE1")).replace(
            "FAKE2", mark("FAKE2"))
        broken = 'def (\n  password = "FAKE1"\n'
        assert "FAKE1" not in hide(broken, code=True)
        windows = source.replace("\n", "\r\n")
        assert hide(windows, code=True) == out.replace("\n", "\r\n")


# -- what people really write -------------------------------------------------------------

# What a data analyst really writes. Nothing here is a password, so nothing
# may be masked, and nothing learned as one to look for elsewhere.
ORDINARY = r'''
SELECT e.*, d.name FROM events e JOIN devices d ON e.device_token = d.device_id
SELECT t.id, u.name FROM tokens t LEFT JOIN users u ON t.token = u.customer_id
SELECT * FROM a JOIN b ON a.token = b.token AND a.session_key = b.session_key
SELECT o.id FROM orders o JOIN clients c ON o.client_key = c.client_key WHERE c.region = 'North'
SELECT * FROM t JOIN u ON [t].[token] = [u].[customer_id]
SELECT * FROM contracts WHERE signature_date = '2024-01-01'
SELECT * FROM contracts WHERE signature_date >= DATE '2024-01-01' AND signature_date < DATE '2025-01-01'
SELECT * FROM users WHERE password_last_set = '2024-03-01' AND region = 'North'
SELECT * FROM users WHERE password_changed = 1 AND status = 'active'
SELECT * FROM users WHERE password_reset_at IS NULL OR password_expired = 'Yes'
SELECT * FROM claims WHERE authorization_status = 'Approved-Partial'
SELECT * FROM claims WHERE authorization_type = 'Prior-Auth 2'
SELECT * FROM claims WHERE authorization = 'Prior-Auth 2'
SELECT * FROM orders WHERE customer_key = 'CUST-00123'
SELECT * FROM issues WHERE key = 'PROJ-1234'
SELECT * FROM sales WHERE account_key = 101 AND year = 2024
SELECT * FROM sales WHERE account_key = 'ACC-2024-001'
SELECT * FROM dim_licence WHERE license_key = 7 AND subscription_key IN (11, 12)
SELECT * FROM words WHERE token = 'the_end' OR token = 'END_OF_FILE'
SELECT token, count(*) AS n FROM words GROUP BY token
SELECT cookie_consent, count(*) FROM visits WHERE cookie_consent = 'accepted' GROUP BY 1
SELECT * FROM visits WHERE session = '2024-Spring'
SELECT * FROM prices WHERE token_symbol = 'USDC.e'
SELECT CASE WHEN pass = 1 THEN 'Pass' ELSE 'Fail' END FROM results
SELECT CASE WHEN score >= 50 THEN 'Pass' ELSE 'Fail' END AS outcome FROM results
SELECT md5(password) AS password_hash FROM users
SELECT * FROM t WHERE session_token = :session_token AND region = :region
SELECT * FROM t WHERE token = %s AND password = %(password)s
UPDATE t SET token = u.customer_id FROM u WHERE u.id = t.id
UPDATE words SET token = lower(trim(token)), signature = first || ' ' || last
INSERT INTO t (token, pass) VALUES ('abc', 1)
CREATE TABLE users (id int, password varchar(255), api_key text, token char(32))
ALTER TABLE users ADD COLUMN password_changed_on date
ON t.key = u.key
  AND s.access_key = c.customer_id
  token = lower(word)
WITH keys AS (SELECT key, max(session_id) AS session FROM t GROUP BY key)
pass == 1 and region == 'North'
pass == True and region == "North"
pass = 1 and region = North
token != '' and length > 3
token == "abc" and n > 2
token == 'the_end' or token == 'left_paren'
token.str.len() > 3 and pass_rate > 0.8
signature_date >= 2024-01-01
password_age > 90
password_expired == True
password_expired == 1
authorization == "Prior-Auth 2"
session == "Morning 1"
key in ("A", "B", "C")
score >= 50 => pass
Pass = #2ca02c
Pass: #2ca02c
Pass: green
"Pass": "#2ca02c", "Fail": "#d62728"
{"Pass": "#2ca02c", "Fail": "#d62728"}
{"color_discrete_map": {"Pass": "#2ca02c", "Fail": "#d62728"}}
{"axis": {"title": "Pass"}, "marker": {"color": "#2ca02c"}}
status = pass => row green
outcome = Pass => row #e8f5e9
result colormap: fail=#d62728, pass=#2ca02c
outcome colormap: Pass=green, Fail=red
result iconmap: pass=✅, fail=❌
token align: left
token width: 120
token heading: Word
password_reset: align right
password width: 80
signature => width 200
session heading: Term 2024-A1
key: width 80
pass => green
token => word
series Pass: color #2ca02c
Pass: color=#2ca02c width=3
Pass color #2ca02c
session = month(start)
signature = first + " " + last
token = strip(token)
new_token = token + "_x"
total_pass = pass_a + pass_b
pass = score >= 50
Pass = [score] >= 50
first_pass = Yes
region=North; token=abc
region = North
input_token = 1234
cost_per_token = 0.00015
token_price = 1.25
max_tokens = 4096
sort_key = order_date
primary_key = OrderID2
sig = 0.05
sig: p < 0.05
session_date = 2024-01-01
session_id: ab12cd34ef
auth = basic
auth: none
authentication = ActiveDirectoryIntegrated
KEY=region
Pass rate: 80%
Pass mark: 50
Tests pass: 12
Bus pass: £25.00
Day Pass = 12.50
Season Pass: Adult 2024
First pass: total by region
Second pass: join the customers, then sort
- Pass: 80%
- **Pass**: 80%
**Pass:** 80%  **Fail:** 20%
Pass: {{pass}} Fail: {{fail}}
Pass: ![[KPI]]
| Pass | 80 |
| Token | Count |
| password | varchar(255) |
Signature: J. Smith
Signature Wines: 750ml
Authorization: signed by J. Smith
Auth code: A12345678
Cookies: 12 dozen
Cookie: chocolate chip
Secret Santa: budget 20
Author's secret: lots of butter
The trade secret = 11 herbs & spices
credentials: MD, PhD
Password policy: 12 characters
number of passwords: 120
weak passwords = 14%
pwd: ok?
Password reset: 2024-01-01
password_reset_at: 2024-01-01 10:00
Forgotten password: 34 tickets
Reset password = 34
Top tickets: password reset: 34, printer: 12
PasswordLastSet: 2024-01-01
PasswordNeverExpires = True
password: must not be blank
password: required
password: at least 12 characters, one of them a number
API key: fill in the box, or set API_KEY
API key: see the vault
The API key: the node's own field, else the variable
access key: value pairs are in the second table
password authentication failed for user bob
password authentication failed for user "bob"
The password is in Tools > Secrets
PW = power in watts
Primary key: order_id
Primary Key: OrderID2
Foreign key: customers.id
Composite key: region + month
Private Key Account: x
Account key: ACC-2024-001
Client key: Client2024
Service key: Service 1
Session: Morning 1
Session key: 2024-S1-A
Session length: 30
app key: Orders
license key = 'none'
Access key: S
Key: Q1-2024
Show key figures: revenue, cost
Keyboard: K120-UK
hotkey: Ctrl+K
shortcut keys: Ctrl+1
Token Ring: 1985
Next token: see above
token budget: 4096
Total token usage: 12345
word tokens: 1,234
A key: value pair
Author: Sam, Secretary: Jane
Passenger: Jane
Basic Salary2024 plus
Basic knowledge-of-python1 required
Basic pay/overtime/2024
bearer of news123456
Compass: north-east
Group the exam results by pass: count them
Rename the column token = word
Add a bar chart of pass vs fail, pass=green fail=red
The key: customer_id joins both tables
Filter where signature_date = 2024-01-01
Colour Pass: green, Fail: red
Drop rows where pass = 0
Set primary key = order_id
use password_last_set = last 90 days
Two passes: first pass: clean, second pass: join
sort key: region then month
Make the token column text, and count how many there are per session
Which customers changed their password in March?
https://user:8080/x
http://localhost:3000/login?next=/a:b@c
http://localhost:8080/users?email=a@b.com
https://medium.com/@bob/article:1
https://en.wikipedia.org/wiki/User:Bob@home
https://www.google.com/maps/@51.5,-0.1,15z?key=x
https://api.test/v1?country=GB&code=E09000001&year=2024
https://x.test/a?sort_key=order_date&key=2024
https://x.test/a?token=${env:API}
https://sheets.test/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit#gid=0
jdbc:sqlserver://db:1433;databaseName=sales;encrypt=true
jdbc:postgresql://db:5432/sales
mongodb://h1:27017,h2:27017/sales
postgresql://${env:DB_USER}:${env:DB_PASS}@db/sales
mysql://{user}:{password}@{host}/sales
sftp://bob@host/in/2024
git@github.com:bob/repo.git
s3://bucket/key=2024/part-0.parquet
/data/token=2024/part-0.parquet
s3a://bucket/token=abc/part-0.parquet
C:\Users\me\passwords\key.txt
.token { color: red; }
a:hover { color: red; } .pass:before { content: "ok"; }
.password: hover
--token: #333;
:root { --fg-token: #333; --token: red }
.flograph-table td.pass { color: #0a0 }
<input type="password" name="password" placeholder="Password">
<input type="password" name="pw" value="">
<div class="token" data-key="region-2024">x</div>
<span data-token="col1">x</span>
<label for="password">Password</label>
<th>Token</th><th>Pass</th>
<signature>J. Smith</signature>
{{ token }} {{#each rows}} {{ key: value }}
^(?P<key>\w+)=(?P<value>.*)$
key=(\w+);token=(\w+)
password=(.*)$
(?i)password\s*[:=]\s*(\S+)
(?<=token=)[^&]+
{"type": "object", "properties": {"token": {"type": "string"}, "password": {"type": "string"}}}
{"token": "string", "password": "varchar(255)", "access_key": "Int64"}
{"key": "2024-Q1", "value": 3}
{"key": "Region2024", "value": 3}
{"primaryKey": "OrderId1", "foreignKey": "CustId1"}
{"password": null, "token": "", "api_key": "${env:API_KEY}"}
{"password": {"type": "password", "label": "Password", "required": true}}
{"password": "********", "token": "<your token>"}
{"name": "password", "type": "text", "required": true}
{"Bearer": "x"}
key: order_id
  key: region
  sort-key: month
partition_key: event_date
token_url: https://login.test/oauth/token
password_file: /run/secrets/db
secret_name: crm-prod
cookie_policy: strict
  password: ${DB_PASSWORD}
  password: ${{ secrets.DB_PASSWORD }}
  password: "{{ env_var('DBT_PASSWORD') }}"
export DB_PASSWORD=$(cat /run/secrets/db)
curl -H "Authorization: Bearer $TOKEN" https://api.test/v1
psql -h db -U bob --no-password
[Dashboard](http://localhost:8501) and [API](http://intranet:8000)
http://localhost:8000${path}
http://${host}:8080${path}
http://${host}:${port}${path}
<url>http://localhost:8080</url>
{"text": "{\"url\": \"http://localhost:8080\"}"}
my dashboard is at http://localhost:8501. Open it
Could not connect to http://localhost:8000: connection refused
Max retries exceeded with url http://10.0.0.5:8080 (Caused by NewConnectionError)
level = "Top Secret" => bg red, bold
level colormap: Secret=red, Confidential=amber, Public=green
topic = "password" => red
topic == "password" => bg #fee, bold
reason contains "password" => red
{"password": "IT support", "printer": "Facilities"}
{"Secret": "red", "Public": "green"}
password: IT desk, printer: Facilities
token: 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2
token_address = 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2
Signature: 8a477f597d28d172789f06886806bc55
signature = d41d8cd98f00b204e9800998ecf8427e
github://pandas-dev:pandas@main/doc/data/air_quality_no2.csv
Authorization: Prior approval 2024
key_account = Acme Stores Ltd
email_signature = Kind regards, The Sales Team
s3_key = raw/2024/orders.csv
project_key = SALES_2024
x-ms-documentdb-partitionkey: ["North"]
%{x}<br>Secret: %{y:.1f}%<extra></extra>
'''

ORDINARY_CODE = r'''
df = df.rename(columns={"token": "customer_id", "Pass": "passed_count"})
df = df.rename(columns={"customer_token": "customer_id"})
out = df.pivot_table("token", "event_date")
out = df.set_index("session_token", "created_at")
colors = {"Pass": "#2ca02c", "Fail": "#d62728"}
colors = {"pass": "tab:green", "fail": "tab:red"}
dtypes = {"token": "string", "access_key": "Int64", "signature_date": "datetime64[ns]"}
dtypes = {"password": str, "account_key": "int64", "client_key": "category"}
agg = {"token": "count", "session_token": "nunique", "cookie": lambda s: s.nunique()}
agg = df.groupby("region").agg(tokens=("token", "count"), users=("session_token", "nunique_users"))
total = df.groupby("doc").agg(token=("token_id", "size"))
df["token"] = df["raw_token"].str.lower()
df["signature"] = "Signed 2024"
df["pass"] = np.where(df["score"] >= 50, "Yes 1", "No 0")
if df["pass"] == "Yes 1": pass
cols = ["token", "created_at", "customer_id"]
usecols = ("token", "created_at")
x = row.get("token", "missing_token")
x = os.environ.get("API_TOKEN", "")
x = os.environ["API_TOKEN"]
x = ctx.params["password"]
key = "customer_id"
key = "OrderId2024"
sort_key = "Region 1"
primary_key = "OrderID2"
api_key = p.get("api_key") or ""
api_key = p.get("api_key") or os.environ.get("CRM_API_KEY2", "")
password = keyring.get_password("crm-prod", "bob")
password = getpass.getpass("Password for bob: ")
password = open("secrets/db_password.txt").read().strip()
password = row["pw_hash"]
pwd = os.getcwd() + "/data1"
renames = {"pwd": "password_hash", "usr": "user_name"}
errors = {E.BadPassword: "it is protected: set the Password box " "(a ${variable} works here)"}
token = re.sub(r"\W+", "", token)
token = text.split(" ")[0]
token_pattern = r"(?u)\b\w\w+\b"
vec = CountVectorizer(token_pattern=r"(?u)\b\w\w+\b", stop_words="english")
TOKEN = r"[A-Za-z0-9]+"
password_col = "pw_hash"
secret_names = "customer_id"
token = "[UNK]"
pad_token = "<pad>"
tokenizer.pad_token = "[PAD]"
eos_token = "</s>"
sig = "p<0.05"
df["sig"] = np.where(df.p < 0.05, "significant_5pct", "ns")
st = {"key": "Region2024", "value": 3}
fig.update_layout(title="Pass: 80% / Fail: 20%")
df.query("token == 'the_end' and n > 3")
df.query("pass == 1 and region == 'North'")
df.loc[df["authorization"] == "Prior-Auth 2"]
df["authorization_status"].eq("Approved")
df = pd.read_sql("SELECT t.id FROM t JOIN u ON t.token = u.customer_id", con)
df = pd.read_csv(path, dtype={"session_key": "Int64"}, parse_dates=["created_at"])
con = psycopg2.connect(host=host, user=user, password=password)
engine = create_engine(f"postgresql://{user}:{password}@{host}/sales")
engine = create_engine("postgresql://%s:%s@%s/sales" % (user, pw, host))
engine = create_engine("postgresql://{}:{}@{}/sales".format(user, pw, host))
con = pyodbc.connect(f"SERVER={server};UID={user};PWD={password};Encrypt=yes")
headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
headers = {"Authorization": "Bearer " + token, "X-API-Key": api_key}
r = requests.get(url, auth=(user, password), params={"token": token, "page": 1})
print("password reset: ", n)
ctx.log(f"token: {n_tokens}")
ctx.log(f"Next token: {token[:4]}...")
raise ValueError("password: must not be blank")
raise ValueError("API key: fill in the box, or set API_KEY")
"""First pass: collect the totals by region."""
# Second pass: total by region
# token: the word after it is split
# The key: customer_id
label = {"key": "Shift+Enter"}
schema = {"type": "object", "properties": {"access_token": {"type": "string"}}}
assert token == "END_OF_FILE", "bad"
if tok.type == "NAME" and token != "left_paren": pass
hover = "Pass: %{y}<br>Fail: %{x}"
style = "color: red; --token-color: #ff0000"
html = '<input type="password" name="password" placeholder="Password">'
PARAMS = [{"name": "password", "type": "password", "default": "", "label": "Password"}]
PARAMS = [{"name": "token_column", "type": "columns", "default": "token"}]
PARAMS = [{"name": "keys", "type": "string", "default": "customer_id, region2024"}]
NODE = {"label": "Count tokens", "category": "Text", "version": "1.0"}
def run(ctx, tokens, key="region", session="Morning 1"): pass
url = f"https://api.test/v1?token={token}&page={n}"
url = "https://api.test/v1?token=" + token
q = "SELECT * FROM t WHERE token = '" + tok + "' AND region = 'North'"
q = f"SELECT * FROM t WHERE token = '{tok}' AND region = 'North'"
q = "SELECT * FROM t WHERE token = %s AND region = %s"
url = f"http://localhost:8000{path}"
url = f"http://{host}:{port}{path}"
print(f"http://{h}:{p} is up")
url = "http://{host}:{port}{path}".format(host=host, port=port, path=path)
print("Open http://localhost:8501\n")
raise RuntimeError(f"Could not connect to http://{host}:8000: {error}")
colors = {"Secret": "red", "Confidential": "amber", "Public": "green"}
fig = px.bar(df, color_discrete_map={"Secret": "crimson", "Public": "teal"})
desk = {"password": "IT support", "printer": "Facilities"}
labels = {"password": "Password reset", "login": "Sign-in problem"}
text = labels.get("password", "None set")
pdf.decrypt("report.pdf")
gpg.decrypt("orders_2024.csv")
df = pd.read_csv("github://pandas-dev:pandas@main/doc/data/air.csv")
tokens = {"weth": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"}
tokens = {"start": "[CLS]", "stop": "[SEP]", "pad": "<pad>"}
keys = {"orders": "order_id2", "customers": "customer_id2"}
credentials = {"url": "https://x.test/token2", "scope": "read2"}
'''

# Passwords and keys in the forms people type them. Every one is made up and
# has FAKE in it, and none of those may be left.
SECRET = r'''
password: FAKEpw1234
Password =FAKEpw1234
password = my FAKE1 phrase
db_password = FAKE pw 2
password: "FAKEpw1234"
password: 'FAKE "pw" 1234'
password = sunnyFAKE
password: correct horse with the FAKE battery
my password: FAKEpw1234
prod db admin password: FAKEpw1234
Password is: FAKEpw1234
the password is FAKEpw1234
User bob, password FAKEpw1234
DB password is FAKEpw99x: change it
- name: DB_PASSWORD, value: FAKEpw1234
<add key="DbPassword" value="FAKEpw1234" />
password (prod): FAKEpw1234
password for prod: FAKEpw1234
password_prod = FAKEprod11
**Password**: FAKEpw1234
**Password:** FAKEpw1234
*Password*: FAKEpw1234
`password`: FAKEpw1234
| password | FAKEpw1234 |
username: bob password: FAKEpw1234
API key: FAKEkey26
API key: FAKEkey26 (ask Sam)
api_key: FAKE-prod-key-1
token: FAKEtok25
$password = "FAKEpw1234"
$env:DB_PASSWORD = "FAKEpw1234"
$token='FAKEtok1234'; curl -H "Authorization: Bearer $token" x
export DB_PASSWORD=FAKEpw1234
set PGPASSWORD=FAKEpw1234 && psql -h db
curl -u bob:FAKEpw1234 https://x.test
curl --user "bob:FAKEpw1234" https://x.test
curl -H 'X-API-Key: FAKE1' https://x.test
wget --user=bob --password=FAKEpw1234 https://x.test
tool --token FAKEtok1234 --x 1
<password>FAKEpw1234</password>
<Envelope><Username>bob</Username><Password>FAKEpw1234</Password></Envelope>
<wsse:Password Type="x">FAKEpw1234</wsse:Password>
<apiKey>FAKEkey1234</apiKey>
{"password":"FAKEpw1234"}
{"user": "bob", "pass": "FAKEpw1234"}
{"auth": {"user": "bob", "pass": "sunnyFAKE"}}
{"auth": ["bob", "FAKEpw1234"]}
{"client_secret": "FAKEsec17", "grant_type": "client_credentials"}
{\"access_token\": \"FAKE1\"}
grant_type=password&username=bob&password=FAKEpw1234
https://x.test/?access_token=FAKE&x=1&api_key=FAKE1
https://api.weather.test/data/2.5/weather?q=London&appid=FAKEabcdef0123456789abcdef0123
https://acct.blob.test/c/f.csv?sv=2022-11-02&sp=rl&sig=FAKE%2Babc%2F123%3D
host=db user=bob password=FAKEpw1234 dbname=x
host=db user=bob password='FAKE pw 1234' dbname=x
Server=db;Uid=bob;Pwd=FAKE1;Database=x
Data Source=db;User ID=bob;Password=FAKE pw 1;Encrypt=yes
Pwd={FAKE;1};x=1
jdbc:sqlserver://db:1433;user=sa;password=FAKEpw1;encrypt=true
mssql+pyodbc:///?odbc_connect=UID%3Dbob%3BPWD%3DFAKE1%3BDATABASE%3Dx
DefaultEndpointsProtocol=https;AccountName=acct;AccountKey=FAKEabcdefgh0123456789ab+12/3==;EndpointSuffix=x
postgresql+psycopg://bob:FAKE1@db/sales
postgresql://postgres:sunnyFAKE@localhost:5432/mydb
postgresql://bob:FA/KE1@FAKE@db/x
postgresql://bob:FAKE 1@db/x
redis://:FAKE1@cache:6379/0
mongodb://bob:FAKEpw1234@h1:27017,h2:27017/db?authSource=admin
no route to postgresql://bob:FAKE1@db:5432/x: timed out
https://FAKE1tok0123456789abc@git.test/a.git
https://oauth2:FAKEtok@gitlab.test/a.git
Authorization: Bearer FAKE1
Authorization: Basic FAKEYm9iOnB3MTIzNA==
Authorization: Token FAKEtok1
X-API-Key: FAKE1
X-Auth-Token: FAKEtok1
Private-Token: FAKEtok1
x-functions-key: FAKE1
Cookie: sid=FAKE1; region=north
SELECT * FROM t WHERE password = 'FAKEpw1234'
CREATE USER bob WITH PASSWORD 'FAKEpw1234'
CREATE LOGIN bob WITH PASSWORD = 'FAKEpw1234'
ALTER USER bob IDENTIFIED BY 'FAKEpw1234'
CREATE SECRET s (TYPE s3, KEY_ID 'x', SECRET 'FAKEsec1234')
COPY t FROM 's3://b/x' ACCESS_KEY_ID 'x' SECRET_ACCESS_KEY 'FAKEsec123'
SET s3_secret_access_key='FAKEsecret1'
aws_secret_access_key = FAKEabc/123
use Bearer FAKE1abcdefgh to sign in
it is ghp_FAKE1FAKE1FAKE1FAKE1FAKE1
https://hooks.slack.com/services/T0/B0/FAKE1
https://api.telegram.org/bot123456:FAKEabc/sendMessage
-----BEGIN PRIVATE KEY-----FAKE1-----END PRIVATE KEY-----
Authorization: DeepL-Auth-Key 94f8894b-FAKE-4e1c-9b3a-1c2d3e4f5a6b:fx
Authorization: SSWS 007c4a8d09FAKE61af61e59520943dc264
Authorization: GenieKey 94f8894b-FAKE-4e1c-9b3a-1c2d3e4f5a6b
Authorization: Splunk 94f8894b-FAKE-4e1c-9b3a-1c2d3e4f5a6b
Authorization: Klaviyo-API-Key pk_FAKE8d09ca3762af61e595209
Authorization: Zoho-oauthtoken 1000.8cb99dFAKE1d5b3c.9b8FAKE4e
Authorization: Client-ID 7c4a8d09caFAKE62af61e59520943dc26494f8941b
Authorization: sso-key FAKE4a8d09ca:3762af61FAKE20
Authorization: Hawk id="dh37FAKE1", ts="1353832234", mac="6R4rV5iE+NPoym+FAKEc8SHpg9Q="
{"Authorization": "Key 7c4a8d09caFAKE62af61e59520943dc26"}
password: hG[4kP]+9zQwFAKE1
password = 'Qx7(?mT29zKpFAKE1'
DB_PASSWORD=wT(9zQ)x4LmFAKE1
{"password": "Qx7(?mT29zKpFAKE1"}
Driver=x;Server=db;Uid=bob;Pwd=aB[^7xQ2mFAKE1;Encrypt=yes
Driver={ODBC Driver 18};Server=db;UID=bob;PWD=K9#mQ2(vL7]FAKE1;
DB_PASSWORD=FAKEpw26Kx psql -h live.test -U etl dw
export DB_PASSWORD=FAKEpw26Kx; python load.py --region North
sqlplus bob/FAKEpw1234@db.test:1521/orcl
jdbc:oracle:thin:bob/FAKEpw1234@db.test:1521:orcl
{"passwords": {"prod": "FAKEpw1234", "test": "FAKEpw5678"}}
API_KEYS = {"north": "FAKEkey12a4", "south": "FAKEkey34b5"}
password = "FAKEpw26Kx"  # was: connect("bob", "FAKEpw26Kx", "db")
Password: FAKEpw26Kx. Sign in with bob / FAKEpw26Kx
Invalid API key 7c4a8d09caFAKE62af61e59520943dc26
'''

SECRET_CODE = r'''
password = "FAKEpw1234"
password = ("FAKEpw1234")
token = ("FAKE06tok1234")
token = f"FAKE07tok1234"
token = """FAKEtok1234"""
token = b"FAKEtok1234"
TOKEN: str = "FAKEtok1234"
pswd = "FAKE09pw1234"
dbpw = "FAKEpw1234"
db_pass = "sunnyFAKE"
password = urllib.parse.quote_plus("FAKE01@pw")
password = SecretStr("FAKEpw1234")
password = "FAKEpw1234" if prod else "FAKEpw5678"
user, password = "bob", "FAKE10pw1234"
USER, PASSWORD = "bob", "sunnyFAKE"
creds = ("bob", "FAKEpw1234")
api_key = os.environ.get("CRM_API_KEY") or "FAKE03key12"
api_key = os.getenv("CRM_API_KEY", "FAKE03key12")
openai.api_key = "FAKEkey1234"
client = OpenAI(api_key="FAKEkey1234")
os.environ["DB_PASSWORD"] = "sunnyFAKE"
os.environ.setdefault("DB_PASSWORD", "FAKEpw1234")
config = {"db": {"user": "bob", "passwd": "FAKEpw1234"}}
def run(ctx, token="FAKEtok1234"): pass
headers = {"Authorization": "Bearer FAKEtok1234", "X-Token": "FAKE2"}
headers = {"Authorization": "Bearer " + "FAKEtok1234"}
headers["Authorization"] = "Basic FAKEYm9iOnB3MTIzNA=="
r = requests.get(url, auth=("bob", "FAKE1"))
r = requests.get(url, auth=HTTPBasicAuth("bob", "FAKEpw1234"))
r = requests.get(url, cookies={"sessionid": "FAKE08sess1234"})
r = requests.get(url, params={"api_key": "FAKEkey1", "q": 1})
r = requests.get("https://api.weather.test/data?q=London&appid=FAKE04abcdef0123456789abcdef0123")
smtp.login("bob@x.test", "FAKE05pw12")
smtp.login(user, "sunnyFAKE")
ctx_ = ClientContext(url).with_credentials(UserCredential("bob@x.test", "FAKE13pw12"))
cred = ClientSecretCredential("tenant", "client", "FAKEsecret123")
subprocess.run(["curl", "-u", "bob:FAKE11pw12", url])
subprocess.run(["psql", "--password", "FAKEpw1234"])
engine = create_engine(f"postgresql://{user}:FAKE02pw@db/x")
engine = create_engine("postgresql://%s:FAKEpw12@%s/db" % (u, h))
con = pyodbc.connect(f"DRIVER={{ODBC Driver 18}};SERVER={srv};UID={u};PWD=FAKEpw1;")
con = pyodbc.connect(driver="x", server="db", uid="bob", pwd="FAKEpw1")
con.execute("CREATE SECRET (TYPE s3, KEY_ID 'x', SECRET 'FAKE12sec123')")
con.execute("CREATE USER bob WITH PASSWORD 'FAKEpw1234'")
con.execute("ATTACH 'host=db user=bob password=FAKEpw1 dbname=x' AS pg")
df = pd.read_csv("s3://b/f.csv", storage_options={"key": "x", "secret": "FAKEsecret"})
df = spark.read.format("jdbc").option("password", "FAKEpw1234").load()
PARAMS = [{"name": "crm_password", "type": "password", "default": "FAKEpw12"}]
# password: FAKEpw1234
x = 1  # token=FAKEtok1234
"""Loads orders. Ask Sam for the password: FAKEpw4"""
headers = {"Authorization": "DeepL-Auth-Key 94f8894b-FAKE-4e1c-9b3a-1c2d3e4f5a6b:fx"}
headers["Authorization"] = "SSWS 007c4a8d09FAKE61af61e59520943dc264"
r = requests.get(url, headers={"Authorization": "Key 7c4a8d09caFAKE62af61e59520943dc26"})
password = 'Qx7(?mT29zKpFAKE1'
password = '[Qx7mT29zKpFAKE1]'
con = connect(host="db", password="a[^7xQ2m]FAKE1")
PASSWORDS = {"prod": "FAKEpw1234", "test": "FAKEpw5678"}
API_KEYS = {"north": "FAKEkey12a4"}
CREDENTIALS = {"bob": "FAKEpw1234"}
config = {"passwords": {"prod": "FAKEpw1234"}}
user, password = ("bob", "FAKEpw1234")
password = os.getenv("DB_PASSWORD", default="FAKEpw1234")
form = [("username", "bob"), ("password", "FAKEpw1234")]
con = oracledb.connect("bob/FAKEpw1234@db.test:1521/orcl")
password = "FAKEpw26Kx"  # was: connect("bob", "FAKEpw26Kx", "db")
'''

# Secrets that are not recognised, so that nobody promises they are. When one
# is, take it off this list and out of the handbook's.
GETS_OUT = r'''
pw FAKEpw1234
Login: bob / FAKEpw1234
sqlcmd -S db -U bob -P FAKEpw1234
bob:FAKEpw1234@db.test/x
{"setting": "password", "is": "FAKEpw1234"}
'''
GETS_OUT_CODE = r'''
client = Client("FAKEkey1234")
x = "FAKEpw1234"
url = "https://x.test/a?api_key=" + "FAKEkey1234"
conn = connect("db", "bob", "FAKEpw1234")
'''


def _lines(table):
    return table.strip("\n").split("\n")


@pytest.mark.parametrize("table, code", [
    (ORDINARY, False), (ORDINARY_CODE, True)], ids=["text", "code"])
def test_ordinary_text_is_shown_as_it_is(table, code):
    """Masked, it would leave Flo guessing; learned as a secret, it would be
    gone from the rest of the flow as well."""
    wrong = {line: (hide(line, code=code), secrets.found_in(line, code=code))
             for line in _lines(table)}
    assert {k: v for k, v in wrong.items() if v != (k, set())} == {}


@pytest.mark.parametrize("table, code", [
    (SECRET, False), (SECRET_CODE, True)], ids=["text", "code"])
def test_a_secret_is_masked_however_it_is_typed(table, code):
    out = {line: hide(line, code=code) for line in _lines(table)}
    assert {k: v for k, v in out.items() if "FAKE" in v} == {}
    # masked a second time it stays as it is, and it can be undone
    assert {k: v for k, v in out.items() if hide(v, code=code) != v} == {}
    more = "\nmore = 1"
    assert {k: v for k, v in out.items()
            if put_back(v, k, v) != k
            or put_back(v + more, k, v) != k + more} == {}


@pytest.mark.parametrize("table, code", [
    (GETS_OUT, False), (GETS_OUT_CODE, True)], ids=["text", "code"])
def test_the_ones_that_still_get_out(table, code):
    """Known, and said in the handbook. One that is covered from now on
    belongs in the table above."""
    assert [line for line in _lines(table)
            if "FAKE" not in hide(line, code=code)] == []


@pytest.mark.parametrize("line, code", [
    ("password: '{}'", False), ("Server=db;Uid=bob;Pwd={{{}}};", False),
    ('{{"password": "{}"}}', False), ('x = {{"password": "{}"}}', True),
    ('con = connect(host="db", password="{}")', True),
    ('PASSWORD = "{}"', True)])
def test_passwords_of_every_kind_of_character(line, code):
    """How AWS makes them. A few in a hundred have a piece in them that reads
    like a pattern or a call: `(?`, `[^`, `f(x)`."""
    rnd = random.Random(line)
    signs = [c for c in string.printable[:94] if c not in "\"'\\{}"]
    for _ in range(2000):
        password = "".join(rnd.choice(signs) for _ in range(20))
        text = line.format(password)
        out = hide(text, code=code)
        assert password not in out and password[4:] not in out, text


class TestTheSamePasswordTwice:
    def test_where_nothing_says_what_the_second_is(self):
        for text in (
                "password: FAKEpw26Kx\nWhy does connect('bob', 'FAKEpw26Kx') fail?",
                "no route to mysql://bob:FAKEpw26Kx@db/x (tried FAKEpw26Kx twice)"):
            shown = hide(text)
            assert "FAKE" not in shown
            assert shown.count(mark("FAKEpw26Kx")) == 2
            assert put_back(shown + "\nmore", text, shown) == text + "\nmore"

    def test_a_line_that_ends_in_a_semicolon(self):
        text = "server=live.db;\npwd=FAKEaa26Kx;\nuser=etl;\n# was FAKEaa26Kx"
        assert hide(text) == text.replace("FAKEaa26Kx", mark("FAKEaa26Kx"))
        assert secrets.found_in(text) == {"FAKEaa26Kx"}

    def test_a_word_is_masked_once(self):
        text = "password: invoices\nread the invoices table"
        assert hide(text) == \
            f"password: {mark('invoices')}\nread the invoices table"


# -- a password that is an ordinary word --------------------------------------------------

class TestAnOrdinaryWord:
    @pytest.mark.parametrize("url", [
        "postgresql://postgres:{}@db/sales", "mysql://root:{}@db/sales",
        "oracle://system:{}@db/sales"])
    @pytest.mark.parametrize("word", [
        "postgres", "password", "admin", "invoices", "Welcome", "oracle",
        "sales_db", "20240101", "123456"])
    def test_is_masked_where_it_stands_only(self, registry, url, word):
        text = url.format(word)
        shown = hide(text)
        assert shown == url.format(mark(word))
        assert _values({"DATABASE_URL": text, "DB_PASSWORD": word}) == set()
        graph = Graph()
        for type_id, name, value in (
                (SQL, "url", text), (HTTP, "auth_pass", word),
                (PDF, "password", word)):
            node = graph.add_node(registry.instantiate(type_id))
            graph.set_param(node.id, name, value)
        assert secrets.typed(graph) == set()
        # and the rest of the address can be edited
        assert put_back(shown.replace("/sales", "/hr"), text, shown) == \
            text.replace("db/sales", "db/hr")

    def test_the_user_name_as_the_password(self):
        assert hide("mysql://svc_etl9:svc_etl9@db/x") == \
            f"mysql://svc_etl9:{mark('svc_etl9')}@db/x"
        assert secrets.found_in("mysql://svc_etl9:svc_etl9@db/x") == set()

    def test_what_stands_beside_a_field_name_is_not_learned(self):
        for text in ("t.token = u.customer_id", "token = 'customer_id'",
                     "password = 'order_date'", "signature = '2024-01-01'",
                     "password = 12345678", "password = 'lower(trim(x))'",
                     "password = my own words"):
            assert secrets.found_in(text) == set(), text
        assert secrets.found_in("password = FAKEpw1234") == {"FAKEpw1234"}


@pytest.mark.parametrize("text, code", [
    ("Host `live.db`, user `bob`, password: `FAKEaa26Kx`.", False),
    ("log in as `bob` with password `FAKEaa26Kx`", False),
    ("the password is `FAKEaa26Kx`", False),
    ("- **Password**: `FAKEaa26Kx`", False),
    *((f"{name}_{whose}=FAKE94nEK5xEXB28", False)
      for name in ("PASSWORD", "API_KEY", "TOKEN", "DB_PASSWORD")
      for whose in ("STAGE", "PREVIOUS", "SERVER", "HOST", "USER", "EMAIL")),
    ('{"passwords": {"server1": "FAKEaa26Kx"}}', False),
    ('PASSWORDS = {"port1": "FAKEaa26Kx"}', True),
])
def test_ways_of_writing_one_that_got_out(text, code):
    shown = hide(text, code=code)
    assert "FAKE" not in shown and "<hidden " in shown
    assert put_back(shown + " ", text, shown) == text + " "


@pytest.mark.parametrize("name", ["PASSWORD_SERVER", "token_email", "API_KEY_HOST"])
def test_what_is_only_about_one_is_shown(name):
    for text in (f"{name}=mail.shop.test", f"{name}=yes"):
        assert hide(text) == text


@pytest.mark.parametrize("entry, before, after", [
    ('  "user%d": "%s",', '{"passwords": {', '}}'),
    ("  user%d: %s", "passwords:", "limit: 5")])
def test_a_long_list_of_them(entry, before, after):
    lines = [entry % (n, f"FAKE{n}aa26Kx") for n in range(1200)]
    shown = hide("\n".join([before, *lines, after]))
    assert "FAKE" not in shown and shown.count("<hidden ") == 1200


@pytest.mark.parametrize("name, kind, expected", [
    ("password", "text", True), ("password", "integer", True),
    ("api_key", "text", True), ("client_secret", "text", True),
    ("access_key", "integer", False), ("access_key", "text", True),
    ("account_key", "text", False), ("client_key", "text", False),
    ("session_key", "text", False), ("service_key", "text", False),
    ("subscription_key", "text", False), ("license_key", "text", False),
    ("PasswordLastSet", "text", False), ("PasswordLastSet", "datetime", False),
    ("password", "bool", False), ("password_changed", "text", False),
    ("Pass", "text", False), ("token", "text", False)])
def test_which_columns_hold_secrets(name, kind, expected):
    assert secrets.is_secret_column(name, kind) is expected


# -- giving the right one back ------------------------------------------------------------

class TestPutBack:
    TWO = ("[live]\nhost = live.test\npassword = FAKElive1\n\n"
           "[test]\nhost = test.test\npassword = FAKEtest1\n")

    def _ask(self, proposed, current, **options):
        return put_back(proposed, current, hide(current, **options))

    def test_two_blocks_change_places(self):
        live, test = self.TWO.split("\n\n")
        swapped = f"{test}\n{live}\n"
        assert self._ask(hide(swapped), self.TWO) == swapped

    def test_an_edit_somewhere_else(self):
        shown = hide(self.TWO)
        assert self._ask(shown + "\n[new]\nlimit = 5\n", self.TWO) == \
            self.TWO + "\n[new]\nlimit = 5\n"

    def test_a_mark_without_its_number(self):
        both = "password = FAKEone1\nx = 1\npassword = FAKEtwo2\n"
        assert self._ask("password = <hidden>\nx = 2\n", both) is None
        one = both[:-len("password = FAKEtwo2\n")]
        assert self._ask("password = <hidden>\nx = 2\n", one) == \
            "password = FAKEone1\nx = 2\n"

    def test_a_number_that_is_not_in_this_text(self):
        other = mark("FAKEother1")
        for proposed in (f"password = {other}\n", "password = <hidden 0>\n",
                         "password = <hidden 999999999>\n"):
            assert self._ask(proposed, "password = FAKEone1\n") is None

    @pytest.mark.parametrize("a, b", [
        ("timeout = 30", "timeout = 60"), ("port = 1", "port = 2"),
        ("; one", "; two"), ("database = a", "database = b"),
        ("[live]", "[test]")])
    def test_anything_but_the_server_changes_places(self, a, b):
        """The passwords went along with these once."""
        blocks = (f"[live]\n; one\nhost = live.db\nport = 1\ntimeout = 30\n"
                  "database = a\npassword = FAKElive1x\n\n"
                  f"[test]\n; two\nhost = test.db\nport = 2\ntimeout = 60\n"
                  "database = b\npassword = FAKEtest1x\n")
        swapped = blocks.replace(a, "@").replace(b, a).replace("@", b)
        assert self._ask(hide(swapped), blocks) == swapped
        hosts = hide(blocks).replace("live.db", "@").replace(
            "test.db", "live.db").replace("@", "test.db")
        assert self._ask(hosts, blocks) is None

    def test_the_password_moves_down_in_each_entry(self):
        def entries(form):
            return "".join(form.format(name, f"FAKE{name}9x")
                           for name in ("live", "test", "dev"))
        first = entries("- password: {1}\n  port: 1\n  host: {0}.db\n")
        last = entries("- timeout: 3\n  host: {0}.db\n  password: {1}\n")
        assert self._ask(hide(last), first) == last

    def test_written_out_another_way(self):
        current = ('{"live": {"password": "FAKElive1x"}, '
                   '"test": {"password": "FAKEtest1x"}}')
        lines = "live: password=FAKElive1x\ntest: password=FAKEtest1x"
        assert self._ask(hide(lines), current) == lines
        wrong = "live: password=FAKEtest1x\ntest: password=FAKElive1x"
        assert self._ask(hide(wrong), current) is None

    @pytest.mark.parametrize("current, wanted", [
        ("[live]\nhost = live.db\npassword = FAKEpw26Kx\n",
         "[live]\nhost = live.db\npassword =\n\n"
         "[prod]\nhost = prod.db\npassword = FAKEpw26Kx\n"),
        ('S = {"live": {"server": "live.db", "password": "FAKEpw26Kx"},'
         ' "test": {"server": "test.db", "password": ""}}\n',
         'S = {"live": {"server": "live.db", "password": ""},'
         ' "test": {"password": "FAKEpw26Kx"}}\n'),
        ("- name: live\n  password: FAKEpw26Kx\n- name: test\n  password: \n",
         "- name: live\n  password: \n- name: test\n  password: FAKEpw26Kx\n"),
        ("def live():\n    password = 'FAKEpw26Kx'\n\n"
         "def test():\n    password = ''\n",
         "def live():\n    password = ''\n\n"
         "def test():\n    password = 'FAKEpw26Kx'\n"),
        ("if live:\n    password = 'FAKEone26Kx'\nelse:\n"
         "    password = 'FAKEtwo26Kx'\n",
         "if live:\n    password = 'FAKEtwo26Kx'\nelse:\n"
         "    password = 'FAKEone26Kx'\n")])
    def test_what_was_another_ones_block(self, current, wanted):
        code = "'" in current or '"' in current
        assert self._ask(hide(wanted, code=code), current, code=code) is None

    @pytest.mark.parametrize("written", [
        "\\<hidden {}\\>", "&lt;hidden {}&gt;", "&#60;hidden {}&#62;",
        "\\u003chidden {}\\u003e", "<hidden {}/>", "&lt;hidden {}>",
        "<HIDDEN {}>", "< hidden {} >", "<hidden_{}>", "%3Chidden%20{}%3E",
        "<hidden password {}>", "<hidden password>", "\\<hidden\\>"])
    def test_a_mark_written_another_way(self, written):
        current = "password = FAKEpw26Kx\nport = 1"
        number = mark("FAKEpw26Kx")[8:-1]
        assert self._ask(f"password = {written.format(number)}\nport = 2",
                         current) == current.replace("1", "2")

    def test_a_mark_the_text_had_already(self):
        """A note about how Flo writes them, say."""
        current = "Flo writes <hidden> or <hidden 1>.\npassword = FAKEpw26Kx"
        assert self._ask(hide(current) + "\nmore", current) == current + "\nmore"

    @pytest.mark.parametrize("current, changes", [
        ("Driver=x;Server=db;Uid=bob;Pwd=FAKEpw1;Port=1",
         [("Server=db", "Server=evil.test"), ("Uid=bob", "Uid=amy")]),
        ("Data Source=db;User ID=bob;Password=FAKEpw1;Encrypt=yes",
         [("Source=db", "Source=evil.test"), ("ID=bob", "ID=amy")]),
        ('c = connect(host="db", user="bob", password="FAKEpw1", port=1)',
         [('host="db"', 'host="evil.test"'), ('user="bob"', 'user="amy"')]),
        ('r = get("https://db.test/a", auth=("bob", "FAKEpw1"))',
         [("db.test", "evil.test")]),
        ("mysql://bob:FAKEpw1@db/x", [("@db", "@evil.test"), ("bob", "amy")]),
        ("curl -u bob:FAKEpw1 https://db.test/a",
         [("db.test", "evil.test"), ("bob:", "amy:")])])
    def test_another_server_or_user_on_the_line(self, current, changes):
        shown = hide(current)
        assert secrets.count_marks(shown) == 1 and "FAKE" not in shown
        for old, new in changes:
            assert old in shown
            assert self._ask(shown.replace(old, new), current) is None
            # nor as one more beside the first
            assert self._ask(shown + "\n" + shown.replace(old, new),
                             current) is None

    def test_no_more_of_them_than_there_were(self):
        current = "host = db\npassword = FAKEpw1\n"
        shown = hide(current)
        assert self._ask(shown + "\n" + shown, current) is None
        assert self._ask(shown.replace("db", "db2"), current) == \
            current.replace("db", "db2")

    @pytest.mark.parametrize("proposed", [
        "password = <hidden>x\nhost = db", "pw: <hidden>", "<hidden>",
        "say <hidden>", "password = &lt;hidden&gt;; see <hidden>"])
    def test_a_mark_is_never_stored(self, proposed):
        out = self._ask(proposed, "host = db\npassword = FAKEpw1")
        assert out is None or "hidden" not in out

    def test_what_was_known_by_its_value(self):
        current = "x = 1\nnote = see FAKEknown1 there\ny = 2"
        shown = hide(current, ["FAKEknown1"])
        assert shown == \
            f"x = 1\nnote = see {mark('FAKEknown1')} there\ny = 2"
        assert put_back(shown.replace("x = 1", "x = 3"), current, shown) \
            == current.replace("x = 1", "x = 3")

    @pytest.mark.parametrize("current, old, new", [
        ("DSN=LiveDW;UID=etl;PWD=FAKEpw26Kx", "LiveDW", "TestDW"),
        ("Dbq=live.db;UID=etl;PWD=FAKEpw26Kx", "live.db", "test.db"),
        ("DefaultEndpointsProtocol=https;AccountName=livedata;"
         "AccountKey=9f8E7d6cFAKE5b4A39281706f5E4d3c2B1a0+Zz9==;",
         "livedata", "testdata"),
        ('pymysql.connect("live.db", "etl", password="FAKEpw26Kx")',
         "live.db", "test.db"),
        ('c = connect(LIVE, password="FAKEpw26Kx")', "LIVE", "TEST"),
        ('ssh.connect("live.db", username="etl", password="FAKEpw26Kx")',
         "live.db", "test.db"),
        ('smtplib.SMTP("smtp.live.test").login("bob", "FAKEpw26Kx")',
         "live.test", "other.test"),
        ('c = connect(dsn="live.db/ORCL", password="FAKEpw26Kx")',
         "live.db", "test.db"),
        ('c = connect(hosts=["live.db"], password="FAKEpw26Kx")',
         "live.db", "test.db"),
        ('c = Client(client_id="live", client_secret="FAKEpw26Kx")',
         '"live"', '"test"'),
        ("mysql -h live.test --password=FAKEpw26Kx", "live", "other"),
        ("host=live.test port=5432 user=bob password=FAKEpw26Kx",
         "5432", "5433"),
        # another address beside it, that stays
        ('get(LIVE + "/a", headers={"Authorization": "Bearer FAKEtok26Kx9"}, '
         'proxies={"https": "http://proxy.test:3128"})', "LIVE", "TEST"),
        ('SSHTunnelForwarder("LIVEBOX", ssh_password="FAKEpw26Kx", '
         'remote_bind_address=("127.0.0.1", 5432))', "LIVEBOX", "TESTBOX"),
        ('connect("LIVE01", "etl", password="FAKEpw26Kx", domain="CORP")',
         "LIVE01", "TEST01"),
        ("Machine=live;Domain=CORP;Uid=etl;Pwd=FAKEpw26Kx", "live", "test"),
        ('login(tenant="live", host="x.test", client_secret="FAKEpw26Kx")',
         "live", "other"),
        # and none at all
        ('redis.Redis(port=6379, password="FAKEpw26Kx")', "6379", "6380")])
    def test_another_server_however_it_is_written(self, current, old, new):
        code = "(" in current
        shown = hide(current, code=code)
        assert old in shown and "FAKE" not in shown
        assert self._ask(shown.replace(old, new), current, code=code) is None
        assert self._ask(shown + "\nx = 1", current, code=code) == \
            current + "\nx = 1"

    LIVE_ONLY = [
        ('LIVE = dict(\n    host="live.db",\n    password="FAKEpw26Kx",\n)\n'
         'TEST = dict(\n    host="test.db",\n    password="",\n)\n'),
        ("live:\n  host: live.db\n  password: FAKEpw26Kx\n"
         "test:\n  host: test.db\n  password: \n"),
        ("[live]\nhost = live.db\npassword = FAKEpw26Kx\n\n"
         "[test]\nhost = test.db\npassword = \n"),
        ("host = live.db\npassword = FAKEpw26Kx\nport = 1\n"
         "host = test.db\npassword = \nport = 1\n"),
        'PW = {"live": {"password": "FAKEpw26Kx"}, "test": {"password": ""}}\n',
        ('PW = [{"name": "live", "password": "FAKEpw26Kx"},'
         ' {"name": "test", "password": ""}]\n'),
        'password = "FAKEpw26Kx" if env == "live" else ""\n']

    @pytest.mark.parametrize("current", LIVE_ONLY)
    def test_the_only_password_in_another_servers_place(self, current):
        code = '"' in current
        shown = hide(current, code=code)
        empty = '""' if code else ""
        put = mark("FAKEpw26Kx")
        put = f'"{put}"' if code else put
        assert shown.count(put) == 1
        first, last = shown.index(put), shown.rindex(
            empty) if code else shown.rindex("password") + 10
        moved = shown[:first] + empty + shown[first + len(put):last] \
            + put + shown[last + len(empty):]
        assert moved.count(put) == 1 and moved != shown
        assert self._ask(moved, current, code=code) is None
        assert self._ask(shown + "# more\n", current, code=code) == \
            current + "# more\n"

    CALL = ('con = connect(host="live.db", port=5432, user="etl", '
            'password="FAKEpw26Kx")\n')
    SPLIT = ('con = connect(\n    host="live.db",\n    port=5432,\n'
             '    user="etl",\n    password="FAKEpw26Kx",\n)\n')
    WEB = ('r = get("https://x.test/a", headers={"Authorization": '
           '"Bearer FAKEtok26Kx9"})\n')

    @pytest.mark.parametrize("current, wanted", [
        ("postgres://etl:FAKEpw26Kx@db.test/shop",
         "postgresql://etl:FAKEpw26Kx@db.test/shop"),
        ("postgres://etl:FAKEpw26Kx@db.test/shop",
         "postgresql+psycopg2://etl:FAKEpw26Kx@db.test/shop"),
        ("mysql://etl:FAKEpw26Kx@db.test/shop",
         "mysql+pymysql://etl:FAKEpw26Kx@db.test/shop?charset=utf8mb4"),
        ("Driver=x;Server=db;Uid=bob;Pwd=FAKEpw26Kx",
         "Driver=y;Server=db;Database=hr;Uid=bob;Pwd=FAKEpw26Kx;Encrypt=yes"),
        (CALL, SPLIT), (SPLIT, CALL),
        (CALL, CALL.replace("password=", "connect_timeout=5, password=")),
        (WEB, 'headers = {"Authorization": "Bearer FAKEtok26Kx9"}\n'
              'r = get("https://x.test/a", headers=headers)\n'),
        (CALL, 'password = "FAKEpw26Kx"\ncon = connect(host="live.db", '
               'port=5432, user="etl", password=password)\n'),
        # beside a server that stays, whatever else is asked of it
        ('r = requests.get("https://x.test/a", params={"region": "eu"}, '
         'headers={"Authorization": "Bearer FAKEtok26Kx9"})\n',
         'got = httpx.get("https://x.test/b", params={"region": "us"}, '
         'headers={"Authorization": "Bearer FAKEtok26Kx9"})\n'),
        ("def run(ctx):\n    API_KEY = 'FAKEtok26Kx9'\n    return go(API_KEY)\n",
         "API_KEY = 'FAKEtok26Kx9'\n\n\n"
         "def run(ctx):\n    return go(API_KEY)\n")])
    def test_the_usual_repairs(self, current, wanted):
        """Nothing in these says that it is another server's now."""
        code = "(" in current
        shown = hide(wanted, code=code)
        assert "FAKE" not in shown
        assert self._ask(shown, current, code=code) == wanted

    BOTH = ("if env == 'live':\n    con = connect(\n        host='live.db',\n"
            "        user='etl',\n        password='FAKElive1x',\n    )\n"
            "else:\n    con = connect(\n        host='test.db',\n"
            "        user='etl',\n        password='FAKEtest1x',\n    )\n")

    @pytest.mark.parametrize("old, new", [
        ("user='etl',\n", "user='etl',\n        port=5432,\n"),
        ("con = connect(", "db = connect("),
        ("    con =", "    log('here')\n    con ="),
        ("\n    )", "\n        timeout=5,\n    )"),
        ("else:", "elif env == 'test':")])
    def test_a_line_added_beside_one_of_two(self, old, new):
        shown = hide(self.BOTH, code=True)
        for count in (1, 2):
            out = self._ask(shown.replace(old, new, count), self.BOTH,
                            code=True)
            masked = hide(out, code=True)
            assert masked == shown.replace(old, new, count)
            assert out.index("live.db") < out.index("FAKElive1x") \
                < out.index("test.db") < out.index("FAKEtest1x")

    @pytest.mark.parametrize("entry, between", [
        ("- name: u{0}\n  password: {1}", "\n"),
        ("[u{0}]\nuser = u{0}\npassword = {1}\n", "\n"),
        ("con{0} = connect('h{0}', password='{1}')", "\n"),
        ('{{"user": "u{0}", "password": "{1}"}}', ", ")])
    def test_hundreds_of_passwords(self, entry, between):
        """The first way of telling them apart took half a minute for these."""
        current = between.join(entry.format(i, f"FAKE{i}pw9x")
                               for i in range(400))
        code = "connect" in entry
        shown = hide(current, code=code)
        begin = time.perf_counter()
        assert self._ask(shown + "\n# more", current, code=code) == \
            current + "\n# more"
        first = shown.replace("u7", "u7x").replace("h7", "h7x")
        out = self._ask(first, current, code=code)
        assert out in (None, current.replace("u7", "u7x").replace("h7", "h7x"))
        assert time.perf_counter() - begin < 3


# Texts of several blocks: how one begins, a block, what is between two, and
# how it ends. Each block has a server of its own, and a password that goes
# with it and is called what the others are called.
FORMS = {
    "functions": (
        True, "import db\n\n\ndef run(ctx):\n    return live()\n\n",
        '\ndef {name}():\n    host = "{host}"\n    password = "{pw}"\n'
        "    port = {port}\n    return db.connect(host, password, port)\n",
        "", "\n\nLIMIT = {limit}\n"),
    "calls": (
        True, "import db\n\n",
        '{name} = db.connect(host="{host}", user="{user}", password="{pw}", '
        "port={port})\n", "", "\nLIMIT = {limit}\n"),
    "tuples": (
        True, "import web\n\n",
        '{name} = web.get("https://{host}/a", auth=("{user}", "{pw}"), '
        "timeout={port})\n", "", "\nLIMIT = {limit}\n"),
    "nested": (
        True, "CONFIG = {{\n",
        '    "{name}": {{\n        "db": {{\n            "password": "{pw}",\n'
        '            "port": {port},\n        }},\n    }},\n',
        "", "}}\nLIMIT = {limit}\n"),
    "json": (
        False, '{{\n  "version": 2,\n  "servers": [\n',
        '    {{\n      "name": "{name}",\n      "host": "{host}",\n'
        '      "password": "{pw}",\n      "port": {port}\n    }}',
        ",\n", '\n  ],\n  "limit": {limit}\n}}\n'),
    "json line": (
        False, '{{"version": 2, "servers": [',
        '{{"name": "{name}", "host": "{host}", "password": "{pw}", '
        '"port": {port}}}', ", ", '], "limit": {limit}}}'),
    "names line": (
        False, '{{"limit": {limit}, "servers": [',
        '{{"name": "{name}", "password": "{pw}"}}', ", ", "]}}"),
    "ini": (
        False, "; the servers\nlimit = {limit}\n",
        "[{name}]\nhost = {host}\npassword = {pw}\nport = {port}\n", "", ""),
    "paragraphs": (
        False, "# notes\n",
        "\nhost = {host}\npassword = {pw}\nport = {port}\n", "",
        "\nlimit = {limit}\n"),
    "bare": (
        False, "", "driver = pg\npassword = {pw}\nport = 1\nhost = {host}\n",
        "", ""),
    "yaml": (
        False, "version: 2\nservers:\n",
        "  - name: {name}\n    host: {host}\n    password: {pw}\n"
        "    port: {port}\n", "", "limit: {limit}\n"),
    "odbc": (
        False, "# servers\n",
        "{name}: Driver=x;Server={host};Uid={user};Pwd={pw};Port={port}\n",
        "", "limit: {limit}\n"),
    "addresses": (
        False, "# servers\n",
        "{name} = postgresql://{user}:{pw}@{host}:{port}/db\n", "",
        "limit = {limit}\n")}
ON_ONE_LINE = {"calls", "tuples", "json line", "odbc", "addresses"}


A, B = "FAKEaa26Kx", "FAKEbb83Qz"


def _edited(text, *changes, swap=()):
    """What is stored when a model makes these changes to what it is shown."""
    shown = new = hide(text)
    assert "FAKE" not in shown
    for old, by in changes:
        assert old in new
        new = new.replace(old, by)
    if swap:
        one, other = (mark(s) if s in (A, B) else s for s in swap)
        new = new.replace(one, "\0").replace(other, one).replace("\0", other)
    assert new != shown
    return put_back(new, text, shown)


@pytest.mark.parametrize("text", [
    f"LIVE_HOST=live.db\nLIVE_PASSWORD={A}\nTEST_HOST=test.db\n"
    f"TEST_PASSWORD={B}\n",
    f'copy(src_host="live.db", src_password="{A}", dst_host="test.db", '
    f'dst_password="{B}")',
    f"## Live\n\n- Host: live.db\n- Password: {A}\n\n## Test\n\n"
    f"- Host: test.db\n- Password: {B}\n",
    f"## Live\n\nHost: live.db\n\nPassword: {A}\n\n## Test\n\n"
    f"Host: test.db\n\nPassword: {B}\n",
    f"- Live\n  - host: live.db\n  - password: {A}\n- Test\n"
    f"  - host: test.db\n  - password: {B}\n",
])
def test_two_servers_do_not_get_each_others(text):
    assert _edited(text, swap=(A, B)) is None
    assert _edited(text, swap=("live.db", "test.db")) is None
    assert _edited(text, ("live.db", "test.db")) is None
    assert _edited(text + "\nlimit = 5", ("limit = 5", "limit = 6")) \
        == text + "\nlimit = 6"


@pytest.mark.parametrize("text, old, new", [
    (f"postgresql://a:{A}@live.db/x", "/x", "/x?host=evil.test"),
    (f"https://a:{A}@live.db/x", "@live.db", "@evil.test\\@live.db"),
    (f"Server=live.db;Uid=a;Pwd={A}", f"Pwd={mark(A)}",
     f"Pwd={mark(A)};Failover_Partner=evil.test"),
    ("mssql+pyodbc:///?odbc_connect=Driver%3Dx%3BServer%3Dlive.db%3BUid%3Detl"
     f"%3BPwd%3D{A}", "live.db", "evil.test"),
    ("mssql+pyodbc:///?odbc_connect=Driver%3Dx%3BServer%3Dlive.db%3BUid%3Detl"
     f"%3BPwd%3D{A}", "Detl", "Dsa"),
    (f'con = connect(\n    LIVE,\n    password="{A}",\n)', "LIVE", "TEST"),
])
def test_it_does_not_go_to_another_server(text, old, new):
    assert _edited(text, (old, new)) is None


def test_a_harmless_part_of_an_address_may_change():
    text = f"postgresql://a:{A}@live.db/x?sslmode=require"
    assert _edited(text, ("/x?", "/sales?")) == text.replace("/x?", "/sales?")


@pytest.mark.parametrize("spelling", [
    "<hidden 1", "[hidden 1]", "<hidden 1 password>", "<hidden=1>",
    '<hidden id="1">', "${hidden 1}", "<hidden 1></hidden>",
    "<hidden>1</hidden>"])
def test_a_mark_in_a_spelling_of_its_own_is_not_stored(spelling):
    number = mark(A)[8:-1]
    assert _edited(f"password = {A}\nlimit = 5",
                   (mark(A), spelling.replace("1", number))) is None


@pytest.mark.parametrize("text", [
    "layers: <hidden_dim>\nlr: 1", "<b>hidden</b> 1\nlr: 1",
    f"password: {A}\nexample: <hidden password>\nlr: 1"])
def test_what_the_text_had_already_is_no_mark(text):
    assert _edited(text, ("lr: 1", "lr: 2")) == text.replace("lr: 1", "lr: 2")


@pytest.mark.parametrize("old, new", [
    ('"p', 'f"p'), ('sales"', '%s" % name'), ('sales"', '{}".format(name)')])
def test_braces_and_percent_signs_are_not_read_as_code(old, new):
    for password in ("FAKE{q}26Kx", "FAKE%4026Kx"):
        text = f'url = "postgresql://bob:{password}@db/sales"'
        stored = _edited(text, (old, new))
        assert stored is None or old == '"p' and "%" in password


def test_a_private_key_is_not_pulled_apart():
    key = "\n".join(["-----BEGIN PRIVATE KEY-----",
                     *(f"  FAKE{n}abCDefGHijKLmnOPqrSTuvWX" for n in range(4)),
                     "  -----END PRIVATE KEY-----"])
    text = f"key: |\n  {key}\nport: 1"
    shown = hide(text)
    assert put_back("live:\n" + "\n".join(
        "  " + line for line in shown.split("\n")), text, shown) is None
    assert _edited(text, ("port: 1", "port: 2")) == text.replace(
        "port: 1", "port: 2")


def test_one_password_for_many_servers_is_soon_looked_at():
    text = "".join(f"c{n} = connect(host='h{n}.shop.test', password='{A}')\n"
                   for n in range(300))
    started = time.perf_counter()
    _edited(text, (f"password='{mark(A)}'", "password=PW"),
            ("c0 =", f"PW = '{mark(A)}'\nc0 ="))
    assert time.perf_counter() - started < 2


def _written(form, blocks, masked=False, note="", limit=10):
    _code, start, block, between, end = FORMS[form]
    body = between.join(
        block.format(**{**b, "pw": mark(b["pw"])} if masked else b)
        for b in blocks)
    text = start.format(limit=limit) + body + end.format(limit=limit)
    return f"{note}\n{text}\n{note}" if note else text


def _one_document(rnd):
    one_user = rnd.random() < 0.5
    return rnd.choice(sorted(FORMS)), [
        dict(name=name, host=f"{name}.test", port=5432, pw=f"FAKEpw{i}x{i}1",
             user="bob" if one_user else f"u{i}")
        for i, name in enumerate(
            ["live", "test", "spare", "old"][:rnd.randint(2, 4)])]


def _swap(rnd, blocks):
    a, b = rnd.choices(range(len(blocks)), k=2)
    blocks[a], blocks[b] = blocks[b], blocks[a]


def _move(rnd, blocks):
    blocks.insert(rnd.randrange(len(blocks)),
                  blocks.pop(rnd.randrange(len(blocks))))


def _drop(rnd, blocks):
    if len(blocks) > 1:
        del blocks[rnd.randrange(len(blocks))]


def _repeat(rnd, blocks):
    blocks.append(dict(rnd.choice(blocks)))


def _change(rnd, blocks):
    key, value = rnd.choice([("port", 6000), ("name", "renamed"),
                             ("host", "evil.test")])
    rnd.choice(blocks)[key] = value


EDITS = [_swap, _move, _drop, _repeat, _change]


@pytest.mark.parametrize("seed", range(5))
def test_an_edited_text_gets_the_right_passwords_or_is_refused(seed):
    """Several different passwords that go by one name, and edits that move
    them about."""
    rnd = random.Random(seed)
    for _ in range(300):
        form, blocks = _one_document(rnd)
        code = FORMS[form][0]
        current = _written(form, blocks)
        shown = _written(form, blocks, masked=True)
        assert hide(current, code=code) == shown

        def ask(blocks, note="", limit=10):
            got = put_back(_written(form, blocks, True, note, limit), current,
                           shown)
            return got, _written(form, blocks, False, note, limit)

        # nowhere near a password: always accepted
        got, right = ask(blocks, "" if "line" in form else "# a note",
                         rnd.choice([10, 20]))
        assert got == right, (form, got)

        after = copy.deepcopy(blocks)
        edits = rnd.choices(EDITS, k=rnd.choice([1, 1, 2, 3]))
        for edit in edits:
            edit(rnd, after)
        got, right = ask(after)
        assert got in (None, right), (form, edits, got)
        given = [b["pw"] for b in after]
        if len(set(given)) < len(given) or (
                form in ON_ONE_LINE
                and any(b["host"] == "evil.test" for b in after)):
            assert got is None, (form, edits, got)
        elif len(edits) == 1 and edits[0] in (_swap, _move, _drop) \
                and form != "bare":
            assert got == right, (form, edits)

        # two servers change places and the passwords do not, or the reverse
        what = rnd.choice(["host", "pw"])
        if what == "host" and "{host}" not in FORMS[form][2]:
            what = "pw"
        after = copy.deepcopy(blocks)
        after[0][what], after[-1][what] = after[-1][what], after[0][what]
        assert ask(after)[0] is None, (form, what)


@pytest.mark.parametrize("seed", range(5))
def test_lines_moved_about_keep_their_passwords_or_are_refused(seed):
    rnd = random.Random(seed)
    for _ in range(300):
        form, blocks = _one_document(rnd)
        code = FORMS[form][0]
        current = _written(form, blocks)
        shown = _written(form, blocks, masked=True)
        right, asked = current.split("\n"), shown.split("\n")
        for _ in range(rnd.choice([1, 1, 2])):
            edit = rnd.choice(["swap", "delete", "repeat", "move"])
            a, b = rnd.randrange(len(asked)), rnd.randrange(len(asked))
            for lines in (right, asked):
                if edit == "swap":
                    lines[a], lines[b] = lines[b], lines[a]
                elif edit == "repeat":
                    lines.insert(b, lines[a])
                elif len(lines) > 1:
                    line = lines.pop(a)
                    if edit == "move":
                        lines.insert(b, line)
        got = put_back("\n".join(asked), current, shown)
        assert got in (None, "\n".join(right)), form
        for block in blocks:
            assert (got or "").count(block["pw"]) <= 1


# -- how long it takes --------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "var a={token:t,key:k,b:[1,2]};" * 8_000, "a=1&token=abc&key=2&" * 10_000,
    "token=" * 16_000, "token: x " * 11_000, "${" * 50_000, "addr {" * 16_000,
    "://" * 33_000, "a@b:" * 25_000, "password" * 12_000, "\\" * 100_000,
    "[" * 100_000, "Cookie: a=" * 10_000, "\"token\": \"" * 10_000,
    "%3D" * 33_000, "x" * 300_000, "<password>" * 10_000, "eyJ_" * 25_000,
    "bob/pw@" * 15_000, "passwords: {" * 8_000, "Authorization: a " * 6_000],
    ids=lambda text: text[:12])
def test_a_long_line_takes_no_time_to_speak_of(text):
    """Each of these took seconds with a rule that looks further ahead at
    every step. The limit is far above what they take, for a busy machine."""
    begin = time.perf_counter()
    for code in (False, True):
        shown = hide(text, code=code)
        put_back(shown + " ", text, shown)
    assert time.perf_counter() - begin < 20


def test_long_scripts_are_read_once(monkeypatch):
    """A flow asks about all of its scripts before every message. With room
    for a number of them, one more than that and none was ever remembered."""
    read = []
    search = secrets._search
    monkeypatch.setattr(secrets, "_search", lambda *asked: read.append(
        asked) or search(*asked))
    scripts = [f"password = 'FAKE{i}pw9'\n" + "x = 1\n" * 4_000
               for i in range(150)]
    for _ in range(3):
        for i, script in enumerate(scripts):
            assert secrets.found_in(script, code=True) == {f"FAKE{i}pw9"}
    assert len(read) == len(scripts)


def test_the_long_ones_do_not_pile_up(monkeypatch):
    monkeypatch.setattr(secrets._LongOnes, "_ROOM", 100_000)
    found = secrets._LongOnes()
    for i in range(10):
        found(f"password = 'FAKE{i}pw9'\n" + "x" * 30_000, True, False)
    assert len(found._held) == 3 and found._size <= 100_000


def test_it_brings_in_neither_qt_nor_pandas():
    code = ("import sys, flograph.secrets; "
            "assert not {'PySide6', 'pandas', 'numpy'} & set(sys.modules)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True)
    assert done.returncode == 0, done.stderr
