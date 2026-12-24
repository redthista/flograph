"""Which rows of two tables belong together (core/pairing.py), and the four
steps that ask it: Join, As-of Join, Fuzzy Join and Lookup Chooser. The
answers are worked out by hand."""
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from flograph.core import losses, pairing
from flograph.core.dates import DateOrderError
from flograph.core.managed_folder import ManagedFolder
from flograph.core.pairing import KeysDiffer
from flograph.core.script import compile_run

from tests.conftest import FakeContext

NA, NAN = None, float("nan")
BIG = 9007199254740993          # 2 ** 53 + 1: as a decimal it reads ...992


def T(**columns):
    return pd.DataFrame(columns)


def cells(column) -> list:
    """A column's cells, None for every blank."""
    return [None if pd.isna(v) else v for v in column.tolist()]


@pytest.fixture
def step(registry):
    """step("join", settings, left=..., right=...) -> (result, context)"""
    def go(name, settings, **inputs):
        spec = registry.get(f"flograph.transform.{name}")
        ctx = FakeContext({**spec.default_params(), **settings})
        return compile_run(spec.source, f"test-{name}")(ctx, **inputs), ctx
    return go


# ------------------------------------------------------------ the columns

@pytest.mark.parametrize("dtype", ["str", "object", "category", "string"])
def test_blank_is_missing_or_only_spaces(dtype):
    column = pd.Series(["a", "", "  ", NA, "0"]).astype(dtype)
    assert pairing.blank(column).tolist() == [False, True, True, True, False]


def test_a_blank_part_makes_the_key_blank():
    table = T(a=["x", "x", " "], b=[1, NAN, 3])
    assert list(pairing.blank_rows(table, ["a", "b"])) == [False, True, True]


def test_the_same_number_reads_the_same_as_text():
    column = pd.Series([1, 1.0, "1", " 1.0 ", "007", "1.10", Decimal("1"), "A"],
                       dtype=object)
    assert cells(pairing.as_text(column)) == [
        "1", "1", "1", "1", "007", "1.10", "1", "A"]


def test_whole_numbers_stay_whole_beside_a_blank():
    table = T(id=[BIG, 1], n=[1, 2], x=[.5, 1])
    safe = pairing.whole_safe(table)
    assert [str(t) for t in safe.dtypes] == ["Int64", "int64", "float64"]
    assert cells(safe.reindex([0, 9])["id"]) == [BIG, None]
    assert pairing.whole_safe(table[["n", "x"]].copy()).dtypes["n"] == "int64"


def test_pandas_own_join_where_nothing_is_blank():
    """Apart from blanks, not a row or a type differs from pandas' own."""
    rng = np.random.default_rng(7)
    for _ in range(60):
        n, m = rng.integers(0, 8, 2)
        left = T(k=rng.integers(0, 4, n), j=rng.integers(0, 2, n), x=rng.random(n))
        right = T(k=rng.integers(0, 4, m), j=rng.integers(0, 2, m), x=rng.random(m))
        how = str(rng.choice(["left", "right", "inner", "outer"]))
        on = ["k", "j"][:rng.integers(1, 3)]
        out, counts = pairing.pair(left, right, on, on, how, suffixes=("_l", "_r"))
        pd.testing.assert_frame_equal(
            out, left.merge(right, on=on, how=how, suffixes=("_l", "_r")))
        assert counts.rows == len(out)


# ------------------------------------------------------------------- Join

@pytest.mark.parametrize("nothing", [NA, "", "  "])
def test_a_blank_key_matches_nothing(step, nothing):
    # 100 + 20 + 5 = 125, and not 150 with each blank beside both blanks
    left = T(id=["A", NA, NA], amount=[100, 20, 5])
    right = T(id=["A", nothing, nothing], rate=[1, 2, 3])
    out, ctx = step("join", {"on": "id"}, left=left, right=right)
    assert out["amount"].sum() == 125
    assert cells(out["rate"]) == [1, None, None]
    assert "2 left rows without id, 2 right rows without id" in "\n".join(ctx.logs)
    out, _ = step("join", {"on": "id", "match_blanks": True}, left=left, right=right)
    assert out["amount"].sum() == 150


