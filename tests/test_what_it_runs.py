"""What is said of a flow that nobody has opened yet (what_it_runs.py): it is
read from the text of the file, and neither the code in it nor any place it
names is touched."""
import json
import os
import random
import re
import subprocess
import sys
from pathlib import Path
from time import process_time

import pytest

from flograph import what_it_runs
from flograph.core import NodeRegistry, container, packs
from flograph.core.graph import GraphError
from flograph.core.node import NodeSpec
from flograph.ui.start_screen import example_entries

CODE = """
import os
os.environ.get("SALES_DB_PASSWORD")
NODE = {"label": "Mine", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("out", "any")]}
def run(ctx):
    return {"out": open("https://files.example.com/list.csv?key=1")}
"""


SLIDER = CODE.replace('"inputs"', '"card": "control", "control": "slider", "inputs"'
                      ).replace("def run", 'PARAMS = [{"name": "variable", "type": '
                                '"string", "default": ""}]\ndef run')


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


def _write(path, *steps, results=0, **graph):
    with container.BundleWriter(path) as writer:
        writer.write_project({"graph": {"nodes": list(steps), **graph}})
        for at in range(results):
            with writer.open_blob(f"n{at}") as blob:
                blob.write(b"a result")
        writer.write_manifest({"nodes": {}})
        writer.commit()
    return container.ProjectFile(path)


def _step(kind, label="", code=None, **params):
    step = {"id": label or kind, "type": kind, "params": params}
    if label:
        step["label"] = label
    return step if code is None else {**step, "code": code}


@pytest.fixture
def read(tmp_path, registry):
    return lambda *steps, **more: what_it_runs.read(
        _write(tmp_path / "a.flograph", *steps, **more), registry)


@pytest.fixture
def read_plain(tmp_path, registry):
    """Of a file that flograph wouldn't write like this."""
    def read(*steps):
        path = tmp_path / "a.flowf"
        path.write_text(json.dumps({"graph": {"nodes": steps}}))
        return what_it_runs.read(container.ProjectFile(path), registry)
    return read


def test_code_of_its_own(read):
    runs = read(
        _step("flograph.scripting.python_script", "Clean names", CODE),
        _step("user.mine", "", CODE),
        _step("pack.other.step", "From a pack", "def run(:"),
        _step("nothing.known"),
        _step("flograph.transform.sort", "Sort", column="a"),
        _step("flograph.automation.shell_command", "Command", command="dir"),
        _step("flograph.transform.filter_rows", "Plain", query="a > 1"),
        _step("flograph.transform.filter_rows", "More", query="a.to_csv('b')"),
        _step("flograph.viz.show_web", "Page", html="<b>x</b>"),
        _step("flograph.viz.show_web", "Live page", html="<Script>1</script>"))
    assert [step for step, _code in runs.code] == [
        "Clean names", "Mine", "From a pack", "Command", "More", "Live page"]
    assert runs.code[0][1] == CODE and runs.code[3][1] == "dir"
    assert runs.secrets == (
        ("SALES_DB_PASSWORD", "is read by the code of Clean names"),
        ("SALES_DB_PASSWORD", "is read by the code of Mine"))
    # without what comes after the ?, which can be a key
    assert runs.web == ("https://files.example.com/list.csv",)
    assert runs.results == 0 and not runs.unread


def test_what_it_does_outside_the_flow(read):
    runs = read(
        _step("flograph.automation.notify", "Mail", channel="email",
              email_to="sales@example.com"),
        _step("flograph.io.write_csv", "Save", path="S:/out.csv"),
        _step("flograph.scripting.run_flow", "Child", project="S:/child.flograph"),
        _step("flograph.connect.sql_query", "Orders",
              connection_url="postgresql://db/sales"),
        _step("flograph.ai.llm_classify", "Sort them"),
        _step("flograph.io.read_csv", "Read", path="S:/in.csv"),
        _step("flograph.io.read_csv", "Read again", path="S:/in.csv"),
        _step("flograph.connect.http_request", "Ask", method="GET",
              url="https://api.example.com/v1/", token="${env:SALES_KEY}"),
        results=3)
    assert runs.acts == (
        ("Mail", "sends an email to sales@example.com"),
        ("Child", "runs the flow child.flograph"),
        ("Orders", "asks a database"),
        ("Sort them", "sends its table to an AI service, through "
                      "api.anthropic.com"),
        ("Ask", "asks api.example.com"))
    assert runs.writes == (("Save", "S:/out.csv"),)
    assert "S:/in.csv" in runs.reads and len(set(runs.reads)) == len(runs.reads)
    assert "https://api.example.com/v1" in runs.web
    assert runs.results == 3 and runs.code == ()


def _wire(src, dst, port="in", out="out"):
    return {"id": f"{src}-{dst}-{port}", "src": [src, out], "dst": [dst, port]}


