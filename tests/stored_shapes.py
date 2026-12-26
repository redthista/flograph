"""Awkward results, made up, and a way to tell whether two are the same down to
the last bit. For test_blobs.py, which also reads them where pyarrow is not
installed: nothing here may need it, bar the shapes that are about it.

`SHAPES` is {name: a function of a number of rows that gives what a step hands
over}. The rows come in fours.
"""
from __future__ import annotations

import datetime as dt
import decimal

import numpy as np
import pandas as pd


def _base(rows: int) -> pd.DataFrame:
    return pd.DataFrame({
        "a": np.arange(rows),
        "b": np.random.default_rng(0).random(rows),
        "t": pd.Series([f"é{i % 997}" for i in range(rows)], dtype="str")})


def _odd_floats(d):
    rows = len(d)
    marked = np.full(rows, np.nan)
    marked.view("u8")[::2] |= 7         # a NaN with something in it
    return d.assign(f=np.where(np.arange(rows) % 3 == 0, np.nan, -0.0),
                    marked=marked, inf=np.where(d.a % 2, np.inf, -np.inf))


def _with_attrs(d):
    d.attrs = {"from_input": "x", "units": {"b": "GBP"}}
    return d


def _locked(d):
    array = d.b.to_numpy().copy()
    array.flags.writeable = False
    return array


