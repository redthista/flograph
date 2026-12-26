"""What a stopped step says: a sentence, without the name of a Python class in
front of it where the words were written for the user, and for the likely
mistakes with files and columns a sentence of flograph's own."""
import os

import pandas as pd
import pytest

from flograph.core.ai_disclosure import FULL, PROFILE, SCHEMA, STRUCTURE
from flograph.core.ai_disclosure import Disclosure
from flograph.core.script import node_filename
from flograph.engine.context import CancellationToken
from flograph.engine.errors import build_node_error
from flograph.engine.worker import NodeRunnable, WorkerSignals

TABLE = pd.DataFrame({"region": ["N"], "qty": [1]})


def stops(body: str, *, inputs=None, filename=node_filename("n1"),
          module="node"):
    """The error of a step whose run() has this body."""
    source = "def run(table):\n" + "\n".join(
        f"    {line}" for line in body.splitlines())
    space = {"__name__": module}
    exec(compile(source, filename, "exec"), space)
    given = (inputs or {}).get("table")
    try:
        space["run"](given if isinstance(given, pd.DataFrame) else TABLE)
    except Exception as exc:                            # noqa: BLE001
        return build_node_error("n1", source, exc,
                                {"table": TABLE} if inputs is None else inputs)
    raise AssertionError("it did not stop")


# ------------------------------------------------------- the class's name

@pytest.mark.parametrize("body, says", [
    ('raise ValueError("The month is missing")', "The month is missing"),
    ('raise ValueError(\n  "The month "\n  "is missing")',
     "The month is missing"),
    ('raise TypeError("Not a table")', "Not a table"),
    ('raise RuntimeError("The service is away")', "The service is away"),
    ('try:\n  int("x")\nexcept ValueError as e:\n'
     '  raise ValueError("Not a year") from e', "Not a year"),
    ('try:\n  raise ValueError("no")\nfinally:\n  table = None', "no"),
    ('import contextlib\nwith contextlib.suppress(KeyError):\n'
     '  raise ValueError("no")', "no"),
    ('def inner():\n  raise ValueError("no")\ninner()', "no"),
    ('def rows():\n  yield 1\n  raise ValueError("no")\nlist(rows())', "no"),
    ('raise FileNotFoundError("Nothing for May yet")', "Nothing for May yet"),
    ('raise FileNotFoundError("source not found: C:/May sales/a.csv")',
     "source not found: C:/May sales/a.csv"),
    ('raise TimeoutError("It took over 5 minutes")',
     "It took over 5 minutes"),
    ('try:\n  open("gone.csv")\nexcept OSError as e:\n'
     '  raise FileNotFoundError("Nothing for May yet") from e',
     "Nothing for May yet"),
    # after a folder was read (folders.read_files)
    ('gone = OSError(2, "no", "May.csv")\ngone.in_file = "May.csv"\n'
     'raise ValueError("Nothing for May yet") from gone',
     "Nothing for May yet"),
    ('raise ImportError("plotly is not installed — add it")',
     "plotly is not installed — add it"),
])
def test_a_sentence_somebody_wrote_stands_alone(body, says):
    error = stops(body)
    assert error.message == says
    # what is copied from the Code tab ends as Python's own does
    assert error.formatted_tb.splitlines()[-1] == f"{error.exc_type}: {says}"


@pytest.mark.parametrize("body, says", [
    ('int("x")', "ValueError: invalid literal for int() with base 10: 'x'"),
    # one that is only passed on is still Python's
    ('try:\n  int("x")\nexcept ValueError:\n  raise',
     "ValueError: invalid literal for int() with base 10: 'x'"),
    ('try:\n  int("x")\nexcept ValueError as e:\n  raise e',
     "ValueError: invalid literal for int() with base 10: 'x'"),
    ('try:\n  int("x")\nfinally:\n  table = None',
     "ValueError: invalid literal for int() with base 10: 'x'"),
    ('raise KeyError("x")', "KeyError: 'x'"),
    # a path alone doesn't say what is wrong with it
    ('raise FileNotFoundError("x")', "FileNotFoundError: x"),
    ('raise FileNotFoundError("C:/May sales/a b.csv")',
     "FileNotFoundError: C:/May sales/a b.csv"),
    ('raise FileNotFoundError("May sales.csv")',
     "FileNotFoundError: May sales.csv"),
    ('raise ImportError("polars")', "ImportError: polars"),
    ('class Oops(ValueError): pass\nraise Oops("no")', "Oops: no"),
    ('raise ValueError', "ValueError"),
    ('raise ValueError(" ")', "ValueError:  "),
    ('assert False, "no"', "AssertionError: no"),
    ('{"a": 1}["b"]', "KeyError: 'b'"),
])
def test_a_slip_keeps_its_name(body, says):
    assert stops(body).message == says