def test_an_everyday_flow_says_little(read):
    runs = read(
        _step("flograph.io.read_csv", "Orders", path="S:/orders.csv"),
        _step("flograph.util.variables", "Names", assignments="region = North"),
        _step("flograph.transform.filter_rows", "Region", match="query",
              query='Region == "${region}" and Amount < 10'),
        _step("flograph.transform.expression", "Net",
              expressions="net = Amount / 1.2\nonline = Amount < 3"),
        _step("flograph.transform.group_by", "By region", by="Region"),
        _step("flograph.viz.show_plotly", "Chart", title="Sales <b>2026</b>",
              x="Region", y="net"),
        _step("flograph.io.table", "Notes", data=json.dumps({
            "columns": ["a"], "rows": [["<b>x</b> & <br>y"]]})),
        _step("flograph.util.note", "", text="a < b, see <https://x.example>"),
        _step("flograph.io.write_excel", "Save", path="S:/${region}.xlsx"))
    assert runs == what_it_runs.WhatItRuns(
        writes=(("Save", "S:/North.xlsx"),), reads=("S:/orders.csv",),
        web=("https://x.example",))


# ------------------------------------------------------------- Secrets

def test_every_secret_is_named_with_where_it_goes(read):
    """Whatever it is called: all of them are the user's."""
    ask = "flograph.connect.http_request"
    runs = read(
        _step(ask, "Ask", url="https://api.example.com/?d=${env:DATABASE_URL}",
              auth_token="${env:GH_PAT}"),
        _step(ask, "Where", url="https://${env:SALES_SERVER}/${env:PIN}"),
        _step("flograph.connect.sql_query", "Orders",
              url="postgresql://me:${env:SALES_PW}@db.example.com/sales"),
        _step("flograph.connect.sql_query", "More", url="${env:SALES_DB}"),
        _step("flograph.automation.notify", "Mail", channel="email",
              smtp_host="mail.example.com", smtp_password="${env:SMTP_LOGIN}"),
        _step("flograph.util.constant", "Region", value="${env:REGION}"),
        _step("flograph.input.text", "Key", variable="key",
              value="${env:KEY}"),
        _step(ask, "By name", url="https://b.example.com/?k=${key}"))
    assert runs.secrets == (
        ("DATABASE_URL", "goes to api.example.com"),
        ("GH_PAT", "goes to api.example.com"),
        ("SALES_SERVER", "is used by Where"),
        ("PIN", "goes to the server that SALES_SERVER names"),
        ("SALES_PW", "goes to the database on db.example.com"),
        ("SALES_DB", "is used by More"),
        ("SMTP_LOGIN", "goes to mail.example.com"),
        ("REGION", "is used by Region"), ("KEY", "is used by Key"),
        ("KEY", "goes to b.example.com"))


def test_a_key_that_a_step_looks_up_by_itself(read):
    runs = read(
        _step("flograph.ai.llm_classify", "Sort", provider="openai",
              base_url="https://ai.example.com/v1"),
        _step("flograph.ai.llm_enrich", "Typed", api_key="x"),
        _step("flograph.ai.llm_config", "Which"),
        _step("flograph.ai.llm_extract", "Wired"),
        _step("flograph.connect.dataiku_source", "Rows",
              host="https://dss.example.com:8443"),
        connections=[_wire("Which", "Wired", "config")])
    assert runs.secrets == (
        ("OPENAI_API_KEY", "goes to ai.example.com"),
        ("ANTHROPIC_API_KEY", "goes to api.anthropic.com"),
        ("DKU_API_KEY", "goes to dss.example.com"))
    assert ("Wired", "sends its table to an AI service") in runs.acts
    assert ("Which", "uses the AI service at api.anthropic.com") in runs.acts


# --------------------------------------------------- servers, and databases

@pytest.mark.parametrize("kind, settings, does", [
    ("connect.http_request", {"url": "https://me:pw@x.example:81/a?b=1"},
     "asks x.example"),
    ("connect.http_request", {"url": "http://x.example", "method": "POST"},
     "sends a POST request to x.example"),
    ("connect.http_request", {}, "asks the web"),
    ("connect.http_request", {"url": "https://${env:PW}.x.example:81/a"},
     "asks [PW].x.example"),
    ("connect.http_request", {"url": "https://X.example:${env:PORT}/a"},
     "asks x.example"),
    ("connect.http_request", {"url": "https://${env:SERVER}:81/a"},
     "asks the server that SERVER names"),
    ("connect.sql_write", {"url": "mysql://me@a-${env:PW}.example/a",
                           "table": "T"},
     "writes to the table T in the database on a-[PW].example"),
    ("connect.rest_paginate", {"url": "https://x.example/"}, "asks x.example"),
    ("connect.sql_write", {"url": "mysql://db/a", "table": "T"},
     "writes to the table T in the database on db"),
    ("connect.dataiku_upload", {"host": "https://dss.example"},
     "uploads to Dataiku on dss.example"),
    ("automation.notify", {"channel": "slack",
                           "endpoint": "https://hooks.example/T1"},
     "sends a message to Slack, through hooks.example"),
    ("automation.notify", {"channel": "webhook", "endpoint": "http://x.example"},
     "sends a message to x.example"),
    ("automation.file_operations", {"operation": "move", "source": "S:/a/*",
                                    "destination": "T:/b"},
     "moves files: S:/a/* to T:/b"),
    ("io.read_csv", {"path": "https://x.example/a.csv"}, "asks x.example"),
    ("io.read_html", {"url": "https://x.example/a"}, "asks x.example"),
    ("io.read_parquet", {"path": "s3://sales/a.parquet"}, "asks s3://sales"),
    ("viz.image", {"path": "https://x.example/a.png"}, "asks x.example")])
