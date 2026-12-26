"""Finding a step by what people call it: "vlookup" is Join.

What is typed is read against each step's own name, then against the words
people use for it (`core.node_words`), then against its category. Only when
none of that fits does it guess: the steps that share a word with a sentence,
a word with one slip of the finger in it, the letters in order anywhere in a
name. Guesses are `NEAR` or worse, and whoever shows them has to say so.

The palette, the Node Library and Flo all ask through `NodeRegistry.find`, so
there is one answer to "which step is this?".
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from math import log
from typing import Callable, Iterable, Optional

from .node import NodeSpec
from .node_words import WORDS
from .registry import fuzzy_score
from .spelling import _edits

#: How a step was found, best first.
NAME = 0            # this is its name
NAME_BEGINS = 1     # its name begins so, or the words of it do: "rcsv"
WORD = 2            # this is one of its everyday words
NAME_HAS = 3        # a later word of its name begins so
WORD_BEGINS = 4     # one of its everyday words begins so
CATEGORY = 5
NEAR = 6            # nothing fits, but this shares a word with it
FAR = 7             # nor that: one slip of the finger, or only the letters

#: What a word counts for that fits only with one slip of the finger, beside
#: one that fits as it is. It may be no slip: "world" isn't meant for "word".
_SLIP = 0.6
#: No more guesses than this.
_GUESSES = 8
#: Nobody types a longer name. A page pasted in by accident is cut here.
_LONGEST = 100

#: Words that don't tell which step is meant, so no guess goes by them. They
#: do count for a match: "year from date" is not "year to date".
_SMALL = frozenset("a an and as at by do for from how i in into is it me my of "
                   "on or please than that the this to two with you".split())
_PIECE = re.compile(r"[^\W_]+|%")
_PLACE = {type_id: i for i, type_id in enumerate(WORDS)}


@dataclass(frozen=True)
class Match:
    spec: NodeSpec
    how: int
    #: the everyday word it was found by, or "" if by its name or category
    why: str = ""


class Finder:
    """Keeps the names and words cut up, so that a keystroke only compares."""

    def __init__(self) -> None:
        self._steps: dict[str, _Step] = {}

    def find(self, specs: Iterable[NodeSpec], query: str) -> list[Match]:
        """The steps that fit `query`, best first. With nothing typed, all
        of them as they came."""
        steps = [self._step(spec) for spec in specs]
        query = query.strip()[:_LONGEST]
        if not query:
            return [Match(step.spec, NAME) for step in steps]
        typed = _pieces(query)
        whole = "".join(typed)

        def fitting(words_begin: bool) -> list[Match]:
            return [m for step in steps
                    if (m := step.match(whole, typed, words_begin))]
        found = []
        if whole:           # "&" says nothing to go by
            # One or two letters begin half the words there are, so those
            # wait until no name begins so: "vl".
            found = fitting(len(whole) > 2)
            if not found and len(whole) < 3:
                found = fitting(True)
        if found:
            return sorted(found, key=lambda m: _rank(m, query))
        return _nearest(steps, query, typed)

    def _step(self, spec: NodeSpec) -> _Step:
        step = self._steps.get(spec.type_id)
        if step is None or step.spec is not spec:   # a user node, reloaded
            step = self._steps[spec.type_id] = _Step(spec)
        return step


class _Step:
    """One step's name, category and words, in pieces that compare."""

    def __init__(self, spec: NodeSpec) -> None:
        self.spec = spec
        self.name = _pieces(spec.label)
        self.category = _pieces(spec.category)
        self.words = [(word, _pieces(word))
                      for word in WORDS.get(spec.type_id, ())]
        self.whole_name = "".join(self.name)
        self.whole_words = ["".join(pieces) for _, pieces in self.words]

    def match(self, whole: str, typed: tuple[str, ...], words_begin: bool
              ) -> Optional[Match]:
        """`whole` is all that was typed, run together, so that "group by"
        and "groupby" are one. `typed` is the words of it, and `words_begin`
        whether the beginning of an everyday word will do."""
        if whole == self.whole_name:
            return Match(self.spec, NAME)
        at = _begins(whole, self.name)
        if at == 0:
            return Match(self.spec, NAME_BEGINS)
        if whole in self.whole_words:
            return Match(self.spec, WORD,
                         self.words[self.whole_words.index(whole)][0])
        if at is not None or len(typed) > 1 and _in_order(typed, self.name):
            return Match(self.spec, NAME_HAS)
        if words_begin:
            for (word, pieces), run in zip(self.words, self.whole_words):
                if run.startswith(whole) or _in_order(typed, pieces):
                    return Match(self.spec, WORD_BEGINS, word)
        if _begins(whole, self.category) is not None:
            return Match(self.spec, CATEGORY)
        return None

    def phrase_in(self, typed: tuple[str, ...]) -> tuple[int, str]:
        """How many words of what was typed are this step's name or one of its
        everyday words, whole, and which: "sum by" of "sum by category". One
        word by itself doesn't tell enough to count here."""
        said = f" {' '.join(typed)} "
        return max(((len(pieces), word)
                    for word, pieces in [("", self.name), *self.words]
                    if len(pieces) > 1 and f" {' '.join(pieces)} " in said),
                   key=lambda found: found[0], default=(0, ""))

    def sharing(self, typed: str, fits: Callable[[str], bool]
                ) -> Optional[tuple[bool, str]]:
        """Whether this step is called so: a piece of its own name `fits`, or
        what was typed is one of its everyday words ("chart") and not only
        part of one ("duplicate column"). And the word it was found by, ""
        where that is its name or category. None where nothing `fits`."""
        if any(map(fits, self.name)):
            return True, ""
        found = [(pieces != (typed,), len(word), word)
                 for word, pieces in self.words if any(map(fits, pieces))]
        if found:
            in_part, _, word = min(found)
            return not in_part, word
        return (False, "") if any(map(fits, self.category)) else None