@pytest.mark.parametrize("module, says", [
    ("flograph.core.headings", "no"), ("flograph_packs.weather", "no"),
    ("flographer", "ValueError: no"), ("pandas.core.frame", "ValueError: no"),
    ("helpers", "ValueError: no")])
def test_whose_words_they_are(module, says):
    """A module goes by its name: a bundled app has no source to look at."""
    assert stops('raise ValueError("no")', filename="gone.py",
                 module=module).message == says


def test_an_error_of_flographs_own_kind():
    from flograph.core.visual_style import StyleError
    space = {"__name__": "flograph.core.visual_style", "Kind": StyleError}
    exec("def fail():\n    raise Kind('no such setting')", space)
    with pytest.raises(StyleError) as stopped:
        space["fail"]()
    assert build_node_error("n", "", stopped.value).message == \
        "no such setting"


def test_one_that_was_never_raised_keeps_its_name():
    """There is nothing to tell by, so nothing is left out."""
    assert build_node_error("n", "", ValueError("no")).message == \
        "ValueError: no"


# --------------------------------------------------- files, and what is in them

def step(registry, type_id, table=None, **settings):
    """The error of a built-in step, run by itself."""
    node = registry.instantiate(f"flograph.{type_id}")
    node.params.update(settings)
    given = {port.name: None for port in node.spec.inputs}
    if table is not None:
        given["table"] = table
    failed, signals = [], WorkerSignals()
    signals.failed.connect(lambda _id, error: failed.append(error))
    NodeRunnable(node.id, node.source, node.params, given,
                 list(node.spec.outputs), CancellationToken(), signals).run()
    return failed[0]


def test_a_file_that_is_not_there(registry, tmp_path):
    path = tmp_path / "it's gone.csv"
    error = step(registry, "io.read_csv", path=str(path))
    assert error.message == (
        f"File not found: {path}. Put it back, or choose it again.")
    assert error.exc_type == "FileNotFoundError"
    assert "[Errno 2]" in error.formatted_tb


def test_a_file_in_a_folder_that_is_not_there(registry, tmp_path):
    """Reading or writing: the words have to be true of both."""
    says = (f"There is no folder {tmp_path / 'new'}. If a file is to be read "
            f"from it, choose the file again. If one is to be written, make "
            f"the folder first.")
    out, here = tmp_path / "new" / "out.txt", tmp_path / "here.txt"
    here.write_text("x")
    assert step(registry, "io.read_csv", path=str(out)).message == says
    for body in (f"open({str(out)!r}, 'w')",
                 f"import shutil\nshutil.copy({str(here)!r}, {str(out)!r})",
                 f"import os\nos.replace({str(here)!r}, {str(out)!r})"):
        assert stops(body).message == says
    # not the folder that both are in
    error = stops(f"import os\nos.replace({str(here) + 'x'!r}, {str(here)!r})")
    assert error.message.startswith(f"File not found: {here}x. ")


def test_a_folder_that_is_not_there(registry, tmp_path):
    error = step(registry, "io.write_csv", TABLE,
                 path=str(tmp_path / "gone" / "out.csv"))
    assert error.message == (f"There is no folder {tmp_path / 'gone'}. Make "
                             f"it first, or choose another.")


def test_a_file_another_program_holds(registry, tmp_path, monkeypatch):
    import builtins
    path, real = tmp_path / "held.csv", open
    path.write_text("a\n1\n")

    def held(file, *args, **kwargs):
        if str(file) == str(path):
            raise PermissionError(13, "Permission denied", str(path))
        return real(file, *args, **kwargs)
    monkeypatch.setattr(builtins, "open", held)
    error = stops(f"open({str(path)!r})")
    assert error.message.startswith(f"{path} can't be opened. If it is open "
                                    f"in another program, such as Excel, ")


def denied(path, onto, winerror=None) -> str:
    """What is said of a file that couldn't be put in the place of another."""
    error = PermissionError(13, "Access is denied", str(path), None, str(onto))
    if winerror is not None:
        class Windows(PermissionError):         # the number is read-only
            pass
        error = Windows(13, "Access is denied", str(path), None, str(onto))
        Windows.winerror = winerror
    return build_node_error("n", "", error).message