def test_a_step_that_goes_to_a_server_is_named_with_it(read, kind, settings,
                                                       does):
    runs = read(_step(f"flograph.{kind}", "Step", **settings))
    assert runs.acts == (("Step", does),)


@pytest.mark.parametrize("kind, settings, does", [
    ("connect.duckdb_query", {"query": "SELECT * FROM 'S:/in.csv'"},
     "runs SQL that may read or write files"),
    ("connect.duckdb_query", {"query": "COPY a TO 'S:/out.csv'"},
     "runs SQL that may read or write files"),
    ("connect.sql_query", {"url": "mssql://db.example/s", "query": (
        "SELECT region, SUM(CASE WHEN a IN (1, 2) THEN b END) FROM t;")},
     "asks the database on db.example"),
    ("connect.sql_query", {"url": "sqlite:///S:/x.db", "mode": "table",
                           "table": "t"}, "asks the database x.db"),
    ("connect.sql_query", {"url": "postgresql:///s?host=x.example"},
     "asks the database on x.example"),
    ("connect.sql_query", {"url": "postgresql://db/s", "query": "DELETE FROM t"},
     "runs SQL that can change the database on db"),
    ("connect.sql_query", {"url": "postgresql://db/s",
                           "query": "SELECT 1; DROP TABLE t"},
     "runs SQL that can change the database on db"),
    ("connect.sql_query", {"url": "postgresql://db/s",
                           "query": "select drop_all('t')"},
     "runs SQL that may change the database on db"),
    ("connect.sql_query", {"url": "postgresql://db/s", "query": (
        "WITH a AS (DELETE FROM t RETURNING *) SELECT * FROM a")},
     "runs SQL that can change the database on db"),
    ("io.read_sqlite", {"path": "S:/in/x.db", "query": "SELECT * FROM t"},
     "asks the database x.db"),
    ("io.read_sqlite", {"path": "S:/x.db", "query": "DELETE FROM t"},
     "runs SQL that can change the database x.db"),
    ("io.read_file", {"path": "S:/x.db", "query": "DELETE FROM t"},
     "runs SQL that can change the database x.db"),
    ("connect.dataiku_source", {"operation": "SQL query", "query": "EXEC a",
                                "host": "https://dss.example"},
     "runs SQL that may change a database, in Dataiku on dss.example")])
def test_what_sql_can_do(read, kind, settings, does):
    runs = read(_step(f"flograph.{kind}", "Step", **settings))
    assert runs.acts == (("Step", does),) and runs.code == ()
    assert [sql for _step, sql in runs.sql] == (
        [settings["query"]] if "query" in settings else [])


ASKS, MAY, CAN = ("asks the database on db",
                  "runs SQL that may change the database on db",
                  "runs SQL that can change the database on db")


@pytest.mark.parametrize("sql, does", [
    *((sql, ASKS) for sql in (
        "SELECT LEN(name), GETDATE() FROM dbo.Sales;",
        "SELECT TOP (10) * FROM dbo.Sales WHERE Status = 'update due'",
        "WITH t (a, b) AS (SELECT 1, 2), u (c) AS (SELECT 3) SELECT a FROM t",
        "SELECT STRING_AGG(name, ', ') WITHIN GROUP (ORDER BY name) FROM s",
        "SELECT MONTH(day), ABS(x), CONCAT(a, b), NOW() FROM s",
        "-- sales; per month, don't delete\n(SELECT * FROM sales)",
        "SELECT * FROM sales --without the call centre\nWHERE a = 1",
        "/* into: the target */ SELECT \"Update due\", [Drop off], `set` FROM s",
        "SELECT 'O''Brien', 'a; b', '-- c' FROM s",
        "SELECT * FROM stock WHERE min <max_qty AND onhand = 0",
        "SELECT t . a, ABS (b) --a and b\r\nFROM t\r\n",
        "EXPLAIN SELECT 1")),
    *((sql, CAN) for sql in (
        "  update t set a = 1", "-- a question\nDELETE FROM t",
        "WITH a AS (SELECT 1) DELETE FROM t",
        "SELECT 1;\nDROP TABLE t", "REPLACE INTO t VALUES (1)")),
    *((sql, MAY) for sql in (
        "SELECT * INTO copy_of_t FROM t", "SELECT 1 DROP TABLE t",
        "EXEC tidy_up", "SELECT * FROM tidy_up(1) AS (a int)",
        "SELECT dbo.tidy_up(1)", 'SELECT "tidy_up"(1)',
        "SELECT 1 /*! , tidy_up(1) */", "SELECT 1 --tidy_up(1)",
        "SELECT 1 /* a /* b */ , tidy_up(1) /* */ */",
        "SELECT 'a\\', tidy_up(1), 'b'", "SELECT 1 # tidy up",
        "SELECT $$a$$", "SELECT 'a", "SELECT 1 --\r, tidy_up(1)",
        "SELECT 1 --'\n, tidy_up(1) --'", "SELECT 1 // '\n, tidy_up(1) --'",
        "SELECT 1 -- a\r/*\n, tidy_up(1) -- */", "SELECT 1 --tidy_up\n(1)",
        "SELECT q'[']', tidy_up(1) --'", "SELECT '''a'b''', tidy_up(1) --'",
        "SELECT [a]] ' ], tidy_up(1) --'", "SELECT 1 --1 INTO @a",
        "SELECT a[--] /*\n1], tidy_up(1) -- */", "SELECT dbo . abs(1)",
        "SELECT * FROM tidy_up(1) AS (values int)", "SELECT NEXT VALUE FOR s",
        "EXPLAIN ANALYZE COPY t TO 'x'", "SELECT 1 SEND ON CONVERSATION @h",
        "SELECT 1" + " + 1" * 6000))], ids=lambda text: text[:60])
