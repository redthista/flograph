"""Column headings: how one reads, and how a setting finds its column.

A heading is what a person reads. 2025 is 2025 whether the file held a number
or text, a date is 2026-01-01, and spaces round a name don't count. The exact
spelling always wins, and two columns that read the same are never guessed
between: the step stops and says so. The table's own labels are left as they
are, so a step gets back the label the table really has.

Qt-free, and pandas is not needed: a table is anything with `.columns`.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterable

_QUOTES = "\"`"
_MIDNIGHT = re.compile(r"(\d{4}-\d\d-\d\d)[ T]00:00(:00(\.0+)?)?")
_WHOLE = re.compile(r"(-?\d+)\.0")


def heading_text(value: Any) -> str:
    """A label as a column heading. A date is written as a date: pandas
    hands over a Timestamp, whose own str() is "2026-01-01 00:00:00". A time
    of day other than midnight keeps its hours and minutes, and a time without
    a date is written as it is, 09:30:00."""
    if all(hasattr(value, part) for part in ("isoformat", "year", "hour")):
        try:
            if (value.hour, value.minute, value.second,
                    getattr(value, "microsecond", 0)) == (0, 0, 0, 0):
                return value.strftime("%Y-%m-%d")
            if value.second == 0:
                return value.strftime("%Y-%m-%d %H:%M")
        except (ValueError, AttributeError):
            pass
    return str(value)


def reads(heading: Any) -> str:
    """A heading as a person reads it: a date as a date, 2025.0 as 2025, no
    spaces round it, a line break or a run of spaces as one space."""
    text = " ".join(heading_text(heading).split())
    seen = _MIDNIGHT.fullmatch(text) or _WHOLE.fullmatch(text)
    return seen.group(1) if seen else text


# ------------------------------------------------------ a setting's own text

def join(names: Iterable[Any]) -> str:
    """Names as a multi-column setting stores them. Only a name that a comma
    list would break is put in quotes."""
    out = []
    for name in map(str, names):
        if ("," in name or "\n" in name or name != name.strip()
                or name[:1] in _QUOTES):
            quote = '"' if '"' not in name else "`"
            name = f"{quote}{name}{quote}"
        out.append(name)
    return ", ".join(out)


def split(setting: Any) -> list[str]:
    """A comma list as names. A quote counts only where a name starts, and
    only if one like it ends a name, so `12" pipe, Men's` is two names."""
    text, out, i = "" if setting is None else str(setting), [], 0
    while i <= len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i < len(text) and text[i] in _QUOTES:
            end = text.find(text[i], i + 1)
            while end != -1 and text[end + 1:].lstrip()[:1] not in ("", ","):
                end = text.find(text[i], end + 1)
            if end != -1:
                out.append(text[i + 1:end])
                comma = text.find(",", end + 1)
                if comma == -1:
                    break
                i = comma + 1
                continue
        comma = text.find(",", i)
        out.append(text[i:comma if comma != -1 else len(text)].strip())
        if comma == -1:
            break
        i = comma + 1
    return [name for name in out if name.strip()]


# --------------------------------------------------------- finding a column

def find(table: Any, name: Any, each: bool = False) -> Any:
    """The column a one-column setting names, as the table's own label.

    `each` is for a step that treats every column by itself, where a heading
    on two columns is harmless."""
    return _Labels(table).picked("" if name is None else str(name), each)[0]


def find_all(table: Any, setting: Any, ctx: Any = None,
             each: bool = False) -> list:
    """The columns a multi-column setting names, in its order, each once.

    Read the way it always was first, split at every comma, so that no saved
    setting changes its meaning; then with quotes; then by the headings that
    have a comma in them."""
    text = "" if setting is None else str(setting)
    if not text.strip(" ,"):
        return []
    labels = _Labels(table)
    # One space after a comma belongs to the list; any more are the name's.
    first, *rest = text.split(",")
    plain = [first, *(p[1:] if p[:1] == " " else p for p in rest)]
    plain = [p for p in plain if p.strip()]
    whole = labels.cut(text)
    names = next((way for way in (plain, split(text), whole)
                  if way and all(map(labels.match, way))), None)
    if names is None:
        raise labels.missing([n for n in split(text) if not labels.match(n)])
    if names is plain and ctx is not None:
        for name in whole:
            if "," in name:
                ctx.log(f"{name!r} is read as separate columns. For the one "
                        f"column with that heading, put it in quotes: "
                        f'"{name}"')
    found = {(type(label), label): label for name in names
             for label in labels.picked(name, each)}
    return list(found.values())


def twins(table: Any, names: Iterable[Any]) -> None:
    """Stops when one of `names`, the columns a formula uses, is on two
    columns: pandas would take one of them and not say which."""
    labels = _Labels(table)
    for name in map(str, names):
        if labels.match(name):
            labels.picked(name, False)


class _Labels:
    """A table's headings, by how they are spelled and how they read."""

    def __init__(self, table: Any) -> None:
        self.labels = list(table.columns)
        self.spelled: dict[str, list[int]] = {}
        self.read: dict[str, list[int]] = {}
        for i, label in enumerate(self.labels):
            self.spelled.setdefault(str(label), []).append(i)
            self.read.setdefault(reads(label), []).append(i)

    def match(self, name: str) -> list[int]:
        """Where the heading `name` is: as spelled, else as it reads."""
        bare = name.strip()
        ways = [bare]
        if len(bare) > 1 and bare[0] == bare[-1] and bare[0] in _QUOTES:
            ways.append(bare[1:-1])
        # A number and a text that look the same are both a hit.
        return next(filter(None, (
            *(self.spelled.get(way) for way in (name, *ways)),
            *(self.read.get(reads(way)) for way in ways if way.strip()))), [])

    def picked(self, name: str, each: bool) -> list:
        hits = self.match(name)
        if not hits:
            raise self.missing([name])
        if len(hits) > 1 and not each:
            raise ValueError(
                f"{len(hits)} columns are called {reads(name)!r} (columns "
                + " and ".join(str(i + 1) for i in hits) + "), so this step "
                "can't tell which one you mean. Give one of them another "
                "name where the table is made (in a query, with AS)")
        return [self.labels[i] for i in hits]

    def missing(self, names: list[str]) -> ValueError:
        shown = [reads(label) for label in self.labels]
        said = []
        for name in names:
            want = reads(name).lower()
            # Read Excel (Folder) used to write a second Units as Units_1.
            near = next((s for s in shown if s.lower() in (
                want, re.sub(r"_(\d+)$", r".\1", want))), "") \
                or _nearest(want, shown)
            said.append(f"No column called {reads(name)!r}."
                        + (f" Did you mean {near!r}?" if near else ""))
            if name.startswith("__UNNAMED__"):
                said.append("That stood in for a heading that wasn't read. "
                            "The column now has the heading in the file: "
                            "pick it again.")
        # Two that read the same are told apart by their spaces: 'A', 'A '
        listed = [repr(str(label)) if shown.count(name) > 1 else name
                  for name, label in zip(shown[:30], self.labels)] \
            + shown[30:]
        error = ValueError(" ".join(said) + (
            f" The table has: {some(listed, 30)}" if shown
            else " The table has no columns"))
        # for engine.errors: the first is where to begin
        error.about = {"kind": "column", "name": reads(names[0])}
        return error

    def cut(self, text: str) -> list[str]:
        """`text` cut so that every piece is a heading, commas and all, the
        longest heading first. Empty if it can't be, or no heading has a
        comma."""
        widest = max((name.count(",") for name in self.read), default=0) + 1
        if widest == 1:
            return []
        parts = text.split(",")
        # From the back: how many parts make the heading that starts here.
        end = len(parts)
        width = {end: 0}
        for at in reversed(range(end)):
            for wide in range(min(widest, end - at), 0, -1):
                name = reads(",".join(parts[at:at + wide]))
                if at + wide in width and (name in self.read or not name):
                    width[at] = wide
                    break
        out, at = [], 0
        while at < end and at in width:
            out.append(reads(",".join(parts[at:at + width[at]])))
            at += width[at]
        return [name for name in out if name]


