"""Noticing that a file a step read has changed (flograph issue #144): what is
written down about each read, what a step's own writing does to it, and the
confirmations a run hands out when it is over."""
import json
import os
import sqlite3
import threading
import time

import pandas as pd
import pytest

from flograph import folders, sources
from flograph.core import Graph, NodeInstance, NodeStatus, parse_spec
from flograph.engine import ExecutionEngine
from flograph.sources import CHANGED, MISSING, SAME, UNSURE, Reading


def node_of(run, params="", inputs="", type_id="user.step", **values):
    """A step of somebody's own with this for a body."""
    node = NodeInstance.create(parse_spec(f"""
NODE = {{"label": "Step", "category": "Test", "inputs": [{inputs}],
        "outputs": [("value", "any")]}}
PARAMS = [{params}]
{run}
""", type_id))
    node.params.update(values)
    return node


FILE = '{"name": "path", "type": "file_open", "default": ""}'
FOLDER = '{"name": "folder", "type": "folder_open", "default": ""}'
SAVE = '{"name": "out", "type": "file_save", "default": ""}'

READ = """
def run(ctx):
    return open(ctx.params["path"]).read()
"""


@pytest.fixture
def bench(qtbot):
    """A graph with an engine, and `press()` for Run: the labels of what ran."""
    class Bench:
        def __init__(self):
            self.graph = Graph()
            self.engine = ExecutionEngine(self.graph)
            self._ran = []
            self.engine.node_started.connect(
                lambda nid, *_: self._ran.append(nid))

        def add(self, node):
            self.graph.add_node(node)
            return node

        def press(self, meanwhile=None):
            self._ran.clear()
            self.engine.run_all()
            if meanwhile is not None:
                meanwhile()
            qtbot.waitUntil(lambda: not self.engine.active, timeout=30000)
            return len(self._ran)

        def value(self, node, port="value"):
            return self.engine.cache.outputs_for(node.id)[port]
    return Bench()


def later(path, text):
    """Write it so that the time differs too, however quick the test is."""
    path.write_text(text)
    now = time.time_ns() + 50_000_000
    os.utime(path, ns=(now, now))


class TestWhatMayWrite:
    @pytest.mark.parametrize("code", [
        'open(ctx.params["path"], "w").write("x")',
        'open(os.path.join(str(a), "b.txt"), mode="a")',
        'open(\n        a,\n        "wb")',
        'pathlib.Path(a).open("r+")',
        'df.to_csv(a)', 'df.to_excel(a)', 'df.to_parquet(a)',
        'df.write_parquet(a)', 'pathlib.Path(a).write_text("x")',
        'fig.savefig(a)', 'picture.save(a)', 'json.dump(a, b)',
        'shutil.copy(a, b)', 'os.replace(a, b)', 'os.remove(a)',
        'subprocess.run(a)', 'os.system(a)', 'conn.commit()',
    ])
    def test_code_that_writes(self, code):
        node = node_of(f"def run(ctx):\n    {code}")
        assert sources.may_write(node, node.params)

    @pytest.mark.parametrize("code", [
        'open(ctx.params["path"]).read()', 'open(a, "rb").read()',
        'pd.read_csv(a).rename(columns={"a": "w"})', 'json.dumps(a)',
        'df["a"].str.extract("(x)")', 'shutil.which("git")',
        'os.path.join(a, "w")',
    ])
    def test_code_that_does_not(self, code):
        node = node_of(f"def run(ctx):\n    {code}")
        assert not sources.may_write(node, node.params)

    def test_flographs_own_steps_go_by_what_they_are(self, registry):
        def may(type_id, code=None):
            node = registry.instantiate(type_id)
            node.code_override = code
            return sources.may_write(node, node.params)
        assert may("flograph.io.write_csv")
        assert may("flograph.automation.shell_command")
        assert may("flograph.automation.file_operations")
        assert not may("flograph.io.read_csv")
        # sends its table to a server by way of a temporary file
        assert not may("flograph.connect.dataiku_upload")
        # but once the code is somebody's own, the code is asked
        assert may("flograph.io.read_csv", "def run(ctx): open('x', 'w')")