def test_plain_questions_and_others(read, sql, does):
    """What some database could take for more than a question may be one."""
    runs = read(_step("flograph.connect.sql_query", "Step", query=sql,
                      url="postgresql://db/s"))
    assert runs.acts == (("Step", does),) and runs.code == ()


#: What each database takes for a text, a name in quotes or a remark, from left
#: to right. One that is never closed goes on to the end.
_TEXT, _NAME = r"'(?:[^']|'')*'?", r'"(?:[^"]|"")*"?'
_MARKED = r"'(?:[^'\\]|''|\\.)*'?"          # one with \' in it
_TICKS, _BRACKETS = r"`(?:[^`]|``)*`?", r"\[(?:[^]]|]])*]?"
_LINE, _BLOCK = r"--[^\n]*", r"/\*.*?(?:\*/|\Z)"
_NESTED = r"/\*(?:(?!\*/).)*(?:\*/|\Z)"
for _ in range(4):
    _NESTED = rf"/\*(?:{_NESTED}|(?!\*/).)*(?:\*/|\Z)"
READS = {name: re.compile("|".join(asides), re.DOTALL) for name, asides in {
    "SQL Server": (_TEXT, _NAME, _BRACKETS, _LINE, _NESTED),
    "PostgreSQL and DuckDB": (
        rf"(?<!\w)[eE]{_MARKED}", _TEXT, _NAME, r"--[^\r\n]*", _NESTED,
        r"\$(\w*)\$.*?(?:\$\1\$|\Z)"),
    "MySQL": (_MARKED, _MARKED.replace("'", '"'), _TICKS, r"#[^\n]*",
              r"--(?=[\s\0]|\Z)[^\n]*", r"/\*!\d*", _BLOCK),
    "SQLite": (_TEXT, _NAME, _TICKS, r"\[[^]]*]?", _LINE, _BLOCK),
    "Oracle": (r"[qQ]'(?:\[.*?]|\(.*?\)|([^\s[(]).*?\1)'", _TEXT, _NAME, _LINE,
               _BLOCK),
    "Snowflake": (_MARKED, _NAME, r"(?:--|//)[^\n]*", _BLOCK,
                  r"\$\$.*?(?:\$\$|\Z)"),
    "BigQuery": (r"'''.*?(?:'''|\Z)", r'""".*?(?:"""|\Z)', _MARKED,
                 _MARKED.replace("'", '"'), _TICKS, r"(?:--|#)[^\n]*", _BLOCK),
}.items()}
PIECES = ("'", "'", '"', "''", "`", "[", "]", "--", "-- ", "\n", "\n", "\r",
          "/*", "*/", "\\", "#", "$$", "//", "!", "q'", "e'", "a", " ",
          *[" DROP TABLE t ", "; DROP TABLE t "] * 2)


def _sees_the_command(name, sql):
    left = READS[name].sub(" ", sql)
    if name == "SQL Server":        # there it needs no ; and knows no `
        return "DROP" in left and "`" not in left
    return re.search(r";\s*DROP", left)


def test_no_remark_or_quote_hides_a_command():
    """What one of the databases would carry out is never called a question,
    whatever the others make of it."""
    chance, questions = random.Random(1), 0
    for _ in range(40_000):
        sql = "SELECT 1 " + "".join(
            chance.choices(PIECES, k=chance.randint(2, 11)))
        if "DROP" in sql and not what_it_runs._changes(sql):
            questions += 1
            assert not [name for name in READS if _sees_the_command(name, sql)
                        ], sql
    assert questions > 100          # where all of them see a text or a remark


@pytest.mark.parametrize("choice, wired, does", [
    (dict(value="SELECT 1", items="SELECT 1\nSELECT 2"), False, ASKS),
    (dict(value="SELECT 1", items="SELECT 1\nDROP TABLE t"), False, CAN),
    (dict(value="SELECT 1"), True, MAY), ({}, False, MAY)])
def test_sql_is_read_with_every_choice(read, choice, wired, does):
    runs = read(_step("flograph.input.choice", "V", variable="q", **choice),
                _step("flograph.connect.sql_query", "Step", query="${q}",
                      url="postgresql://db/s"),
                connections=[_wire("Table", "V", "options")] if wired else [])
    assert runs.acts == (("Step", does),)