def _nearest(want: str, shown: list[str]) -> str:
    """The heading that a slip of the finger was meant for, or "". Spaces and
    signs don't count: unitprice may be Unit Price. A number does: 2024 is
    not a slip for 2025."""
    from difflib import get_close_matches

    def bare(text: str) -> str:
        return re.sub(r"[\W_]+", "", text).lower()

    numbers = re.findall(r"\d+", want)
    alike = {bare(name): name for name in reversed(shown)
             if bare(name) and re.findall(r"\d+", name) == numbers}
    near = get_close_matches(bare(want), alike, 1, 0.75)
    return alike[near[0]] if near else ""


# -------------------------------------------------- tables put on each other

def align(frames: list, names: list[str], log: Callable[[str], None]) -> list:
    """Tables about to be stacked: headings that read the same take one
    spelling, so that they become one column. Only headings are touched.

    The spelling is the first one written as it reads, else the first. Two
    in one table that read the same stay as they are. The log says what was
    matched, and which table lacks which heading."""
    labels = [list(frame.columns) for frame in frames]
    texts = [_texts(row) for row in labels]
    spelled: dict[str, Any] = {}
    for row, read in zip(labels, texts):
        for label, text in zip(row, read):
            if text and (text not in spelled or str(spelled[text])
                         != text == str(label)):
                spelled[text] = label

    def same(a: Any, b: Any) -> bool:
        return type(a) is type(b) and a == b

    out: list = []
    taken: dict[tuple[str, str, bool], list[str]] = {}
    for frame, name, row, read in zip(frames, names, labels, texts):
        new = [spelled.get(text, label) for label, text in zip(row, read)]
        for label, kept in zip(row, new):
            if not same(label, kept):
                taken.setdefault((str(label), str(kept), isinstance(
                    label, str)), []).append(name)
        out.append(frame if all(map(same, row, new))
                   else frame.set_axis(new, axis=1))
    for (label, kept, text), where in taken.items():
        log(f"{some(where)}: the heading {label!r} was taken as {kept!r}, "
            f"which reads the same" if label != kept else
            f"{some(where)}: the heading {label!r} is "
            f"{'text' if text else 'not text'} there, unlike in the others. "
            f"It was taken as the same column")
    held = [set(map(reads, row)) for row in labels]
    lacking: dict[tuple, list[str]] = {}
    for text in spelled:
        without = tuple(n for n, have in zip(names, held) if text not in have)
        if without:
            lacking.setdefault(without, []).append(repr(text))
    for without, missing in lacking.items():
        log(f"{some(list(without))}: no column {some(missing, 10)}")
    return out


def _texts(labels: list) -> list[str]:
    """How each label reads; blank for one that something beside it reads
    the same as."""
    texts = [reads(label) for label in labels]
    counts: dict[str, int] = {}
    for text in texts:
        counts[text] = counts.get(text, 0) + 1
    return [text if counts[text] == 1 else "" for text in texts]


def some(names: list[str], shown: int = 5) -> str:
    more = len(names) - shown
    return ", ".join(names[:shown]) + (f" and {more} more" if more > 0 else "")


def unique(names: Iterable[Any]) -> list[str]:
    """`names` with later twins numbered .1, .2, as the CSV and Excel
    readers do."""
    names = [str(name) for name in names]
    given, used, out = set(names), set(), []
    for name in names:
        new, n = name, 0
        while new in used or (n and new in given):
            n += 1
            new = f"{name}.{n}"
        used.add(new)
        out.append(new)
    return out
