"""scripts/helper_reach.py: a correction in shared code cannot stay unseen.

A step's saved result counts as current while its own script is the same.
Where the arithmetic is in shared code, a correction there left saved files
showing the old number as current (flograph issue #156). The first test
fails whenever such code changes, until somebody has decided what it means
for the steps that use it, and whenever a step's own script changes and keeps
its version. The rest are about when it should speak, and when it had better
not.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "helper_reach.py"


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("helper_reach", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def now(script):
    return script.survey(script.PACKAGE)


def test_shared_code_and_its_record_agree(script, now):
    problem = script.problem(script.read(), now)
    if problem:
        pytest.fail(problem, pytrace=False)


def test_the_real_steps_are_seen(script, now):
    """An empty record agrees with a survey that finds nothing."""
    assert "io/table" in now["core/sheet/values.py::format_number"]
    assert {"transform/filter_rows", "transform/conditional_column"} <= set(
        now["core/conditions.py::parse_condition"])
    # Excel's functions are only ever looked up in a dict
    assert "io/table" in now["core/sheet/functions_more.py::_fn_today"]
    assert now["engine/scheduler.py::_read_only_view"][1:] == ["every step"]
    files = {name.partition("::")[0] for name in now}
    assert set(script.AROUND_EVERY_STEP) <= files


def test_the_version_on_record_is_the_one_the_user_sees(registry, now):
    read = {spec.type_id.removeprefix("flograph.").replace(".", "/"): spec.version
            for spec in registry.all() if spec.type_id.startswith("flograph.")}
    assert read == {name.removeprefix("nodes/").removesuffix(".py"): entry[1]
                    for name, entry in now.items() if "::" not in name}


FILES = {
    "nodes/io/table.py": '''
NODE = {"label": "Table", "category": "IO", "version": "1.0"}
def run(ctx, table):
    from flograph.core import sheet
    return sheet.compute(table)
''',
    "nodes/transform/pivot.py": '''
NODE = {"label": "Pivot", "category": "Transform", "version": "1.0"}
def run(ctx, table):
    from flograph.core.matrix import pivot as make
    return make(table)
''',
    "nodes/transform/sort.py": '''
NODE = {"label": "Sort", "category": "Transform", "version": "1.0"}
def run(ctx, table):
    return table
''',
    "core/sheet/__init__.py": "from .engine import compute\n",
    "core/sheet/engine.py": '''
from .values import format_number

FUNCTIONS = {}


def compute(table):
    return [FUNCTIONS["ROUND"](format_number(cell)) for cell in table]


def _round(text):
    return text


FUNCTIONS.update({"ROUND": _round})
''',
    "core/sheet/values.py": '''
"""Cell values."""
PLACES = 10


def format_number(value):
    """Shortest clean text."""
    text = repr(round(value, PLACES))     # hides float noise
    return text


def nobody_uses_this(value):
    return value
''',
    "core/matrix.py": '''
from .sheet.values import format_number


class Frame:
    pass


def pivot(table: Frame) -> Frame:
    return format_number(table)
''',
    "engine/worker.py": "def start(run):\n    return run()\n",
    "engine/frames.py": '''
def normalize(value):
    return text(value)
def text(value):
    return value
''',
    "engine/varsubst.py": '''
from ..core.varlinks import substitute
def resolve(params):
    return substitute(params)
''',
    "engine/scheduler.py": '''
def prepare(node):
    return node
def run_everything():
    pass
''',
    "core/varlinks.py": "def substitute(params):\n    return params\n",
    "core/bypass.py": "def hand_on(value):\n    return value\n",
}
VALUES = "core/sheet/values.py"
NUMBER = "core/sheet/values.py::format_number"


@pytest.fixture
def small(script, tmp_path, monkeypatch):
    """A small flograph with its record written, and a way to change it:
    `small(file, old, new)` gives what the test above would then say."""
    package = tmp_path / "src" / "flograph"
    for name, text in FILES.items():
        (package / name).parent.mkdir(parents=True, exist_ok=True)
        (package / name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(script, "ROOT", tmp_path)
    monkeypatch.setattr(script, "PACKAGE", package)
    monkeypatch.setattr(script, "RECORD", tmp_path / "helper_reach.json")
    script.main()

    def change(file: str, old: str, new: str, newline: str = "\n") -> str:
        text = (package / file).read_text(encoding="utf-8")
        assert old in text
        (package / file).write_text(text.replace(old, new), encoding="utf-8",
                                    newline=newline)
        return script.problem(script.read(), script.survey(package))
    return change


class TestItSpeaks:

    def test_says_who_uses_it_and_what_to_do(self, small):
        said = small(VALUES, "return text", "return text or '0'")
        assert f"{NUMBER}\n      used by io/table, transform/pivot" in said
        for part in ('Raise "version"', "src/flograph/nodes/io/table.py",
                     "src/flograph/core/corrections.py",
                     "python scripts/helper_reach.py"):
            assert part in said

    @pytest.mark.parametrize("file, old, new, name, steps", [
        # a number a function goes by
        (VALUES, "PLACES = 10", "PLACES = 2", "PLACES", "io/table, transform/pivot"),
        # called through the package that hands it on
        ("core/sheet/engine.py", "for cell in", "for cell in 2 *", "compute", "io/table"),
        # a function only found in a dict, and what fills the dict
        ("core/sheet/engine.py", "return text", "return text * 2", "_round", "io/table"),
        ("core/sheet/engine.py", '.update({"ROUND"', '.update({"INT"', "FUNCTIONS", "io/table"),
        # another function under the name it was called by
        ("core/matrix.py", "import format_number", "import nobody_uses_this as format_number", "pivot", "transform/pivot"),
        # what every step's settings, inputs and results pass through
        ("engine/frames.py", "return value", "return str(value)", "text", "every step"),
        ("engine/scheduler.py", "return node", "return node.copy()", "prepare", "every step"),
        ("core/varlinks.py", "return params", "return {}", "substitute", "every step"),
    ])
    def test_wherever_the_change_is(self, small, file, old, new, name, steps):
        assert f"{file}::{name}\n      used by {steps}\n" in small(file, old, new)

    def test_when_a_step_changes_and_keeps_its_version(self, small, script):
        said = small("nodes/transform/sort.py", "return table", "return None")
        assert "nodes/transform/sort.py, still 1.0" in said
        for part in ('Raise "version"', "src/flograph/core/corrections.py",
                     "python scripts/helper_reach.py"):
            assert part in said
        # with a new version the record only has to be written again
        said = small("nodes/transform/sort.py", '"1.0"', '"1.1"')
        assert "Nothing to decide" in said
        assert "of another version than before: nodes/transform/sort.py" in said
        script.main()
        assert not script.problem(script.read(), script.survey(script.PACKAGE))

    def test_about_a_step_and_shared_code_at_once(self, small):
        small(VALUES, "return text", "return text or '0'")
        said = small("nodes/transform/sort.py", "return table", "return None")
        assert "nodes/transform/sort.py, still 1.0" in said and NUMBER in said

    def test_a_function_that_is_gone_is_cleared_up(self, small, script):
        small("nodes/transform/pivot.py", '"1.0"', '"1.1"')
        said = small("nodes/transform/pivot.py", "make(table)", "table")
        assert "Nothing to decide" in said
        assert "gone, or no longer used by a step: core/matrix.py::pivot" in said
        assert f"used by other steps than before: {VALUES}::PLACES, {NUMBER}" in said
        script.main()
        assert "core/matrix.py::pivot" not in script.read()
        assert not script.problem(script.read(), script.survey(script.PACKAGE))

    def test_a_function_that_starts_being_used_goes_on_the_record(self, small):
        """Without it, the next change to it would go by unseen."""
        small("nodes/transform/sort.py", '"1.0"', '"1.1"')
        said = small("nodes/transform/sort.py", "    return table",
                     "    from flograph.core.sheet.values import nobody_uses_this"
                     "\n    return nobody_uses_this(table)")
        assert f"newly used by a step: {VALUES}::nobody_uses_this" in said


class TestItKeepsQuiet:

    @pytest.mark.parametrize("old, new", [
        ("# hides float noise", "# 0.1 + 0.2 is 0.3"),
        ('"""Shortest clean text."""', '"""Two lines\n\n    of it."""'),
        ("    text = repr", "\n    # a line of its own\n\n    text = repr"),
        ('"""Cell values."""\n', '"""Cell values."""\nimport math\n'),
        ("def nobody_uses_this", "def a_new_one():\n    pass\n\n\ndef nobody_uses_this"),
        ("(value):\n    return value", "(value):\n    return None"),
    ], ids=["comment", "docstring", "blank lines", "import", "new helper",
            "helper nobody uses"])
    def test_about(self, small, old, new):
        assert not small(VALUES, old, new)

    def test_about_a_function_that_moved_in_its_file(self, small):
        start = FILES[VALUES].index("def format_number")
        end = FILES[VALUES].index("def nobody_uses_this")
        one, other = FILES[VALUES][start:end], FILES[VALUES][end:]
        assert not small(VALUES, one + other, other + "\n\n" + one)

    def test_about_the_line_endings(self, small):
        assert not small(VALUES, "", "", newline="\r\n")

    def test_about_what_a_step_says_of_itself(self, small):
        assert not small("nodes/transform/sort.py", "\nNODE",
                         '\n"""Puts rows in order."""\n\n# by one column\nNODE')

    def test_about_what_is_only_a_note_on_the_type(self, small):
        assert not small("core/matrix.py", "class Frame:\n    pass",
                         "class Frame:\n    rows = 0")

    def test_the_hash_is_the_same_in_every_python(self, script, tmp_path):
        """One record serves them all. What they disagree on is where the
        parts of an f-string are, and how a parsed tree is written out."""
        (tmp_path / "one.py").write_text('''
@wrap(1)    # with a decorator
def words(a, b: int = 1):
    """Goes."""
    return f"""{a:>{b}} # stays

  {[x for x in b if x > {1: 2}[1]]!r}""" + 'é'  # goes
''', encoding="utf-8")
        text = script.Module(tmp_path / "one.py", tmp_path).text("words")
        assert text == ('@wrap(1)\ndef words(a, b: int = 1):\n'
                        '    return f"""{a:>{b}} # stays\n\n'
                        '  {[x for x in b if x > {1: 2}[1]]!r}""" + \'é\'')