def _not_utf8(d):
    """As pandas reads it from a Parquet file that an older tool wrote."""
    import pyarrow as pa
    held = pa.array([b"K\xf6ln", b"ok", b"Z\xfcrich", None] * (len(d) // 4),
                    pa.large_binary())
    return pd.array(pa.LargeStringArray.from_buffers(
        len(held), held.buffers()[1], held.buffers()[2], held.buffers()[0]),
        dtype=pd.StringDtype("pyarrow", na_value=np.nan))


def _of(values, **how):
    """A column of these four, over and over."""
    return lambda d: d.assign(x=pd.Series(list(values) * (len(d) // 4), **how))


def _column(make):
    return lambda d: d.assign(x=make(d))


_TABLES = {
    "plain": lambda d: d,
    "attrs": _with_attrs,
    "odd floats": _odd_floats,
    "small numbers": lambda d: d.assign(
        i1=d.a.astype("int8"), u2=d.a.astype("uint16"),
        f4=d.b.astype("float32"), f2=d.b.astype("float16")),
    "complex": _column(lambda d: d.b + 1j),
    "yes and no with blanks": _of([True, None, False, True], dtype="boolean"),
    "whole numbers with blanks": _of([1, None, 3, 4], dtype="Int64"),
    "text with blanks": _of(["a", None, "", "NaN"], dtype="str"),
    "text with NA": _of(["a", None, "", "b"], dtype="string"),
    "only blanks": _of([None] * 4, dtype="str"),
    "text amounts": _of(["£1,200.50", "(3)", " 4 ", "1.234,5"], dtype="str"),
    "text with a nul and a line break": _of(["a\0b", "c\nd", "\t", "😀"],
                                            dtype="str"),
    "text that Python holds": _of(
        ["a", None, "", "b"], dtype=pd.StringDtype("python", na_value=np.nan)),
    "text as objects": _of(["a", None, "", "NaN"], dtype=object),
    "mixed cells": _of([1, "a", None, 2.5], dtype=object),
    "lists in cells": _of([[1, 2], ["a"], None, ()], dtype=object),
    "records in cells": _of([{"a": 1}, {"b": [2]}, {}, None], dtype=object),
    "decimals": _of([decimal.Decimal("1.10"), None] * 2, dtype=object),
    "python dates": _of([dt.date(2024, 1, 1), None] * 2, dtype=object),
    "category": _column(lambda d: pd.Categorical(
        ["lo", "hi", "mid", None] * (len(d) // 4),
        categories=["lo", "mid", "hi"], ordered=True)),
    "category of numbers": _column(
        lambda d: pd.Categorical([3, 1, 2, 3] * (len(d) // 4))),
    "category not used": _column(
        lambda d: pd.Categorical(["a"] * len(d), categories=["z", "a"])),
    "dates": _column(lambda d: pd.date_range(
        "2020-01-01", periods=len(d), freq="h").as_unit("ns")),
    "dates by the second": _column(lambda d: pd.Series(
        [pd.Timestamp("1066-10-14"), pd.NaT] * (len(d) // 2)
        ).astype("datetime64[s]")),
    "dates in a time zone": _column(lambda d: pd.date_range(
        "2020-01-01", periods=len(d), freq="h", tz="UTC")),
    "dates at a fixed distance": _column(lambda d: pd.date_range(
        "2020-01-01", periods=len(d), freq="h", tz="+05:30")),
    "dates in two time zones": _of(
        [pd.Timestamp("2020-01-01", tz="UTC"),
         pd.Timestamp("2020-01-01", tz="+09:00")] * 2, dtype=object),
    "spans": _column(lambda d: pd.to_timedelta(d.a, unit="s")),
    "periods": _column(
        lambda d: pd.period_range("1990-01", periods=len(d), freq="D")),
    "intervals": _column(lambda d: pd.interval_range(0, len(d))),
    "sparse": _column(
        lambda d: pd.arrays.SparseArray([0] * (len(d) - 1) + [1])),
    "types that are pyarrow's own":
        lambda d: d.convert_dtypes(dtype_backend="pyarrow"),
    "text that is not UTF-8": _column(_not_utf8),
    "the same heading twice": lambda d: d.set_axis(["a", "a", "t"], axis=1),
    "headings with spaces and commas":
        lambda d: d.set_axis(["Net, GBP", " b ", "t\nt"], axis=1),
    "mixed headings": lambda d: d.set_axis([1, "b", None], axis=1),
    "dates for headings": lambda d: d.set_axis(
        pd.date_range("2024-01-01", periods=3, freq="MS"), axis=1),
    "two rows of headings": lambda d: d.set_axis(pd.MultiIndex.from_tuples(
        [("x", "a"), ("x", "b"), ("y", "")], names=["p", None]), axis=1),
    "named headings": lambda d: d.rename_axis(columns="measure"),
    "text for an index": lambda d: d.set_index("t"),
    "dates for an index": lambda d: d.set_index(
        pd.date_range("2020-01-01", periods=len(d), freq="h", name="when")),
    "every other number for an index": lambda d: d.set_index(
        pd.RangeIndex(5, 5 + 2 * len(d), 2, name="n")),
    "two columns for an index": lambda d: d.set_index(["a", "t"]),
    "a category for an index": lambda d: d.set_index(
        pd.CategoricalIndex(["p", "q"] * (len(d) // 2))),
    "gaps in the index": lambda d: d[d.a % 3 == 0],
    "a stretch of rows": lambda d: d.iloc[len(d) // 10:-len(d) // 10],
    "every other row": lambda d: d.iloc[::2],
    "backwards": lambda d: d.iloc[::-1],
    "put together from two": lambda d: pd.concat([d, d], ignore_index=True),
    "one column": lambda d: d[["b"]],
    "no rows": lambda d: d.iloc[:0],
    "no columns": lambda d: d[[]],
    "nothing": lambda d: pd.DataFrame(),
    "pivot": lambda d: d.assign(k=d.a % 50, m=d.a % 12).pivot_table(
        index="k", columns="m", values="b", aggfunc=["sum", "mean"]),
    "on its side": lambda d: d[["a", "b"]].T,
    "laid out by column": lambda d: pd.DataFrame(np.asfortranarray(
        np.random.default_rng(1).random((len(d), 6)))),
    "a column by itself": lambda d: d.t.rename("name"),
    "an index by itself": lambda d: pd.Index(d.t),
    "a list of tables": lambda d: [d, d.head(3), d],
    "tables by name": lambda d: {"x": d, "y": {"z": (d, None)}},
    "an array": lambda d: d.b.to_numpy().copy(),
    "an array to look at only": _locked,
    "an array of text": lambda d: np.array(["a", "bb"] * len(d)),
    "a flat array by column": lambda d: np.asfortranarray(
        np.random.default_rng(1).random((len(d) // 4, 9))),
    "bytes": lambda d: b"x" * (len(d) * 40),
    "bytes to write in": lambda d: bytearray(b"x" * (len(d) * 40)),
    "words": lambda d: "é" * (len(d) * 40),
    "a number": lambda d: 1.5,
    "blank": lambda d: None,
}

#: Nobody without pyarrow can have these, or open them.
NEED_ARROW = {"types that are pyarrow's own", "text that is not UTF-8"}

SHAPES = {name: (lambda rows, make=make: {"value": make(_base(rows))})
          for name, make in _TABLES.items()}


def _twice(rows):
    table = _base(rows)
    return {"one": table, "two": table}


SHAPES["the same table twice"] = _twice


def look(value):
    """Everything about a result that can differ, so that two which look the
    same are the same: types, blanks, names, how text is held, and whether it
    can be written to."""
    if isinstance(value, dict):
        return {key: look(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [type(value).__name__, *map(look, value)]
    if isinstance(value, np.ndarray):
        held = ([look(item) for item in value] if value.dtype == object
                else value.tobytes())
        return ["array", str(value.dtype), value.shape, held,
                value.flags.writeable]
    if isinstance(value, pd.MultiIndex):
        return ["index", list(value.names), *(
            look(value.get_level_values(i)) for i in range(value.nlevels))]
    if isinstance(value, pd.Index):
        steps = ([value.start, value.stop, value.step]
                 if isinstance(value, pd.RangeIndex) else [])
        return [type(value).__name__, repr(value.dtype), value.name,
                getattr(value, "freqstr", None), _cells(value.array), *steps]
    if isinstance(value, pd.Series):
        return ["column", value.name, repr(value.dtype), _cells(value.array),
                look(value.index), repr(value.attrs)]
    if isinstance(value, pd.DataFrame):
        return ["table", look(value.columns), look(value.index),
                repr(value.attrs), *(
                    [repr(value.iloc[:, i].dtype),
                     _cells(value.iloc[:, i].array)]
                    for i in range(value.shape[1]))]
    return [type(value).__name__, repr(value)]


def _cells(array):
    dtype = array.dtype
    if isinstance(dtype, np.dtype) and dtype != object:
        return np.asarray(array).tobytes()
    if isinstance(dtype, pd.CategoricalDtype):
        return [array.codes.tobytes(), look(array.categories), array.ordered]
    if isinstance(dtype, pd.DatetimeTZDtype):
        return [str(dtype), array.asi8.tobytes()]
    try:
        return [(type(item).__name__, repr(item)) for item in array]
    except UnicodeDecodeError:
        return [repr(item) for item in
                array.__arrow_array__().cast("large_binary")]
