"""Mapping-directed managed lookups. Imports pandas only when called."""


def other_way(exc, name, files):
    """The first of the lookup `files`, as (its name, what its key holds), that
    no column can match together with `name`, the file of `exc`. They come as
    (name, the cells of its key)."""
    from .pairing import apart, holds
    for other, cells in files:
        if other != name and apart(exc.held[1], held := holds(cells)):
            return other, held


def for_file(exc, name, other=None, cells=True):
    """A KeysDiffer for a lookup file. No step stands in front of the file, so
    whatever can be converted is the data's own column, and nothing can where
    there is an `other_way`. Without `cells`, no value of the data is shown."""
    from .losses import mark, unmarked
    from .pairing import KeysDiffer, fix
    held, column = exc.held, exc.columns[0]
    if other:
        return KeysDiffer(
            f"For the key {column}, {mark(repr(other[0]))} holds {other[1]} and {mark(repr(name))} holds {held[1]}, "
            f"so {column} can't match both. The files need the same kind of key: correct the one that is wrong.",
            held, exc.columns)
    params, said = exc.ways.get("left", (None, ""))
    why = exc.why.get("left", "")
    if not cells:
        why = "" if why != unmarked(why) else why
        said = said.partition(", which leaves ")[0]
    return KeysDiffer(
        f"{column} holds {held[0]} in the data and {exc.columns[1]} holds {held[1]} in {mark(repr(name))}, "
        "so nothing can match. " + (
            f"Put a Convert Types step in front, with {said}." if params else
            f"{why}{' ' if why else ''}Make them the same, in the file or with Convert Types."),
        held, exc.columns, params and fix("table", column, params))