class TestReadingFor:
    """Which of the reads above a step it is taken to write over."""

    def kept(self, node, read, **inputs):
        reading = sources.reading_for(node, node.params, inputs,
                                      [("above", read)])
        return bool(reading._above)

    def test_named_in_the_code_a_setting_or_a_wired_text(self, tmp_path):
        read = {"kind": "file", "path": str(tmp_path / "list.csv"), "sig": []}
        text = '{"name": "to", "type": "string", "default": ""}'
        write = "def run(ctx, a=None): open({}, 'w')"
        a = '("a", "any")'
        assert self.kept(node_of(write.format("r'c:/x/list.csv'"), inputs=a),
                         read)
        assert self.kept(node_of(write.format("ctx.params['to']"), text, a,
                                 to=read["path"]), read)
        assert self.kept(node_of(write.format("a"), inputs=a), read,
                         a=read["path"])
        assert not self.kept(node_of(write.format("'report.csv'"), inputs=a),
                             read, a="some words")
        assert not self.kept(node_of(write.format("'mylist.csv'"), inputs=a),
                             read)
        assert not self.kept(node_of(write.format("'list.csv.bak'"),
                                     inputs=a), read)
        # it names the file, but only to read it
        assert not self.kept(node_of("def run(ctx, a): open('list.csv')",
                                     inputs=a), read)

    def test_a_folder_has_to_look_like_one_in_code(self, tmp_path):
        read = {"kind": "folder", "path": str(tmp_path / "data"), "sig": []}
        assert self.kept(node_of(
            "def run(ctx): open('/x/data/out.csv', 'w')"), read)
        assert not self.kept(node_of(
            "def run(ctx, data=1): open('/x/out.csv', 'w').write(data)"), read)

    def test_a_save_setting_counts_by_its_path(self, registry, tmp_path):
        node = registry.instantiate("flograph.io.write_csv")
        node.params["path"] = str(tmp_path / "in" / "report.csv")
        inside = {"kind": "folder", "path": str(tmp_path / "in"), "sig": []}
        beside = {"kind": "folder", "path": str(tmp_path / "in2"), "sig": []}
        assert self.kept(node, inside)
        assert not self.kept(node, beside)

    def test_file_operations_writes_to_its_destination(
            self, registry, tmp_path):
        node = registry.instantiate("flograph.automation.file_operations")
        node.params.update(operation="zip", source="*.csv",
                           destination=str(tmp_path / "in" / "all.zip"))
        assert self.kept(node, {"kind": "folder", "sig": [],
                                "path": str(tmp_path / "in")})
        assert not self.kept(node, {"kind": "folder", "sig": [],
                                    "path": str(tmp_path / "other")})


