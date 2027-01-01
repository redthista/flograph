"""What the two steps that write Excel files put in the cells: the values as
the table has them, and a word about any that Excel can't hold."""
import datetime as dt
import os

import numpy as np
import openpyxl
import pandas as pd
import pytest

from flograph import workbooks
from flograph.core import compile_run, corrections
from flograph.core.excel_cells import MAX_TEXT
from flograph.engine.errors import build_node_error
from tests.conftest import FakeContext
from tests.test_excel_cells import HOLDS, account_numbers

ONE, SHEETS = "flograph.io.write_excel", "flograph.io.write_excel_sheets"
LONG = 1234567890123456789
FRAME = pd.DataFrame({
    "=id": [LONG, 5], "note": ["=A1+1", "#N/A"], "n": [1, 2.5],
    "kind": pd.Categorical(["-x", "=y"])})


@pytest.fixture(params=[ONE, SHEETS])
def step(registry, tmp_path, request):
    """Runs one of the two, and gives its first sheet and what it said."""
    path = tmp_path / "out.xlsx"

    def run(table, type_id=request.param, **params):
        spec = registry.get(type_id)
        ctx = FakeContext(params={**spec.default_params(), "path": str(path),
                                  **params})
        compile_run(spec.source, "test")(
            ctx, **{"table" if type_id == ONE else "sheet1": table})
        return openpyxl.load_workbook(path).worksheets[0], ctx
    run.path = path
    return run


def values(sheet, **where):
    return [[c.value for c in row] for row in sheet.iter_rows(**where)]


def test_text_stays_text(step):
    before = FRAME.copy()
    sheet, ctx = step(FRAME)
    assert values(sheet) == [
        ["=id", "note", "n", "kind"], [str(LONG), "=A1+1", 1, "-x"],
        ["5", "#N/A", 2.5, "=y"]]
    assert {c.data_type for row in sheet.iter_rows() for c in row} \
        == {"s", "n"}
    assert any("“Text that begins with = is a formula”" in line and
               '"=id"' in line and '"note"' in line and '"kind"' in line
               for line in ctx.logs)
    pd.testing.assert_frame_equal(FRAME, before)


def test_formulas_for_who_asks_for_them(step):
    sheet, ctx = step(FRAME, formulas=True)
    assert sheet["B2"].data_type == "f" and sheet["B2"].value == "=A1+1"
    assert not any("begins with" in line for line in ctx.logs)


def test_a_long_number_arrives_in_full_and_is_named(step):
    sheet, ctx = step(FRAME[["=id", "n"]])
    assert [sheet["A2"].value, sheet["A3"].value] == [str(LONG), "5"]
    assert 'Long numbers in "=id" went as text: Excel keeps only 15 ' \
        "digits." in ctx.logs
    assert not ctx.losses


@pytest.mark.parametrize("held", HOLDS)
def test_account_numbers_beside_a_gap_keep_their_digits(step, held):
    frame, written = account_numbers(held)
    sheet, ctx = step(frame)
    assert [c.value for c in sheet["A"]] == ["account", *written]
    assert 'Long numbers in "account" went as text: Excel keeps only 15 ' \
        "digits." in ctx.logs
    # and where the table has them wrong already
    assert ["may have lost" in line for line in ctx.losses] \
        == [True] * ("loat" in held)


def test_row_labels_and_headings_go_the_same_way(step):
    last = pd.Timestamp("2026-01-31 23:59:59.999999")
    table = pd.DataFrame(
        [[1, 2]], columns=pd.Index([LONG, 7]),
        index=pd.MultiIndex.from_tuples([(float(LONG), last)],
                                        names=["id", None]))
    sheet, ctx = step(table, index=True)
    assert values(sheet) == [
        ["id", None, str(LONG), "7"],
        [str(int(float(LONG))), dt.datetime(2026, 1, 31, 23, 59, 59), 1, 2]]
    assert any('"id" and "headings"' in line for line in ctx.logs)


# ------------------------------------------------------- dates of every kind

def _in(dtype):
    return lambda cells: pd.Series(cells, dtype=dtype)


def _in_arrow(kind, *args):
    def made(cells):
        pa = pytest.importorskip("pyarrow")
        return pd.Series(cells, dtype=pd.ArrowDtype(getattr(pa, kind)(*args)))
    return made