@pytest.mark.parametrize("how", ["inner", "left"])
@pytest.mark.parametrize("on", ["id", "id, n"])
def test_a_join_keeps_its_order_when_keys_are_blank(step, how, on):
    # five rows from five: pandas mixes them up when the numbers are the same
    left = T(id=["b", "a", NA, "b", "c", "c"], n=1, x=[1, 2, 3, 4, 5, 6])
    right = T(id=["a", NA, "b", "a", "c"], n=1, y=[1, 2, 3, 4, 5])
    for right in (right, right[right["id"] != "c"]):
        out, ctx = step("join", {"on": on, "how": how, "suffixes_right": "_r"}, left=left, right=right)
        out = out.dropna(subset="y")
        assert list(zip(out["x"], out["y"])) == [
            (x, y) for x, a in zip(left["x"], left["id"]) for y, b in zip(right["y"], right["id"]) if a and a == b]
        assert "1 left row without id" in "\n".join(ctx.logs)
        assert list(out.columns) == (["id", "n", "x", "y"] if "n" in on else ["id", "n_left", "x", "n_r", "y"])


def test_every_row_against_one_without_a_key(step):
    for how, rows in (("outer", 4), ("left", 3), ("right", 1), ("inner", 0)):
        out, _ = step("join", {"left_on": "a", "right_on": "b", "how": how},
                      left=T(a=pd.Series([1, 2, 2], dtype=object)), right=T(b=pd.Series([NA], dtype=object)))
        assert len(out) == rows


def test_one_blank_part_of_two(step):
    left = T(a=["x", "x"], b=["y", NA], n=[1, 2])
    out, _ = step("join", {"on": "a, b"}, left=left, right=left.rename(columns={"n": "m"}))
    assert cells(out["m"]) == [1, None]


@pytest.mark.parametrize("how, rows", [("inner", 1), ("left", 2), ("right", 2), ("outer", 3)])
def test_blanks_in_every_kind_of_join(step, how, rows):
    out, _ = step("join", {"on": "id", "how": how, "indicator": True},
                  left=T(id=["A", NA], x=[1, 2]), right=T(id=["A", NA], y=[1, 2]))
    assert len(out) == rows
    assert (out["_merge"] == "both").sum() == 1


class TestJoinWithoutKeys:
    LEFT = T(id=[1, 2], date=["2026-01-01", "2026-01-02"])
    RIGHT = T(id=[1, 2], date=["2026-01-01", "2026-02-02"], note=["p", "q"])

    def test_the_one_shared_column_is_used_and_said(self, step):
        out, ctx = step("join", {}, left=self.LEFT[["id"]], right=self.RIGHT)
        assert cells(out["note"]) == ["p", "q"]
        assert "matched by id" in ctx.logs[0]

    @pytest.mark.parametrize("left, says", [
        (LEFT, "Both tables have id and date"),
        # a space round it doesn't make it another column
        (LEFT.rename(columns={"id": "id "}), "Both tables have id and date"),
        (LEFT.set_axis(["x", "y"], axis=1), "no column in common")])
    def test_several_or_none_stop(self, step, left, says):
        with pytest.raises(ValueError, match=says):
            step("join", {}, left=left, right=self.RIGHT)


def test_repeats_on_the_right_are_said(step):
    left, right = T(c=["Acme", "B"], amount=[100, 50]), T(c=["Acme", "Acme", "B"], city=list("LMN"))
    out, ctx = step("join", {"on": "c"}, left=left, right=right)
    assert out["amount"].sum() == 250
    assert "1 left row matched more than one right row" in "\n".join(ctx.logs)
    with pytest.raises(ValueError, match="2 right rows have the same c") as stop:
        step("join", {"on": "c", "validate": "many_to_one"}, left=left, right=right)
    assert "Acme" not in str(stop.value)       # a key may be a person