class TestAStepThatWritesOverItsSource:
    def test_a_script_that_adds_to_the_list_does_so_once(
            self, bench, registry, tmp_path):
        path = tmp_path / "list.csv"
        path.write_text("n\n1\n")
        read = bench.add(registry.instantiate("flograph.io.read_csv"))
        read.params["path"] = str(path)
        script = bench.add(node_of(f"""
def run(ctx, table):
    import pandas as pd
    out = pd.concat([table, pd.DataFrame({{"n": [99]}})])
    out.to_csv(r"{path}", index=False)
    return len(out)
""", inputs='("table", "dataframe")'))
        bench.graph.connect(read.id, "table", script.id, "table")
        assert [bench.press() for _ in range(3)] == [2, 0, 0]
        assert path.read_text().split() == ["n", "1", "99"]
        later(path, "n\n5\n")                       # somebody else's
        assert bench.press() == 2
        assert path.read_text().split() == ["n", "5", "99"]

    def test_a_shell_command_in_the_folder_listed_above_it(
            self, bench, registry, tmp_path):
        inbox = tmp_path / "inbox"
        inbox.mkdir()
        (inbox / "a.csv").write_text("x")
        files = bench.add(registry.instantiate("flograph.io.list_files"))
        files.params["folder"] = str(inbox)
        shell = bench.add(
            registry.instantiate("flograph.automation.shell_command"))
        shell.params.update(command="echo hi>> log.txt", cwd=str(inbox))
        bench.graph.connect(files.id, "count", shell.id, "stdin")
        assert [bench.press() for _ in range(3)] == [2, 0, 0]
        assert (inbox / "log.txt").read_text().split() == ["hi"]

    def test_a_file_somebody_else_replaced_meanwhile_is_read_again(
            self, qtbot, bench, tmp_path):
        # The step below writes, but not there: it must not vouch for it.
        path, gate = tmp_path / "in.txt", tmp_path / "gate"
        path.write_text("1")
        read = bench.add(node_of(READ, FILE, path=str(path)))
        slow = bench.add(node_of(f"""
def run(ctx, value):
    import os, time
    while not os.path.exists(r"{gate}"):
        time.sleep(0.005)
    open(r"{tmp_path / 'report.txt'}", "w").write(value)
    return value
""", inputs='("value", "any")'))
        bench.graph.connect(read.id, "value", slow.id, "value")

        def replace():
            qtbot.waitUntil(lambda: slow.status is NodeStatus.RUNNING,
                            timeout=20000)
            later(path, "1000")
            gate.write_text("")
        bench.press(meanwhile=replace)
        assert bench.value(slow) == "1"
        assert bench.press() == 2
        assert bench.value(slow) == "1000"

    def test_a_step_that_updates_the_file_it_reads(self, bench, tmp_path):
        path = tmp_path / "count.txt"
        path.write_text("1")
        node = bench.add(node_of("""
def run(ctx):
    n = int(open(ctx.params["path"]).read()) + 1
    open(ctx.params["path"], "w").write(str(n))
    return n
""", FILE, path=str(path)))
        assert [bench.press() for _ in range(3)] == [1, 0, 0]
        later(path, "10")
        assert bench.press() == 1
        assert bench.value(node) == 11

    def test_a_saved_file_only_vouches_for_itself(self, tmp_path):
        # It has a "save to" of its own, somewhere else entirely.
        path = tmp_path / "template.txt"
        path.write_text("1")
        node = node_of("def run(ctx): open(ctx.params['out'], 'w')",
                       f"{FILE}, {SAVE}",
                       path=str(path), out=str(tmp_path / "out.txt"))
        with sources.reading_for(node, node.params, {}) as reading:
            later(path, "2")
        reading.finish()
        assert sources.compare(reading.record())[0] == CHANGED


class TestSomebodysFolderStep:
    BODY = """
def run(ctx):
    import os, time
    names = sorted(os.listdir(ctx.params["folder"]))
    while ctx.params["gate"] and not os.path.exists(ctx.params["gate"]):
        time.sleep(0.005)
    return names
"""
    GATE = '{"name": "gate", "type": "string", "default": ""}'

    def test_a_file_that_arrives_while_it_reads_is_picked_up_next(
            self, qtbot, bench, tmp_path):
        inbox, gate = tmp_path / "in", tmp_path / "gate"
        inbox.mkdir()
        (inbox / "a").write_text("1")
        node = bench.add(node_of(self.BODY, f"{FOLDER}, {self.GATE}",
                                 folder=str(inbox), gate=str(gate)))

        def arrive():
            qtbot.waitUntil(lambda: node.status is NodeStatus.RUNNING,
                            timeout=20000)
            qtbot.wait(100)
            (inbox / "b").write_text("2")
            gate.write_text("")
        bench.press(meanwhile=arrive)
        assert bench.press() == 1
        assert bench.value(node) == ["a", "b"]
        assert bench.press() == 0
        (inbox / "c").write_text("3")
        assert bench.press() == 1
        assert bench.value(node) == ["a", "b", "c"]

    def test_a_folder_it_writes_to_is_not_a_source(self, bench, tmp_path):
        out = tmp_path / "out"
        out.mkdir()
        bench.add(node_of("""
def run(ctx):
    import os, uuid
    open(os.path.join(ctx.params["folder"], uuid.uuid4().hex), "w")
""", FOLDER, folder=str(out)))
        assert [bench.press() for _ in range(3)] == [1, 0, 0]
        assert len(list(out.iterdir())) == 1

    @pytest.mark.parametrize("code, seen", [
        ("sorted(pathlib.Path(folder).rglob('*.csv'))", True),
        ("sorted(glob.glob(folder + '/**/*.csv', recursive=True))", True),
        ("[f for _, _, names in os.walk(folder) for f in names]", True),
        ("sorted(os.listdir(folder), key=lambda n: len(n) ** 2)", False),
    ])
    def test_subfolders_count_if_the_code_goes_into_them(
            self, tmp_path, code, seen):
        sub = tmp_path / "2026"
        sub.mkdir()
        (sub / "a.csv").write_text("1")
        node = node_of(f"""
def run(ctx):
    import glob, os, pathlib
    folder = ctx.params["folder"]
    return {code}
""", FOLDER, folder=str(tmp_path))
        with sources.reading_for(node, node.params, {}) as reading:
            pass
        reading.finish()
        later(sub / "a.csv", "1000")
        assert sources.compare(reading.record())[0] == (
            CHANGED if seen else SAME)

    def test_a_pattern_that_is_not_a_plain_one_hides_nothing(self, tmp_path):
        node = node_of("def run(ctx): pass", FOLDER
                       + ', {"name": "pattern", "type": "string",'
                         ' "default": ""}', folder=str(tmp_path))
        for pattern, seen in (("*.csv", False), (r"^sales_\d+", True),
                              ("*.csv, *.txt", True), ("sales", True)):
            node.params["pattern"] = pattern
            with sources.reading_for(node, node.params, {}) as reading:
                pass
            # not named by the clock: Python 3.11's stands still for 15 ms on
            # Windows, and two rounds got one name
            (tmp_path / f"{len(list(tmp_path.iterdir()))}.txt").write_text("")
            assert sources.compare(reading.record())[0] == (
                CHANGED if seen else SAME), pattern

    def test_a_file_another_program_is_writing(self, tmp_path):
        # Windows' folder listing goes on showing the old size and time.
        node = node_of("def run(ctx): pass", FOLDER, folder=str(tmp_path))
        with open(tmp_path / "log.txt", "w") as fh:
            fh.write("1\n")
            fh.flush()
            with sources.reading_for(node, node.params, {}) as reading:
                pass
            fh.write("1000\n")
            fh.flush()
            assert sources.compare(reading.record())[0] == CHANGED


