"""What is in a file is what comes in, whichever step or engine reads it.

Every awkward file goes through every step and engine that can read it, and
has to give the one table that was worked out by hand (flograph.readers)."""
import datetime as dt
import json
import os
import sqlite3
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd
import pytest

from flograph import folders, readers, web
from flograph.core import compile_run, dates
from flograph.core.managed_folder import ManagedFolder
from tests.conftest import FakeContext

LONG = 9007199254740993         # a decimal number can't hold the 3


def step(registry, type_id, params, order="day", **inputs):
    """(result, everything it logged, everything it said was lost)"""
    spec = registry.get(f"flograph.{type_id}")
    unknown = set(params) - {param.name for param in spec.params}
    assert not unknown, unknown
    ctx = FakeContext({**spec.default_params(), **params})
    with dates.using(order):
        result = compile_run(spec.source, type_id)(ctx, **inputs)
    return result, "\n".join(ctx.logs), "\n".join(ctx.losses)


def cells(table):
    """A table as headings and rows, with None for a blank."""
    rows = table.astype(object).to_numpy().tolist()
    return list(table.columns), [
        [None if pd.isna(value) else value for value in row] for row in rows]


# --------------------------------------------------------------------- CSV

def _folder(params):
    return {**params, "path": os.path.dirname(params["path"])}


def _as_file(params):
    return {**{{"sep": "separator"}.get(k, k): v for k, v in params.items()}}


CSV_WAYS = {
    **{f"Read CSV, {engine}": ("io.read_csv", lambda p, e=engine: {
        **p, "engine": e}) for engine in ("auto", "python", "pyarrow")},
    **{f"folder, {engine}": ("io.read_csv_folder", lambda p, e=engine: {
        **_folder(p), "engine": e})
       for engine in ("auto", "python", "pyarrow", "polars")},
    "dictionary": ("io.read_csv_dict", _folder),
    "dictionary, polars": ("io.read_csv_dict", lambda p: {
        **_folder(p), "engine": "polars"}),
    **{f"Read File, {engine}": ("io.read_file", lambda p, e=engine: {
        **_as_file(p), "csv_engine": e})
       for engine in ("auto", "python", "pyarrow")},
    "Read File, polars": ("io.read_file", lambda p: {
        **_as_file(p), "engine": "polars"}),
}


@pytest.fixture(params=CSV_WAYS)
def read_csv(request, registry, tmp_path):
    """Puts text in a file and reads it, one way after another."""
    type_id, fit = CSV_WAYS[request.param]
    if "polars" in request.param:
        pytest.importorskip("polars")
    if "pyarrow" in request.param:
        pytest.importorskip("pyarrow")

    def read(text, encoding="utf-8", order="day", **params):
        path = tmp_path / "a.csv"
        path.write_bytes(text if isinstance(text, bytes)
                         else text.encode(encoding))
        result, log, lost = step(
            registry, type_id, fit({**params, "path": str(path)}), order)
        read.lost = lost
        return result["a.csv" if "tables" not in result else "tables"][
            "a.csv"] if type_id.endswith("dict") else result, log + lost
    read.stacks = type_id.endswith("folder")
    return read


D = dt.datetime
CSV_FILES = {
    "every row ends with a comma": (
        "region,units\nN,1,\nS,2,\n", {},
        ["region", "units"], [["N", 1], ["S", 2]], "ends with a separator"),
    "rows have a value more than the headings": (
        "region,units,price\nN,1,2.5,x\nS,2,3.5,y\n", {},
        ["region", "units", "price", "Unnamed: 3"],
        [["N", 1, 2.5, "x"], ["S", 2, 3.5, "y"]], "'Unnamed: 3'"),
    "a comma more and columns picked": (
        "region,units,price\nN,1,2.5,\nS,2,3.5,\n", {"columns": "price, region"},
        ["region", "price"], [["N", 2.5], ["S", 3.5]], ""),
    "a long number beside a blank": (
        f"card,units\n{LONG},1\n,2\n", {},
        ["card", "units"], [[LONG, 1], [None, 2]], ""),
    "a type for a heading with a space, and for a year": (
        "Code ,2025\n007,012\n010,1\n",
        {"dtypes": "Code = string\n2025 = string"},
        ["Code ", "2025"], [["007", "012"], ["010", "1"]], ""),
    "a type for a column that isn't there": (
        "code\n1\n", {"dtypes": "cod = string"}, ["code"], [[1]],
        "No column called 'cod'"),
    "a comma in a heading": (
        'region,"Net, GBP",x\nN,5,1\n', {"columns": 'region, "Net, GBP"'},
        ["region", "Net, GBP"], [["N", 5]], ""),
    "a comma in a heading, as it was picked before": (
        'region,"Net, GBP",x\nN,5,1\n', {"columns": "region, Net, GBP"},
        ["region", "Net, GBP"], [["N", 5]], ""),
    "days first": (
        "d\n05/10/2026\n06/10/2026\n", {"parse_dates": "d"},
        ["d"], [[D(2026, 10, 5)], [D(2026, 10, 6)]], ""),
    "days first, one of them past the 12th": (
        "d\n05/10/2026\n16/10/2026\n", {"parse_dates": "d"},
        ["d"], [[D(2026, 10, 5)], [D(2026, 10, 16)]], ""),
    "no date among dates": (
        "d\n2026-10-05\nTBC\n", {"parse_dates": "d"},
        ["d"], [[D(2026, 10, 5)], [None]], "TBC"),
    "dates in digits": (
        "d\n20261005\n20261006\n", {"parse_dates": "d"},
        ["d"], [[D(2026, 10, 5)], [D(2026, 10, 6)]], ""),
    "a comma and a space": (
        "region, units\nN, 1\nS, 2\n", {"sep": ", "},
        ["region", "units"], [["N", 1], ["S", 2]], ""),
    "two bars": (
        "region||units\nN||1\nS||2\n", {"sep": "||"},
        ["region", "units"], [["N", 1], ["S", 2]], ""),
    "two bars, as a pattern": (
        "region||units\nN||1\nS||2\n", {"sep": r"\|\|"},
        ["region", "units"], [["N", 1], ["S", 2]], ""),
    "a broken bar, and a line break in quotes": (
        'region¦note\nN¦"a\nb"\nZoë¦c\n', {"sep": "¦"},
        ["region", "note"], [["N", "a\nb"], ["Zoë", "c"]], ""),
    "one column": ("a\n1\n2\n", {}, ["a"], [[1], [2]], ""),
    "headings and no rows": ("a,b\n", {}, ["a", "b"], [], ""),
}


@pytest.mark.parametrize("case", CSV_FILES)
def test_a_csv_file(read_csv, case):
    text, params, names, rows, said = CSV_FILES[case]
    table, log = read_csv(text, **params)
    assert cells(table) == (names, rows)
    assert said in log