def test_a_blank_is_no_repeat(step):
    out, _ = step("join", {"on": "c", "validate": "one_to_one"},
                  left=T(c=["x", NA, NA], n=[1, 2, 3]), right=T(c=["x", NA, NA], m=[1, 2, 3]))
    assert len(out) == 3


@pytest.mark.parametrize("left, right, port, to", [
    ([1001, 1002], ["1001", "1002"], "right", "int"),
    ([1001, 1002], ["1001", "X9"], "left", "string"),
    ([1001.0, NAN], ["1001", "X9"], "left", "string"),
    ([1001, 1002], ["1001", "9" * 23], "left", "string"),   # too long a number
    ([1.5], ["1.5"], "right", "float"),
    ([BIG], [str(BIG)], "right", "int"),
    # 1,001 is 1001 here and 1.001 there: the other table tells
    ([1001, 1002, 1003], ["1,001", "1,002", "1,004"], "right", "int"),
    ([1.001, 1.002], ["1,001", "1,004"], "right", "float"),
    (["1,001", "999"], [1001, 5], "left", "int"),
    (["1.250,50", "3,00"], [1250.5, 3], "left", "float"),
    (pd.to_datetime(["2026-01-01"]), ["2026-01-01"], "right", "datetime"),
    (["04/25/2026", "04/02/2026"], pd.to_datetime(["2026-04-25"]), "left", "datetime"),
    (["04/25/2026", "TBC"], pd.to_datetime(["2026-04-25"]), "left", "datetime"),
    (["2026-04-25", "TBC"], pd.to_datetime(["2026-04-25"]), "left", "datetime")])
def test_keys_that_can_never_match_stop_with_the_way_out(step, left, right, port, to):
    tables = {"left": T(sku=left), "right": T(sku=right)}
    with pytest.raises(KeysDiffer, match="sku holds .* so nothing can match") as stop:
        step("join", {"on": "sku"}, **tables)
    fix = stop.value.fix
    assert (fix["port"], fix["params"]["to"]) == (port, to) and KeysDiffer.plain
    tables[port], _ = step("convert_types", fix["params"], table=tables[port])
    out, ctx = step("join", {"on": "sku", "indicator": True}, **tables)
    assert (out["_merge"] == "both").any() and ctx.losses == []
    if "TBC" in left:
        assert "On bad values \"set missing\", which leaves 'TBC' blank" in str(stop.value)


@pytest.mark.parametrize("left, right, why", [
    ([7, 1001], ["007", "1001"], "'007' would become 7 as a number.* front of the right table, with sku as int"),
    ([1001, 1.001], ["1,001", "1,001"], "'1,001' can be read two ways"),
    ([1002], ["1,001"], "'1,001' can be read two ways"),
    ([1001], ["North", "South"], "'North'.* which columns are matched"),
    ([1001], ["1,001.50", "TBC"], "which columns are matched"),
    (pd.to_datetime(["2026-01-01"]), ["A1", "B2"], "'A1'.* which columns are matched"),
    (pd.to_datetime(["2026-01-01"]).tz_localize("UTC"), ["2026-01-01"], "time zone"),
    ([pd.Timestamp("2026-01-01").date()], ["2026-01-01"], "in front of both tables"),
    (pd.to_datetime(["2026-01-01"]), ["04/25/2026", "25/04/2026"], "both '04/25/2026'")])
def test_no_button_that_could_not_work(step, left, right, why):
    with pytest.raises(KeysDiffer, match=f"so nothing can match.*{why}") as stop:
        step("join", {"on": "sku"}, left=T(sku=left), right=T(sku=right))
    assert stop.value.fix is None


def test_numbers_and_text_in_one_column(step):
    out, ctx = step("join", {"on": "sku"}, left=T(sku=[1001, "1002", "X9"], q=[5, 6, 7]),
                    right=T(sku=pd.Series([1001, 1002, "X9"], dtype=object), price=[2, 3, 4]))
    assert (out["q"] * out["price"]).sum() == 38
    assert "1 left row more would match" in "\n".join(ctx.logs)


