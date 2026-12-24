"""Lookup Chooser

Enrich each row using the lookup filename in that row. Connect your data
table and a Managed Folder, choose Filename column, then set Left columns
and Right columns. For multiple keys, enter comma-separated names in the
same order, e.g. product,region on the left and sku,area on the right.

Each distinct lookup file is read once per run. This is a left join: every
input row remains in its original order; unmatched keys get empty lookup
values. Lookup keys must be unique within each file, so a lookup cannot
accidentally multiply your rows. A blank key matches nothing, on either side.
Missing/blank filenames or missing files stop with an explanation. Existing main columns are retained and duplicate right join keys omitted.

Connect rules to apply multiple lookups per source file. Rules columns are
source_file, lookup_file, left_on, right_on, and optional columns (blank =
all lookup value columns). Optional rule columns encoding, separator, sheet
and format override the node defaults for mixed file types. The diagnostics
output explains incomplete matches.
"""
NODE = {
    "label": "Lookup Chooser", "category": "Transform", "version": "1.3",
    "inputs": [("table", "dataframe"),
               ("rules", "dataframe", {"optional": True}),
               ("folder", "object", {"suggest": ["flograph.io.managed_folder"]})],
    "outputs": [("table", "dataframe"), ("diagnostics", "dataframe")],
}
PARAMS = [
    {"name": "source_column", "type": "columns", "multi": False,
     "label": "Source filename column (with rules)", "default": "filename"},
    {"name": "columns", "type": "string", "label": "Columns to return (optional)",
     "default": "", "placeholder": "empty = all lookup values; otherwise comma-separated"},
    {"name": "filename_column", "type": "columns", "multi": False,
     "label": "Filename column", "default": "", "placeholder": "e.g. lookup_file"},
    {"name": "left_on", "type": "columns", "label": "Left columns (data)",
     "default": "", "placeholder": "product, region"},
    {"name": "right_on", "type": "string", "label": "Right columns (lookup)",
     "default": "", "placeholder": "sku, area — same order as left columns"},
    {"name": "separator", "type": "string", "label": "CSV separator", "default": ","},
    {"name": "sheet", "type": "string", "label": "Excel sheet (empty = first)", "default": ""},
    {"name": "encoding", "type": "string", "default": "utf-8"},
]


