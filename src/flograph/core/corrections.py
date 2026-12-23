"""What an update put right, in words.

When a built-in step gives a different result than it used to, because it was
wrong before, an entry here says so in one sentence a spreadsheet user reads.
**Tools > What Changed** and `flograph check` show it above the figures that
moved.

The step's own version (`NODE["version"]`) is what makes its saved results
out of date and has the check run it again. So a correction made in shared
code under `core/` has to raise the version of every step it reaches as well,
or their saved results go on showing the old number as current;
tests/test_helper_reach.py fails until somebody has decided. Not every new
version is a correction: without an entry here the check says that the step
was updated, and what moved, if anything did.

Take the words from what was wrong, not from what was done about it, and from
a case that is a test. Newest last.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Correction:
    type_id: str
    #: the first version of the step that has it
    version: str
    #: the first flograph that has it, for a file that does not say which
    #: version of the step made its results (saved before 0.1.32)
    release: str
    says: str


CORRECTIONS: tuple[Correction, ...] = (
    Correction("flograph.io.table", "1.7", "0.1.32",
               "A Table fed by another Table lost its numbers with decimals."),
)


def number(version: Optional[str]) -> tuple[int, ...]:
    """A version as something to compare: "1.10" is above "1.9". Anything but
    text, in a file somebody edited by hand, is no version at all."""
    return tuple(int(part) for part in re.findall(
        r"\d+", version if isinstance(version, str) else ""))


def since(type_id: str, step: Optional[str], flograph: Optional[str],
          now: Optional[str] = None) -> list[Correction]:
    """What has been put right in this step since the edition that made a
    result: `step`, or, where that is not known, the one in `flograph`. Up to
    `now`, the edition of the step that is here, if that is given."""
    def is_new(entry: Correction) -> bool:
        if step:
            return number(step) < number(entry.version)
        return number(flograph) < number(entry.release)

    return [entry for entry in CORRECTIONS if entry.type_id == type_id
            and (now is None or number(entry.version) <= number(now))
            and is_new(entry)]