MOMENTS = [pd.Timestamp(text) for text in (
    "2026-04-03 10:30", "2026-04-03", "2026-01-31 23:59:59.999999",
    "1850-06-01", "1900-02-28 10:00")]
IN_EXCEL = [dt.datetime(2026, 4, 3, 10, 30), dt.datetime(2026, 4, 3),
            dt.datetime(2026, 1, 31, 23, 59, 59), "1850-06-01",
            "1900-02-28 10:00:00"]
ABROAD = [moment.tz_localize("Europe/Berlin") for moment in MOMENTS]
#: name: (what holds them, the cells, what has to be in the file)
DATED = {
    **{kind: (_in(kind), MOMENTS, IN_EXCEL) for kind in (
        "datetime64[ns]", "datetime64[us]", "object", "category")},
    "in pyarrow": (_in_arrow("timestamp", "us"), MOMENTS, IN_EXCEL),
    "of numpy": (_in(object), [np.datetime64(moment) for moment in MOMENTS],
                 IN_EXCEL),
    "abroad": (_in(None), ABROAD, IN_EXCEL),
    "abroad in pyarrow": (
        _in_arrow("timestamp", "us", "Europe/Berlin"), ABROAD, IN_EXCEL),
    **{name: (made, [moment.date() for moment in MOMENTS], [
        dt.datetime(2026, 4, 3), dt.datetime(2026, 4, 3),
        dt.datetime(2026, 1, 31), "1850-06-01", "1900-02-28"])
       for name, made in (("days", _in(object)),
                          ("days in pyarrow", _in_arrow("date32")))},
}


@pytest.mark.parametrize("gap", [False, True], ids=["", "with a gap"])
@pytest.mark.parametrize("name", DATED)
def test_a_date_is_a_date_whatever_holds_it(step, name, gap):
    made, cells, written = DATED[name]
    if gap:
        cells, written = [None, *cells], [None, *written]
    sheet, ctx = step(pd.DataFrame({"when": made(cells), "n": 1}))
    assert [c.value for c in sheet["A"][1:]] == written
    assert any("time zone" in line for line in ctx.losses) \
        == ("abroad" in name)


# ------------------------------------------- the workbook that was there before

#: More columns than a sheet has
TOO_WIDE = pd.DataFrame(np.zeros((1, 16_385)))


@pytest.fixture
def there(step):
    """The file of the last run, and whether it is still as it was."""
    step(FRAME)
    before = step.path.read_bytes()

    def same() -> bool:
        return step.path.read_bytes() == before \
            and os.listdir(step.path.parent) == [step.path.name]
    return same


def test_a_step_that_fails_leaves_it_as_it_was(step, there):
    with pytest.raises(ValueError, match="too large"):
        step(TOO_WIDE)
    assert there()
    with pytest.raises(ValueError, match="too large"):
        step(TOO_WIDE, mode="add sheet")
    assert there()


def test_so_does_one_that_is_stopped(step, there, monkeypatch):
    class Stopped(Exception):
        pass

    def stop(self):
        raise Stopped
    monkeypatch.setattr(FakeContext, "check_cancelled", stop)
    with pytest.raises(Stopped):
        step(FRAME.head(1))
    assert there()


def test_one_that_is_open_elsewhere_is_said_before_the_work(
        step, there, monkeypatch):
    def held(path, mode):
        raise PermissionError(13, "Permission denied", path)
    monkeypatch.setattr(workbooks, "open", held, raising=False)
    monkeypatch.setattr(pd.DataFrame, "to_excel", None)
    with pytest.raises(PermissionError) as failed:
        step(FRAME)
    assert failed.value.filename == str(step.path)
    assert there()


@pytest.mark.parametrize("step", [ONE], indirect=True)
def test_a_file_that_cannot_be_is_said_before_the_work(step, monkeypatch):
    monkeypatch.setattr(pd.DataFrame, "to_excel", None)
    with pytest.raises(OSError) as failed:
        step(FRAME, path=str(step.path.parent / "none" / "out.xlsx"))
    said = build_node_error("n", "", failed.value)
    assert "There is no folder" in said.message
    assert said.about["kind"] == "folder"
    with pytest.raises(ValueError, match="must end in .xlsx, .xlsm or .ods"):
        step(FRAME, path=str(step.path.with_suffix(".xls")))
    assert not os.listdir(step.path.parent)