def run(ctx, table, folder, rules=None):
    import numpy as np
    import pandas as pd
    from flograph import readers
    from flograph.core import headings, pairing
    from flograph.core.lookup_rules import for_file, other_way
    from flograph.core.managed_folder import ManagedFolder, read_table
    if not isinstance(folder, ManagedFolder):
        raise TypeError("Connect a Managed Folder to folder")
    if rules is not None:
        from flograph.core.lookup_rules import enrich
        return enrich(ctx, table, folder, rules)
    filename_column = ctx.params.get("filename_column", "")
    if not filename_column.strip():
        raise ValueError("Choose a Filename column that exists in the data table")
    filename_column = headings.find(table, filename_column)
    left_on, right_on = ctx.params.get("left_on", ""), ctx.params.get("right_on", "")
    left, right = headings.split(left_on), headings.split(right_on)
    if not left or not right or len(left) != len(right):
        raise ValueError("Set Left columns and Right columns with the same number of comma-separated names")
    if len(set(left)) != len(left) or len(set(right)) != len(right):
        raise ValueError("Each join column must be listed only once")

    def find(where, setting, what):
        """The columns of `where` that a setting names."""
        try:
            found = headings.find_all(where, setting, ctx)
        except ValueError as exc:
            raise ValueError(f"{what}: {exc}") from None
        return found

    def read(name, notes):
        return read_table(folder, name, separator=ctx.params.get("separator", ","),
                          sheet=ctx.params.get("sheet", ""), encoding=ctx.params.get("encoding", "utf-8"),
                          ctx=notes)

    def keys(column):
        """(its name, the cells of its key for `column`) of each lookup file that can be read."""
        at = list(map(str, left)).index(column)
        for name in names:
            ctx.check_cancelled()
            try:
                lookup = read(name, readers.Notes())
                cells = lookup[headings.find_all(lookup, right_on)[at]]
            except Exception:
                continue            # it has a stop of its own
            yield name, cells

    left = find(table, left_on, "Left columns missing from the data table")
    filenames = table[filename_column]
    if not all(isinstance(n, str) and n.strip() for n in filenames):
        raise ValueError("Every row needs a non-blank lookup filename in Filename column")
    listed = ["main_row", "lookup_file", "key_values", "reason"]
    if table.empty:
        # No row names a file, so only the columns that were asked for are known.
        known = {headings.reads(c) for c in [*table.columns, *right]}
        table = table.copy(deep=False)
        for name in headings.split(ctx.params.get("columns", "")):
            if headings.reads(name) not in known:
                table[name] = pd.Series(index=table.index, dtype=object)
        return {"table": table, "diagnostics": pd.DataFrame(columns=listed)}
    ordinal = "__flograph_lookup_row__"
    while ordinal in table.columns:
        ordinal += "_"
    pieces = []
    diagnostics = []
    kept_out, would_match, said = {}, 0, []
    groups = table.groupby(filename_column, sort=False, observed=True).indices
    names = list(groups)
    for i, name in enumerate(names):
        ctx.check_cancelled()
        said.append((name, readers.Notes()))
        lookup = read(name, said[-1][1])
        right = find(lookup, right_on, f"Right columns missing from {name!r}")
        if len(left) != len(right):
            raise ValueError(f"Left columns and Right columns name a different number of columns for {name!r}")
        no_key = pairing.blank_rows(lookup, right)
        if no_key.any():
            lookup = lookup[~no_key]
            ctx.log(f"{name}: {int(no_key.sum())} lookup row(s) left out, without {' or '.join(map(str, right))}")
        if lookup.duplicated(subset=right).any():
            raise ValueError(f"Lookup keys in {name!r} are not unique; remove duplicates or add more join columns")
        selected = find(lookup, ctx.params.get("columns", ""), f"Columns to return missing from {name!r}")
        if not selected:
            selected = [c for c in lookup.columns if c not in right]
        kept_out.update(dict.fromkeys(c for c in selected if c not in right and c in table.columns))
        selected = [c for c in selected if c not in right and c not in table.columns]
        lookup = lookup[list(dict.fromkeys(right + selected))].copy(deep=False)
        while ordinal in lookup.columns:
            ordinal += "_"
        positions = groups[name]
        rows = table.iloc[positions].copy(deep=False)
        rows[ordinal] = positions
        indicator = ordinal + "_match"
        while indicator in rows.columns or indicator in lookup.columns:
            indicator += "_"
        lookup[indicator] = 1
        try:
            joined, counts = pairing.pair(rows, lookup, left, right, "left", suffixes=("", "_lookup"))
        except pairing.KeysDiffer as exc:
            raise for_file(exc, name, other_way(exc, name, keys(exc.columns[0]))) from None
        would_match += counts.would_match
        no_key = pairing.blank_rows(rows, left)
        # a left join by unique keys: row for row the rows that went in
        gone = np.flatnonzero(joined[indicator].isna().to_numpy())
        for at, key in zip(gone, pairing.keys_at(rows, left, gone)):
            diagnostics.append({"main_row": int(positions[at]), "lookup_file": name,
                                "key_values": key,
                                "reason": "missing_main_key" if no_key[at] else "key_not_found"})
        joined = joined.drop(columns=indicator)
        # Keep the ordering helper out of user columns and consistent across files.
        order = joined.pop(ordinal).to_numpy()
        joined = joined.drop(columns=[c for c in right if c not in table.columns], errors="ignore")
        pieces.append((pairing.whole_safe(joined), order))
        ctx.progress((i + 1) / len(names))
    readers.tell(ctx, said)
    order = np.concatenate([p[1] for p in pieces])
    combined = pd.concat([p[0] for p in pieces], ignore_index=True, sort=False)
    permutation = np.argsort(order, kind="stable")
    combined = combined.iloc[permutation]
    combined.index = table.index.take(order[permutation])
    ctx.log(f"Applied {len(names)} lookup file(s) to {len(table)} rows"
            + (f"; {len(diagnostics)} found no match, listed in diagnostics" if diagnostics else ""))
    if kept_out:
        ctx.log(f"The data has {', '.join(map(str, kept_out))} already, so the lookup's was left out")
    if would_match:
        ctx.log(f"{would_match} more row(s) would match if numbers and the same numbers held as text were equal")
    return {"table": combined, "diagnostics": pd.DataFrame(diagnostics, columns=listed)}