@pytest.mark.parametrize("how", ["left", "inner"])
def test_nothing_matching_is_a_loss(step, how):
    _, ctx = step("join", {"on": "sku", "how": how},
                  left=T(sku=["A1", "A2"]), right=T(sku=["a1", "B9"], p=[1, 2]))
    assert "None of the 2 left rows" in ctx.losses[0]


def test_a_long_number_beside_an_unmatched_row(step):
    out, _ = step("join", {"on": "id"}, left=T(id=["A", "B"]), right=T(id=["A"], acct=[BIG]))
    assert cells(out["acct"]) == [BIG, None]


@pytest.mark.parametrize("left, right", [
    (pd.DataFrame({2025: [1, 2]}), pd.DataFrame({"2025": [1, 2], "b": [5, 6]})),
    (pd.DataFrame({"2025 ": [1, 2]}), pd.DataFrame({2025: [1, 2], "b": [5, 6]})),
    (T(**{"2025": [1, 2]}).rename_axis("2025"), pd.DataFrame({2025: [1, 2], "b": [5, 6]}))])
def test_keys_with_odd_headings(step, left, right):
    out, _ = step("join", {"on": "2025"}, left=left, right=right)
    assert list(out["b"]) == [5, 6] and len(out.columns) == 2


def test_headings_that_differ_by_a_space(step):
    left = T(**{" id": [1, 2], "x": [5, 6]})
    right = T(**{" id": [2, 1], "id": [1, 9], "y": [7, 8]})
    out, ctx = step("join", {}, left=left, right=right)     # the ones spelled alike
    assert cells(out["y"]) == [8, 7] and 'matched by " id"' in "\n".join(ctx.logs)
    with pytest.raises(ValueError, match="right table has both \" id\" and id.*'Left key columns'"):
        step("join", {"on": "id"}, left=left, right=right)
    out, _ = step("join", {"left_on": "id", "right_on": "id"}, left=left, right=right)
    assert cells(out["y"]) == [7, None]
    both = left.assign(id=[1, 2])
    with pytest.raises(ValueError, match='Both tables have " id" and id: choose'):
        step("join", {}, left=both, right=T(**{"id ": [1]}))
    # a comma in the heading, and columns with the names of its parts
    parts = T(**{"Sales, net": [1, 2], "Sales": [3, 3], "net": [4, 4]})
    out, _ = step("join", {}, left=parts, right=T(**{"Sales, net": [2], "y": [7]}))
    assert cells(out["y"]) == [None, 7]


@pytest.mark.parametrize("name, settings", [
    ("join", {"on": 'id, "id "'}), ("asof_join", {"left_on": "t", "by": 'id, "id "'})])
def test_keys_that_are_two_columns_in_one_table_only(step, name, settings):
    left, right = T(**{"id": [1], "id ": [2], "t": [1]}), T(id=[1], t=[1])
    with pytest.raises(ValueError, match="names 2 columns in the left table and 1 in the right"):
        step(name, settings, left=left, right=right)


def test_tables_without_rows(step):
    empty, full = T(id=[1])[:0], T(id=[1], n=[2])
    for how, rows in (("left", 0), ("outer", 1)):
        out, ctx = step("join", {"on": "id", "how": how}, left=empty, right=full)
        assert len(out) == rows and list(out.columns) == ["id", "n"] and not ctx.losses


# ------------------------------------------------------------------ As-of

@pytest.mark.parametrize("left, right, settings, b", [
    # a left row without a time is kept, below the others
    (T(t=[NA, "2026-01-01"]), T(t=["2026-01-01", NA], b=[1, 2]), {}, [1, None]),
    # whole numbers against decimals
    (T(t=[1, 2]), T(t=[1.0, 1.5], b=[1, 2]), {}, [1, 2]),
    # seconds against nanoseconds, a date against a time
    (T(t=pd.Series([pd.Timestamp("2026-01-02")]).astype("datetime64[s]")),
     T(t=pd.Series([pd.Timestamp("2026-01-02")]).astype("datetime64[ns]"), b=[1]), {}, [1]),
    # 4 March is after 1 March; 25 April is after 3 April
    (T(t=["04/03/2026", "25/04/2026"]), T(t=["01/03/2026", "03/04/2026"], b=[1, 2]), {}, [1, 2]),
    # a blank in By matches nothing, and 1 is 1.0 there too
    (T(t=[1, 2, 3], k=["a", NA, ""]), T(t=[1, 1, 1], k=["a", NA, ""], b=[1, 2, 3]),
     {"by": "k"}, [1, None, None]),
    (T(t=[1, 2, 3], k=[1, 2, 3]), T(t=[1, 1, 1], k=[1.0, 2.0, NAN], b=[1, 2, 3]),
     {"by": "k"}, [1, 2, None]),
    (T(t=[1, 5]), T(t=[2], b=[BIG]), {}, [None, BIG])])