class TestSomethingThatWasNotThere:
    def test_an_optional_file_that_turns_up(self, bench, tmp_path):
        path = tmp_path / "extra.txt"
        node = bench.add(node_of("""
def run(ctx):
    import os
    path = ctx.params["path"]
    return open(path).read() if os.path.exists(path) else "defaults"
""", FILE, path=str(path)))
        assert [bench.press() for _ in range(2)] == [1, 0]
        assert bench.value(node) == "defaults"
        path.write_text("now here")
        assert bench.press() == 1
        assert bench.value(node) == "now here"
        path.unlink()                   # there before and gone now: kept
        assert bench.press() == 0
        assert bench.value(node) == "now here"

    def test_an_empty_folder_that_fills_up(self, bench, tmp_path):
        inbox = tmp_path / "in"
        inbox.mkdir()
        node = bench.add(node_of("""
def run(ctx):
    from flograph import folders
    return len(folders.discover(ctx.params["folder"], [".csv"]))
""", FOLDER, folder=str(inbox)))
        assert [bench.press() for _ in range(2)] == [1, 0]
        (inbox / "notes.txt").write_text("")        # not what it looks for
        assert bench.press() == 0
        (inbox / "a.csv").write_text("")
        assert bench.press() == 1
        assert bench.value(node) == 1

    def test_a_folder_that_is_made_later(self, tmp_path):
        folder = tmp_path / "later"
        node = node_of("""
def run(ctx):
    from flograph import folders
    folders.discover(ctx.params["folder"], [".csv"])
""", FOLDER, folder=str(folder))
        with sources.reading_for(node, node.params, {}) as reading:
            pass                        # it looked, and made do without
        record = reading.record()
        assert sources.compare(record) == (SAME, [])
        folder.mkdir()
        assert sources.compare(record)[0] == CHANGED

    def test_it_survives_being_saved(self, tmp_path):
        record = sources.look(str(tmp_path / "a.csv"))
        again = json.loads(json.dumps(record))
        assert again == record and sources.is_record(again)
        # what a copy of flograph without this checks a record for: usable,
        # and as good as a file that has gone
        assert all(isinstance(read["sig"], list) for read in again["reads"])

    def test_words_that_name_nothing_are_not_a_file_to_wait_for(
            self, tmp_path):
        node = node_of("def run(ctx, a): pass", FILE, '("a", "any")')
        with sources.reading_for(node, node.params,
                                 {"a": "Quarterly totals"}) as reading:
            pass
        assert not (reading.record() or {}).get("reads")

    def test_a_pasted_picture_is_not_a_path(self):
        node = node_of("def run(ctx): pass", FILE,
                       path="data:image/png;base64," + "A" * 200)
        assert sources.planned(node, node.params, {}) == []
        node.params["path"] = "A" * 5000
        assert sources.planned(node, node.params, {}) == []


