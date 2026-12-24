"""Fuzzy Join

Join two tables on columns that *nearly* match — company names with and
without "Ltd", addresses typed two ways, product titles from two systems.
For each left row it finds the best-scoring right row above the **threshold**
and merges them; unmatched left rows come through with blank right columns
when **Keep unmatched** is on.

Scoring uses rapidfuzz. Pick a **scorer**:

    ratio            — plain edit-distance similarity
    partial_ratio    — best matching substring (good for "ACME" vs "ACME Corp")
    token_sort_ratio — word order ignored ("John Smith" vs "Smith, John")
    token_set_ratio  — extra words ignored

The added `match_score` column (0–100) shows how close each match was, so you
can eyeball the borderline ones. Needs the `rapidfuzz` package.

A key without a letter or a digit ("--", or blank) matches nothing. When two
right rows score the same, the first is taken, and the log says how often. A
right column whose name is taken already gets the suffix, and a number if that
name is taken as well, so no column of the left table is written over.
"""
NODE = {
    "label": "Fuzzy Join",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("left", "dataframe"), ("right", "dataframe")],
    "outputs": [("joined", "dataframe"), ("unmatched", "dataframe")],
}
PARAMS = [
    {"name": "left_on", "type": "columns", "label": "Left column",
     "default": "", "multi": False},
    {"name": "right_on", "type": "columns", "label": "Right column",
     "default": "", "multi": False},
    {"name": "scorer", "type": "choice", "label": "Scorer",
     "options": ["ratio", "partial_ratio", "token_sort_ratio",
                 "token_set_ratio"], "default": "token_sort_ratio"},
    {"name": "threshold", "type": "int", "label": "Threshold (0–100)",
     "default": 85, "min": 0, "max": 100},
    {"name": "case_insensitive", "type": "bool", "label": "Ignore case",
     "default": True},
    {"name": "keep_unmatched", "type": "bool", "label": "Keep unmatched left rows",
     "default": True},
    {"name": "suffix", "type": "string", "label": "Right-column suffix",
     "default": "_right", "placeholder": "for name clashes"},
]


def _texts(series):
    """The keys as texts, numbers written one way: 101.0 is "101"."""
    from flograph.core.pairing import as_text, kind

    if kind(series) != "text":
        series = as_text(series)
    return series.astype("string").fillna("").tolist()


def run(ctx, left, right):
    import numpy as np
    from rapidfuzz import fuzz, process, utils
    from flograph.core import headings, pairing

    p = ctx.params
    if not (p.get("left_on") or "").strip() \
            or not (p.get("right_on") or "").strip():
        raise ValueError("set both 'Left column' and 'Right column'")
    columns = []
    for table, side in ((left, "left"), (right, "right")):
        try:
            columns.append(headings.find(table, p[f"{side}_on"]))
        except ValueError as exc:
            raise ValueError(f"In the {side} table: {exc}") from None
    lcol, rcol = columns

    scorer = {
        "ratio": fuzz.ratio,
        "partial_ratio": fuzz.partial_ratio,
        "token_sort_ratio": fuzz.token_sort_ratio,
        "token_set_ratio": fuzz.token_set_ratio,
    }[p["scorer"]]
    threshold = float(p.get("threshold", 85))

    def ready(keys):
        """{key: the text to score}, less those with nothing to go by."""
        plain = {key: utils.default_process(key) for key in dict.fromkeys(keys)}
        return {key: text if p.get("case_insensitive", True) else key
                for key, text in plain.items() if text}

    left_keys, right_keys = _texts(left[lcol]), _texts(right[rcol])
    wanted, offered = ready(left_keys), ready(right_keys)
    # each text once, with the rows that have it
    rows_of: dict = {}
    for at, key in enumerate(right_keys):
        if key in offered:
            rows_of.setdefault(offered[key], []).append(at)
    choices = list(rows_of)

    best: dict = {}         # left key -> (right row, score, was it a tie)
    for i, (key, text) in enumerate(wanted.items()):
        if i % 200 == 0:
            ctx.check_cancelled()
            ctx.progress(i / len(wanted))
        found = process.extract(text, choices, scorer=scorer, processor=None,
                                score_cutoff=threshold, limit=2)
        if found:
            choice, score, _ = found[0]
            rows = [r for c, s, _ in found if s == score for r in rows_of[c]]
            best[key] = min(rows_of[choice]), round(float(score), 1), \
                len(rows) > 1
    ctx.progress(1.0)

    taken = {str(c) for c in left.columns}

    def free(name):
        """`name`, numbered if a column has it already."""
        new, n = name, 2
        while new in taken:
            new, n = f"{name} ({n})", n + 1
        taken.add(new)
        return new

    suffix = p.get("suffix") or "_right"
    clashes = set(left.columns) & set(right.columns)
    names = [c if c not in clashes else None for c in right.columns]
    taken.update(str(c) for c in names if c is not None)
    names = [free(f"{old}{suffix}") if new is None else new
             for old, new in zip(right.columns, names)]

    hits = [best.get(key) for key in left_keys]
    row, score = "\x00row", free("match_score")
    has = np.array([hit is not None for hit in hits], dtype=bool)
    marked = left.assign(**{row: np.array(
        [hit[0] if hit else -1 for hit in hits], dtype="int64")})
    if not p.get("keep_unmatched", True):
        marked = marked[has]
    joined, counts = pairing.pair(
        marked, right.set_axis(names, axis=1).assign(
            **{row: np.arange(len(right))}),
        [row], [row], "left", suffixes=("", ""))
    joined = joined.drop(columns=row)
    joined.columns = joined.columns.infer_objects()
    scores = np.array([hit[1] if hit else np.nan for hit in hits], dtype=float)
    joined[score] = scores if len(joined) == len(left) else scores[has]
    unmatched = left[~has].reset_index(drop=True)

    ctx.log(f"matched {int(has.sum())} / {len(left)} left rows "
            f"(threshold {threshold:g})")
    ties = sum(1 for hit in hits if hit and hit[2])
    if ties:
        ctx.log(f"{ties:,} left row{'' if ties == 1 else 's'} matched more "
                f"than one right row equally well: the first was taken")
    if counts.right_repeated:
        ctx.log(f"{counts.right_repeated:,} right row"
                f"{'' if counts.right_repeated == 1 else 's'} matched more "
                f"than one left row")
    for side, keys, known in (("left", left_keys, wanted),
                              ("right", right_keys, offered)):
        empty = sum(1 for key in keys if key not in known)
        if empty:
            ctx.log(f"{empty:,} {side} row{'' if empty == 1 else 's'} without "
                    f"a letter or digit in {columns[side == 'right']}: that "
                    f"matches nothing")
    return {"joined": joined, "unmatched": unmatched}