def test_a_file_that_cannot_be_replaced(tmp_path):
    """The one to close is the one that was to be replaced, not the new file
    beside it, which is gone again. Windows has a number of its own for a file
    that is held itself while it is moved."""
    new, old = tmp_path / "book.ico.77.part", tmp_path / "book.ico"
    assert denied(new, old).startswith(f"{old} can't be opened. If it is ")
    assert denied(new, old, 5).startswith(f"{old} can't be opened. If it is ")
    assert denied(new, old, 32).startswith(f"{new} can't be opened. If it is ")
    assert denied(new, tmp_path).startswith(f"This is a folder: {tmp_path}. ")


@pytest.mark.skipif(os.name != "nt", reason="only Windows holds a file")
def test_a_held_file_is_named_as_windows_tells_it(tmp_path):
    new, old = tmp_path / "book.part", tmp_path / "book.ico"
    new.write_text("new")
    old.write_text("old")
    with open(old):
        error = stops(f"import os\nos.replace({str(new)!r}, {str(old)!r})")
    assert error.message.startswith(f"{old} can't be opened. ")
    with open(new):
        error = stops(f"import os\nos.replace({str(new)!r}, {str(old)!r})")
    assert error.message.startswith(f"{new} can't be opened. ")


def test_a_json_file_that_is_there_but_cannot_be_opened(
        registry, tmp_path, monkeypatch):
    """pandas before 3.1 says of each of these that it does not exist."""
    path = tmp_path / "held.json"
    said = step(registry, "io.read_json", path=str(path)).message
    assert said.startswith(f"File not found: {path}. ")
    said = step(registry, "io.read_json", path=str(tmp_path)).message
    assert said.startswith(f"This is a folder: {tmp_path}. ")
    held = PermissionError(13, "Permission denied", str(path))
    try:
        raise FileNotFoundError(f"File {path} does not exist") from held
    except FileNotFoundError as exc:
        # as pandas raises it: in a module that is not flograph's
        assert build_node_error("n", "", exc).message.startswith(
            f"{path} can't be opened. If it is open in another program, ")


@pytest.mark.parametrize("reads", ["one after the other", "side by side"])
def test_which_file_of_a_folder(registry, tmp_path, monkeypatch, reads):
    settings = dict(path=str(tmp_path), engine="c",
                    parallel_files=1 if reads == "one after the other" else 2)
    (tmp_path / "1 jan.csv").write_text("a,b\n1,2\n")
    bad = tmp_path / "2 feb.csv"

    bad.write_text("")
    error = step(registry, "io.read_csv_folder", **settings)
    assert error.message.startswith("2 feb.csv: There is nothing to read in ")
    assert "feb" not in told(error, SCHEMA) and "<value>" in told(error, SCHEMA)

    bad.write_text("a,b\n1,2\n3,4,5,6\n")
    error = step(registry, "io.read_csv_folder", **settings)
    assert error.message.startswith("2 feb.csv: Line 3 of the file has 4 ")

    # this one names the file by itself
    import builtins
    real = open

    def held(file, *args, **kwargs):
        if str(file) == str(bad):
            raise PermissionError(13, "Permission denied", str(bad))
        return real(file, *args, **kwargs)
    monkeypatch.setattr(builtins, "open", held)
    error = step(registry, "io.read_csv_folder", **settings)
    assert error.message.startswith(f"{bad} can't be opened. If it is open ")


def test_which_workbook_of_a_folder(registry, tmp_path):
    pytest.importorskip("openpyxl")
    TABLE.to_excel(tmp_path / "1 jan.xlsx")
    (tmp_path / "2 feb.xlsx").write_text("region,qty\nN,1\n")
    assert step(registry, "io.read_excel_folder",
                path=str(tmp_path)).message == (
        "2 feb.xlsx: This is not an Excel file, whatever its name says, or it "
        "has a password.")


def test_a_folder_in_the_place_of_a_file(registry, tmp_path):
    error = step(registry, "io.read_csv", path=str(tmp_path))
    assert error.message == (
        f"This is a folder: {tmp_path}. If a file is wanted here, choose one. "
        f"If not, check that you may open the folder.")