class TestTwoPaths:
    def test_the_one_by_wire_and_the_one_in_the_settings(
            self, bench, tmp_path):
        data, config = tmp_path / "data", tmp_path / "config"
        data.write_text("d1")
        config.write_text("c1")
        path = bench.add(node_of(f"def run(ctx): return r'{config}'"))
        both = bench.add(node_of("""
def run(ctx, config):
    return open(ctx.params["path"]).read(), open(config).read()
""", FILE, '("config", "any")', path=str(data)))
        bench.graph.connect(path.id, "value", both.id, "config")
        assert [bench.press() for _ in range(2)] == [2, 0]
        later(data, "d2")
        assert bench.press() == 1
        later(config, "c2")
        assert bench.press() == 1
        assert bench.value(both) == ("d2", "c2")


class TestADatabase:
    def test_rows_that_are_still_in_the_log(self, bench, registry, tmp_path):
        path = tmp_path / "app.db"
        app = sqlite3.connect(path)
        try:
            app.execute("PRAGMA journal_mode=wal")
            app.execute("CREATE TABLE t(n)")
            app.execute("INSERT INTO t VALUES (1)")
            app.commit()
            node = bench.add(registry.instantiate("flograph.io.read_sqlite"))
            node.params.update(path=str(path), query="SELECT sum(n) s FROM t")
            # its own reading does not make the file look changed
            assert [bench.press() for _ in range(3)] == [1, 0, 0]
            app.execute("INSERT INTO t VALUES (1000)")
            app.commit()
            assert bench.press() == 1
            assert bench.value(node, "table")["s"].tolist() == [1001]
            assert bench.press() == 0
        finally:
            app.close()

    def test_an_empty_log_or_one_tidied_away_is_no_change(self, tmp_path):
        path, log = tmp_path / "app.db", tmp_path / "app.db-wal"
        path.write_text("rows")
        read = {"kind": "file", "path": str(path)}
        read["sig"] = sources.sign(read)
        log.write_text("")
        assert sources.state(read) == SAME
        log.write_text("new rows")
        assert sources.state(read) == CHANGED
        read["sig"] = sources.sign(read)
        assert sources.state(read) == SAME
        log.unlink()
        assert sources.state(read) == SAME
        later(path, "more rows")
        assert sources.state(read) == CHANGED


class TestResultsSavedBefore:
    def test_a_path_that_came_by_wire(self, registry, tmp_path):
        reader = registry.instantiate("flograph.io.read_csv_folder")
        now = time.time() + 60
        assert sources.from_before(reader, now, wired=True)[0] == UNSURE
        # whatever is left in the box
        (tmp_path / "a.csv").write_text("n\n1\n")
        reader = registry.instantiate("flograph.io.read_csv")
        reader.params["path"] = str(tmp_path / "a.csv")
        assert sources.from_before(reader, now)[0] == SAME
        assert sources.from_before(reader, now, wired=True)[0] == UNSURE
        # one that may do more than read is left alone
        own = node_of(READ, FILE, path=str(tmp_path / "a.csv"))
        assert sources.from_before(own, now, wired=True)[0] == SAME


    @pytest.mark.parametrize("type_id, setting, text", [
        ("flograph.connect.duckdb_query", "files", "# old\ns = {}/s*.csv"),
        ("flograph.connect.duckdb_query", "files", "s = {}/s1.csv"),
        ("flograph.automation.wait_for_file", "path", "{}/s*.csv"),
        ("flograph.io.read_html", "url", "{}/s1.csv"),
    ])
    def test_a_file_named_in_a_text_setting(self, registry, tmp_path,
                                            type_id, setting, text):
        path = tmp_path / "s1.csv"
        path.write_text("n\n1\n")
        node = registry.instantiate(type_id)
        node.params[setting] = text.format(tmp_path)
        assert sources.tracks(node)
        state, record = sources.from_before(node, time.time() + 60)
        assert state == SAME and sources.is_record(record)
        assert sources.compare(record)[0] == SAME
        assert sources.from_before(node, time.time() - 60)[0] == CHANGED
        path.unlink()
        assert sources.from_before(node, time.time() + 60)[0] == MISSING
        # as it runs it says so itself, and once
        assert sources.reading_for(node, node.params, {})._planned == []

    def test_a_web_address_has_nothing_to_look_at(self, registry):
        node = registry.instantiate("flograph.io.read_html")
        node.params["url"] = "https://example.com/prices"
        assert sources.planned(node, node.params, {}) == []


