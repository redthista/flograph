"""Places in an order: rank, percent rank and equal groups.

Rows that agree in every column of the order share a place, and rows with
nothing in a "Partition by" column are a group of their own. Shared by Window
Function and HTML Template's rank(). pandas is only reached through the
tables handed in.
"""
from __future__ import annotations


def group_key(table, columns):
    """One number per row, the same for rows of one group."""
    return table.groupby(list(columns), dropna=False, observed=True,
                         sort=False).ngroup()


def places(ordered, columns, key, how: str = "rank"):
    """Each row's place in its group. `ordered` is already in order by
    `columns` within each `key`; `how` is rank, dense or percent. A row with
    nothing in the first column has no place."""
    within = ordered.groupby(key, sort=False).cumcount()
    new = within == 0
    for column in columns:
        # Numbers of the values, since the values lose digits on the way.
        cells = group_key(ordered, [column])
        new |= cells != cells.groupby(key, sort=False).shift()
    has_place = ordered[columns[0]].notna()
    if how == "dense":
        place = new.astype("float64").groupby(key, sort=False).cumsum()
    else:
        place = (within + 1.0).where(new).groupby(key, sort=False).ffill()
    if how == "percent":
        rows = has_place.groupby(key, sort=False).transform("sum")
        place = ((place - 1) / (rows - 1).where(rows > 1)).fillna(0.0)
    return place.where(has_place)


def tiles(within, size, n: int):
    """Which of `n` equal groups each row is in, from its position in its
    partition and the partition's size. The first groups take the rows that
    are left over, as in SQL."""
    small, over = size // n, size % n
    cut = over * (small + 1)
    first = within // (small + 1)
    return first.where(within < cut,
                       over + (within - cut) // small.clip(lower=1)) + 1


def places_of(numbers) -> list:
    """Each number's place, the largest first. Equal numbers share one, and
    what is missing has none."""
    filled = sorted((n for n in numbers if n is not None and n == n),
                    reverse=True)
    first: dict = {}
    for place, number in enumerate(filled, 1):
        first.setdefault(number, place)
    return [first.get(n) if n is not None and n == n else None
            for n in numbers]