def test_rows_of_different_lengths(registry, tmp_path):
    path = tmp_path / "ragged.csv"
    path.write_text("a,b\n1,2\n3,4,5,6\n")
    error = step(registry, "io.read_csv", path=str(path))
    assert error.message.startswith(
        "Line 3 of the file has 4 values, and there are 2 columns. A value")
    path.write_text("Sales\nMay 2026\na,b,c\n1,2,3\n")
    assert step(registry, "io.read_csv", path=str(path)).message.startswith(
        "Line 3 of the file has 3 values, and there is 1 column. ")


def test_a_file_with_nothing_in_it(registry, tmp_path):
    path = tmp_path / "empty.csv"
    path.write_text("")
    assert step(registry, "io.read_csv", path=str(path)).message == (
        "There is nothing to read in the file. It is empty, or all of it is "
        "skipped.")


def test_a_file_only_named_like_a_workbook(registry, tmp_path):
    pytest.importorskip("openpyxl")
    path = tmp_path / "book.xlsx"
    path.write_text("region,qty\nN,1\n")
    assert step(registry, "io.read_excel", path=str(path)).message == (
        "This is not an Excel file, whatever its name says, or it has a "
        "password.")
    # the step picks the library; the others say it in words of their own
    assert stops(f"import openpyxl\nopenpyxl.load_workbook({str(path)!r})"
                 ).message.startswith("This is not an Excel file")
    assert stops(f"import zipfile\nzipfile.ZipFile({str(path)!r})"
                 ).message == "BadZipFile: File is not a zip file"


# --------------------------------------------------------- columns in a script

HAS = "The table that came in has no column of that name. It has: region, qty"


@pytest.mark.parametrize("body, says", [
    ('table["quantity"]', f"KeyError: 'quantity'. {HAS}"),
    ('table["Jane\'s"]', f"KeyError: \"Jane's\". {HAS}"),
    ('table.groupby("month").sum()', f"KeyError: 'month'. {HAS}"),
    ('table.sort_values("month")', f"KeyError: 'month'. {HAS}"),
    ('table.apply(lambda row: row["month"], axis=1)',
     f"KeyError: 'month'. {HAS}"),
    ('table.loc[:, "month"]', f"KeyError: 'month'. {HAS}"),
    ('table.pop("month")', f"KeyError: 'month'. {HAS}"),
    ('table.merge(table, on="month")', f"KeyError: 'month'. {HAS}"),
    # it looks in a smaller table that nobody has seen
    ('table.pivot_table(index=["region", "month"], values="qty")',
     f"KeyError: 'month'. {HAS}"),
])
def test_a_column_that_is_not_there(body, says):
    assert stops(body).message == says


@pytest.mark.parametrize("body, has", [
    ('PRICES["month"]', "code, price"),
    ('table.apply(lambda row: PRICES["month"], axis=1)', "code, price"),
    ('table.merge(PRICES, left_on="region", right_on="month")',
     "code, price"),
    ('table.assign(new=1)["month"]', "region, qty, new"),
])
def test_a_column_of_another_table_than_the_one_that_came_in(body, has):
    prices = ('import pandas as pd\n'
              'PRICES = pd.DataFrame({"code": ["N"], "price": [2]})\n')
    assert stops(prices + body).message == (
        f"KeyError: 'month'. The table it was looked for in has no column of "
        f"that name. It has: {has}")


@pytest.mark.parametrize("body", [
    # a region that has no price
    'table.apply(lambda row: PRICE[row["region"]], axis=1)',
    'table["region"].apply(lambda region: PRICE[region])',
    'table["region"].map(lambda region: PRICE.loc[region])',
    'table.groupby("region").get_group("S")',
    'table.set_index("region").xs("S")',
    'table.set_index("region").index.get_loc("S")',
    'table.sort_values("S", axis=1)',
    # sentences of pandas, not names
    'table.astype({"amount": int})', 'table.agg({"amount": "sum"})',
    'table.groupby("region")["amount"].sum()', 'table.set_index("month")',
    'table.melt(id_vars="month")', 'pd.get_option("no.such.option")',
])
def test_what_is_no_column_is_not_called_one(body):
    error = stops('import pandas as pd\nPRICE = pd.Series({"X": 1})\n' + body)
    assert "Error: " in error.message
    assert "The table" not in error.message and "It has" not in error.message


@pytest.mark.parametrize("body", [
    'table[["quantity", "x"]]', 'table[["qty", "x"]]',
    'table.drop(columns="x")', 'table.set_index("region").loc["S"]',
    'table.set_index("region")["qty"]["S"]', 'table[3]',
    # it came in with that column, and lost it since
    'table = table.drop(columns="qty")\ntable["qty"]'])