class TestLook:
    def test_a_file_a_pattern_and_an_address(self, tmp_path):
        for name in ("a1.csv", "a2.csv", "b.csv"):
            (tmp_path / name).write_text(name)
        record = sources.look([str(tmp_path / "b.csv"),
                               str(tmp_path / "a*.csv"),
                               "https://example.com/x.csv", "s3://b/*.csv"])
        assert [read["kind"] for read in record["reads"]] == ["file", "glob"]
        assert sources.compare(record) == (SAME, [])
        (tmp_path / "c.csv").write_text("")
        assert sources.compare(record) == (SAME, [])
        (tmp_path / "a3.csv").write_text("")
        assert sources.compare(record)[0] == CHANGED

    def test_the_newest_one(self, tmp_path):
        def write(name, age):
            (tmp_path / name).write_text(name)
            then = time.time() - age
            os.utime(tmp_path / name, (then, then))
        write("monday.csv", 300)
        write("tuesday.csv", 200)
        record = sources.look(str(tmp_path / "*.csv"), newest=True)
        assert sources.is_record(json.loads(json.dumps(record)))
        (tmp_path / "monday.csv").unlink()          # nothing it looked at
        assert sources.compare(record)[0] == SAME
        write("sunday.csv", 400)
        assert sources.compare(record)[0] == SAME
        # the one it took was put away: what is left is not newer
        (tmp_path / "tuesday.csv").unlink()
        assert sources.compare(record)[0] == MISSING
        write("wednesday.csv", 100)
        assert sources.compare(record)[0] == CHANGED

    def test_a_name_with_a_bracket_is_a_name(self, tmp_path):
        (tmp_path / "sales[1].csv").write_text("")
        [read] = sources.look(str(tmp_path / "sales[1].csv"))["reads"]
        assert read["kind"] == "file" and read["sig"]


class TestStepsThatSayWhatTheyRead:
    """Steps whose files are named in plain text settings (issue #150)."""

    def test_duckdb_files(self, bench, registry, tmp_path):
        pytest.importorskip("duckdb")
        (tmp_path / "s1.csv").write_text("n\n1\n")
        (tmp_path / "ref.csv").write_text("n\n10\n")
        node = bench.add(registry.instantiate("flograph.connect.duckdb_query"))
        node.params.update(
            query="SELECT (SELECT sum(n) FROM s) + (SELECT sum(n) FROM r) t",
            files=f"s = {tmp_path / 's*.csv'}\nr = {tmp_path / 'ref.csv'}")

        def total():
            return bench.value(node, "result")["t"].tolist()
        assert [bench.press() for _ in range(2)] == [1, 0]
        assert total() == [11]
        later(tmp_path / "ref.csv", "n\n20\n")
        assert bench.press() == 1
        (tmp_path / "s2.csv").write_text("n\n100\n")
        assert bench.press() == 1
        assert total() == [121]
        assert bench.press() == 0

    def test_wait_for_file(self, bench, registry, tmp_path):
        def write(name, age):
            (tmp_path / name).write_text(name)
            then = time.time() - age
            os.utime(tmp_path / name, (then, then))
        write("sales-1.csv", 300)
        node = bench.add(
            registry.instantiate("flograph.automation.wait_for_file"))
        node.params.update(path=str(tmp_path / "sales-*.csv"),
                           stable_for=0.0, poll=0.2, timeout=5.0)

        def found():
            return os.path.basename(bench.value(node, "path"))
        assert [bench.press() for _ in range(2)] == [1, 0]
        write("sales-0.csv", 400)                   # older: not the answer
        assert bench.press() == 0
        write("sales-2.csv", 100)
        assert bench.press() == 1
        assert found() == "sales-2.csv"
        (tmp_path / "sales-2.csv").unlink()         # loaded and put away
        assert bench.press() == 0
        assert found() == "sales-2.csv"

    def test_wait_for_file_that_gave_up(self, bench, registry, tmp_path):
        path = tmp_path / "late.csv"
        node = bench.add(
            registry.instantiate("flograph.automation.wait_for_file"))
        node.params.update(path=str(path), stable_for=0.0, poll=0.2,
                           timeout=1.0, on_timeout="return not-ready")
        assert [bench.press() for _ in range(2)] == [1, 0]
        assert bench.value(node, "ready") is False
        path.write_text("x")
        assert bench.press() == 1
        assert bench.value(node, "ready") is True

    def test_read_html_tables(self, bench, registry, tmp_path):
        pytest.importorskip("lxml")
        page = "<table><tr><th>n</th></tr><tr><td>{}</td></tr></table>"
        path = tmp_path / "p.html"
        path.write_text(page.format(1))
        node = bench.add(registry.instantiate("flograph.io.read_html"))
        node.params["url"] = str(path)
        assert [bench.press() for _ in range(2)] == [1, 0]
        later(path, page.format(100))
        assert bench.press() == 1
        assert bench.value(node, "table")["n"].tolist() == [100]


