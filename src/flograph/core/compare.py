"""What differs between two results of one step, in words for a reader.

`flograph check` works a result out again and asks two things about the saved
one and the new one. Could the next step tell them apart? Then it has to be
worked out again too (`strict`). Could a reader? Then it is worth telling
(`kind`). Text "100" that has become the number 100 reads the same, and adds
up to something else further down: one answer cannot serve both.

Nothing is called the same because it could not be compared. That is "unsure",
and the words say so. See flograph issue #156.
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import pickle
import re
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from functools import reduce
from typing import Any, Callable, Iterable, Iterator, Optional

#: Adding the same figures in another order moves a total by at most 8e-14 of
#: it, over five million of them. Half a penny is never called rounding, and
#: so neither is the step from one long code to the next.
ROUNDING, HALF_PENNY = 1e-12, 0.005
#: ...or by 2e-7 of it where the figures are kept in half the space.
ROUGH = 5e-7
#: Lists, records and mixed columns are compared one cell at a time. A column
#: with more of them than this is "unsure" rather than minutes of waiting.
MOST_CELLS = 300_000

#: Takes passwords and keys out of a text. It knows them by the whole of it, so
#: it comes before a text is cut.
_hide: ContextVar[Callable[[str], str]] = ContextVar("hide", default=str)


def _say_nothing(text: str) -> str:
    """Stands in for it where only the kind of a difference is asked for, many
    times over: `_moved` then leaves the words out."""
    return ""


@dataclass
class Difference:
    #: the next step could not tell the two apart
    strict: bool = True
    #: "same"; "held", it reads the same but is held, ordered or drawn another
    #: way; "moved"; or "unsure", it could not be compared
    kind: str = "same"
    #: what the three below are about: "amount, added up", "rows", or "" for
    #: a result that is a single value
    what: str = ""
    old: str = ""
    new: str = ""
    change: str = ""
    #: one to three sentences
    words: str = ""


def compare(old: Any, new: Any, hide: Optional[Callable[[str], str]] = None) -> Difference:
    """How `new` differs from `old`. Never raises. Texts go through `hide`
    before they are cut; what is said in the end is still to go through it."""
    before = _hide.set(hide or str)
    try:
        return _compare(old, new)
    except Exception:
        return _unsure("These two results")
    finally:
        _hide.reset(before)


def compare_outputs(old: dict, new: dict,
                    hide: Optional[Callable[[str], str]] = None) -> dict[str, Difference]:
    """The same for each output that both have, by port."""
    return {port: compare(old[port], new[port], hide) for port in old if port in new}


def _held(words: str = "The same, held another way.") -> Difference:
    return Difference(False, "held", words=words)


def _unsure(thing: str) -> Difference:
    return Difference(False, "unsure",
                      words=f"{thing} can't be compared, so there may be a change.")


def _moved(old: Any, new: Any, what: str = "", code: bool = False) -> Difference:
    if _hide.get() is _say_nothing:
        return Difference(False, "moved")
    a, b, change = _versus(old, new, code)
    if a == b:
        thing = what or _thing(new)
        return Difference(False, "moved", what, words=f"{thing[0].upper()}{thing[1:]} differs.")
    return Difference(False, "moved", what, a, b, change,
                      f"{what}{':' if what.endswith('values') else ' is'} {b}, was {a}."
                      if what else f"{b}, was {a}.")


def _compare(old: Any, new: Any) -> Difference:
    import numpy as np
    import pandas as pd

    def both(*types: type) -> bool:
        return isinstance(old, types) and isinstance(new, types)

    alike = type(old) is type(new)
    if old is new:
        return Difference()
    if _blank(old) or _blank(new):
        if _blank(old) != _blank(new):
            return _moved(old, new)
        return Difference() if alike else _held()
    if both(pd.DataFrame):
        return _compare_tables(old, new)
    if both(pd.Series):
        return _compare_tables(*(s.to_frame("values" if s.name is None else s.name)
                                 for s in (old, new)))
    if both(str):
        return _compare_texts(old, new)
    if _is_number(old) and _is_number(new):
        return _compare_numbers(old, new)
    if both(dict):
        return _compare_records(old, new)
    if both(list, tuple):
        return _compare_lists(old, new)
    if both(np.ndarray):
        found = _compare_lists(old.tolist(), new.tolist())
        return _held() if found.strict and old.dtype != new.dtype else found
    if hasattr(old, "to_plotly_json") and hasattr(new, "to_plotly_json"):
        return _compare_charts(old, new)
    if _is_plain(old) and _is_plain(new):       # dates, or two of a different kind
        if _reads(old) == _reads(new):
            return Difference() if alike and str(old) == str(new) else _held()
        found = _moved(old, new)
        if not alike and (was := _thing(old)) != (now := _thing(new)):
            found.words = f"Now {now}, was {was}: {found.words}"
        return found
    if not alike:
        return _moved(old, new)
    if hasattr(old, "to_pandas"):       # polars and Arrow tables
        found = _compare(old.to_pandas(), new.to_pandas())
        return _held() if found.strict and not old.equals(new) else found
    if type(old).__eq__ is not object.__eq__:       # a file, a picture, a period
        equal = old == new
        if isinstance(equal, (bool, np.bool_)):
            return Difference() if equal else _moved(old, new)
    a, b = _written_down(old), _written_down(new)
    if a == b:
        return Difference()
    return _held() if _steady(a) == _steady(b) else _unsure(_thing(old).capitalize())


# -- single values ----------------------------------------------------------

#: Text that is a number and nothing else: "1E3" and "1,000" do not read the
#: same as the number 1000, and as noughts in front stay, nor does "007" as 7
_NUMBER = re.compile(r"\s*(-?\d+(?:\.\d+)?)\s*")
_KINDS = {"text": "text", "number": "a number", "bool": "true or false", "date": "a date",
          "time": "a time", "length": "a length of time", "mixed": "a mixture"}
_THINGS = {"DataFrame": "a table", "Series": "a column", "dict": "a record", "bytes": "a file",
           "list": "a list", "tuple": "a list", "Figure": "a chart", "Map": "a map",
           "Image": "a picture", "ManagedFolder": "a folder of files"}


def _blank(v: Any) -> bool:
    from pandas import api, isna
    return v is None or (api.types.is_scalar(v) and bool(isna(v)))


def _is_number(v: Any) -> bool:
    import numpy as np
    return isinstance(v, (int, float, np.integer, np.floating, Decimal)) and not isinstance(v, bool)


def _is_plain(v: Any) -> bool:
    import numpy as np
    return _is_number(v) or isinstance(
        v, (str, bool, np.bool_, dt.date, dt.time, dt.timedelta))


def _thing(v: Any) -> str:
    """What sort of thing a value is."""
    if _is_plain(v):
        import pandas as pd
        return _KINDS[_kind(pd.Series([v]))]
    return "a trained model" if hasattr(v, "fit") else _THINGS.get(type(v).__name__, "a result")


def _reads(v: Any) -> Optional[str]:
    """A value as it reads, whatever it is held as: 100, 100.0 and "100" give
    the same text."""
    if _blank(v):
        return None
    if isinstance(v, dt.timedelta):
        import pandas as pd
        return str(pd.Timedelta(v))
    if _is_number(v):
        text = str(v)
        text = format(Decimal(text), "f") if "e" in text.lower() else text
    elif isinstance(v, str) and (number := _NUMBER.fullmatch(v)):
        text = number[1]
    else:
        text = str(v).removesuffix(" 00:00:00")
        return text.title() if text in ("true", "false", "TRUE", "FALSE") else text
    text = text.rstrip("0").rstrip(".") if "." in text else text
    return "0" if text == "-0" else text


def _show(v: Any) -> str:
    if _blank(v):
        return "blank"
    if isinstance(v, str):
        return f'"{_cut(v)}"' if v else "empty text"
    if _is_number(v):
        return _figures(v, v)[0]
    if hasattr(v, "columns") or hasattr(v, "iloc"):
        return f"{_thing(v)} of {len(v):,} row{'s' * (len(v) != 1)}"
    if isinstance(v, bytes):
        return f"{len(v):,} bytes"
    text = str(v).removesuffix(" 00:00:00")
    if not _is_plain(v) and (type(v).__name__ in _THINGS and len(text) > 40 or text[0] == "<"):
        return _thing(v)
    return _cut(text)


def _cut(text: str, room: int = 40) -> str:
    """The beginning of a text, on one line."""
    return _piece(_hide.get()(text) if len(text) > room else text, 0, room)


def _piece(text: str, start: int, room: int) -> str:
    return ("..." * bool(start) + text[start:start + room].replace("\n", " ")
            + "..." * (len(text) > start + room))


def _figures(a: Any, b: Any, comma: str = ",") -> tuple[str, str, str]:
    """Two figures and the step between them, each with the same number of
    digits: as many as it takes for all three to be within a hundredth of what
    they are. The step is that between the two as written, so that it adds up."""
    exact = [Decimal(str(v)) for v in (a, b)]
    if not all(v.is_finite() for v in exact):
        return str(a), str(b), ""
    size = max(map(abs, exact))
    # the largest and the smallest as a spreadsheet writes them: 1.00E+300
    form = "f" if not size or Decimal("1e-9") <= size < 10 ** 24 else "E"
    whole = form == "f" and all(v == v.to_integral_value() for v in exact)
    # one that is nothing beside the other may be written as nought
    wanted = [(v, max(abs(v) / 100, size * Decimal(ROUNDING))) for v in exact]
    wanted.append((exact[1] - exact[0], abs(exact[1] - exact[0]) / 100))
    for places in range(0 if whole else 2, 30):
        x, y = (f"{v:z{comma}.{places}{form}}" if v else f"{v:z.{places}f}" for v in exact)
        p, q = (Decimal(text.replace(",", "")) for text in (x, y))
        if all(abs(shown - v) <= near for shown, (v, near) in zip((p, q, q - p), wanted)):
            break
    return x, y, f"{q - p:+z{comma}.{places}{form}}"


def _versus(old: Any, new: Any, code: bool = False) -> tuple[str, str, str]:
    """Two values that differ, and for figures the step from one to the other.
    A code or a year is not a figure: it has no commas and no step."""
    if _is_number(old) and _is_number(new) and not (_blank(old) or _blank(new)):
        x, y, step = _figures(old, new, "" if code else ",")
        return x, y, "" if code else step
    if isinstance(old, str) and isinstance(new, str) and max(len(old), len(new)) > 40:
        old, new = map(_hide.get(), (old, new))
        start = 0
        if old != new:      # from just before where they differ
            while old[start:start + 20] == new[start:start + 20]:
                start += 10
        x, y = (f'"{_piece(text, start, 40)}"' if text else "empty text" for text in (old, new))
        return x, y, ""
    return _show(old), _show(new), ""


def _is_rounding(x, y, floor: float = 0.0, share: float = ROUNDING):
    """Where two figures are one but for the last digits a computer makes up."""
    import numpy as np
    with np.errstate(all="ignore"):
        step, size = np.abs(x - y), np.maximum(np.abs(x), np.abs(y))
        return (step <= np.maximum(share * size, floor)) & (step < HALF_PENNY)


def _compare_numbers(old: Any, new: Any) -> Difference:
    # numpy would compare a long whole number with a decimal one as decimals
    a, b = (v.item() if hasattr(v, "item") else v for v in (old, new))
    if a == b:
        return Difference() if type(old) is type(new) and str(old) == str(new) else _held()
    if not (isinstance(a, int) and isinstance(b, int)) and _is_rounding(
            float(a), float(b), floor=1e-12 if 0 in (a, b) else 0.0):
        return _held("The same, but for rounding.")
    return _moved(old, new)


# -- text, lists, records and anything else ---------------------------------

_PAGE = re.compile(r"<(html|div|svg|style|script|table|body|p|span)\b", re.I)
_MADE_UP = re.compile(r"(?<![0-9a-f>])(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}"
                      r"-[0-9a-f]{12})(?![0-9a-f])", re.I)


def _steady(page: str) -> str:
    """A page with the names a library makes up each time it draws one numbered
    in the order they come. One straight after a tag is there to be read."""
    seen: dict[str, str] = {}
    return _MADE_UP.sub(lambda m: seen.setdefault(m[0].lower(), f"id{len(seen)}"), page)


def _compare_texts(old: str, new: str) -> Difference:
    if old == new:
        return Difference()
    a, b = old.splitlines(), new.splitlines()
    page = _PAGE.search(old[:4000]) or _PAGE.search(new[:4000])
    if a == b or (page and _steady(old) == _steady(new)):
        return _held()
    if page:
        return Difference(False, "moved", words="The page differs.")
    if len(a) < 2 and len(b) < 2:
        return _moved(old, new)
    # a key can go over several lines, and then it is one line once hidden
    safe = [_hide.get()(text).splitlines() for text in (old, new)]
    at, shown = _first_apart(a, b), _first_apart(*safe)
    return _moved(*(lines[shown] if shown < len(lines) else None for lines in safe),
                  f"Line {at + 1:,}")


def _first_apart(a: list, b: list) -> int:
    """Where two lists begin to differ."""
    return next((i for i, (p, q) in enumerate(zip(a, b)) if p != q), min(len(a), len(b)))


def _gone_and_new(of: str, old: Iterable, new: Iterable) -> str:
    """"Columns gone: a, b; new: c.", with no more than four of each named."""
    sides = [[name for name in here if name not in there] for here, there in
             ((old, new), (new, old))]
    # "1" for 1, or a space at the end: in quotes, or the two look the same
    alike = set.intersection(*({_bare(name) for name in names} for names in sides))
    parts = []
    for word, names in zip(("gone", "new"), sides):
        said = [f'"{_cut(name, 80)}"' if isinstance(name, str) and _bare(name) in alike
                else _cut(str(name), 80) for name in names[:4]]
        more = f" and {len(names) - 4:,} more" if len(names) > 4 else ""
        parts += [f"{word}: {', '.join(said)}{more}"] if names else []
    return f"{of} {'; '.join(parts)}."


def _bare(name: Any) -> str:
    return " ".join(str(name).split())


def _gather(parts: Iterable[tuple[str, Difference]]) -> Difference:
    """One difference for a result in parts: the gravest, by the name of its
    part, and how many there are like it."""
    parts = [(name, d) for name, d in parts if not d.strict]
    if not parts:
        return Difference()
    kind = next(k for k in ("moved", "unsure", "held") if any(d.kind == k for _, d in parts))
    alike = [(name, d) for name, d in parts if d.kind == kind]
    name, worst = alike[0]
    more = f" (one of {len(alike):,} that differ)" if len(alike) > 1 else ""
    return Difference(False, kind, ": ".join(filter(None, (name, worst.what))),
                      worst.old, worst.new, worst.change,
                      f"{name}{more}: {worst.words}" if name else worst.words)


def _compare_records(old: dict, new: dict) -> Difference:
    parts = [(str(k), _compare(old[k], new[k])) for k in old if k in new]
    if old.keys() != new.keys():
        words = _gone_and_new("Entries", old, new)
        parts.insert(0, ("", Difference(False, "moved", words=words)))
    elif type(old) is not type(new) or list(old) != list(new):
        parts.append(("", _held()))
    return _gather(parts)


def _compare_lists(old: Any, new: Any) -> Difference:
    if len(old) != len(new):
        found = _moved(len(old), len(new), "items")
        found.words = f"{found.new} item{'s' * (len(new) != 1)}, was {found.old}."
        if all(isinstance(v, str) for v in (*old, *new)) and set(old) != set(new):
            found.words += " " + _gone_and_new("Items", dict.fromkeys(old), dict.fromkeys(new))
        return found
    found = _gather((f"Item {i:,}", _compare(a, b))
                    for i, (a, b) in enumerate(zip(old, new), 1) if not _same_cell(a, b))
    # figures in a list are a place or a series, where the order says something
    if found.kind == "moved" and all(isinstance(v, (str, dict)) for v in (*old, *new)):
        a, b = (sorted(v, key=repr) for v in (old, new))
        if not any(_compare(p, q).kind == "moved" for p, q in zip(a, b)):
            return _held("The same items, in a different order.")
    return _held() if found.strict and type(old) is not type(new) else found


class _Pickler(pickle.Pickler):
    """Writes an object down so that two made the same way come out the same:
    without memory addresses, and arrays by what is in them."""

    def reducer_override(self, obj: Any) -> Any:
        import numpy as np
        getattr(obj, "__dict__", None)      # an empty one is only there once asked for
        if isinstance(obj, (np.ndarray, np.generic)) and not obj.dtype.hasobject:
            parts = [obj[name] for name in obj.dtype.names or ()] or [obj]
            return tuple, ([(part.dtype.str, part.shape, part.tobytes()) for part in parts],)
        if type(obj).__module__.startswith("matplotlib."):
            made = obj.__reduce_ex__(4)
            if isinstance(made, tuple) and len(made) > 2 and isinstance(made[2], dict):
                state = {k: v for k, v in made[2].items() if k not in ("_parents", "_cid_gen")}
                return (*made[:2], state, *made[3:])
        return NotImplemented


def _written_down(v: Any) -> str:
    """It is read back once first, as the saved one has been: that alone
    changes which parts of an object are shared."""
    out = io.BytesIO()
    _Pickler(out, 4).dump(pickle.loads(pickle.dumps(v, 4)))
    return out.getvalue().decode("latin-1")


# -- columns ----------------------------------------------------------------

_OBJECTS = {"string": "text", "boolean": "bool", "integer": "number", "floating": "number",
            "decimal": "number", "mixed-integer-float": "number", "date": "date",
            "datetime": "date", "time": "time", "timedelta": "length"}
_DTYPES = {"b": "bool", "i": "number", "u": "number", "f": "number", "M": "date", "m": "length"}


def _kind(s) -> str:
    import pandas as pd
    if s.dtype == object:
        return _OBJECTS.get(pd.api.types.infer_dtype(s, skipna=True), "mixed")
    return "text" if isinstance(s.dtype, pd.StringDtype) else _DTYPES.get(
        getattr(s.dtype, "kind", ""), "mixed")


def _numbers(s):
    """The figures of a column, whole ones as whole numbers so that a long code
    keeps its last digits. None when they are too long for that."""
    import numpy as np
    if s.dtype.kind == "f":
        return s.to_numpy(getattr(s.dtype, "numpy_dtype", None), na_value=np.nan)
    if s.dtype != object:
        return s.to_numpy(np.uint64 if s.dtype.kind == "u" else np.int64, na_value=0)
    filled = s.where(s.notna(), 0).tolist()
    v = np.array(filled)
    if v.dtype.kind in "bi":
        return v.astype(np.int64)
    v = np.array(filled, dtype=np.float64)
    return v if _largest(v) < 2 ** 53 else None


def _largest(v) -> float:
    import numpy as np
    return float(np.max(np.abs(v), where=np.isfinite(v), initial=0.0))


def _out_of_categories(s):
    """A column of categories as one of plain values. Whole numbers, and true
    or false, have no blank of their own."""
    kind = s.dtype.categories.dtype
    return s.astype(object if kind.kind in "iub" and s.hasnans else kind)


def _line_up(a, b) -> tuple:
    """Two columns held alike, so that x != y finds the cells that differ, then
    which cells of each are blank, and what each column holds."""
    import numpy as np
    import pandas as pd
    a, b = (_out_of_categories(s) if isinstance(s.dtype, pd.CategoricalDtype)
            else s.astype(object) if isinstance(s.dtype, pd.ArrowDtype) else s for s in (a, b))
    p, q = a.isna().to_numpy(), b.isna().to_numpy()
    if p.all() or q.all():
        nothing = np.zeros(len(a), np.int8)
        return nothing, nothing, p, q, "blank", "blank"
    was, now = _kind(a), _kind(b)
    zones = [getattr(s.dtype, "tz", None) for s in (a, b)]
    x = y = None
    if was == now in ("number", "bool"):
        x, y = _numbers(a), _numbers(b)
        if x is not None and y is not None and "f" in (x.dtype.kind, y.dtype.kind):
            x, y = np.where(p, 0, x), np.where(q, 0, y)
            if x.dtype.kind != y.dtype.kind:
                # as whole numbers where they all are, for a decimal one loses digits
                v = x if x.dtype.kind == "f" else y
                whole = np.abs(v).max() < 2 ** 63 and np.array_equal(np.trunc(v), v)
                x, y = (v.astype(np.int64 if whole else np.float64) for v in (x, y))
    elif was == now == "text":
        x, y = (s.astype(pd.StringDtype(na_value=np.nan)).array for s in (a, b))
    elif was == now == "mixed":
        x, y = a.astype(object).to_numpy(), b.astype(object).to_numpy()
    elif was == now and object not in (a.dtype, b.dtype):
        if zones[0] == zones[1]:
            x, y = a.array, b.array
        elif None in zones:     # by the clock on the wall, which is what is read
            x, y = a.dt.tz_localize(None).array, b.dt.tz_localize(None).array
    if x is None or y is None:
        x, y = _as_read(a), _as_read(b)
    return x, y, p, q, was, now


def _as_read(s):
    """A column as the text it reads as, to hold against one of another kind."""
    import numpy as np
    import pandas as pd
    at, values = (np.arange(len(s)), s) if s.dtype == object else pd.factorize(s)
    return pd.array([_reads(v) for v in values] + [None],
                    dtype=pd.StringDtype(na_value=np.nan)).take(at)


def _differ(x, y, p, q) -> tuple:
    """Which cells differ, what to say of others that do but read the same, and
    whether some could not be compared."""
    import numpy as np
    cells, filled, close, unsure = p != q, ~(p | q), "", False
    if x.dtype == object:
        slow = [i for i in np.flatnonzero(filled) if not _same_cell(x[i], y[i])]
        before = _hide.set(_say_nothing)
        try:
            for i in slow[:MOST_CELLS]:
                found = _compare(x[i], y[i])
                cells[i] = found.kind == "moved"
                close = close or (found.words if found.kind == "held" else "")
                unsure = unsure or found.kind == "unsure"
        finally:
            _hide.reset(before)
        return cells, close, unsure or len(slow) > MOST_CELLS
    wrong = np.asarray(x != y, dtype=bool) & filled
    if x.dtype.kind == "f" and wrong.any():
        at = np.flatnonzero(wrong)
        # a sum that comes to nought is off by a share of what was added up
        floor = min(1e-13 * min(_largest(x), _largest(y)), 1e-6)
        rounding = _is_rounding(x[at], y[at], floor,
                                ROUGH if min(x.itemsize, y.itemsize) < 8 else ROUNDING)
        wrong[at[rounding]] = False
        close = "The same, but for rounding." if rounding.any() else ""
    return cells | wrong, close, False


def _same_cell(a: Any, b: Any) -> bool:
    return a is b or (type(a) is type(b) and type(a) in (str, int, float, bool) and a == b)


def _held_alike(a, b) -> bool:
    """Whether two columns that read the same are also held the same."""
    import pandas as pd
    d, e = a.dtype, b.dtype
    if isinstance(d, pd.StringDtype) and isinstance(e, pd.StringDtype):
        return (d.na_value is pd.NA) == (e.na_value is pd.NA)
    if d == e == object:
        return all(p is q or type(p) is type(q) and (isinstance(p, str) or repr(p) == repr(q))
                   for p, q in zip(a, b))
    if isinstance(d, pd.CategoricalDtype) and d == e:
        return list(d.categories) == list(e.categories)
    return d == e and getattr(a.array, "crs", None) == getattr(b.array, "crs", None)


# -- tables -----------------------------------------------------------------

#: The last word in the name of a column of whole numbers that are not figures
_CODES = set("id no nr num number code key ref reference index ean sku upc isbn barcode year yr "
             "month week day rank account invoice order customer product supplier employee zip "
             "postcode phone".split())
#: ...and of one that says nothing when added up, whatever is in it
_RATES = set("rate pct percent percentage ratio average avg mean median latitude longitude "
             "lat lon lng".split())


def _total(name: str, s) -> tuple[Optional[float], bool]:
    """What a column adds up to, or None where that says nothing: text, rates,
    whole numbers of which no two are the same, codes and years. Then whether
    it is one of those last two, which are not written as figures either."""
    import numpy as np
    word = (re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", name) or [""])[-1].lower()
    v = _numbers(s) if _kind(s) == "number" else None
    if v is None:
        return None, False
    v = v[~s.isna().to_numpy()]
    total = float(v.sum(dtype=np.float64))
    # a blank among them turns codes into decimal numbers
    if len(v) and np.array_equal(np.trunc(v), v):
        years = len(v) > 1 and 1900 <= v.min() and v.max() <= 2100
        if word in _CODES or years or np.abs(v).min() >= 1e10:
            return None, True
    if word in _RATES or "%" in name or not np.isfinite(total):
        return None, False
    if v.dtype.kind == "f":
        return total, False
    if len(v) > 1 and all(len(np.unique(some)) == len(some) for some in (v[:10_000], v)):
        return None, False
    return int(v.sum()) if abs(total) < 9e18 else total, False


def _spare(name: str, taken: Iterable[str]) -> str:
    """The name, or "name (2)" for the second of that name."""
    first, again = name, 1
    while name in taken:
        again += 1
        name = f"{first} ({again})"
    return name


def _column(name: str) -> str:
    """A heading in a sentence, where "1" alone would be read as a figure."""
    return name if any(c.isalpha() for c in name) else f"column {name}"


def _columns(table) -> dict[str, Any]:
    """The columns by name, a second "amount" as "amount (2)". Row labels are
    among them, unless they are only row numbers."""
    import pandas as pd
    index = table.index
    named = [(name, table.iloc[:, i]) for i, name in enumerate(table.columns)]
    if len(index) and (index.nlevels > 1 or index.name is not None
                       or not pd.api.types.is_integer_dtype(index.dtype)):
        named[:0] = [("row labels" if name is None else name, pd.Series(index.get_level_values(i)))
                     for i, name in enumerate(index.names)]
    found: dict[str, Any] = {}
    for name, column in named:
        if isinstance(name, tuple):
            name = " / ".join(filter(None, map(str, name)))
        found[_spare(str(name) or "(blank)", found)] = column
    return found


def _reordered(was: dict, now: dict, differing: Iterable[str], rows: int) -> bool:
    """Whether the rows are the same ones in another order. Both sides are
    sorted, by what is exact and then by the figures, which may carry rounding,
    and compared again: a key alone would prove nothing."""
    import numpy as np
    import pandas as pd

    def key(v):
        if v.dtype == object:
            v = np.array([str(cell) for cell in v], dtype=object)
        elif v.dtype.kind == "M":
            v = v.as_unit("us")
        return pd.util.hash_pandas_object(pd.Series(v), index=False).to_numpy()

    exact, loose = np.zeros((2, rows), np.uint64), np.zeros((2, rows))
    # those that differ first: most tables are let go at the first of them
    for n, name in enumerate(sorted(was, key=lambda name: name not in differing), 1):
        x, y, p, q, *_ = _line_up(was[name], now[name])
        exact = exact * np.uint64(1000003) + np.stack((p, q))
        if x.dtype.kind == "f":
            if abs(x.sum() - y.sum()) > ROUNDING * np.abs(x).sum():
                return False
            loose += np.nan_to_num(np.stack((x, y)) / (_largest(x) or 1.0)) * n ** 0.5
        else:
            keys = np.stack((key(x), key(y)))
            if keys[0].sum() != keys[1].sum():
                return False
            exact += keys
    i, j = (np.lexsort((loose[side], exact[side])) for side in (0, 1))
    for name in was:
        x, y, p, q, *_ = _line_up(was[name], now[name])
        cells, _, unsure = _differ(x[i], y[j], p[i], q[j])
        if unsure or cells.any():
            return False
    return True


def _compare_tables(old, new, row: str = "row") -> Difference:
    was, now = _columns(old), _columns(new)
    names, changed = [c for c in was if c in now], was.keys() != now.keys()
    strict = type(old) is type(new) and _compare(old.attrs, new.attrs).strict and all(
        a.equals(b) and list(a.names) == list(b.names)
        for a, b in ((old.columns, new.columns), (old.index, new.index)))
    moved: dict[str, tuple] = {}
    unsure, held, beside = [], [], len(old) == len(new)
    for name in names if beside else ():
        *cells, a, b = _line_up(was[name], now[name])
        differ, close, doubt = _differ(*cells)
        if differ.any():
            moved[name] = int(differ.sum()), int(differ.argmax()), a, b
        elif doubt:
            unsure.append(name)
        elif a != b:
            held.append(f"{_column(name)} is now {_KINDS[b]}, was {_KINDS[a]}. "
                        "It reads the same.")
        elif close:
            held.append(close)
        strict = strict and not close and _held_alike(was[name], now[name])
    if moved and len(old) > 1 and _reordered({c: was[c] for c in names}, now, moved, len(old)):
        moved, strict = {}, False
        held.insert(0, f"The same {row}s, in a different order.")

    said, best = [], None
    if not beside:
        best = _moved(len(old), len(new), f"{row}s")
        said.append(f"{best.new} {row}{'s' * (len(new) != 1)}, was {best.old}.")
    if changed:
        said.append(_gone_and_new("Columns", was, now))
        best = best or (_moved(len(was), len(now), "columns") if len(was) != len(now) else None)
    found = sorted(filter(None, (_column_moved(name, was[name], now[name], moved.get(name), row)
                                 for name in (moved if beside else names))), key=lambda f: -f[0])
    if not said and not found:
        return (_unsure(_column(unsure[0])) if unsure
                else Difference() if strict else _held(*held[:1]))
    room = 3 - len(said)
    said += [d.words for _, d in found[:room]]
    if len(found) > room:
        more = len(found) - room
        said[-1] = f"{said[-1][:-1]}, and {more:,} more column{'s' * (more > 1)} changed."
    if found and (best is None or found[0][0] >= 0):
        best = found[0][1]
    best = best or Difference()
    return Difference(False, "moved", best.what, best.old, best.new, best.change, " ".join(said))


def _column_moved(name: str, a, b, cells: Optional[tuple], row: str) -> Optional[tuple]:
    """What to say of a column that differs, after how far it moved: its total
    by what share, or, below nought, how many cells of one without a total."""
    (t, code), (u, too) = _total(name, a), _total(name, b)
    figures, code, name = t is not None and u is not None, code or too, _column(name)
    if len(a) == len(b) == 1:
        found = _moved(a.iloc[0], b.iloc[0], name, code)
        if cells and cells[2] != cells[3] and found.new:
            found.words = (f"{name} is now {_KINDS[cells[3]]}, was {_KINDS[cells[2]]}: "
                           f"{found.new}, was {found.old}.")
        return abs(u - t) / max(abs(t), abs(u)) if figures and found.change else -1.0, found
    level = figures and (t == u or bool(_is_rounding(float(t), float(u))))
    if figures and not level:
        x, y, change = _figures(t, u)
        return abs(u - t) / max(abs(t), abs(u)), Difference(
            False, "moved", f"{name}, added up", x, y, change,
            f"{name} add{'s' * (not name.endswith('values'))} up to {y}, was {x}.")
    if cells is None:       # rows came or went: no telling which cell became which
        was, now = (_kind(s) if s.count() else "mixed" for s in (a, b))
        if was == now or "mixed" in (was, now):
            return None
        return -2.0, _held(f"{name} is now {_KINDS[now]}, was {_KINDS[was]}.")
    count, first, was, now = cells
    found = _moved(a.iloc[first], b.iloc[first], f"{name}, {row} {first + 1:,}", code)
    text = f"{name}: " if was == now else f"{name} is now {_KINDS[now]}, was {_KINDS[was]}: "
    text += f"{count:,} of {len(a):,} values differ"
    text += f", such as {found.new}, was {found.old} ({row} {first + 1:,})" if found.new else ""
    found.words = text + (", but it adds up to the same." if level else ".")
    return count / len(a) - 2, found


# -- charts -----------------------------------------------------------------

#: How a chart is drawn, unless there is a figure under it for each point, as
#: there is for the size of a bubble...
_DRAWN = {"marker", "line", "fill", "font", "textfont", "align", "hoverlabel"}
#: ...and whatever is under it
_LAYOUT = {"domain", "colorscale", "range", "selectedpoints", "template"}


def _settings(v: Any, at: tuple = ()) -> Iterator[tuple[tuple, Any]]:
    """Every setting of a chart that has a value, by where it is. Plotly drops
    the empty ones when it reads a chart back, and packs figures."""
    import numpy as np
    if isinstance(v, dict) and "bdata" in v:
        shape = [int(n) for n in str(v.get("shape", -1)).split(",")]
        v = np.frombuffer(base64.b64decode(v["bdata"]), v["dtype"]).reshape(shape)
    if isinstance(v, np.ndarray) and v.dtype.kind in "biuf":
        v = v.tolist()
    if isinstance(v, dict):
        for key, part in v.items():
            yield from _settings(part, (*at, str(key))) if key != "uid" else ()
    elif isinstance(v, (list, tuple)) and any(isinstance(part, dict) for part in v):
        for i, part in enumerate(v):
            yield from _settings(part, (*at, i))
    elif v is not None and (not hasattr(v, "__len__") or len(v)):
        yield at, v


def _read_chart(chart: dict) -> tuple[dict, dict, dict]:
    """The points of each series, the words and figures written on the chart,
    and how it is drawn."""
    import pandas as pd
    points: dict = {}
    written: dict = {}
    drawn: dict = {}
    for at, v in _settings(chart):
        # a theme has examples of each kind of series, and they are not drawn
        cut = at.index("data") + 2 if "data" in at and "template" not in at else 0
        many = hasattr(v, "__len__") and not isinstance(v, str)
        words = isinstance(v, str) or many and any(isinstance(part, str) for part in v)
        here = points.setdefault(at[:cut], {}) if cut else {}
        if cut and _part(chart, at[:cut]).get("type") == "table":
            if at[cut:cut + 2] == ("cells", "values"):
                headings = _headings(_part(chart, at[:cut]))
                for i, column in enumerate(v) if len(at) == cut + 2 else [(at[-1], v)]:
                    heading = headings[i] if i < len(headings) else str(i + 1)
                    here[_spare(heading, here)] = pd.Series(list(column))
            else:
                drawn[at] = v
        elif _LAYOUT & set(at) or words and _DRAWN & set(at[cut:]):
            drawn[at] = v
        elif cut and many:
            here[" ".join(map(str, at[cut:]))] = pd.Series(list(v))
        elif at[-1] in ("text", "name", "value", "reference") or (
                "shapes" in at and at[-1] in ("x0", "x1", "y0", "y1")):
            written[at] = v
        else:
            drawn[at] = v
    return points, written, drawn


def _part(chart: dict, at: tuple) -> Any:
    return reduce(lambda part, key: part[key], at, chart)


def _untagged(text: Any) -> str:
    """The words of a title or a heading: "<b>Sales</b>" is Sales."""
    lines = text if isinstance(text, (list, tuple)) else [text]
    return re.sub(r"</?[a-z][^<>]*>", "", re.sub(r"<br ?/?>", " ", " ".join(map(str, lines))))


def _headings(table: dict) -> list[str]:
    values = next((v for at, v in _settings(table.get("header") or {}) if at == ("values",)), ())
    return [_untagged(v) for v in values]


def _axis_title(chart: dict, series: tuple, letter: str) -> str:
    """What a chart calls its x, y or z."""
    layout, trace = chart["layout"], _part(chart, series)
    if letter not in ("x", "y", "z"):
        return ""
    axes = layout.get(trace.get("scene")) or layout
    axis = axes.get(f"{letter}axis{str(trace.get(f'{letter}axis') or letter)[1:]}") or {}
    if letter == "z" and axes is layout:
        axis = (layout.get(trace.get("coloraxis")) or trace).get("colorbar") or {}
    elif not axis.get("title") and axis.get("matches"):     # one of several small charts
        axis = axes.get(f"{letter}axis{axis['matches'][1:]}") or {}
    return _untagged((axis.get("title") or {}).get("text") or "")


def _pair_series(old: list, new: list) -> list:
    """The series of a new chart, each at the place its namesake has in the old
    one. Those that have none come after all of the old ones."""
    place: dict[int, int] = {}      # in the old chart, by that in the new one
    for by in (("name", "xaxis", "yaxis"), ("name",)):
        waiting: dict[tuple, list] = {}
        for i, one in enumerate(old):
            if i not in place.values():
                waiting.setdefault(tuple(one.get(part) or "" for part in by), []).append(i)
        for n, one in enumerate(new):
            same = waiting.get(tuple(one.get(part) or "" for part in by))
            if n not in place and same:
                place[n] = same.pop(0)
    left = [i for i in range(len(old)) if i not in place.values()]
    for n, one in enumerate(new):
        # one without a name can only go by its place
        if n not in place and left and (len(old) == len(new) == 1
                                        or not (one.get("name") and old[left[0]].get("name"))):
            place[n] = left.pop(0)
    found: list = [None] * (len(old) + len(new))
    for n, one in enumerate(new):
        found[place.get(n, len(old) + n)] = one
    return found


def _compare_charts(old: Any, new: Any) -> Difference:
    """Two Plotly charts by what is in them. The points and the words are what
    a chart says; its colours, sizes and layout are how it says it."""
    import pandas as pd
    before, after = (chart.to_plotly_json() for chart in (old, new))
    parts = []
    frames = zip(before.get("frames") or (), after.get("frames") or ())
    for one, other in ((before, after), *frames):
        series = other.get("data") or []
        other["data"] = _pair_series(one.get("data") or [], series)
        if any(p is not q for p, q in zip(series, other["data"])):
            parts = [("", _held("The same series, in a different order."))]
    (was, a, drawn), (now, b, redrawn) = _read_chart(before), _read_chart(after)
    if was.keys() != now.keys():
        names = [dict.fromkeys(text[(*at, "name")] for at in side if (*at, "name") in text)
                 for side, text in ((was, a), (now, b))]
        said = _gone_and_new("Series", *names) if names[0].keys() != names[1].keys() else ""
        found = (_moved(len(was), len(now), "Number of series") if len(was) != len(now)
                 else Difference(False, "moved", words="" if said else "The series differ."))
        found.words = f"{found.words} {said}".strip()
        parts.append(("", found))
    for n, series in enumerate((at for at in was if at in now), 1):
        sides, row = [was[series], now[series]], "row"
        # figures in a grid, or with nothing beside them, go by their place
        placed = any("z" in side or len(side) == 1 for side in sides)
        if redrawn.get((*series, "type")) != "table":
            row = "point"
            called: dict = {}
            for key in {**sides[0], **sides[1]}:
                name = _axis_title(after, series, key) or key + " values" * (len(key) == 1)
                called[key] = _spare(name, called.values())
            sides = [{called[key]: v for key, v in side.items()} for side in sides]
        tables = [pd.DataFrame(side or dict.fromkeys(other, ()))
                  for side, other in (sides, sides[::-1])]
        if placed and row == "point":
            tables = [t.set_index(pd.RangeIndex(len(t), name="place")) for t in tables]
        name = b.get((*series, "name")) or f"Series {n}" if len(now) > 1 else ""
        parts.append((name, _compare_tables(*tables, row=row)))
    for at in {**a, **b}:
        name = ("Title" if "title" in at else "Value" if at[-1] in ("value", "reference")
                else "Line on the chart" if "shapes" in at else "Text on the chart")
        parts.append((name, _compare(a.get(at), b.get(at))))
    for chart, how in ((old, drawn), (new, redrawn)):
        how["script"] = _steady(getattr(chart, "_flograph_post_script", None) or "")
    if drawn.keys() != redrawn.keys() or not all(
            _compare(v, redrawn[at]).strict for at, v in drawn.items()):
        parts.append(("", _held("The same figures, drawn another way.")))
    return _gather(parts)