def _pieces(text: str) -> tuple[str, ...]:
    """Lower case, cut at whatever is no letter, digit or %, in one
    spelling."""
    return tuple(_one_spelling(p) for p in _PIECE.findall(text.casefold()))


def _one_spelling(word: str) -> str:
    """summarize and summarise, color and colour, columns and column, and %
    is percent."""
    if word == "%":
        return "percent"
    word = (word.replace("iz", "is").replace("yz", "ys")
            .replace("color", "colour"))
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return word


def _begins(typed: str, name: tuple[str, ...], start: int = 0
            ) -> Optional[int]:
    """Which word of `name` `typed` begins at, if it can be cut into pieces
    that begin words of it, in order: "fr" and "filtr" are Filter Rows."""
    for i in range(start, len(name)):
        same = 0
        for a, b in zip(typed, name[i]):
            if a != b:
                break
            same += 1
        for cut in range(same, 0, -1):
            if cut == len(typed) or \
                    _begins(typed[cut:], name, i + 1) is not None:
                return i
    return None


def _in_order(typed: tuple[str, ...], pieces: tuple[str, ...]) -> bool:
    """Whether every word typed begins one of `pieces`, in the same order.
    What has only some of the words, or has them the other way round, may be
    quite another step."""
    left = iter(pieces)
    return all(any(p.startswith(t) for p in left) for t in typed)


def _shares(typed: str, piece: str) -> bool:
    """One begins the other: "chart" and "charting", typed either way."""
    return piece.startswith(typed) or (
        len(piece) > 3 and typed.startswith(piece)
        and len(typed) - len(piece) < 4)


def _place(spec: NodeSpec) -> tuple[int, str]:
    """Between equals: the order of WORDS, then somebody's own nodes."""
    return _PLACE.get(spec.type_id, len(_PLACE)), spec.label


def _rank(match: Match, query: str) -> tuple:
    by_name = match.how in (NAME, NAME_BEGINS, NAME_HAS)
    return (match.how,
            -fuzzy_score(query, match.spec.label) if by_name else 0.0,
            *_place(match.spec))


def _nearest(steps: list[_Step], query: str, typed: tuple[str, ...]
             ) -> list[Match]:
    # Each word typed is worth more the fewer steps know it: in "join two
    # tables" it is "join" that tells.
    known: dict[str, list[tuple[float, bool, str]]] = {}
    how = FAR
    for word in tuple(t for t in typed if t not in _SMALL) or typed:
        if len(word) < 3:
            continue
        hits = _sharing(steps, word, lambda piece: _shares(word, piece))
        weight = 1.0
        if hits:
            how = NEAR
        elif len(word) > 3:
            hits = _sharing(steps, word, _edits(word).__contains__)
            weight = _SLIP
        for type_id, (by_name, why) in hits.items():
            worth = weight * log(1 + len(steps) / len(hits))
            known.setdefault(type_id, []).append((worth, by_name, why))
    if known:
        guesses = []
        for step in steps:
            hits = known.get(step.spec.type_id)
            if hits is None:
                continue
            long, phrase = step.phrase_in(typed)
            # A whole phrase tells most. Then it goes by worth, and between
            # equals a word in a step's own name comes before one that is
            # only used for it.
            order = (-long, -round(sum(worth for worth, _, _ in hits), 6),
                     -sum(by_name for _, by_name, _ in hits),
                     *_place(step.spec))
            why = phrase if long else max(hits, key=lambda hit: hit[0])[2]
            guesses.append((order, Match(step.spec, how, why)))
        guesses.sort(key=lambda guess: guess[0])
        return [match for _, match in guesses[:_GUESSES]]
    loose = [(fuzzy_score(query, step.spec.label), step.spec)
             for step in steps]
    loose = sorted((pair for pair in loose if pair[0] > 0),
                   key=lambda pair: (-pair[0], pair[1].label))
    return [Match(spec, FAR) for _, spec in loose[:_GUESSES]]


def _sharing(steps: list[_Step], typed: str, fits: Callable[[str], bool]
             ) -> dict[str, tuple[bool, str]]:
    found = ((step.spec.type_id, step.sharing(typed, fits)) for step in steps)
    return {type_id: hit for type_id, hit in found if hit is not None}