def test_asof(step, left, right, settings, b):
    out, _ = step("asof_join", {"left_on": "t", **settings}, left=left, right=right)
    assert cells(out["b"]) == b


def test_asof_says_what_it_did(step):
    left = T(t=["2026-01-05", "2026-01-06", NA], amount=[50., 50, 50])
    _, ctx = step("asof_join", {"left_on": "t", "by": "amount", "direction": "forward"},
                  left=left, right=T(t=["2026-01-06"], amount=[50.], b=["B1"]))
    said = "\n".join(ctx.logs)
    assert "1 right row matched more than one left row" in said
    assert "1 left row without a time" in said
    _, ctx = step("asof_join", {"left_on": "t"}, left=T(t=["2025-01-01"]),
                  right=T(t=["2025-06-05"], b=[1]))
    assert "None of the 1 left row" in ctx.losses[0]


@pytest.mark.parametrize("right, settings, error, port", [
    (T(t=["04/25/2026"], k=[1]), {}, DateOrderError, "right"),
    (T(t=["2026-01-01"] * 2, k=["x", "1"]), {"by": "k"}, KeysDiffer, "left")])
def test_asof_offers_the_way_out_on_the_right_side(step, right, settings, error, port):
    with pytest.raises(error) as stop:
        step("asof_join", {"left_on": "t", **settings},
             left=T(t=["2026-04-03"], k=[1]), right=right)
    assert stop.value.fix["port"] == port


# ------------------------------------------------------------------ Fuzzy

@pytest.mark.parametrize("left, right, want", [
    # nothing to compare: no letter and no digit
    (T(name=["--", NA, "Acme"]), T(name=["..", "acme", ""], x=[1, 2, 3]), [None, None, 2]),
    # 101 beside a blank is still 101
    (T(name=[101.0, NAN]), T(name=["101", "102"], x=[1, 2]), [1, None])])
def test_fuzzy(step, left, right, want):
    out, _ = step("fuzzy_join", {"left_on": "name", "right_on": "name"}, left=left, right=right)
    assert cells(out["joined"]["x"]) == want


def test_fuzzy_says_what_it_chose(step):
    names = {"left_on": "name", "right_on": "name"}
    out, ctx = step("fuzzy_join", names, left=T(name=["Smith"]),
                    right=T(name=["Smith", "Smith"], acct=[1, 2]))
    assert cells(out["joined"]["acct"]) == [1]
    assert "more than one right row equally well" in "\n".join(ctx.logs)
    _, ctx = step("fuzzy_join", {**names, "threshold": 80},
                  left=T(name=["Acme Ltd", "ACME Limited"]), right=T(name=["ACME LTD"]))
    assert "1 right row matched more than one left row" in "\n".join(ctx.logs)


def test_fuzzy_overwrites_no_column(step):
    out, _ = step("fuzzy_join", {"left_on": "name", "right_on": "name"},
                  left=T(name=["acme"], name_right=["old"], match_score=[7]),
                  right=T(name=["Acme"], v=[1]))
    out = out["joined"]
    assert list(out["name_right"]) == ["old"] and list(out["match_score"]) == [7]
    assert list(out["match_score (2)"]) == [100] and out.columns.is_unique


# ---------------------------------------------------------- Lookup Chooser

FILE = b"sku,price\nA,10\nB,20\n,99\n"