class TestConfirm:
    def test_in_order_on_a_thread_of_its_own(self):
        did, said, gate = [], [], threading.Event()

        def fail():
            raise OSError("the drive has gone")

        def job(name):
            return lambda: did.append((name, threading.current_thread().name))
        first = sources.confirm(
            [("a", gate.wait), ("a", job("one")), ("b", fail),
             ("c", job("two"))], lambda *words: said.append(words))
        second = sources.confirm([("d", job("three"))],
                                 lambda *words: said.append(words))
        assert not did and not first.is_set()       # it came straight back
        assert not second.wait(0.1)                 # and one at a time
        assert not sources.settle(timeout=0.1)
        gate.set()
        assert sources.settle(timeout=20)
        assert first.is_set() and second.is_set()
        assert [name for name, _thread in did] == ["one", "two", "three"]
        assert threading.current_thread().name not in {t for _, t in did}
        assert said == [("b", "the drive has gone")]

    def test_nothing_to_do_is_done(self):
        assert sources.confirm([], None).is_set()

    def test_stop_ends_the_waiting(self):
        gate = threading.Event()
        sources.confirm([("a", gate.wait)], print)

        class Stopped(Exception):
            pass

        def stop():
            raise Stopped
        try:
            with pytest.raises(Stopped):
                sources.settle(stop)
        finally:
            gate.set()
        assert sources.settle(timeout=20)

    def noted(self, confirm):
        """`(reading, what happened)` for a step that has something to undo."""
        happened = []

        def finished():
            confirm()
            happened.append("confirmed")
        reading = Reading([])
        with reading:
            sources.when_finished(finished, lambda: happened.append("undone"))
        return reading, happened

    def test_a_run_that_fails_undoes_it(self):
        reading, happened = self.noted(lambda: None)
        del reading
        assert sources.settle(timeout=20)
        assert happened == ["undone"]

    def test_a_run_that_works_does_not(self):
        reading, happened = self.noted(lambda: None)
        jobs = [("a", each) for each in reading.confirmations]
        del reading
        sources.confirm(jobs, print)
        del jobs
        assert sources.settle(timeout=20)
        assert sources.settle(timeout=20)
        assert happened == ["confirmed"]

    def test_nor_does_one_that_cannot_be_confirmed_keep_it(self):
        def broken():
            raise OSError("no")
        reading, happened = self.noted(broken)
        sources.confirm([("a", each) for each in reading.confirmations],
                        lambda *_said: None)
        del reading
        assert sources.settle(timeout=20)       # the confirmation...
        assert sources.settle(timeout=20)       # ...and what it left behind
        assert happened == ["undone"]

    def test_one_that_is_kept_for_later(self):
        reading, happened = self.noted(lambda: None)
        for job in sources.give_up(reading.confirmations):
            job()
        assert happened == ["undone"]
        for each in reading.confirmations:      # the next run got there
            each()
        del reading, each
        assert sources.settle(timeout=20)
        assert happened == ["undone", "confirmed"]


def test_finding_nothing_is_still_noted(tmp_path):
    with Reading([]) as reading:
        assert folders.discover(str(tmp_path), [".csv"]) == []
    [read] = reading.record()["reads"]
    assert sources.state(read) == SAME
    pd.DataFrame({"a": [1]}).to_csv(tmp_path / "a.csv")
    assert sources.state(read) == CHANGED