TEA = pd.DataFrame({"item": ["Tea", "Milk"], "qty": [5, 3]})
ROWS, KEPT = "taken as that and not as a column", "stays in its place"
NAMES = "a warning where tables are stacked, which counts the rows anew"
#: every row has a value more than there are headings: what the rows hold,
#: the row labels, what is said, and whether that is a warning
LONGER = {
    "R, write.table": (
        '"item","qty"\n"1","Tea",5\n"2","Milk",3\n', {},
        TEA.values.tolist(), [1, 2], ROWS, False),
    "pandas, without a heading for them": (
        TEA.to_csv(index_label=False), {},
        TEA.values.tolist(), [0, 1], ROWS, False),
    "R, columns picked": (
        '"item","qty"\n"1","Tea",5\n"2","Milk",3\n', {"columns": "qty"},
        [[5], [3]], [1, 2], ROWS, False),
    "R, after rows were taken out": (
        '"item","qty"\n"1","Tea",5\n"2","Milk",3\n"4","Jam",2\n', {},
        [["Tea", 5], ["Milk", 3], ["Jam", 2]], [1, 2, 4], ROWS, False),
    "R, rows with names": (
        '"kind","qty","note"\n"Tea, green","leaf",5,"a\nb"\n"Milk","whole",NA,NA\n', {},
        [["leaf", 5, "a\nb"], ["whole", None, None]], ["Tea, green", "Milk"], ROWS, NAMES),
    "R, for a spreadsheet with decimal commas": (
        '"kind";"price"\n"Tea";"leaf";1,5\n"Milk";"whole";2,25\n', {"sep": ";", "decimal": ","},
        [["leaf", 1.5], ["whole", 2.25]], ["Tea", "Milk"], ROWS, NAMES),
    "names in quotes, and no numbers": (
        '"kind","note"\n"Tea","leaf","a"\n"Milk","whole","b"\n', {},
        [["Tea", "leaf", "a"], ["Milk", "whole", "b"]], [0, 1], KEPT, True),
    "one row's first value without quotes": (
        '"kind","qty"\n"Tea","leaf",5\nMilk,"whole",3\n', {},
        [["Tea", "leaf", 5], ["Milk", "whole", 3]], [0, 1], KEPT, True),
    "headings without quotes": (
        'kind,qty\n"Tea","leaf",5\n"Milk","whole",3\n', {},
        [["Tea", "leaf", 5], ["Milk", "whole", 3]], [0, 1], KEPT, True),
    "quotes, and a comma at the end": (
        '"item","qty"\n"Tea",5,\n"Milk",3,\n', {},
        TEA.values.tolist(), [0, 1], "ends with a separator", False),
    "values": (
        "item,qty\nN,Tea,5\nS,Milk,3\n", {},
        [["N", "Tea", 5], ["S", "Milk", 3]], [0, 1], KEPT, True),
    "numbers that don't count up": (
        "item,qty\n1001,Tea,5\n1002,Milk,3\n", {},
        [[1001, "Tea", 5], [1002, "Milk", 3]], [0, 1], KEPT, True),
    "the same number all the way": (
        "item,qty\n1,Tea,5\n1,Milk,3\n", {},
        [[1, "Tea", 5], [1, "Milk", 3]], [0, 1], KEPT, True),
    "a comma at the end": (
        "item,qty\nTea,5,\nMilk,3,\n", {},
        TEA.values.tolist(), [0, 1], "ends with a separator", False),
    "line numbers, and a comma at the end": (
        "line,item,qty\n1,Tea,5,\n2,Milk,3,\n", {},
        [[1, "Tea", 5], [2, "Milk", 3]], [0, 1], "counts 1, 2, 3", True),
}


@pytest.mark.parametrize("case", LONGER)
def test_rows_with_a_value_more_than_the_headings(read_csv, case):
    text, params, rows, labels, said, warns = LONGER[case]
    table, log = read_csv(text, **params)
    if labels is not None:
        assert cells(table)[1] == rows
        assert table.index.tolist() == (
            list(range(len(rows))) if read_csv.stacks else labels)
    assert said in log and bool(read_csv.lost) == (
        read_csv.stacks if warns is NAMES else warns)
    if warns is NAMES and read_csv.stacks:
        table, log = read_csv(text, **params, index_col="0")
        assert table.index.tolist() == labels and not read_csv.lost


@pytest.mark.parametrize("blank", ["float64", "datetime64[us]", "datetime64[us, Europe/London]", "timedelta64[us]",
                                   "str", "object", "Int64", "boolean"])
@pytest.mark.parametrize("rows", [2, 0])
def test_a_blank_column_of_any_type_goes_under_any_other(blank, rows):
    lacks = pd.DataFrame({"X": pd.Series([None] * rows, dtype=blank)})
    for held, kind in ((pd.Series([1.5, 2]), "float64"), (pd.Series([1, 2]), "int64" if not rows else "float64"),
                       (pd.Series([1, None], dtype="Int64"), "Int64"), (pd.Series([LONG, 2]), "Int64"),
                       (pd.Series(["a", None], dtype="str"), "str"), (pd.Series([D(2026, 4, 3)] * 2), "datetime64[us]"),
                       (pd.Series([D(2026, 4, 3)] * 2).dt.tz_localize("Europe/London"),
                        "datetime64[us, Europe/London]")):
        held = held if kind[:4] != "date" else held.astype(kind)
        for frames in ([held.to_frame("X"), lacks], [lacks, held.to_frame("X")]):
            table = readers.stack(FakeContext(), frames, ["x", "y"])
            want = [value for frame in frames for value in cells(frame)[1]]
            assert cells(table)[1] == want
            assert str(table["X"].dtype) == kind or kind == "int64" and blank in ("Int64", "boolean")


def test_a_file_from_r_in_part_and_in_another_encoding(read_csv):
    text = '"kind","qty"\n"Caf\u00e9","leaf",5\n"Milk","whole",3\n"Tea","leaf",2\n'
    for rows in (1, 2):
        table, log = read_csv(text, "cp1252", nrows=rows, index_col="0")
        assert table.index.tolist() == ["Caf\u00e9", "Milk"][:rows] and ROWS in log
        assert cells(table) == (["kind", "qty"], [["leaf", 5], ["whole", 3]][:rows])


def test_row_numbers_as_the_index_column(read_csv):
    text = '"item","qty"\n"1","Tea",5\n"2","Milk",3\n'
    for column, names, labels in (("0", ["item", "qty"], [1, 2]),
                                  ("1", ["qty"], ["Tea", "Milk"]),
                                  ("item", ["qty"], ["Tea", "Milk"])):
        table, _ = read_csv(text, index_col=column)
        assert (list(table.columns), table.index.tolist()) == (names, labels)


@pytest.mark.parametrize("encoding, said", [
    ("utf-8", ""), ("utf-8-sig", ""), ("cp1252", "Windows text"),
    ("utf-16", "UTF-16")])
def test_a_csv_in_any_encoding(read_csv, encoding, said):
    table, log = read_csv("name,price,town\nZoë,£1.50,Orléans\n", encoding)
    assert cells(table) == (["name", "price", "town"],
                            [["Zoë", "£1.50", "Orléans"]])
    assert said in log


def test_times_in_parse_dates_go_on_one_day(read_csv):
    table, log = read_csv("in,out\n09:30,17:00\n08:15,4:45 pm\n,Closed\n",
                          parse_dates="in, out")
    assert ((table["out"] - table["in"]).dt.total_seconds() / 3600
            ).tolist()[:2] == [7.5, 8.5]
    assert cells(table)[1][0] == [D(2000, 1, 1, 9, 30), D(2000, 1, 1, 17)]
    assert "'in' holds times without a date, so they go on 1 January 2000" \
        in log
    assert read_csv.lost.count("can't be read") == 1
    assert "1 of 3 values in 'out' can't be read as times and was left " \
        "blank, such as 'Closed'" in read_csv.lost


def test_years_in_parse_dates_are_their_first_day(read_csv):
    table, log = read_csv("y,n\n2024,1\n,2\n2026,3\n", parse_dates="y")
    assert cells(table)[1] == [[D(2024, 1, 1), 1], [None, 2], [D(2026, 1, 1), 3]]
    assert "'y' holds years, read as 1 January of each" in log
    assert not read_csv.lost


def test_other_numbers_have_to_come_out_of_parse_dates(read_csv):
    for held in ("202601", "46115", "1767571200", "2101"):
        with pytest.raises(dates.NotDates, match=f"such as {held}.*For that, "
                                                 "take it out of Parse dates"):
            read_csv(f"d\n{held}\n{held}\n", parse_dates="d")


def test_a_date_that_cannot_be_in_the_flows_order_stops_the_step(read_csv):
    with pytest.raises(dates.DateOrderError, match="04/25/2026"):
        read_csv("d\n04/25/2026\n01/02/2026\n", parse_dates="d")
    table, _ = read_csv("d\n04/25/2026\n01/02/2026\n", parse_dates="d",
                        order="month")
    assert table["d"].tolist() == [D(2026, 4, 25), D(2026, 1, 2)]


def test_a_code_in_a_large_file_is_one_code(read_csv):
    """pandas reads a large file in parts, and 4000 was a number in one part
    and text in another."""
    codes = ["4000", "4001", "4002"] * 23_333 + ["4000"]
    codes[69_000] = "X69000"
    more = ",".join("0" for _ in range(18))
    table, _ = read_csv(
        "account,amount," + ",".join(f"c{n}" for n in range(18)) + "\n"
        + "".join(f"{code},1,{more}\n" for code in codes))
    assert table.groupby("account")["amount"].sum().to_dict() == {
        "4000": 23_333, "4001": 23_333, "4002": 23_333, "X69000": 1}


def test_a_separator_that_is_worked_out(registry, tmp_path):
    path = tmp_path / "a.csv"
    params = {"path": str(path), "sep": "auto"}
    path.write_text("region;units\nN;1;\nS;2;\n")
    table, _, _ = step(registry, "io.read_csv", {**params, "columns": "units"})
    assert cells(table) == (["units"], [[1], [2]])
    path.write_text("region;units\nN;1;\nS;2;3;4\n")
    with pytest.raises(ValueError, match="Set Separator"):
        step(registry, "io.read_csv", params)