def enrich(ctx, table, folder, rules):
    import pandas as pd
    import numpy as np
    from .. import readers
    from . import headings, pairing
    from .managed_folder import read_table

    source_column = ctx.params.get("source_column", "filename")
    required = ["source_file", "lookup_file", "left_on", "right_on"]
    missing = [c for c in required if c not in rules.columns]
    if missing:
        raise ValueError(f"Lookup rules need columns: {', '.join(required)}; missing {missing}")
    try:
        source_column = headings.find(table, source_column)
    except ValueError as exc:
        raise ValueError(f"Source filename column {source_column!r} is missing from the main table. {exc}") from None
    for what, columns in (("main table", table.columns), ("rules", rules.columns)):
        if not columns.is_unique:
            twice = str(columns[columns.duplicated()][0])
            raise ValueError(f"The {what} has more than one column called {twice!r}. Rename one of them, "
                             "so that it is clear which is meant.")
    result = table.copy(deep=False)
    groups = table.groupby(source_column, sort=False, observed=True, dropna=False).indices
    cache, diagnostics, assigned, said = {}, [], {}, []
    keyed, differ = [], []
    covered = np.zeros(len(table), dtype=bool)

    def report(reason, source, lookup, rule, *, row=None, keys=None, columns="", detail=""):
        diagnostics.append({"rule_row": rule, "source_file": source, "lookup_file": lookup,
                            "main_row": row, "key_values": keys, "columns": columns,
                            "reason": reason, "detail": detail})

    def text(value):
        return "" if pd.isna(value) else str(value).strip()

    def there(column):
        if column not in result.columns:
            result[column] = pd.Series([pd.NA] * len(result), index=result.index, dtype=object)

    def found(where, value):
        """(the columns a cell of the rules names, the names it can't find)."""
        try:
            return headings.find_all(where, text(value)), []
        except ValueError:
            missing = []
            for name in headings.split(text(value)):
                try:
                    headings.find(where, name)
                except ValueError:
                    missing.append(name)
            return [], missing

    for rule_number, rule in enumerate(rules.to_dict("records"), 1):
        ctx.check_cancelled()
        source, filename = text(rule["source_file"]), text(rule["lookup_file"])
        positions = groups.get(source)
        if positions is None:
            report("source_not_found", source, filename, rule_number,
                   detail="No main-table rows have this source filename")
            if len(table):
                continue
            positions = np.array([], dtype=int)     # for the headings alone
        covered[positions] = True
        left, right = headings.split(text(rule["left_on"])), headings.split(text(rule["right_on"]))
        if not left or len(left) != len(right) or len(set(left)) != len(left) or len(set(right)) != len(right):
            report("invalid_join_keys", source, filename, rule_number,
                   detail="Provide the same number of unique comma-separated left and right columns")
            continue
        left, missing = found(table, rule["left_on"])
        if missing:
            report("missing_main_columns", source, filename, rule_number, columns=", ".join(missing))
            continue
        options = {key: text(rule.get(key, "")) or ctx.params.get(key, default)
                   for key, default in (("encoding", "utf-8"), ("separator", ","), ("sheet", ""))}
        options["format"] = text(rule.get("format", "")) or "auto"
        cache_key = (filename, *options.values())
        if cache_key not in cache:
            said.append((filename, readers.Notes()))
            try:
                cache[cache_key] = read_table(folder, filename, **options, ctx=said[-1][1])
            except Exception as exc:
                # A bad lookup is diagnostic data, not a reason to lose the main data.
                cache[cache_key] = exc
        lookup = cache[cache_key]
        if isinstance(lookup, Exception):
            report("missing_lookup_file" if isinstance(lookup, FileNotFoundError) else "lookup_read_error",
                   source, filename, rule_number, detail=str(lookup))
            continue
        if not lookup.columns.is_unique:
            report("duplicate_lookup_columns", source, filename, rule_number)
            continue
        right, missing = found(lookup, rule["right_on"])
        selected, unknown = found(lookup, rule.get("columns", ""))
        if missing or unknown:
            report("missing_lookup_columns", source, filename, rule_number, columns=", ".join(missing + unknown))
            continue
        if len(left) != len(right):
            report("invalid_join_keys", source, filename, rule_number,
                   detail="The left and right columns do not name the same number of columns")
            continue
        selected = [c for c in selected or lookup.columns if c not in right]
        missing_keys = pairing.blank_rows(lookup, right)
        if missing_keys.any():
            report("missing_lookup_key", source, filename, rule_number, columns=", ".join(right),
                   detail=f"{int(missing_keys.sum())} lookup rows have incomplete keys and were excluded")
            lookup = lookup.loc[~missing_keys]
        if lookup.duplicated(subset=right).any():
            report("duplicate_lookup_keys", source, filename, rule_number,
                   detail="Lookup keys must be unique; no rows were expanded")
            continue
        # Join only keys plus selected values; integer column ids avoid all suffix collisions.
        payload = lookup[right + selected].copy(deep=False)
        payload.columns = list(range(len(payload.columns)))
        keys = table.iloc[positions][left].copy(deep=False)
        keys.columns = list(range(len(right)))
        marker = len(payload.columns)
        payload = payload.copy(deep=False)
        payload[marker] = np.arange(len(payload))
        on = list(range(len(right)))
        keyed += [(str(a), filename, cache[cache_key][b]) for a, b in zip(left, right)]
        try:
            pairing.held(table.iloc[positions], lookup, left, right)
            merged, counts = pairing.pair(keys, payload, on, on, "left", suffixes=("", ""))
        except pairing.KeysDiffer as exc:
            report("join_error", source, filename, rule_number)
            differ.append((exc, filename, rule_number, diagnostics[-1]))
            for column in selected:
                there(column)       # blank, for the steps below
            continue
        except (ValueError, TypeError) as exc:
            report("join_error", source, filename, rule_number, detail=str(exc))
            continue
        if counts.would_match:
            ctx.log(f"{filename}: {counts.would_match} more row(s) would match if numbers and the same numbers "
                    "held as text were equal")
        matched = merged[marker].notna().to_numpy()
        incomplete_main = pairing.blank_rows(keys, on)
        gone = np.flatnonzero(~matched)
        for local, key in zip(gone, pairing.keys_at(keys, on, gone)):
            report("missing_main_key" if incomplete_main[local] else "key_not_found", source, filename, rule_number, row=int(positions[local]),
                   keys=key, detail="Main key was not found in this lookup")
        used = merged.loc[matched, marker].to_numpy(dtype=int)
        unused = np.full(len(lookup), len(positions) > 0)
        unused[used] = False
        gone = np.flatnonzero(unused)
        for local, key in zip(gone, pairing.keys_at(lookup, right, gone)):
            report("lookup_key_unused", source, filename, rule_number,
                   keys=key, detail=f"Lookup row {lookup.index[local]} has no matching main row for this source")
        for offset, column in enumerate(selected, len(right)):
            if column in table.columns:
                report("column_already_exists", source, filename, rule_number, columns=str(column),
                       detail="Original main column retained; duplicate lookup column omitted")
                continue
            written = assigned.setdefault(column, np.zeros(len(table), dtype=bool))
            conflict = written[positions] & matched
            if conflict.any():
                report("conflicting_rules", source, filename, rule_number, columns=str(column),
                       detail=f"{int(conflict.sum())} rows already populated by an earlier rule; earlier values retained")
            there(column)
            values = merged[offset]
            gone = np.flatnonzero(matched & values.isna().to_numpy())
            for local, key in zip(gone, pairing.keys_at(keys, on, gone)):
                report("empty_lookup_value", source, filename, rule_number, row=int(positions[local]),
                       keys=key, columns=str(column))
            target = matched & ~conflict
            result.iloc[positions[target], result.columns.get_loc(column)] = values[target].astype(object).to_numpy()
            written[positions[target]] = True
        ctx.progress(rule_number / max(len(rules), 1))
    for exc, filename, rule_number, line in differ:
        other = other_way(exc, filename, [each for column, *each in keyed if column == exc.columns[0]])
        line["detail"] = str(for_file(exc, filename, other))
        # This line is kept with the result, and so in the file.
        ctx.lost(f"Nothing came from {filename!r} for rule {rule_number}: "
                 f"{for_file(exc, filename, other, cells=False)}")
    for pos in np.flatnonzero(~covered):
        report("no_rule", table.iloc[pos][source_column], "", None, row=int(pos),
               detail="No lookup rule applies to this source filename")
    readers.tell(ctx, said)
    columns = ["rule_row", "source_file", "lookup_file", "main_row", "key_values", "columns", "reason", "detail"]
    return {"table": result, "diagnostics": pd.DataFrame(diagnostics, columns=columns)}