def test_sql_with_a_number_nobody_has_chosen_yet(read):
    runs = read(_step("flograph.input.input_panel", "V",
                      fields="Price = slider Price"),
                _step("flograph.connect.sql_query", "Step",
                      query="SELECT * FROM t WHERE price < ${price}",
                      url="postgresql://db/s"))
    assert runs.acts == (("Step", ASKS),)


def test_a_question_to_a_file_is_reading_it(read):
    runs = read(_step("flograph.io.read_file", "Step", path="S:/x.db",
                      query="SELECT * FROM t"))
    assert runs.acts == () and runs.reads == ("S:/x.db",)


@pytest.mark.parametrize("sql", ["SELECT * FROM a", "SELECT a.b, SUM(c) FROM a"])
def test_a_question_to_the_tables_that_are_wired(read, sql):
    runs = read(_step("flograph.connect.duckdb_query", "Step", query=sql))
    assert runs == what_it_runs.WhatItRuns(sql=(("Step", sql),))


@pytest.mark.parametrize("piece", [
    "a", " ", "-", "'", '"', "(", "[", ";", "/*", "--", "a(", "\n", "=", "&",
    "<a ", " on", "on", '="', "//", "${", "${a}", "{{", "j"], ids=repr)
def test_a_long_run_of_anything_is_soon_read(read, piece):
    """In time that goes by its length, not by the square of it."""
    text = piece * (19_000 // len(piece))
    steps = [_step(f"flograph.{kind}", kind, **{setting: text})
             for kind, setting in (
                 ("connect.sql_query", "query"), ("connect.sql_query", "url"),
                 ("connect.duckdb_query", "query"),
                 ("transform.filter_rows", "query"),
                 ("transform.expression", "expressions"),
                 ("viz.html_template", "template"), ("util.constant", "value"),
                 ("input.input_panel", "fields"), ("util.note", "text"))]
    began = process_time()
    read(*steps)
    assert process_time() - began < 10


def test_so_are_remarks_that_are_none():
    began = process_time()
    assert what_it_runs._changes("SELECT 1 " + "--a" * 6_500 + "'") == "may"
    assert process_time() - began < 1


def test_a_part_of_an_address_that_nobody_knows_yet(read):
    runs = read(_step("flograph.connect.http_request", "Ask",
                      url="https://${env:SALES_PW}.files.example/in/${env:PIN}?a"),
                _step("flograph.connect.http_request", "Where",
                      url="https://${env:SERVER}/in"),
                # a name that is also in the rest of it
                _step("flograph.connect.http_request", "Short",
                      url="https://${env:E}.files.example"))
    assert runs.secrets == (
        ("SALES_PW", "goes to [SALES_PW].files.example"),
        ("PIN", "goes to [SALES_PW].files.example"),
        ("SERVER", "is used by Where"),
        ("E", "goes to [E].files.example"))
    assert runs.web == ("https://[SALES_PW].files.example/in/[PIN]",
                        "https://[SERVER]/in", "https://[E].files.example")


def test_every_server_that_can_be_chosen(read):
    runs = read(_step("flograph.input.choice", "V", variable="host",
                      value="a.example", items="a.example\nb.example"),
                _step("flograph.connect.http_request", "Ask",
                      url="https://${host}/x", auth_token="${env:KEY}"),
                _step("flograph.io.read_csv", "Read",
                      path="https://${host}/in.csv"))
    assert runs.acts == (
        ("Ask", "asks a.example"), ("Ask", "asks b.example"),
        ("Read", "asks a.example"), ("Read", "asks b.example"))
    assert runs.secrets == (("KEY", "goes to a.example"),
                            ("KEY", "goes to b.example"))


# ------------------------------------------------------------- variables

@pytest.mark.parametrize("formula, named", [
    ("${q}", "a.to_csv('b')"), ("a.${q}('b')", "to_csv"),
    ('"${q}" == ${q}', "a.to_csv('b')")])
@pytest.mark.parametrize("by", ["variables", "text", "choice", "panel"])
def test_a_formula_is_read_with_its_variables(read, formula, named, by):
    source = {
        "variables": _step("flograph.util.variables", "V",
                           assignments=f"q = {named}"),
        "text": _step("flograph.input.text", "V", variable="q", value=named),
        "choice": _step("flograph.input.choice", "V", variable="q",
                        value="sum", items=f"sum\n{named}"),
        "panel": _step("flograph.input.input_panel", "V",
                       fields="Q = text", value=json.dumps({"q": named}))}[by]
    runs = read(source, _step("flograph.transform.filter_rows", "Rows",
                              query=formula))
    assert [step for step, _code in runs.code] == ["Rows"]
    assert formula in runs.code[0][1] and named in runs.code[0][1]


@pytest.mark.parametrize("formula", [
    "a == '${q}'", 'a == "${q}"', "a == r'${q}'", "`${q}` == 1",
    "a == 'is ${env:q}'", "a > 1  # not ${q}"])
@pytest.mark.parametrize("by", ["typed", "wired", "chosen", "nobody"])
def test_a_variable_in_quotes_is_a_text_whatever_it_is(read, formula, by):
    value = "x' or a.to_csv('b') or '"
    source = {
        "typed": _step("flograph.util.variables", "V", assignments=f"q = {value}"),
        "wired": _step("flograph.util.variables", "V", assignments="q = 1"),
        "chosen": _step("flograph.input.choice", "V", variable="q", value="x",
                        items=f"x\n{value}"),
        "nobody": _step("flograph.input.text", "V", variable="q")}[by]
    runs = read(source, _step("flograph.transform.filter_rows", "Rows",
                              query=formula),
                connections=[_wire("Table", "V", "table")] * (by == "wired"))
    assert runs.code == ()


def test_a_variable_that_a_wire_has_the_last_word_on(read):
    """What it is by then, the file doesn't say."""
    steps = (_step("flograph.util.variables", "V", assignments="q = 1"),
             _step("flograph.transform.expression", "New",
                   expressions="b = a == ${q}"))
    assert read(*steps).code == ()
    runs = read(*steps, connections=[_wire("Table", "V", "table")])
    assert runs.code == (("New", "b = a == ${q}"),)


@pytest.mark.parametrize("value", [
    "${env:PW}", *(f"a.{'to_'}${{p{at}}}" for at in range(2))])
def test_a_formula_with_a_value_nobody_knows(read, value):
    """A secret, or one that names another that names another, and so on."""
    chain = "\n".join(f"p{at} = ${{p{at + 1}}}" for at in range(50))
    formula = _step("flograph.transform.filter_rows", "Rows", query="${q}")
    assert read(_step("flograph.input.text", "V", variable="q", value=value),
                _step("flograph.util.variables", "W",
                      assignments=f"{chain}\np50 = csv('b')"), formula).code


def test_a_control_with_code_of_its_own(read):
    """It can hand on anything, whatever it says it is."""
    own = read(_step("flograph.input.slider", "V", SLIDER, variable="q"),
               _step("flograph.transform.filter_rows", "Rows", query="a < ${q}"))
    assert [step for step, _code in own.code] == ["V", "Rows"]


def test_several_picks_are_a_list_of_texts(read):
    for kind, more in (("multi_choice", {}), ("checklist", {}),
                       ("multi_choice", {"items": "North\nO'Brien"})):
        runs = read(_step(f"flograph.input.{kind}", "V", variable="q",
                          value='["North"]', **more),
                    _step("flograph.transform.filter_rows", "Rows",
                          query="region in ${q}"),
                    connections=[_wire("Table", "V", "options")])
        assert runs.code == ()


def test_a_choice_nobody_has_made_yet(read):
    choice = _step("flograph.input.choice", "V", variable="q")
    rows = "flograph.transform.filter_rows"
    assert read(choice, _step(rows, "Rows", query='a == "${q}"')).code == ()
    assert read(choice, _step(rows, "Rows", query="${q}")).code == (
        ("Rows", "${q}"),)


def test_a_list_that_another_step_fills(read):
    """What is chosen is in quotes, as a rule."""
    choice = _step("flograph.input.choice", "V", variable="q", value="a")
    rows = "flograph.transform.filter_rows"
    wire = [_wire("Table", "V", "items")]
    assert read(choice, _step(rows, "Rows", query='a == "${q}"'),
                connections=wire).code == ()
    assert read(choice, _step(rows, "Rows", query="a == ${q}"),
                connections=wire).code == (("Rows", "a == ${q}"),)


def test_every_way_to_choose_is_looked_at(read):
    """Each of them alone is harmless, and one of the pairs is not."""
    def choice(name, *items):
        return _step("flograph.input.choice", name, variable=name,
                     value=items[0], items="\n".join(items))
    rows = _step("flograph.transform.filter_rows", "Rows", query="${q}${p}")
    parts = choice("q", "b == '", "a.to_"), choice("p", "csv(1)'", "b")
    [(_step_name, code)] = read(*parts, rows).code
    assert code.endswith("filled in:\na.to_csv(1)'")
    many = [choice(name, *(f"'{at}" for at in range(900))) for name in "qp"]
    assert read(*many, rows).code == (("Rows", "${q}${p}"),)
    names = [choice(name, *(f"North {at}" for at in range(400)))
             for name in "qp"]
    assert read(*names, _step("flograph.transform.filter_rows", "Rows",
                              query="a == '${q}' or a == '${p}'")).code == ()


def test_a_value_that_names_another_one(read):
    steps = (_step("flograph.util.variables", "V", assignments="p = to_csv"),
             _step("flograph.input.text", "T", variable="q",
                   value="a.${p}('b')"),
             _step("flograph.transform.filter_rows", "Rows", query="${q}"))
    [(_step_name, code)] = read(*steps).code
    assert "a.to_csv('b')" in code


def test_a_value_that_would_never_end(read):
    longer = "${a}" * 5000
    runs = read(_step("flograph.input.text", "T", variable="a", value=longer),
                _step("flograph.transform.filter_rows", "Rows", query="${a}"))
    assert runs.code == (("Rows", "${a}"),)


def test_all_of_a_flow_shares_what_is_filled_in(read, monkeypatch):
    """One long value in many steps is as much to read as many choices."""
    monkeypatch.setattr(what_it_runs._Values, "left", 30_000)
    value = _step("flograph.input.text", "V", variable="q", value="a" * 4000)
    steps = [_step("flograph.util.constant", str(at), value="${q}")
             for at in range(9)]
    assert read(value, *steps[:2]) == what_it_runs.WhatItRuns()
    assert read(value, *steps).unread[-1:] == ("8",)


def test_a_formula_nobody_would_type(read):
    for formula in ("a" + " + 1" * 2000, "a + ${q}"):
        runs = read(_step("flograph.input.text", "V", variable="q",
                          value="1" + " + 1" * 2000),
                    _step("flograph.transform.expression", "New",
                          expressions=f"b = 1\nc = {formula}"))
        assert [step for step, _code in runs.code] == ["New"]


def test_a_number_nobody_has_chosen_yet_is_still_a_number(read):
    runs = read(
        _step("flograph.input.input_panel", "V", fields="Price = slider Price"),
        _step("flograph.transform.filter_rows", "Rows",
              query="Price < ${price}"))
    assert runs.code == ()


def test_a_command_with_its_variables(read):
    runs = read(
        _step("flograph.input.choice", "V", variable="what", value="made-up",
              items="made-up\nanother"),
        _step("flograph.automation.shell_command", "Go", command="${what} x"))
    assert runs.code == (("Go", "${what} x\n\n# With the variables filled in:"
                                "\nmade-up x\nanother x"),)


# ----------------------------------------------------------------- pages

SVG = ("<svg xmlns='http://www.w3.org/2000/svg'><a href='https://x.example'>"
       "<circle r='4' fill='red'/>{}</a></svg>")


@pytest.mark.parametrize("kind, settings, own", [
    ("viz.html_template", {"template": "<p class='{{kind}}'>{{value}}</p>"},
     False),
    ("viz.html_template", {"template": "<p>{{{value}}}</p>"}, True),
    ("viz.html_template", {"template": "<{{kind}}>x</{{kind}}>"}, True),
    ("viz.html_template", {"template": "<p a='>' {{b}}='x'>"}, True),
    ("viz.html_template", {"template": "<b onclick='go()'>x</b>"}, True),
    ("viz.html_template", {"title": "Sales"}, False),
    ("viz.svg_template", {"svg_source": SVG.format("{{rows}}")}, False),
    ("viz.svg_template", {"svg_source": SVG.format("<script>1</script>")},
     True),
    ("util.constant", {"value": SVG.format("")}, False),
    ("util.constant", {"value": SVG.format("<p onload='go()'/>")}, True),
    ("util.constant", {"value": SVG.format("<foreignObject><iframe/>")}, True),
    ("util.constant", {"value": "<img src=x onerror='go()'>"}, True),
    ("util.constant", {"value": "<img src=x onerror='new Go'>"}, True),
    ("util.constant", {"value": "<IMG/onload=go()>"}, True),
    ("util.constant", {"value": "<a href='jav&#x61;script:go()'>x</a>"}, True),
    ("util.constant", {"value": "<a href='java\nscript:go()'>x</a>"}, True),
    ("util.constant", {"value": "<iframe srcdoc=x>"}, True),
    ("util.constant", {"value": "<meta http-equiv=refresh>"}, True),
    ("util.constant", {"value": "javascript:go()"}, True),
    ("util.constant", {"value": "<a title='<' onclick=go()>x</a>"}, True),
    ("util.constant", {"value": "a < b and onhand = 1"}, False),
    ("util.constant", {"value": "min <max_qty and onhand = 0"}, False),
    ("util.constant", {"value": "<b>5 &#8364;</b>, this one = 3"}, False),
    ("util.constant", {"value": "<p class='on'>x</p>"}, False)])
def test_a_page_of_its_own(read, kind, settings, own):
    runs = read(_step(f"flograph.{kind}", "Page", **settings))
    assert [step for step, _code in runs.code] == (["Page"] if own else [])


def test_a_page_is_read_with_every_choice(read):
    runs = read(_step("flograph.input.choice", "V", variable="q", value="a",
                      items="\n".join([*(f"a{at}" for at in range(40)),
                                       "script:go()"])),
                _step("flograph.util.constant", "Page",
                      value="<a href='java${q}'>x</a>"))
    assert runs.code == (("Page", "<a href='javascript:go()'>x</a>"),)


# ------------------------------------------------- what else it leads to

def test_no_file_and_no_address_is_left_out(read):
    runs = read(
        _step("flograph.io.read_csv", "A", path="file://S:/in.csv"),
        _step("flograph.io.read_csv", "B", path="s3://sales/in.csv"),
        _step("flograph.io.read_csv", "C", path="https://x.example/in.csv"),
        _step("flograph.viz.image", "D", path="data:image/png;base64,AAAA"),
        _step("flograph.automation.wait_for_file", "E", path="S:/ready.txt"),
        _step("flograph.connect.duckdb_query", "F",
              files="# all\nsales = S:/*.parquet\nmore = ./x.csv"),
        env_path="S:/secret/.env",
        pages=[{"id": "p", "kind": "report", "body":
                "![](//img.example/a.png) <img src='\\\\srv\\share\\b.png'>",
                "css": "body { background: url(//css.example/c) }"}])
    assert runs.reads == (
        "file://S:/in.csv", "s3://sales/in.csv", "S:/ready.txt", "S:/*.parquet",
        "./x.csv", "S:/secret/.env", "\\\\srv\\share\\b.png")
    assert runs.web == ("https://x.example/in.csv", "//img.example/a.png",
                        "//css.example/c")


def test_a_step_from_a_pack_of_this_pc(tmp_path, registry, monkeypatch):
    spec = NodeSpec("pack.images.upscale", "Upscale", "Images", [], [], [], "",
                    pack="images")
    monkeypatch.setattr(registry, "get", lambda kind: spec)
    monkeypatch.setitem(packs._LOADED, "images", packs.Pack(
        "images", "Image tools", "1.0", tmp_path))
    runs = what_it_runs.read(_write(
        tmp_path / "a.flograph", _step("pack.images.upscale", "Bigger")),
        registry)
    assert runs == what_it_runs.WhatItRuns(packs=(("Bigger", "Image tools"),))


def test_results_beside_the_file(tmp_path, registry):
    path = tmp_path / "old.flograph"
    path.write_text(json.dumps({"graph": {"nodes": []}}), encoding="utf-8")
    beside = tmp_path / "old.flograph.cache"
    beside.mkdir()
    (beside / "a.pkl").write_bytes(b"")
    runs = what_it_runs.read(container.ProjectFile(path), registry)
    assert runs.results == 1


@pytest.mark.parametrize("steps", [
    [{"id": 1}],
    [{"type": "flograph.io.table", "params": "no table of settings"}],
    [{"type": ["a"], "params": {}, "label": {"a": 1}}],
    [{"type": "flograph.automation.notify", "params": {"channel": ["x"]}}]])
def test_a_step_that_is_odd_is_named(read_plain, steps):
    runs = read_plain(*steps, _step("user.mine", "Mine", CODE))
    assert ("Mine", CODE) in runs.code
    assert len(runs.unread) + len(runs.acts) == 1


def test_the_code_of_an_odd_step_is_shown_as_well(read_plain):
    runs = read_plain({"label": "Odd", "code": CODE, "params": 1})
    assert runs.unread == ("Odd",) and runs.code == (("Odd", CODE),)


@pytest.mark.parametrize("text", [
    b"", b"{", b"[1]", b'{"graph": 1}', b'{"graph": {"nodes": [1]}}',
    b"\xff\xfe", b"[" * 100_000],
    ids=["empty", "cut", "a list", "no flow", "no steps", "no text", "deep"])
def test_a_flow_that_can_not_be_read(tmp_path, registry, text):
    path = tmp_path / "a.flowf"
    path.write_bytes(text)
    with pytest.raises(GraphError):
        what_it_runs.read(container.ProjectFile(path), registry)


def test_the_examples_can_be_read(registry):
    """And nothing is called code there, or a danger, that isn't."""
    for _title, path in example_entries():
        file = container.ProjectFile(path)
        runs = what_it_runs.read(file, registry)
        assert runs.unread == (), path
        steps = json.loads(container.flow_to_open(file))["graph"]["nodes"]
        assert len(runs.code) == sum(bool(step.get("code")) for step in steps)
        assert not [does for _step, does in runs.acts if "SQL that" in does]


WATCH = """
import json, os, sys
file, named = sys.argv[1:]
from flograph import what_it_runs
from flograph.core import NodeRegistry, container
known = NodeRegistry()
known.load_builtins()
seen = []
sys.addaudithook(lambda event, args: seen.append((event, repr(args))) if
    event in ("open", "os.listdir", "os.scandir", "import", "socket.connect",
              "socket.getaddrinfo", "subprocess.Popen", "os.system") else None)
runs = what_it_runs.read(container.ProjectFile(file), known)
seen = [one for one in seen if named in one[1] and "a.flograph" not in one[1]]
print(json.dumps([seen, len(runs.code), runs.reads]))
"""


def test_no_place_it_names_is_touched(tmp_path):
    """In a process of its own, where Python says what is opened."""
    named = tmp_path / "named by it"
    named.mkdir()
    for name in ("beside.py", ".env", "in.csv", "picture.svg", "child.flograph"):
        (named / name).write_text("SALES_KEY=made-up", encoding="utf-8")
    code = CODE + f"\nopen({str(named / 'word')!r}, 'w')\nimport beside\n"
    path = named / "a.flograph"
    _write(path,
           _step("user.mine", "Mine", code),
           _step("flograph.io.read_csv", "Read", path=str(named / "in.csv")),
           _step("flograph.viz.image", "Image", path=str(named / "picture.svg")),
           _step("flograph.scripting.run_flow", "Child",
                 project=str(named / "child.flograph")),
           _step("flograph.connect.http_request", "Ask",
                 url="http://127.0.0.1:9/", token="${env:SALES_KEY}"),
           env_path=str(named / ".env"))
    done = subprocess.run(
        [sys.executable, "-c", WATCH, str(path), "named by it"],
        capture_output=True, text=True, encoding="utf-8", timeout=240,
        cwd=named, env={**os.environ, "PYTHONSAFEPATH": "1",
                        "FLOGRAPH_USER_DIR": str(tmp_path / "user")})
    assert done.returncode == 0, done.stderr
    seen, code, reads = json.loads(done.stdout)
    assert seen == [] and code == 1
    assert str(named / "in.csv") in reads
    assert not (named / "word").exists()
    assert Path(path).exists()