@pytest.fixture
def look_up(step):
    def go(table, file=FILE, rules=False, **settings):
        inputs = {"table": table.assign(f="v.csv"),
                  "folder": ManagedFolder().with_file("v.csv", file)}
        if rules:
            inputs["rules"] = T(source_file=["v.csv"], lookup_file=["v.csv"],
                                left_on=["sku"], right_on=["sku"])
        out, ctx = step("lookup_chooser", {
            "filename_column": "f", "source_column": "f", "left_on": "sku",
            "right_on": "sku", **settings}, **inputs)
        return out["table"], out["diagnostics"], ctx
    return go


@pytest.mark.parametrize("rules", [False, True])
@pytest.mark.parametrize("file", [FILE, FILE + b",98\n"], ids=["one blank", "two"])
def test_the_blank_line_of_a_lookup_is_nobodys(look_up, rules, file):
    out, notes, _ = look_up(T(sku=["A", NA, "Z"]), file, rules)
    assert [v and float(v) for v in cells(out["price"])] == [10, None, None]
    assert {"missing_main_key", "key_not_found"} <= set(notes["reason"])


@pytest.mark.parametrize("rules", [False, True])
def test_a_long_number_from_a_lookup(look_up, rules):
    out, *_ = look_up(T(sku=["A", "B"]), f"sku,acct\nA,{BIG}\n".encode(), rules)
    assert cells(out["acct"]) == [BIG, None]


def test_the_key_in_the_diagnostics_is_the_one_in_the_table(look_up):
    # beside a column of decimals, a whole number is still a whole number
    _, notes, _ = look_up(T(sku=[1, BIG]), f"sku,price\n1,.5\n{BIG + 2},1.5\n".encode(), rules=True)
    assert dict(zip(notes["reason"], notes["key_values"])) == {
        "key_not_found": (BIG,), "lookup_key_unused": (BIG + 2,)}
    for rules in (False, True):
        _, notes, _ = look_up(T(sku=[7]), b"sku,price\n1,.5\n", rules)
        assert str(notes["key_values"][0]) == "(7,)"


@pytest.mark.parametrize("rules", [False, True])
def test_the_keys_of_a_big_lookup_are_taken_a_column_at_a_time(look_up, rules, monkeypatch):
    asked, keys_at = [], pairing.keys_at
    monkeypatch.setattr(pairing, "keys_at", lambda table, columns, rows: (
        asked.append(len(rows)), keys_at(table, columns, rows))[1])
    data = [None if n % 50 == 0 else n for n in range(300)]
    _, notes, _ = look_up(T(sku=pd.array(data, dtype="Int64")), b"sku,price\n7,1\n1000,2\n", rules)
    gone = notes[notes["reason"].isin(["missing_main_key", "key_not_found"])]
    assert len(gone) == 299 and len(asked) <= 3 and max(asked) == 299
    keys = [key for key, in gone["key_values"]]
    assert [None if pd.isna(key) else key for key in keys] == [n for n in data if n != 7]
    assert all(pd.isna(key) or type(key) is int for key in keys)


def test_a_lookup_that_can_never_match(look_up, step):
    with pytest.raises(KeysDiffer, match="holds numbers in the data.* columns are matched") as stop:
        look_up(T(sku=[1, 2]))
    assert stop.value.fix is None       # A and B are no numbers
    for data, file, to in (([1, 2], b"1,10\nB,20\n", "string"), (["1,001", "5"], b"1001,10\n", "int")):
        with pytest.raises(KeysDiffer, match=f"step in front, with sku as {to}") as stop:
            look_up(T(sku=data), b"sku,price\n" + file)
        fix = stop.value.fix
        assert (fix["port"], fix["params"]["to"]) == ("table", to)
        data, _ = step("convert_types", fix["params"], table=T(sku=data))
        out, *_ = look_up(data, b"sku,price\n" + file)
        assert cells(out["price"]) == [10, None]
    with pytest.raises(KeysDiffer, match="'007' would become 7 as a number. Make .* in the file") as stop:
        look_up(T(sku=["007"]), b"sku,price\n7,10\n")
    assert stop.value.fix is None
    out, notes, _ = look_up(T(sku=[1, 2]), rules=True)
    assert "nothing can match" in "\n".join(map(str, notes["detail"]))
    assert cells(out["price"]) == [None, None]      # for the steps below