def test_what_excel_cannot_hold_is_said(step):
    sheet, ctx = step(pd.DataFrame({
        "long": ["x" * (MAX_TEXT + 5)], "odd": ["a\x00b"],
        "when": pd.to_datetime(["2026-04-03 10:00"]).tz_localize("UTC"),
        "early": pd.to_datetime(["1850-06-01"])}))
    assert [len(sheet["A2"].value), *values(sheet)[1][1:]] == [
        MAX_TEXT, "ab", dt.datetime(2026, 4, 3, 10), "1850-06-01"]
    assert len(ctx.losses) == 4


def test_a_table_with_nothing_of_the_kind_is_written_without_a_word(step):
    sheet, ctx = step(pd.DataFrame({"a": [1], "b": ["x"]}))
    assert values(sheet) == [["a", "b"], [1, "x"]]
    assert len(ctx.logs) == 1 and not ctx.losses


@pytest.mark.parametrize("step", [ONE], indirect=True)
@pytest.mark.parametrize("header", [True, False])
@pytest.mark.parametrize("index", [True, False])
def test_what_is_around_the_table_is_left_alone(step, header, index):
    """Written into a sheet that has formulas of its own, on every side."""
    down, across = 2 + header, 2 + index
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    ring = [(r, c) for r in range(1, down + 3) for c in range(1, across + 3)
            if r in (1, down + 2) or c in (1, across + 2)]
    for r, c in ring:
        sheet.cell(r, c, "=1+1")
    book.save(step.path)
    table = pd.DataFrame({"x": ["=a", "b"], "y": ["c", "=d"]},
                         index=["=i", "j"])
    sheet, _ = step(table, mode="add sheet", if_sheet_exists="overlay",
                    startrow=1, startcol=1, header=header, index=index)
    assert {sheet.cell(*at).data_type for at in ring} == {"f"}
    inside = [c for row in sheet.iter_rows(2, down + 1, 2, across + 1)
              for c in row]
    assert not any(c.data_type == "f" for c in inside)
    assert sum(str(c.value).startswith("=") for c in inside) == 2 + index


@pytest.mark.parametrize("step", [ONE], indirect=True)
def test_a_sheet_beside_one_of_that_name(step):
    """What is in the old one is none of its business."""
    book = openpyxl.Workbook()
    book.active.title = "Sheet1"
    for row in range(1, 5):
        book.active.cell(row, 1, "=1+1")
    book.save(step.path)
    step(pd.DataFrame({"x": ["=a", "b"]}), mode="add sheet",
         if_sheet_exists="new")
    old, new = openpyxl.load_workbook(step.path).worksheets
    assert [c.data_type for c in old["A"]] == ["f"] * 4
    assert [(c.value, c.data_type) for c in new["A"]] == [
        ("x", "s"), ("=a", "s"), ("b", "s")]
    # nor has a table without columns any
    step(pd.DataFrame(), mode="add sheet", if_sheet_exists="new")
    assert len(openpyxl.load_workbook(step.path).worksheets) == 3


@pytest.mark.parametrize("step", [ONE], indirect=True)
def test_the_corner_that_a_table_leaves_free(step):
    book = openpyxl.Workbook()
    book.active.title = "Sheet1"
    book.active["A1"] = "=1+1"
    book.save(step.path)
    sheet, _ = step(pd.DataFrame({"x": ["=a"]}), index=True,
                    mode="add sheet", if_sheet_exists="overlay")
    assert sheet["A1"].data_type == "f" and sheet["B2"].data_type == "s"


@pytest.mark.parametrize("step", [ONE], indirect=True)
def test_two_rows_of_headings_and_an_empty_table(step):
    table = pd.DataFrame([["=a", 1]], columns=pd.MultiIndex.from_tuples(
        [("=top", "=x"), ("=top", "y")]))
    for header in (True, False):
        sheet, _ = step(table, index=True, header=header)
        assert not any(c.data_type == "f"
                       for row in sheet.iter_rows() for c in row)
        assert "=a" in values(sheet)[-1]
    assert values(step(table.head(0).droplevel(0, axis=1), header=False)[0]
                  ) == []


def test_the_update_says_what_it_put_right():
    for type_id in (ONE, SHEETS):
        said = corrections.since(type_id, "1.1", None)
        assert {each.version for each in said} == {"1.2"}
        assert any("text stays text" in each.says for each in said)
