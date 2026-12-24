"""What a step could not keep, said by the step itself (`ctx.lost`).

A step that worked can still have left something out: a date it couldn't
read, a download it had to stop. Only the step knows, so it says so in a
line: how many of how many, in which column, an example, what to do. The line
stays with the result (`NodeInstance.lost`) and is saved with it.

Not for what the user asked to be left out, and not for cells that were blank
before. No Qt, and pandas is only touched through the columns handed in.

An error that shows cells says as well where in its words they are (`mark`),
so that it can be told without them: to an AI service that may not see the
data (`core.ai_disclosure`).
"""
from __future__ import annotations

import re
import threading
from typing import Any, Callable

from .ports import is_flow

#: One run keeps this many different lines, each this long.
KEPT, LONGEST = 20, 300
#: In place of the lines of a step with code of its own, where no cell may
#: stand: nobody can tell where in them there is one.
UNSAID = ("Something was left out. What this step says of it is not kept "
          "here, because it may show data that is kept out of the file.")
#: Around a cell in the words of an error. They are characters of no text.
_FROM, _TO = "\ufdd0", "\ufdd1"
#: What stands there for who may not see the cell.
UNSHOWN = "<value>"


class Lost:
    """The lines of one run. A step may say them from threads of its own."""

    def __init__(self) -> None:
        self._lines: dict[str, int] = {}
        self._more = 0
        self._lock = threading.Lock()

    def add(self, text: Any) -> str:
        """Keep a line, and return it as kept, or "" if it says nothing new."""
        text = " ".join(str(text).split())
        if len(text) > LONGEST:
            # First the cells: what to do comes after them, and one that is
            # cut in two could not be told from the rest of the line.
            text = no_examples(text)
        if len(text) > LONGEST:
            text = text[:LONGEST - 1] + "…"
        with self._lock:
            if text in self._lines:
                self._lines[text] += 1
            elif len(self._lines) >= KEPT:
                self._more += 1
            elif text:
                self._lines[text] = 1
                return text
        return ""

    def lines(self) -> tuple[str, ...]:
        with self._lock:
            said = [text if times == 1 else f"{text} ({times:,} times)"
                    for text, times in self._lines.items()]
            if self._more:
                said.append(f"and {self._more:,} more")
        return tuple(said)


def blanked(before, after):
    """The cells of `before` that had something in them and came out empty.

    Goes by position, so rows that share a number are no trouble. Text of
    nothing but spaces was blank already.
    """
    gone = before[after.isna().to_numpy() & before.notna().to_numpy()]
    if len(gone) and gone.dtype.kind not in "iufbMm":
        gone = gone[(gone.astype("string").str.strip() != "").to_numpy()]
    return gone


def examples(cells, most: int = 3) -> str:
    """Up to three of these cells, each once, quoted and cut short."""
    seen: dict[str, None] = {}
    for value in cells.iloc[:10_000]:
        text = " ".join(str(value).split())
        seen[text if len(text) <= 40 else text[:39] + "…"] = None
        if len(seen) == most:
            break
    return ", ".join(f"'{text}'" for text in seen)


def unread(ctx, column, before, after, kind: str, do: str = "") -> None:
    """Say how many cells of a column couldn't be read as `kind` ("dates",
    "numbers") and were left blank, with examples and what to do about it."""
    gone = blanked(before, after)
    if ctx is not None and len(gone):
        ctx.lost(f"{len(gone):,} of {len(before):,} values in '{column}' "
                 f"can't be read as {kind} and "
                 f"{'was' if len(gone) == 1 else 'were'} left blank, such as "
                 f"{examples(gone)}. {unmarked(do)}".strip())


def no_examples(line: str) -> str:
    """A line without the cells it shows, for a step that is set to keep its
    data out of the file (Drop Output). They stand after "such as", in quotes,
    and there can be a quote in one, or the line can be cut short in one. The
    last may be told as the numbers it can be too (`amounts.two_ways`)."""
    line = re.sub(r",? \(?such as '(?:.*…(?: \([\d,]+ times\))?$|.*'\)?|.*)",
                  "", line)
    return re.sub(r" can be read two ways: (with .*?) it is \S+, (with .*?) "
                  r"it is \S+\.", r". They can be read two ways, \1 or \2.", line)


def mark(cells: Any) -> str:
    """This piece of an error's words as a cell of the data, or some, or what
    was made of one: 471 of '00471'. For `ShowsCells` and `showing`."""
    return f"{_FROM}{unmarked(str(cells))}{_TO}"


def unmarked(words: str) -> str:
    """Words as they are shown."""
    return words.replace(_FROM, "").replace(_TO, "")


class ShowsCells(ValueError):
    """An error in whose words each cell of the data is a `mark`. Its message
    has them without the marks, and `marked` with."""

    def __init__(self, words: str) -> None:
        super().__init__(unmarked(words))
        self.marked = words

    def reword(self, change: "Callable[[str], str]") -> "ShowsCells":
        """The same error with its words changed, for who has more to say.
        A new one made of the message would no longer know the cells in it."""
        self.marked = change(self.marked)
        self.args = (unmarked(change(self.args[0])),)
        if getattr(self, "by_hand", ""):
            self.by_hand = unmarked(change(self.by_hand))
        return self


def showing(words: str) -> ValueError:
    """A plain ValueError in whose words each cell is a `mark`."""
    error = ValueError(unmarked(words))
    error.marked = words
    return error


def without_cells(error: BaseException) -> str:
    """The message of an error with `<value>` for each cell in it, or "" where
    it doesn't say which they are, or its words were changed since."""
    marked = getattr(error, "marked", None)
    if not isinstance(marked, str) or unmarked(marked) not in (
            str(error), getattr(error, "by_hand", "")):
        return ""
    return re.sub(f"{_FROM}(['\"]?)[^{_TO}]*{_TO}",
                  rf"\1{UNSHOWN}\1", marked)


def in_words(steps: int) -> str:
    """For the end of a run: "1 step left something out"."""
    return f"{steps:,} step{'' if steps == 1 else 's'} left something out"


def above(graph) -> dict[str, list[str]]:
    """`{node id: [the steps that lost something, itself or above it]}`, only
    for those that have any: what a reader of a figure should know about.

    One pass down the flow. A frozen step hands on nothing from above it: what
    it holds was worked out before.
    """
    if not any(node.lost for node in graph.nodes.values()):
        return {}
    found: dict[str, list[str]] = {}
    for node_id in graph.topo_order():
        node = graph.nodes[node_id]
        said = dict.fromkeys(
            [] if node.frozen else
            (step for wire in graph.in_connections(node_id)
             if not is_flow(wire.dst_port)
             for step in found.get(wire.src_node, ())))
        if node.lost:
            said[node_id] = None
        if said:
            found[node_id] = list(said)
    return found