@pytest.fixture
def north_and_south(step):
    """The data's rows are matched with north.csv, and the last with south."""
    def go(table, north, south, rules=False):
        names = ["north.csv"] * (len(table) - 1) + ["south.csv"]
        inputs = {"table": table.assign(f=names), "folder": ManagedFolder().with_file(
            "north.csv", b"sku,price\n" + north).with_file("south.csv", b"sku,price\n" + south)}
        if rules:
            inputs["rules"] = T(source_file=names[-2:], lookup_file=names[-2:],
                                left_on=["sku"] * 2, right_on=["sku"] * 2)
        out, ctx = step("lookup_chooser", {
            "filename_column": "f", "source_column": "f", "left_on": "sku", "right_on": "sku"}, **inputs)
        return out["table"], out["diagnostics"], ctx
    return go


@pytest.mark.parametrize("data", [[1, 2, 1], ["1", "2", "B7"]], ids=["numbers", "text"])
def test_lookup_files_that_hold_the_key_differently(north_and_south, data):
    # whichever file it stops at, no Convert Types helps, so none is offered
    want = r"'(north|south).csv' holds (numbers|text) and '(north|south).csv' holds (numbers|text), so sku can't"
    with pytest.raises(KeysDiffer, match=f"key sku, {want}.*need the same kind") as stop:
        north_and_south(T(sku=data), b"1,10\n2,20\n", b"1,30\nB7,40\n")
    assert stop.value.fix is None
    assert "'north.csv' holds numbers" in str(stop.value) and "'south.csv' holds text" in str(stop.value)
    assert "north.csv" not in str(losses.without_cells(stop.value))
    _, notes, ctx = north_and_south(T(sku=data), b"1,10\n2,20\n", b"1,30\nB7,40\n", rules=True)
    [line], [detail] = ctx.losses, notes["detail"][notes["reason"] == "join_error"]
    assert "'north.csv' holds numbers" in detail and "'south.csv' holds text" in detail
    assert detail in line and "Convert Types" not in line
    out, *_ = north_and_south(T(sku=[1, 2, 7]), b"1,10\n2,20\n", b"1,30\n7,40\n")
    assert cells(out["price"]) == [10, 20, 40]      # with the wrong one put right


def test_lookup_files_that_hold_it_alike_keep_the_button(north_and_south):
    with pytest.raises(KeysDiffer, match="step in front, with sku as string") as stop:
        north_and_south(T(sku=[1, 2, 1]), b"1,10\nA2,20\n", b"1,30\nB7,40\n")
    assert stop.value.fix["params"]["to"] == "string"


@pytest.mark.parametrize("data, file, advice", [
    (["0048213"], b"48213,10\n", "Make them the same, in the file"),
    (["1,001"], b"1002,10\n1.5,20\n", "Make them the same, in the file"),
    ([7311], b"A41,10\nB52,20\n", "Make them the same, in the file"),
    (["7311"], b"7311,10\n", "Put a Convert Types step in front, with sku as int")])
def test_the_note_of_a_lookup_shows_no_cell(look_up, data, file, advice):
    out, notes, ctx = look_up(T(sku=data), b"sku,price\n" + file, rules=True)
    [line], [detail] = ctx.losses, notes["detail"][notes["reason"] == "join_error"]
    assert "Nothing came from 'v.csv' for rule 1" in line and advice in line and advice in detail
    held = [*map(str, data), *(row.split(b",")[0].decode() for row in file.split())]
    assert not [cell for cell in held if cell in line], line
    assert cells(out["price"]) == [None]


def test_a_lookup_column_the_data_has_is_said(look_up):
    out, _, ctx = look_up(T(sku=["A"], price=[5]), columns="price")
    assert cells(out["price"]) == [5]
    assert "has price already" in "\n".join(ctx.logs)