def test_what_may_be_something_else_is_left_as_it_is(body):
    error = stops(body)
    assert error.message.startswith("KeyError: ")
    assert "came in" not in error.message


@pytest.mark.parametrize("inputs", [
    {}, {"left": TABLE, "right": TABLE}, {"table": "text"}])
def test_not_where_nobody_can_say_which_table(inputs):
    assert stops('table["quantity"]', inputs=inputs).message == \
        "KeyError: 'quantity'"


def test_a_wide_table_is_not_listed_whole():
    wide = pd.DataFrame([range(200)], columns=[f"c{i}" for i in range(200)])
    said = stops('table["quantity"]', inputs={"table": wide}).message
    assert said.endswith("c28, c29 and 170 more")


def test_better_words_never_cost_the_error(monkeypatch):
    class Odd:
        iloc = None

        @property
        def columns(self):
            raise MemoryError
    # hasattr passes a MemoryError on
    assert stops('table["quantity"]', inputs={"table": Odd()}).message == \
        "KeyError: 'quantity'"


# ------------------------------------------- a script that never gets to run()

@pytest.mark.parametrize("top, line, says", [
    ("LIMIT = 1\nRATE = LIMIT / 0", 5, "ZeroDivisionError: division by zero"),
    ("def rate():\n    return 1 / 0\nRATE = rate()", 5, "ZeroDivisionError"),
    ("import no_such_package_x", 4, "no_such_package_x"),
    ("RATES = (1, 2", 4, "was never closed"),
    ("eval('1 +')", 4, "SyntaxError: "),
])
def test_a_mistake_at_the_top_has_its_line(top, line, says):
    source = ('NODE = {"label": "Mine", "outputs": [("out", "any")]}\n\n\n'
              f'{top}\n\ndef run(ctx):\n    return {{"out": 1}}\n')
    failed, signals = [], WorkerSignals()
    signals.failed.connect(lambda _id, error: failed.append(error))
    NodeRunnable("n1", source, {}, {}, [], CancellationToken(), signals).run()
    assert failed[0].script_line == line
    assert says in failed[0].message
    assert failed[0].formatted_tb.splitlines()[-1] == failed[0].message


# --------------------------------------------- what the assistant is told of it

def told(error, level, *known) -> str:
    return Disclosure(level, known_columns=known).error_text(
        error.message, error.without_cells)


@pytest.mark.parametrize("level", [STRUCTURE, SCHEMA, PROFILE])
def test_no_folder_and_no_cell_goes_out_with_them(registry, tmp_path, level):
    folder = tmp_path / "Haversham" / "it's 'Merlin'"
    gone = step(registry, "io.read_csv", path=str(folder / "sales.csv"))
    nowhere = step(registry, "io.write_csv", TABLE,
                   path=str(folder / "sales.csv"))
    denied = stops(f"raise PermissionError(13, 'no', {str(folder)!r})")
    folder.mkdir(parents=True)
    not_a_file = step(registry, "io.read_csv", path=str(folder))
    for error in (gone, nowhere, denied, not_a_file):
        assert "Haversham" in error.message
        said = told(error, level)
        assert "Haversham" not in said and "Merlin" not in said, said
        assert "<value>" in said
    # a heading can be a cell: one column per customer, after a pivot
    wide = pd.DataFrame([[1, 2]], columns=["Haversham", "O'Brien Mews"])
    for name in ("Quillfeather", "Jane's 'Osprey'"):
        said = told(stops(f"table[{name!r}]", inputs={"table": wide}), level)
        for piece in ("Haversham", "Brien", "Quillfeather", "Jane", "Osprey"):
            assert piece not in said
        assert said.startswith("KeyError: ") and "no column of that" in said


def test_a_known_column_is_told_as_ever():
    error = stops('table["revenue"]')
    assert told(error, SCHEMA, "revenue").startswith("KeyError: 'revenue'. ")
    assert "revenue" not in told(error, STRUCTURE, "revenue")
    assert told(error, FULL, "revenue") == error.message


def test_a_script_is_read_no_differently_once_it_is_compiled():
    """`python -O`, and a bundle: no source, and other byte code."""
    source = 'def run(table):\n    raise ValueError("no")\n'
    for optimize in (0, 1, 2):
        space = {"__name__": "node"}
        exec(compile(source, node_filename("n1"), "exec", optimize=optimize),
             space)
        with pytest.raises(ValueError) as stopped:
            space["run"](TABLE)
        assert build_node_error("n1", "", stopped.value).message == "no"