def test_an_engine_that_cannot_go_by_the_separator_is_named(registry, tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("a||b\n1||2\n")
    for engine, said in (("c", "not c, which can't go by '||'"),
                         ("pyarrow", "not pyarrow,"), ("python", "")):
        table, log, _ = step(registry, "io.read_csv", {
            "path": str(path), "sep": "||", "engine": engine})
        assert cells(table) == (["a", "b"], [[1, 2]])
        assert said in log and bool(said) == ("python engine" in log)


def test_an_encoding_that_was_asked_for_is_used_as_it_is(registry, tmp_path):
    path = tmp_path / "a.csv"
    path.write_bytes("name\nZoë\n".encode("cp1252"))
    with pytest.raises(ValueError, match="utf-8 text. Clear Encoding"):
        step(registry, "io.read_csv", {"path": str(path), "encoding": "utf-8"})


@pytest.mark.parametrize("engine", ["auto", "python", "pyarrow"])
def test_lines_that_are_left_out_are_counted(registry, tmp_path, engine):
    path = tmp_path / "a.csv"
    path.write_text("a,b\n1,2\n3,4,5\n6,7\n8\n")
    params = {"path": str(path), "on_bad_lines": "skip", "engine": engine}
    table, _, lost = step(registry, "io.read_csv", params)
    assert cells(table) == (["a", "b"], [[1, 2], [6, 7], [8, None]])
    assert lost.startswith("1 of 4 rows was left out")
    path.write_text("a,b\n1,2\n")
    assert step(registry, "io.read_csv", params)[2] == ""
    path.write_text("a,b\n1,2,\n3,4,5,6\n")
    table, _, lost = step(registry, "io.read_csv", params)
    assert cells(table) == (["a", "b"], [[1, 2]])
    assert lost.startswith("1 of 2 rows was left out")


@pytest.mark.parametrize("sep, raw", [
    (",", "town,units\nOrléans,1,\n"), ("||", "town||units\nOrléans||1\n")])
def test_a_managed_file_is_read_the_same_way(registry, sep, raw):
    result, log, _ = step(
        registry, "io.read_managed_file",
        {"filename": "a.csv", "encoding": "", "separator": sep},
        folder=ManagedFolder().with_file("a.csv", raw.encode("cp1252")))
    table = result["table"]
    assert cells(table) == (["town", "units"], [["Orléans", 1]])
    assert "Windows text" in log


@pytest.mark.parametrize("rules", [False, True])
def test_what_a_lookup_file_leaves_open_is_said(registry, rules):
    inputs = {"table": pd.DataFrame({"sku": ["A"], "f": ["v.csv"]}),
              "folder": ManagedFolder().with_file(
                  "v.csv", b"sku,price\nA,10,x\nB,20,y\n")}
    if rules:
        inputs["rules"] = pd.DataFrame({
            "source_file": ["v.csv"], "lookup_file": ["v.csv"],
            "left_on": ["sku"], "right_on": ["sku"]})
    result, _, lost = step(registry, "transform.lookup_chooser", {
        "filename_column": "f", "source_column": "f", "left_on": "sku",
        "right_on": "sku"}, **inputs)
    assert result["table"]["price"].tolist() == [10]
    assert lost.startswith("v.csv: ") and "'Unnamed: 2'" in lost


def test_a_lookup_for_no_rows_keeps_the_headings(registry):
    result, *_ = step(registry, "transform.lookup_chooser", {
        "filename_column": "f", "left_on": "sku", "right_on": "code",
        "columns": "code, price"}, table=pd.DataFrame({"sku": [], "f": []}),
        folder=ManagedFolder())
    assert list(result["table"].columns) == ["sku", "f", "price"]
    assert list(result["diagnostics"].columns) == [
        "main_row", "lookup_file", "key_values", "reason"]


# ------------------------------------------------------------------- Excel

EXCEL_WAYS = {
    **{f"Read Excel, {e}": ("io.read_excel", lambda p, e=e: {
        **p, "engine": e}) for e in ("auto", "openpyxl", "calamine")},
    **{f"folder, {e}": ("io.read_excel_folder", lambda p, e=e: {
        **_folder(p), "engine": e})
       for e in ("auto", "openpyxl", "calamine", "polars")},
    **{f"Read File, {e}": ("io.read_file", lambda p, e=e: {
        **p, "excel_engine": e}) for e in ("auto", "openpyxl", "calamine")},
    "Read File, polars": ("io.read_file", lambda p: {**p, "engine": "polars"}),
}


@pytest.fixture(params=EXCEL_WAYS)
def read_excel(request, registry, tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    if "calamine" in request.param:
        pytest.importorskip("python_calamine")
    type_id, fit = EXCEL_WAYS[request.param]

    def read(sheets, order="day", **params):
        book = openpyxl.Workbook()
        book.remove(book.active)
        for name, rows in sheets.items():
            sheet = book.create_sheet(name)
            for row in rows:
                sheet.append(row)
        book.save(tmp_path / "a.xlsx")
        result, log, lost = step(registry, type_id, fit(
            {**params, "path": str(tmp_path / "a.xlsx")}), order)
        return result, log + lost
    return read


JAN, FEB = D(2026, 1, 1), D(2026, 2, 1)
EXCEL_FILES = {
    "a title above the headings": (
        {"S": [["ACME sales"], ["By finance"], [], ["Region", "Units", "Price"],
               ["N", 10, 1.5], ["S", 20, 2.5], [], ["E", 30, 3.5]]},
        {"skiprows": 3}, ["Region", "Units", "Price"],
        [["N", 10, 1.5], ["S", 20, 2.5], [None] * 3, ["E", 30, 3.5]]),
    "dates, a year and a repeat for headings": (
        {"S": [["Region", JAN, 2025, "Units", "Units", None],
               ["N", 10, 20, 1, 2, 3]]}, {},
        ["Region", JAN, 2025, "Units", "Units.1", "Unnamed: 5"],
        [["N", 10, 20, 1, 2, 3]]),
    "columns picked by a year and a date": (
        {"S": [["Region", JAN, 2025], ["N", 10, 20]]},
        {"columns": "2025, 2026-01-01"}, [JAN, 2025], [[10, 20]]),
    "columns by letter": (
        {"S": [["a", "b", "c"], [1, 2, 3]]}, {"columns": "A:B"},
        ["a", "b"], [[1, 2]]),
    "a time and a code": (
        {"S": [["at", "id"], [dt.time(9, 30), 1001], [None, 1002], [None, None],
               [None, 7]]}, {"dtypes": "id = string"},
        ["at", "id"], [[dt.time(9, 30), "1001"], [None, "1002"], [None, None],
                       [None, "7"]]),
    "one code as a number and as text": (
        {"S": [["acct", "amt"], [4000, 10], ["4000", 20], ["X150", 1]]}, {},
        ["acct", "amt"], [["4000", 10], ["4000", 20], ["X150", 1]]),
    "a long number beside a blank row": (
        {"S": [["n"], [1], [None], [2]]}, {}, ["n"], [[1], [None], [2]]),
    "dates in digits": (
        {"S": [["d"], [20261005], [20261006]]}, {"parse_dates": "d"},
        ["d"], [[D(2026, 10, 5)], [D(2026, 10, 6)]]),
    "dates as cells and as text": (
        {"S": [["d", "x"], [D(2026, 10, 5), 1], ["06/10/2026", 2]]},
        {"parse_dates": "d"},
        ["d", "x"], [[D(2026, 10, 5), 1], [D(2026, 10, 6), 2]]),
    "no headings": (
        {"S": [["a", 1], ["b", 2]]}, {"header": False},
        [0, 1], [["a", 1], ["b", 2]]),
    "a column picked from every sheet, one of them empty": (
        {"A": [["a", "b"], [1, 2]], "B": [], "C": [["b", "a"], [3, 4]]},
        {"sheet_name": "*", "columns": "a"},
        ["sheet", "a"], [["A", 1], ["C", 4]]),
    "every sheet": (
        {"Jan": [["Region", "Units"], ["N", 1], ["S", 2]],
         "Feb": [["Units", "Region"], [3, "N"]],
         "Mar": [["region ", "Units"], ["N", 4]],
         "Apr": [["Region ", "Units"], ["N", 5]],
         "Empty": []}, {"sheet_name": "*"},
        ["sheet", "Region", "Units", "region "],
        [["Jan", "N", 1, None], ["Jan", "S", 2, None], ["Feb", "N", 3, None],
         ["Mar", None, 4, "N"], ["Apr", "N", 5, None]]),
}


@pytest.mark.parametrize("case", EXCEL_FILES)
def test_a_workbook(read_excel, case):
    sheets, params, names, rows = EXCEL_FILES[case]
    table, _ = read_excel(sheets, **params)
    assert cells(table) == (names, rows)
    if "header" not in params:
        assert list(map(type, table.columns)) == list(map(type, names))


def test_text_far_down_a_column_of_numbers(read_excel):
    codes = [*range(4000, 4300), "X150", "X250", 4999]
    table, _ = read_excel({"S": [["code"], *([code] for code in codes)]})
    assert table["code"].tolist() == codes


def test_a_sheet_can_be_called_2026(read_excel):
    sheets = {"Sheet": [["a"], [1]], "2026": [["a"], [2]]}
    assert read_excel(sheets, sheet_name="2026")[0]["a"].tolist() == [2]
    assert read_excel(sheets, sheet_name="1")[0]["a"].tolist() == [2]
    assert read_excel(sheets, sheet_name="0")[0]["a"].tolist() == [1]


def test_the_index_column_of_every_sheet(read_excel):
    table, _ = read_excel({"A": [["id", "v"], [1001, 1.5]],
                           "B": [["id", "v"], [1002, 2.5]]},
                          sheet_name="*", index_col="id")
    assert table.index.tolist() == [1001, 1002] and table.index.name == "id"
    assert cells(table) == (["sheet", "v"], [["A", 1.5], ["B", 2.5]])


def test_a_saved_polars_setting_is_read_by_what_auto_takes(registry, tmp_path):
    pytest.importorskip("openpyxl")
    pd.DataFrame({"a": [1]}).to_excel(tmp_path / "a.xlsx", index=False)
    _, log, _ = step(registry, "io.read_excel_folder",
                     {"path": str(tmp_path), "engine": "polars"})
    assert "not polars" in log



#: text and numbers as a workbook holds them, and as they come in
TYPED = {
    "zeros in front": (["007", "0123"], ["007", "0123"]),
    "what looks like a number": (["1E5", " 12 "], ["1E5", " 12 "]),
    "words for a blank": (["NA", "None", None], ["NA", "None", None]),
    "TRUE as text": (["TRUE", "no"], ["TRUE", "no"]),
    "numbers, and a word for a blank": ([5, "n/a"], [5, None]),
    "numbers": ([5, None, 7], [5, None, 7]),
    "ticks": ([True, None, False], [True, None, False]),
    "dates": ([JAN, None], [JAN, None]),
    "a code of both kinds": (["A12", 1001], ["A12", 1001]),
}


@pytest.mark.parametrize("engine", ["auto", "openpyxl", "calamine", "polars"])
@pytest.mark.parametrize("case", TYPED)
def test_a_folder_of_workbooks_leaves_text_as_text(registry, tmp_path, engine,
                                                   case):
    pytest.importorskip("openpyxl")
    if engine == "calamine":
        pytest.importorskip("python_calamine")
    typed, want = TYPED[case]
    pd.DataFrame({"n": range(len(typed)), "x": pd.Series(typed, dtype=object)}
                 ).to_excel(tmp_path / "a.xlsx", index=False)
    table, _, lost = step(registry, "io.read_excel_folder",
                          {"path": str(tmp_path), "engine": engine})
    assert cells(table) == (["n", "x"], [[n, x] for n, x in enumerate(want)])
    assert lost == ""


@pytest.mark.parametrize("params, want", [
    ({}, ["1,234", "007"]), ({"dtypes": "x = string"}, ["1,234", "007"]),
    ({"thousands": ","}, [1234, 7])])
def test_text_in_a_workbook_is_a_number_where_a_setting_says_so(
        registry, tmp_path, params, want):
    pytest.importorskip("openpyxl")
    pd.DataFrame({"x": ["1,234", "007"]}).to_excel(tmp_path / "a.xlsx", index=False)
    table, _, _ = step(registry, "io.read_excel_folder",
                       {"path": str(tmp_path), **params})
    assert table["x"].tolist() == want


def test_a_code_is_one_code_in_every_workbook(registry, tmp_path):
    pytest.importorskip("openpyxl")
    for name, codes in (("a", ["007", "0123"]), ("b", ["007", "A12"])):
        pd.DataFrame({"code": codes, "units": [1, 2]}).to_excel(
            tmp_path / f"{name}.xlsx", index=False)
    table, _, _ = step(registry, "io.read_excel_folder", {"path": str(tmp_path)})
    assert table.groupby("code")["units"].sum().to_dict() == {
        "007": 2, "0123": 2, "A12": 2}


# --------------------------------------------------------- a folder of files

@pytest.fixture(params=["auto", "python", "pyarrow", "polars"])
def read_folder(request, registry, tmp_path):
    if request.param in ("pyarrow", "polars"):
        pytest.importorskip(request.param)

    def read(files, order="day", **params):
        for name, text in files.items():
            (tmp_path / name).write_bytes(
                text if isinstance(text, bytes) else text.encode())
        return step(registry, "io.read_csv_folder", {
            **params, "path": str(tmp_path), "engine": request.param}, order)
    return read


FOLDERS = {
    "a code that is a number in one file": (
        {"a.csv": "acct,amt\n4000,10\n00123,1\n",
         "b.csv": "acct,amt\n4000,5\nX150,7\n00123,2\n"}, {},
        ["acct", "amt"], [["4000", 10], ["00123", 1], ["4000", 5], ["X150", 7],
                          ["00123", 2]], "'acct' is text in b.csv"),
    "headings with a space, in another order, and one missing": (
        {"a.csv": "Region,Amount,Price\nN,10,1\n", "b.csv": "Amount ,Region\n20,N\n"},
        {}, ["Region", "Amount", "Price"], [["N", 10, 1], ["N", 20, None]],
        "b.csv: no column 'Price'"),
    "one date order for all of the files": (
        {"a.csv": "d\n05/10/2026\n", "b.csv": "d\n16/10/2026\n"},
        {"parse_dates": "d"}, ["d"], [[D(2026, 10, 5)], [D(2026, 10, 16)]], ""),
    "dates in one file and text in the other": (
        {"a.csv": "d\n2026-10-05\n", "b.csv": "d\nTBC\n"}, {"parse_dates": "d"},
        ["d"], [[D(2026, 10, 5)], [None]], "TBC"),
    "dates in digits in one file": (
        {"a.csv": "d\n20261005\n", "b.csv": "d\n2026-10-06\n"},
        {"parse_dates": "d"}, ["d"], [[D(2026, 10, 5)], [D(2026, 10, 6)]], ""),
    "tabs in one, and a readme": (
        {"a.csv": "region,units\nN,1\n", "b.tsv": "region\tunits\nS\t2\n",
         "readme.txt": "These files come from finance\nask Jo\n"},
        {"exclude_pattern": "readme*"},
        ["region", "units"], [["N", 1], ["S", 2]], "read with tabs"),
    "each in its own encoding": (
        {"a.csv": "name\nZoë\n".encode("cp1252"), "b.csv": "name\nZoë\n"}, {},
        ["name"], [["Zoë"], ["Zoë"]], "a.csv: not UTF-8"),
    "a long number and a file without the column": (
        {"a.csv": f"id\n{LONG}\n", "b.csv": "x\n1\n"}, {},
        ["id", "x"], [[LONG, None], [None, 1]], ""),
    "a file with only headings": (
        {"a.csv": "a,n\n", "b.csv": "a,n\nx,1\n"}, {},
        ["a", "n"], [["x", 1]], ""),
}


@pytest.mark.parametrize("case", FOLDERS)
@pytest.mark.parametrize("workers", [1, 3])
def test_a_folder(read_folder, case, workers):
    files, params, names, rows, said = FOLDERS[case]
    table, log, lost = read_folder(files, parallel_files=workers, **params)
    assert cells(table) == (names, rows)
    assert said in log + lost


def test_the_readme_is_named(read_folder):
    _, log, _ = read_folder({"a.csv": "region\nN\n", "b.csv": "region\nS\n",
                             "readme.txt": "About\nask Jo\n"})
    assert "readme.txt has none of the headings that the others have" in log


def test_the_index_column_and_where_a_row_came_from(read_folder, tmp_path):
    table, _, _ = read_folder(
        {"a.csv": "id,v\n1001,1.5\n1002,2.5\n", "b.csv": "id,v\n1003,1.5\n"},
        index_col="id", add_source_file=True)
    assert table.index.tolist() == [1001, 1002, 1003]
    assert list(table.columns)[-1] == "v"
    assert table.iloc[2, 0].endswith("b.csv")
    at, _, _ = read_folder({}, index_col="0", add_source_file=True)
    assert at.index.name == "id"


def test_a_file_that_cannot_be_read_is_named(read_folder):
    with pytest.raises(Exception, match="b.csv: "):
        read_folder({"a.csv": "a\n1\n", "b.csv": ""})


def test_a_folder_that_cannot_be_opened_stops_the_step(tmp_path, monkeypatch):
    (tmp_path / "2026").mkdir()
    scandir = os.scandir

    def refuse(path="."):
        if os.path.basename(str(path)) == "2026":
            raise PermissionError(13, "Access is denied", str(path))
        return scandir(path)
    monkeypatch.setattr(os, "scandir", refuse)
    (tmp_path / "a.csv").write_text("a\n1\n")
    with pytest.raises(Exception, match="2026.*Exclude folders"):
        folders.discover(str(tmp_path), (".csv",), "", "", recursive=True)


def test_months_from_different_workbooks_are_not_added_together(
        registry, tmp_path):
    pytest.importorskip("openpyxl")
    mar = D(2026, 3, 1)
    for name, row, values in (("a", ["Region", JAN, FEB], ["N", 10, 20]),
                              ("b", ["Region", FEB, mar], ["N", 30, 40])):
        pd.DataFrame([values], columns=row).to_excel(
            tmp_path / f"{name}.xlsx", index=False)
    for engine in ("auto", "polars", "openpyxl"):
        table, _, _ = step(registry, "io.read_excel_folder", {
            "path": str(tmp_path), "engine": engine})
        assert table[[JAN, FEB, mar]].sum().tolist() == [10, 50, 40]


def test_a_step_that_was_made_from_a_folder_reader_still_works():
    """Its code in the flow calls folders.stack with frames and files."""
    ctx = FakeContext()
    table = folders.stack(ctx, [pd.DataFrame({"a": [1]}),
                                pd.DataFrame({"a ": [2]})], ["x.csv", "y.csv"])
    assert table["a"].tolist() == [1, 2]
    with pytest.raises(ValueError, match="no rows read"):
        folders.stack(ctx, [], ["x.csv"])


def test_types_that_differ_only_through_blanks():
    """No table's blanks decide the type of a column."""
    ctx = FakeContext()
    whole, blank, gaps = (pd.DataFrame({"n": values}) for values in (
        [1, 2], pd.Series([None, None], dtype="str"), [3.0, None]))
    for frames in ([whole, blank], [blank, whole], [whole, gaps, blank]):
        table = readers.stack(ctx, frames, list("abc")[:len(frames)])
        assert pd.api.types.is_numeric_dtype(table["n"]), table.dtypes
        assert table["n"].sum() == sum(f["n"].astype(float).sum()
                                       for f in frames)
    kinds = pd.DataFrame({"c": pd.Categorical(["x"]),
                          "d": pd.to_datetime(["2026-01-01"])})
    table = readers.stack(ctx, [kinds, kinds, kinds.head(0)], list("abc"))
    assert table["d"].dtype.kind == "M" and table["c"].tolist() == ["x", "x"]
    assert ctx.losses == []


@pytest.mark.parametrize("one, other, kind", [
    (pd.Series([1, None], dtype="int64[pyarrow]"), [2.5], "double[pyarrow]"),
    (pd.Series([1, None], dtype="Int64"), [2], "Int64"),
    ([2 ** 63 + 5], [-1], "float64"), ([1e300], [LONG], "float64"),
    ([Decimal("1.10")], [Decimal("2")], "object"),
    ([True], [False], "bool"), ([dt.time(9)], ["x"], "object"),
    ([[1, 2]], ["x"], "object"),
    (pd.Categorical(["x"], ["x", "y"]), pd.Categorical(["y"], ["x", "y"]),
     "category"),
    (pd.to_datetime(["2026-01-01"], utc=True), pd.to_datetime(["2026-01-02"]),
     "object"),
])
def test_other_kinds_of_columns_are_stacked_as_pandas_does(one, other, kind):
    frames = [pd.DataFrame({"a": one}), pd.DataFrame({"a": other})]
    table = readers.stack(FakeContext(), frames, ["x", "y"])
    assert str(table["a"].dtype) == kind
    pd.testing.assert_frame_equal(table, pd.concat(frames, ignore_index=True))


@pytest.mark.parametrize("parse, file, want", [
    ("csv", b"region,units\nN,1,\nS,2,\n", [["N", 1], ["S", 2]]),
    ("csv", f"card,name\n{LONG},Zo\u00eb\n,Ann\n".encode("cp1252"), [[LONG, "Zo\u00eb"], [None, "Ann"]]),
    ("json", b'[{"date": "05/10/2026", "n": 1}, {"date": "16/10/2026", "n": 2}]',
     [[D(2026, 10, 5), 1], [D(2026, 10, 16), 2]]),
    ("json", f'[{{"card": {LONG}, "n": 1}}, {{"card": null, "n": 2}}]'.encode(), [[LONG, 1], [None, 2]])])
def test_a_file_from_dataiku(registry, monkeypatch, parse, file, want):
    """It is read as the same file from a disk would be."""
    from contextlib import nullcontext
    from types import SimpleNamespace as Some

    from flograph.nodes.connect import _dataiku
    folder = Some(get_file=lambda path: nullcontext(Some(content=file)))
    monkeypatch.setattr(_dataiku, "connect", lambda *_, **__: (
        None, Some(get_managed_folder=lambda name: folder)))
    table, *_ = step(registry, "connect.dataiku_source", {
        "operation": "download file", "folder_id": "f", "path": "/a", "parse": parse})
    assert cells(table)[1] == want


# -------------------------------------------------------------------- JSON

JSON_FILES = {
    "a code with zeros": (
        [{"id": "007", "n": 1}], {"dtypes": "id = string"},
        ["id", "n"], [["007", 1]]),
    "a long number beside a blank": (
        [{"card": LONG, "n": 1}, {"card": None, "n": 2}], {},
        ["card", "n"], [[LONG, 1], [None, 2]]),
    "a field that comes late": (
        [{"a": n} for n in range(3)] + [{"a": 3, "late": "x"}], {},
        ["a", "late"], [[0, None], [1, None], [2, None], [3, "x"]]),
    "days first": (
        [{"date": "05/10/2026"}, {"date": "16/10/2026"}], {},
        ["date"], [[D(2026, 10, 5)], [D(2026, 10, 16)]]),
    "a date that is not one": (
        [{"date": "2026-10-05"}, {"date": "TBC"}], {},
        ["date"], [["2026-10-05"], ["TBC"]]),
}


@pytest.mark.parametrize("case", JSON_FILES)
@pytest.mark.parametrize("layout", ["records", "lines"])
@pytest.mark.parametrize("type_id, how", [
    ("io.read_json", {}), ("io.read_file", {}),
    ("io.read_file", {"engine": "polars"}),
    ("io.read_json", {"flatten": True})])
def test_a_json_file(registry, tmp_path, type_id, how, layout, case):
    records, params, names, rows = JSON_FILES[case]
    if how.get("engine"):
        pytest.importorskip("polars")
    if how.get("flatten") and case == "days first":
        rows = [["05/10/2026"], ["16/10/2026"]]     # Flatten detects none
    path = tmp_path / "a.json"
    path.write_text(json.dumps(records) if layout == "records" else
                    "\n".join(map(json.dumps, records)))
    table, _, _ = step(registry, type_id, {
        **params, **how, "path": str(path), "layout": layout})
    assert cells(table) == (names, rows)


SECONDS = [1767571200, 1770681600, 157766400]    # two days in 2026, one in 1975


@pytest.mark.parametrize("type_id, how", [
    ("io.read_json", {}), ("io.read_file", {}),
    ("io.read_file", {"engine": "polars"})])
@pytest.mark.parametrize("name, unit", [
    ("seconds", 1), ("milliseconds", 10 ** 3), ("microseconds", 10 ** 6),
    ("nanoseconds", 10 ** 9)])
@pytest.mark.parametrize("blank", [False, True])
def test_a_moment_counted_from_1970(registry, tmp_path, type_id, how, name,
                                    unit, blank):
    if how.get("engine"):
        pytest.importorskip("polars")
    path = tmp_path / "a.json"
    path.write_text(json.dumps([{"date": n * unit} for n in SECONDS]
                               + [{"date": None}] * blank))
    table, log, _ = step(registry, type_id, {"path": str(path), **how})
    assert cells(table)[1] == [[D(2026, 1, 5)], [D(2026, 2, 10)],
                               [D(1975, 1, 1)]] + [[None]] * blank
    assert f"'date' holds numbers, read as {name} since 1970" in log


@pytest.mark.parametrize("values", [
    [1, 45000], [2025, 2026], [20261005, 20261006], [202610051430, 202610060915],
    [20261005143000, 20261006091500], [0, 1767571200], [-86400, 1767571200],
    [-86400000, -172800000], [True, False], [1.5, 2.5]])
def test_a_number_that_counts_no_moment_stays_one(registry, tmp_path, values):
    path = tmp_path / "a.json"
    path.write_text(json.dumps([{"date": value} for value in values]))
    table, log, _ = step(registry, "io.read_json", {"path": str(path)})
    assert table["date"].tolist() == values and "1970" not in log


@pytest.mark.parametrize("encoding, said", [
    ("utf-8", ""), ("utf-8-sig", ""), ("cp1252", "Windows text"),
    ("utf-16", "UTF-16")])
@pytest.mark.parametrize("layout", ["records", "lines"])
@pytest.mark.parametrize("flatten", [False, True])
def test_a_json_file_in_any_encoding(registry, tmp_path, encoding, said, layout,
                                     flatten):
    path = tmp_path / "a.json"
    record = json.dumps({"Größe": "Zoë", "note": "a\nb"}, ensure_ascii=False)
    path.write_bytes((f"[{record}]" if layout == "records" else f"{record}\n{record}\n")
                     .encode(encoding))
    table, log, _ = step(registry, "io.read_json", {
        "path": str(path), "layout": layout, "flatten": flatten})
    assert cells(table.head(1)) == (["Größe", "note"], [["Zoë", "a\nb"]])
    assert said in log


def test_a_field_far_down_a_file_of_json_lines(registry, tmp_path):
    pytest.importorskip("polars")
    path = tmp_path / "a.jsonl"
    path.write_text("\n".join([json.dumps({"a": n}) for n in range(1500)]
                              + ['{"a": 1500, "late": "x"}']))
    for engine in ("pandas", "polars"):
        table, _, _ = step(registry, "io.read_file",
                           {"path": str(path), "engine": engine})
        assert table["late"].tolist()[-1] == "x"


def test_a_long_number_inside_a_nested_object():
    table = readers.from_records([{"a": {"id": LONG}}, {"a": {}}, {"b": True}])
    assert table["a.id"].tolist()[0] == LONG
    assert table["b"].tolist()[2] is True


# ----------------------------------------------------------------- Parquet

PARQUET = pd.DataFrame({
    "region": ["N", "S", "N", "E"], "units": [1, 20, 30, 4],
    "acct": ["00123", "00456", "123", "7"],
    "day": pd.to_datetime(["2026-01-01", "2026-02-01", "2026-03-01", None]),
    "paid": [True, False, True, False]})


@pytest.mark.parametrize("filters, left", [
    ("units >= 10", [20, 30]), ("region == N\nunits > 1", [30]),
    ("region in N, E", [1, 30, 4]), ("region not in N, E", [20]),
    ("acct == 00123", [1]), ("day >= 2026-02-01", [20, 30]),
    ("day < 01/03/2026", [1, 20]), ("paid == true", [1, 30]),
    ("units != 20", [1, 30, 4]), ("", [1, 20, 30, 4])])
@pytest.mark.parametrize("engine", ["auto", "pyarrow", "fastparquet"])
@pytest.mark.parametrize("columns", ["", "units"])
def test_row_filters(registry, tmp_path, engine, filters, left, columns):
    pytest.importorskip("fastparquet" if engine == "fastparquet" else "pyarrow")
    PARQUET.to_parquet(tmp_path / "a.parquet")
    for type_id, params in (
            ("io.read_parquet", {"engine": engine}),
            ("io.read_file", {"parquet_engine": engine}),
            ("io.read_parquet_folder", {"engine": engine})):
        path = tmp_path if type_id.endswith("folder") else tmp_path / "a.parquet"
        table, _, _ = step(registry, type_id, {
            **params, "path": str(path), "filters": filters, "columns": columns})
        assert table["units"].tolist() == left, type_id
        assert len(table.columns) == (1 if columns else 5)


@pytest.mark.parametrize("filters, said", [
    ("units > ten", "'units' holds numbers, and 'ten' isn't one"),
    ("day > soon", "'day' holds dates, and 'soon' isn't one"),
    ("paid == maybe", "neither"), ("unit > 1", "No column called 'unit'")])
def test_a_row_filter_that_cannot_be_right(registry, tmp_path, filters, said):
    pytest.importorskip("pyarrow")
    PARQUET.to_parquet(tmp_path / "a.parquet")
    with pytest.raises(ValueError, match=said):
        step(registry, "io.read_parquet", {
            "path": str(tmp_path / "a.parquet"), "filters": filters})


def test_read_file_does_with_parquet_what_its_panel_says(registry, tmp_path):
    pytest.importorskip("pyarrow")
    pd.DataFrame({"region": ["N"], "units": [7], "when": ["05/10/2026"]}
                 ).to_parquet(tmp_path / "a.parquet")
    for engine in ("pandas", "polars"):
        if engine == "polars":
            pytest.importorskip("polars")
        table, log, _ = step(registry, "io.read_file", {
            "path": str(tmp_path / "a.parquet"), "engine": engine,
            "dtypes": "units = string", "parse_dates": "when",
            "index_col": "region", "thousands": ","})
        assert table.index.tolist() == ["N"]
        assert cells(table) == (["units", "when"], [["7", D(2026, 10, 5)]])
        assert "filled in, but not used for parquet: Thousands" in log


def test_a_folder_of_parquet_files(registry, tmp_path):
    pytest.importorskip("pyarrow")
    pd.DataFrame({"region": ["N"], "units": [1], "id": [LONG]}
                 ).set_index("region").to_parquet(tmp_path / "a.parquet")
    pd.DataFrame({"region": ["S"], "units ": [2]}
                 ).set_index("region").to_parquet(tmp_path / "b.parquet")
    for engine in ("auto", "fastparquet"):
        if engine == "fastparquet":
            pytest.importorskip(engine)
        table, log, _ = step(registry, "io.read_parquet_folder",
                             {"path": str(tmp_path), "engine": engine})
        assert table.index.tolist() == ["N", "S"]
        assert table["units"].tolist() == [1, 2]
        assert table["id"].tolist()[0] == LONG
        assert "'units '" in log


def test_time_cells_of_a_workbook_in_parse_dates(registry, tmp_path):
    path = str(tmp_path / "a.xlsx")
    pd.DataFrame({"in": [dt.time(9, 30)], "out": ["17:00"], "y": [2026]}
                 ).to_excel(path, index=False)
    for name in ("read_excel", "read_file", "read_excel_folder"):
        table, _, lost = step(registry, f"io.{name}", {
            "path": str(tmp_path) if "folder" in name else path,
            "parse_dates": "in, out, y"})
        assert cells(table[["in", "out", "y"]])[1] == [
            [D(2000, 1, 1, 9, 30), D(2000, 1, 1, 17), D(2026, 1, 1)]]
        assert not lost


def test_times_in_a_json_file(registry, tmp_path):
    path = tmp_path / "a.json"
    path.write_text(json.dumps([
        {"start_time": "09:30", "end_time": "17:00", "lead_time": "26:10"},
        {"start_time": None, "end_time": "16:45", "lead_time": "8:15"}]))
    for name in ("read_json", "read_file"):
        table, log, lost = step(registry, f"io.{name}", {"path": str(path)})
        assert cells(table)[1] == [      # one that isn't all times is text
            [D(2000, 1, 1, 9, 30), D(2000, 1, 1, 17), "26:10"],
            [None, D(2000, 1, 1, 16, 45), "8:15"]]
        assert "'start_time' holds times without a date" in log
        assert "'lead_time'" not in log and not lost


# --------------------------------------------------------------- databases

@pytest.fixture
def database(tmp_path):
    path = tmp_path / "a.db"
    with sqlite3.connect(path) as conn:
        conn.execute("create table t (day text, ymd integer, at integer, "
                     "card integer, amount)")
        conn.executemany("insert into t values (?, ?, ?, ?, ?)", [
            ("2026-10-05", 20261005, 1_791_158_400, LONG, 1.5),
            ("05/10/2026", 20261006, None, None, 2),
            ("TBC", 20261007, 1_791_158_400, 7, 3)])
    conn.close()
    return path


@pytest.fixture(params=["io.read_sqlite", "io.read_file", "connect.sql_query"])
def query(request, registry, database):
    def ask(sql, **params):
        if request.param == "connect.sql_query":
            pytest.importorskip("sqlalchemy")
            params["url"] = f"sqlite:///{database.as_posix()}"
        else:
            params["path"] = str(database)
        return step(registry, request.param, {**params, "query": sql})
    return ask


def test_dates_from_a_database(query):
    table, log, lost = query("select * from t", parse_dates="day, ymd, at")
    five = D(2026, 10, 5)
    assert cells(table)[1] == [
        [five, five, five, LONG, 1.5],
        [five, D(2026, 10, 6), None, None, 2.0],
        [None, D(2026, 10, 7), five, 7, 3.0]]
    assert "1 of 3" in lost and "TBC" in lost
    assert "'at' holds numbers, read as seconds since 1970" in log


def test_times_and_years_from_a_database(registry, query):
    sql = "select '09:30' as a, 2026 as y union all select '17:00', 2027"
    table, log, lost = query(sql, parse_dates="a, y")
    want = [[D(2000, 1, 1, 9, 30), D(2026, 1, 1)],
            [D(2000, 1, 1, 17), D(2027, 1, 1)]]
    assert cells(table)[1] == want and not lost
    assert "1 January 2000" in log and "'y' holds years" in log


def test_years_beside_a_total_in_excel():
    from flograph.core import dates
    mixed = pd.Series([2024, 2025.0, "Total"], dtype=object)
    assert [str(day)[:10] for day in dates.to_dates(mixed, "y")] == ["2024-01-01", "2025-01-01", "NaT"]
    mixed = pd.Series([2024, 17, "Total"], dtype=object)        # an amount, by its neighbour
    assert dates.to_dates(mixed, "y").isna().all()


@pytest.mark.parametrize("day", ["21/03/2026", D(2026, 3, 21), 20260321])
def test_an_amount_among_dates_in_excel_is_no_year(day):
    from flograph.core import dates
    ctx = FakeContext()
    found = dates.to_dates(pd.Series(["03/04/2026", day, 2000, "TBC"], dtype=object), "paid", ctx)
    assert [str(cell)[:10] for cell in found] == ["2026-04-03", "2026-03-21", "NaT", "NaT"]
    assert "2 of 4 values in 'paid'" in ctx.losses[0]
    found = dates.to_dates(pd.Series(["03/04/2026", "1987", "TBC"]), "born", ctx)       # text may be a year
    assert [str(cell)[:10] for cell in found] == ["2026-04-03", "1987-01-01", "NaT"]
    said = "'1987' in 'born' stands beside whole dates and is taken as the year, from 1 January"
    assert ctx.logs == [said]
    ctx = FakeContext()
    dates.as_time(pd.Series(["03/04/2026", "1987", "21/03/2026"]), "born", ctx)     # Sort, Group By, Card
    assert ctx.logs == [said] and not ctx.losses
    ctx = FakeContext()
    dates.as_time(pd.Series(["2026", "1987", "TBC", "Apr 2026"]), "born", ctx)      # no whole date among them
    dates.as_time(pd.Series(["2026-04", "2026-05", "2025"]), "month", ctx)
    assert not ctx.logs
    ctx = FakeContext()
    dates.as_time(pd.Series(["03/04/2026", "21/03/2026", "2000", "1500.50", "04/04/2026"]), "due", ctx)
    assert not ctx.logs and "'2000', '1500.50'" in ctx.losses[0]        # it isn't used as a year


def test_a_year_beside_dates_in_json(registry, tmp_path):
    """The Log's own line about it had the column stay text."""
    path = tmp_path / "songs.json"
    path.write_text(json.dumps([{"date": day} for day in ("2019-05-03", "1987", "1999-01-12")]))
    table, log, _ = step(registry, "io.read_json", {"path": str(path)})
    assert [str(day)[:10] for day in table["date"]] == ["2019-05-03", "1987-01-01", "1999-01-12"]
    assert "'1987' in 'date' stands beside whole dates" in str(log)


def test_a_list_beside_a_year():
    from flograph.core import dates
    for year in (2019, "2019"):
        found = dates.to_dates(pd.Series([year, "n.d.", ["2018", "2019"], {"a": 1}], dtype=object), "y")
        assert [str(cell)[:10] for cell in found] == ["2019-01-01", "NaT", "NaT", "NaT"]


@pytest.mark.parametrize("values", [
    [1950, 2010, ""], ["2026-04-03", 1950, "2026-04-05"], [2019, "n.d.", ["2018", "2019"]]])
def test_numbers_nobody_called_dates_stay_in_json(registry, tmp_path, values):
    import json
    path = tmp_path / "a.json"
    path.write_text(json.dumps([{"load_time": value} for value in values]))
    spec = registry.get("flograph.io.read_json")
    ctx = FakeContext(params=spec.default_params() | {"path": str(path)})
    out = compile_run(spec.source, spec.type_id)(ctx)
    table = next(iter(out.values())) if isinstance(out, dict) else out
    assert table.load_time.tolist() == values and not ctx.losses


def test_times_with_a_type_of_dates(registry, database):
    table, log, lost = step(registry, "io.read_sqlite", {
        "path": str(database), "query": "select '09:30' as a",
        "dtypes": "a = datetime64[ns]"})
    assert cells(table)[1] == [[D(2000, 1, 1, 9, 30)]] and not lost
    assert "1 January 2000" in log


def test_a_query_with_one_heading_twice_and_one_without_a_table(query):
    table, _, _ = query("select day, card, day from t limit 1",
                        parse_dates="day")
    assert [str(kind)[:10] for kind in table.dtypes] == [
        "datetime64", "int64", "datetime64"]
    with pytest.raises(ValueError, match="No column called 'when'"):
        query("select day from t", parse_dates="when")
    with pytest.raises(ValueError, match="start it with SELECT"):
        query("create table u (a)")
    assert cells(query("select * from t where ymd = 0")[0])[1] == []


# --------------------------------------------------------- a paged service

DATA = [{"id": n, "amt": 1} for n in range(15_000)]
#: replies for HTTP Request
REPLIES = {
    "one": {"id": 0, "total": 250},
    "nested": {"data": {"items": DATA[:5], "none": None}},
    "two": {"warnings": DATA[:1], "orders": DATA[:5]},
    "nothing": {"count": 0, "results": None},
    "left_out": {"range": "A1:B2"},
}


class _Service(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        where, asked = urlparse(self.path), self.server.asked
        asked.append(self.path)
        q = {k: v[0] for k, v in parse_qs(where.query).items()}
        size, page = int(q.get("per_page", 100)), int(q.get("page", 1))
        offset, at = int(q.get("offset", 0)), int(q.get("cursor", 0))
        own = f"http://127.0.0.1:{self.server.server_port}{where.path}"
        code, extra, few = 200, {}, DATA[:250]

        def after(rows, step=100, **reply):
            more = at + step < len(rows)
            return {"items": rows[at:at + step],
                    "next_cursor": at + step if more else None, **reply}

        kind = where.path.strip("/")
        if kind in ("many", "exact", "busy"):
            rows = {"many": DATA, "exact": DATA[:1000],
                    "busy": DATA[:300]}[kind]
            body = rows[(page - 1) * size:page * size]
            if kind == "busy" and page == 3 and self.path not in asked[:-1]:
                code, extra, body = q.get("code", 429), {"Retry-After": "0"}, {}
        elif kind == "offset":
            body = few[offset:offset + min(size, int(q.get("most", 999)))]
        elif kind == "short":
            body = few[(page - 1) * 50:page * 50]
        elif kind == "clamped":     # past the end comes the last page again
            page = min(page, -(-250 // size))
            body = few[(page - 1) * size:page * size]
        elif kind == "limited":     # it refuses to go past page 2
            body = DATA[(page - 1) * size:page * size]
            code = 200 if page < 3 else 422
        elif kind == "last404":
            body = few[(page - 1) * size:page * size]
            code = 200 if body else 404
        elif kind == "all":
            body = DATA[:7]
        elif kind == "cursor":
            body = after(DATA)
        elif kind == "gap":
            body = after(DATA[:400])
            body["items"] = [] if at == 100 else body["items"]
        elif kind == "address":
            body = {"results": few[(page - 1) * 100:page * 100], "next":
                    f"{own}?page={page + 1}" if page < 3 else None}
        elif kind == "elsewhere":
            body = {"results": few, "next": "http://example.invalid/?page=2"}
        elif kind == "link":
            body = few[(page - 1) * 100:page * 100]
            if page < 3:
                extra["Link"] = f'<{own}?page={page + 1}>; rel="next"'
        elif kind in REPLIES:
            body = REPLIES[kind]
        elif kind == "total":
            body = {"items": few[offset:offset + size], "total": 250}
        else:
            body = {"error": "quota used up"}
        sent = json.dumps(body).encode()
        self.send_response(int(code))
        for name, value in {**extra, "Content-Length": len(sent)}.items():
            self.send_header(name, str(value))
        self.end_headers()
        self.wfile.write(sent)


@pytest.fixture(scope="module")
def service():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Service)
    server.asked = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


OFFSET = {"strategy": "offset", "page_param": "offset"}
CURSOR = {"strategy": "cursor", "records_path": "items"}


def paged(registry, service, kind, params):
    pytest.importorskip("httpx")
    service.asked.clear()
    result, log, lost = step(registry, "connect.rest_paginate", {
        **params, "url": f"http://127.0.0.1:{service.server_port}/{kind}"})
    ids = [] if result["table"].empty else result["table"]["id"].tolist()
    return ids, log, lost


@pytest.mark.parametrize("kind, params, rows, said", [
    ("exact", {"max_pages": 10}, 1000, "starts at page 1"),
    ("many", {"max_records": 120}, 120, "done"),
    ("short", {}, 250, ""), ("last404", {}, 250, ""),
    ("last404", {"page_size": 50}, 250, "not found, so that was the last"),
    ("offset", OFFSET, 250, "starts at offset 0"),
    ("offset", {**OFFSET, "start": 0}, 250, ""),
    ("offset", {**OFFSET, "start": 50}, None, "starts at offset 50"),
    ("offset", {**OFFSET, "first_offset": 50}, None, "starts at offset 50"),
    ("offset", {**OFFSET, "query_params": "most: 50"}, 250, ""),
    ("total", {**OFFSET, "records_path": "items"}, 250, "there are 250"),
    ("all", {}, 7, "taken as the last"),
    ("clamped", {}, 250, "page 4 is page 3 again"),
    ("limited", {"max_pages": 2}, 200, "the service didn't say (422)"),
    ("gap", CURSOR, None, ""),
    ("cursor", {**CURSOR, "cursor_path": "next"}, 100,
     "the reply has no 'next', so this was taken as the only page. It has: "
     "items, next_cursor"),
    ("address", {"strategy": "cursor", "records_path": "results",
                 "cursor_path": "next"}, 250, ""),
    ("link", {"strategy": "link_header"}, 250, ""),
    ("busy", {}, 300, ""), ("busy", {"query_params": "code: 503"}, 300, ""),
])
def test_every_record_of_a_paged_service(registry, service, kind, params,
                                         rows, said):
    ids, log, lost = paged(registry, service, kind, params)
    expected = (list(range(rows)) if rows is not None else
                [n for n in range(400) if not 100 <= n < 200]
                if kind == "gap" else list(range(50, 250)))
    assert ids == expected
    assert said in log and lost == ""


@pytest.mark.parametrize("kind, params", [("many", {}), ("cursor", CURSOR)])
def test_stopping_at_max_pages_is_said(registry, service, kind, params):
    ids, _, lost = paged(registry, service, kind, {**params, "max_pages": 3})
    assert ids == list(range(300))
    assert lost.startswith("Stopped at Max pages (3): 300 records were read "
                           "and there are more")


def test_what_may_be_missing_is_said(registry, service):
    ids, _, lost = paged(registry, service, "clamped", {"page_size": 50})
    assert ids == list(range(250))
    assert lost.startswith("Page 6 is page 5 again")
    ids, _, lost = paged(registry, service, "gap", {**CURSOR, "max_pages": 1})
    assert ids == list(range(100)) and "there are more" in lost


@pytest.mark.parametrize("kind, params, said", [
    ("offset", {}, "page 2 is the same as page 1.*takes no notice of 'page'"),
    ("cursor", {**CURSOR, "cursor_param": "after"},
     "page 2 is the same as page 1.*no notice of 'after'"),
    ("elsewhere", {"strategy": "cursor", "records_path": "results",
                   "cursor_path": "next"}, "another server"),
    ("broken", {"records_path": "items"},
     "no list of records at items.*no list in it, only: error"),
    ("total", {"records_path": "data.rows"}, "The reply has lists at: items"),
])
def test_a_paged_service_that_is_set_up_wrong(registry, service, kind, params,
                                              said):
    with pytest.raises(ValueError, match=said):
        paged(registry, service, kind, params)


@pytest.mark.parametrize("kind, path, rows, said, warning", [
    ("one", "", 1, "a single object, so the table has one row", ""),
    ("nested", "data.items", 5, "", ""),
    ("nested", "data.none", 0, "", ""),
    ("nested", "", 0, "The reply has data.items (5): set JSON path", ""),
    ("two", "", 1, "made from warnings (1). The reply also has orders (5)", ""),
    ("two", "orders", 5, "", ""),
    ("nothing", "", 0, "", ""),
    ("left_out", "values", 0, "", "the reply has no 'values'. It has: range"),
    ("total", "items", 100, "says 250 in all and holds 100. REST Paginate", ""),
    ("link", "", 100, "a next page. REST Paginate", ""),
    ("busy?page=3", "", 100, "the service said 429: trying again", ""),
    ("busy?page=3&code=503", "", 100, "the service said 503", ""),
])
def test_the_table_of_a_reply(registry, service, kind, path, rows, said,
                              warning):
    pytest.importorskip("httpx")
    service.asked.clear()
    result, log, lost = step(registry, "connect.http_request", {
        "url": f"http://127.0.0.1:{service.server_port}/{kind}",
        "json_path": path})
    assert len(result["table"]) == rows
    assert said in log and warning in lost and bool(lost) == bool(warning)


@pytest.mark.parametrize("kind, path, said", [
    ("nested", "data.rows", "The reply has lists at: data.items"),
    ("all", "items", "The reply itself is the list"),
    ("busy?page=3", "", "429"),
])
def test_a_reply_that_cannot_be_the_table(registry, service, kind, path, said):
    pytest.importorskip("httpx")
    service.asked.clear()
    with pytest.raises(ValueError, match=said):
        step(registry, "connect.http_request", {
            "url": f"http://127.0.0.1:{service.server_port}/{kind}",
            "json_path": path, "retries": 0})


@pytest.mark.parametrize("params, asked", [
    ({}, "/all?status=open&x=1"), ({"y": "2"}, "/all?status=open&x=1&y=2"),
    ({"x": "3"}, "/all?status=open&x=3")])
def test_an_address_keeps_the_query_it_has(service, params, asked):
    httpx = pytest.importorskip("httpx")
    service.asked.clear()
    with httpx.Client() as client:
        web.send(FakeContext(), client, "GET", params=params, url=(
            f"http://127.0.0.1:{service.server_port}/all?status=open&x=1"))
    assert service.asked == [asked]


def test_a_busy_service_is_asked_again(service):
    httpx = pytest.importorskip("httpx")
    replies = [(429, {"Retry-After": "0"}), (503, {}), (200, {})]
    seen = []

    def answer(request):
        code, extra = replies[len(seen)]
        seen.append(request.url.path)
        return httpx.Response(code, headers=extra, json={"n": len(seen)})

    waits = []
    with httpx.Client(transport=httpx.MockTransport(answer)) as client, \
            pytest.MonkeyPatch.context() as patch:
        patch.setattr(web, "pause", lambda ctx, seconds: waits.append(seconds))
        ctx = FakeContext()
        assert web.send(ctx, client, "GET", "http://x.test/").json() == {"n": 3}
        assert waits[0] == 0 and waits[1] > 0 and len(ctx.logs) == 2
        seen.clear()
        assert web.send(ctx, client, "GET", "http://x.test/",
                        retries=1).status_code == 503


def test_the_list_in_a_reply():
    reply = {"warnings": [{"a": 1}], "data": {"orders": [1, 2, 3]}, "n": 5}
    assert web.find_list(reply, "data.orders")[0] == [1, 2, 3]
    with pytest.raises(ValueError, match="data.orders"):
        web.find_list(reply, "data.rows")
    assert web.dig(reply, "data.nothing.here") is None
    assert web.has({"next": None}, "next") and not web.has({}, "next")


# -------------------------------------------------------------- small parts

def test_column_types_as_they_are_typed():
    assert readers.column_types("a = str\n# note\n\nx = y = int64") == {
        "a": "str", "x = y": "int64"}
    with pytest.raises(ValueError, match="line 2"):
        readers.column_types("a = str\nb")


def test_a_plain_file_is_not_read_twice(monkeypatch, tmp_path):
    """A million plain rows must not cost a second reading."""
    path = tmp_path / "a.csv"
    pd.DataFrame({"n": np.arange(50), "x": np.arange(50) / 3}).to_csv(
        path, index=False)
    whole = []
    real = pd.read_csv
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: (
        whole.append(k.get("nrows")), real(*a, **k))[1])
    readers.read_csv(FakeContext(), str(path), **readers.csv_settings(
        {}, ",", "auto"))
    assert whole == [1, None]
