"""Table

A spreadsheet you fill in directly on the canvas — type values into the
grid and they flow out as a DataFrame.

Cells starting with = are Excel-style formulas: A1-style references
(=A2*B2, =SUM(C1:C10), $A$1 pins), named column references ([@Price] for
this row's value, [Price] for the whole column — =[@Price]*[@Qty],
=SUM([Total])), the usual operators, and about a hundred of Excel's
functions: SUM, IF and ROUND, lookups (VLOOKUP, XLOOKUP, INDEX/MATCH),
SUMIF/COUNTIF(S), IFERROR, text (SUBSTITUTE, TEXT, TEXTJOIN) and dates
(TODAY, EDATE, DATEDIF, NETWORKDAYS). Dates add and subtract like Excel's:
=[@Due]+7, =[@End]-[@Start], and =MAX([Due]) is the latest of them. Row 1 is
the first data row. Named references follow renames and mean the same column
wherever it stands — ideal for linked-input tables whose column layout may
change. Moving a column takes its letter along in every formula. Sorting or
moving rows takes a row's formulas along: =B2*C2 goes on reading its own row.
References to other rows, and those with a $, keep their address.

The ribbon along the top of the grid holds every command, grouped like
Excel's: Home (clipboard, rows and columns, fill, find), Data (sort, filter,
column type, dropdown lists), View (freeze panes, fit columns) and Formulas.
Right-click any cell, row number or column header for the same commands
where you are. Hover a button for what it does and its shortcut.

Submit: on a big flow, every edit re-running what follows is a lot of
waiting. Turn off Auto-apply on the ribbon (or set Apply edits to submit)
and edits are held — the flow keeps using the table as last submitted until
you press Submit (F9), or Discard to throw them away. Held edits are saved
with the project and undo like any other.

Conditional formatting uses Show Table's rules — colour scales, data
bars, icon sets, highlights — from the ribbon's Conditional Formatting list
or the Conditional formatting box in Properties (its Rules… button builds
them). Rules paint the grid; they never change a value.

Each column has a type (right-click its header): auto guesses numbers,
while text/number/integer/date/bool make the output dtype explicit —
values that don't fit become missing (the grid flags them red as you
type), and the step says how many and shows one. A date typed like
03/04/2026 is read in this flow's date order, day or month first, by the
grid, its formulas and what flows on alike. One that can't be in that order
stops the step where its column is of type date, and where a formula goes by
it as a date whatever the column. A short one like 12-05-26 may be a code: it
is a day in a column of type date, and a label in any other. Use the expand
button on the card for the full editor with a formula bar, and paste straight
from Excel or Sheets.
Drag the node onto a dashboard page and the grid comes with it, still
editable — maximize that tile for a full-page spreadsheet, and edits re-run
the visuals beside it.

The optional input links the table to upstream data, like an Excel table
with custom columns beside a Power Query load: every run refreshes the
columns the input owns (matched by name), while columns you add on top
survive — their formulas fill down as rows grow. Edits to input-owned
cells are overwritten on the next run; put your work in your own columns.
If a formula of yours reads a column that the input no longer has, the node
stops and names it.

What you type beside a row stays with that row: when the input has new rows,
fewer or another order, your values, notes and colours go where the row goes.
With the first thing you type there, flograph chooses the column that names
each row, one with a value in every row and none twice: a code or a number
such as that of an invoice if there is one, else a name, else a room number or
a date in the first column. If no column does it alone, it is two or three
together, such as building and room, those furthest left. An amount or a
status never names a row. A key in the heading shows which it is, and Rows are
known by is where you choose another one. From then on only that column
counts: the same name is the same row. If a name stands twice, a row that is
gone may be there under another name, or nothing names the rows and they have
changed, the step says so. Type a value again where it is right, and the step is sure of that
row. A new row has nothing typed beside it. What you typed beside a row that
the input doesn't have now is kept in the table and comes back with the row.

Formulas go on reading the rows they read. One that more than half of the
rows have goes into new rows too. One that reads the row above, as a running
balance does, has to be in all of them: else it is a subtotal, and stays with
the rows it adds up. In a formula that is filled down, a $ on the first row or
the last one means whichever is first or last now. A total of a whole column
at the top of a column of yours stays there, and so do a few of them with
their labels on the left. A rate in the first cell, or a list from there down,
stays where it is if formulas read it with a $ or by a name. So does a list of
two columns that only lookups such as VLOOKUP read, also if it is as long as
the table. The step stops if a formula reads a row that is gone, or a range of
rows that no longer stand together. The rows stay in the input's order: sort
or filter them in a step before or after this one.

A grid holds up to 200,000 linked rows. Past that the node stops with a
message rather than turning millions of rows into spreadsheet cells, which
costs gigabytes of memory before anything is drawn — use Show Table to look
at data that size, or filter it down before the grid.

Dropdown lists from other tables: wire any table into the empty "helper"
port at the bottom and another empty port appears below it, as on
Concatenate — as many helper tables as you like. Then Dropdown List… on a
column offers "Values from a helper table": pick the helper and its column
and the list is that column's distinct values, kept up to date as the
helper changes. Helpers feed only the lists; they never change the table
that flows on.

Disconnect the input and the contents stay — whatever the grid was showing
is written into the table as your own cells, so the node carries the data
from there on. Undo puts the wire and the old sheet back together. If you
wire in another table later, its columns take the place of the old input's,
unless you have typed in the grid since: then all of it counts as yours and
stays. Right-click for "Import input into table" to copy the input's cells
into the table without disconnecting.
"""
import json

NODE = {
    "label": "Table",
    "category": "IO",
    "version": "1.9",
    "card": "grid",
    "inputs": [
        ("table", "dataframe", {"optional": True}),
        # the always-empty slot at the bottom: wiring a helper table in adds
        # a permanent port (in2, in3, ...) and a fresh empty slot appears
        # below it, as on Concatenate. Helpers feed dropdown lists only.
        ("helper", "dataframe", {"optional": True, "spare": True}),
    ],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "data", "type": "text", "label": "Table data (JSON)",
     "hidden": True,
     # how the sheet looks, not what it holds: changing only these re-runs
     # nothing (core/params.ParamSpec.presentation)
     "presentation": ["freeze", "totals", "notes", "styles", "groups",
                      "hidden_rows", "row_heights", "wired", "unplugged",
                      "before", "known", "away",
                      "columns.*.width",
                      "columns.*.format",
                      "columns.*.total", "columns.*.choices",
                      "columns.*.strict", "columns.*.choices_from",
                      "columns.*.validation",
                      "columns.*.hidden"],
     "default": json.dumps({
         "version": 2,
         "columns": [{"name": "A", "type": "auto"},
                     {"name": "B", "type": "auto"}],
         "rows": [["", ""], ["", ""]],
     })},
    # live: every edit goes straight into the flow. submit: edits wait in
    # `draft` (cosmetic, so it marks nothing out of date and starts no run)
    # until Submit — see ui/spreadsheet/binding.py.
    {"name": "apply", "type": "choice", "label": "Apply edits",
     "options": ["live", "submit"], "default": "live", "cosmetic": True},
    {"name": "draft", "type": "text", "label": "Edits not yet submitted",
     "hidden": True, "default": "", "cosmetic": True},
    # which row of the input is the one somebody typed beside: see
    # core/sheet/same_rows.py, where the grid asks the same
    {"name": "known_by", "type": "columns", "label": "Rows are known by",
     "default": "", "placeholder": "empty = flograph chooses"},
    # Conditional formatting, in Show Table's rules language and with its
    # rule builder. Paints the grid only: never changes a value or what
    # flows on, so editing it re-runs nothing.
    {"name": "rules", "type": "text", "label": "Conditional formatting",
     "default": "", "cosmetic": True, "rule_wizard": True,
     "placeholder": "Total scale green\nUnits bar blue\n"
                    "Status = Open => bg amber"},
    {"name": "width", "type": "int", "label": "Width",
     "default": 400, "min": 220, "max": 4000, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height",
     "default": 260, "min": 160, "max": 4000, "cosmetic": True},
]

_MEND = "Correct them in the grid, or give the column another type."


def _coerce_auto(values):
    """Best-effort numeric coercion for a column; None means "leave the
    whole column alone" (mixed or non-numeric content)."""
    numeric = []
    for v in values:
        if v is None or v == "":
            numeric.append(None)
            continue
        if isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            numeric.append(v)
            continue
        try:
            numeric.append(int(v))
            continue
        except (TypeError, ValueError):
            pass
        try:
            numeric.append(float(v))
        except (TypeError, ValueError):
            return None
    return numeric


def _rounded(ctx, name, before, after):
    """Say which long whole numbers a column of decimals changed."""
    changed = [v for i, v in enumerate(before)
               if type(v) is int and v != int(after.iloc[i])]
    if changed:
        ctx.lost(f"{len(changed):,} of {len(before):,} values in '{name}' "
                 f"{'is' if len(changed) == 1 else 'are'} too long for a "
                 f"column of decimals, which changed the last digits, such as "
                 f"in '{changed[0]}'. Make the column Integer, or Text for "
                 f"more than 18 digits.")


def _dates(ctx, values, name, mend="correct the dates the grid shows in red"):
    """A Date column as the grid reads it: as text, since 2026 typed there
    is a number to a formula, and no date to either."""
    from flograph.core import dates
    from flograph.core.losses import mark
    from flograph.core.sheet import format_value

    texts = values.map(lambda v: v if v is None or isinstance(v, str)
                       else format_value(v))
    try:
        return dates.to_dates(texts, name, ctx)
    except dates.DateOrderError as wrong:
        if wrong.fix is None:
            raise
        # typed here, so no step can stand in front of it: what an input
        # brings as dates is no text any more
        raise dates.DateOrderError(
            f"'{name}' has '{mark(wrong.cell)}', which can't be "
            f"{dates.order()} first, the order this flow reads dates in. "
            f"Change the flow's date order, or {mend}.", name, wrong.cell
        ) from None


def _say_what_changed(ctx, sheet, given):
    """The input has other columns than when the user last typed here: stop if
    a formula reads one that is gone, and else say what formulas read now."""
    from flograph.core.headings import some

    if sheet.gone:
        gone = [repr(name) for name in sheet.gone]
        readers = [repr(name) for name in dict.fromkeys(sheet.gone.values())]
        raise ValueError(
            f"the input has no column {some(gone)} any more, and formulas in "
            f"{some(readers)} read {'it' if len(gone) == 1 else 'them'}. Bring "
            f"{'it' if len(gone) == 1 else 'them'} back in a step before this "
            f"one, or change those formulas.")
    if sheet.instead:
        ctx.log("The input has other columns in the same places, and formulas "
                "that go by letters read those: " + some(
                    [f"{new!r} for {old!r}"
                     for old, new in sheet.instead.items()]))
    if sheet.kept:
        its = "it" if len(sheet.kept) == 1 else "them"
        ctx.lost(f"The input has no column {some([repr(name) for name in sheet.kept])}. The "
                 f"table still has {its} from before the input was unplugged, "
                 f"with the figures of that time. Delete {its} here if you "
                 f"don't want {its}")
    if sheet.column_names()[:len(given)] != given:
        ctx.log("The columns of the input have another order. This table "
                "keeps its own, as formulas read several of them side by side")
    if sheet.reworded:
        before, now = sheet.reworded
        ctx.log(f"The columns of the input have changed. Formulas go on "
                f"reading the ones they read before, so {before} is now {now}")


def _say_what_moved(ctx, moved, by):
    """The input has other rows than when the user last typed here: stop if a
    formula reads one that is gone, and else name what is kept for it, and
    the rows of which it isn't sure which they are. `by` is what the user has
    said that they are known by."""
    from flograph.core.losses import showing
    from flograph.core.sheet import same_rows

    def names(columns):
        *first, last = [repr(name) for name in columns] or [""]
        if len(first) > 3:
            first, last = first[:3], f"{len(first) - 2} more"
        return " and ".join(filter(None, [", ".join(first), last]))

    if moved.stops:
        raise showing(moved.stops)
    known, more = names(moved.names), names(moved.better)
    choose = ("choose one more column" + (f", such as {more}," if more else "")
              if by else f"choose {more or 'the columns that name each row'}"
              ) + " under Rows are known by"
    if moved.before:
        why = (f"The input has no {names(moved.lost)} now, which named its "
               f"rows. So what you typed goes by {known}" if moved.lost
               else f"What you typed goes by {known} now, and no longer by "
               f"its place, as the input has other rows than when you last "
               f"typed here")
        ctx.lost(f"{why}. Check it: from your next entry on, it stays with "
                 f"its {known}. If that doesn't name the rows, choose the "
                 f"column that does under Rows are known by.")
    _say_what_is_out(ctx, moved, names)
    if moved.twice:
        column, value, other, name, last = moved.twice
        ctx.lost(f"'{name}' has two values in {column!r}, as one was typed "
                 f"while another column named the rows. '{value}' counts"
                 f"{', as it was typed last' if last else ' for now'}. If "
                 f"'{other}' is the right one, type it there.")
    if moved.covered:
        column, value, name = moved.covered
        ctx.lost(f"What is typed in {column!r} for a row that is now at the "
                 f"top or the end isn't used, such as '{value}' beside "
                 f"'{name}'. That column has a cell of its own there, as "
                 f"its formula reads the row next to its own.")
    if moved.cut:
        column, count, rows = moved.cut
        ctx.lost(f"The totals at the top of {column!r} take {count} rows, and "
                 f"the input has {rows} now, so {count - rows} of them "
                 f"{'is' if count - rows == 1 else 'are'} missing. The table "
                 f"keeps them until there are {count} rows again.")
    for why, (count, name) in moved.unsure.items():
        one = count == 1
        theirs = (f"{count:,} row{'' if one else 's'} with something of yours "
                  f"beside {'it' if one else 'them'}")
        them, they_were = ("it", "it was") if one else ("them", "they were")
        check = (f"Check {them}: type a value again where it is right. Or "
                 f"{choose}.")
        if why == same_rows.UNKNOWN:
            ctx.lost("The table has no record of the rows that you typed "
                     "beside, so that stands in the order you typed it, from "
                     "the first row on. Check it: from your next entry on, it "
                     "goes with its row.")
        elif why == same_rows.NAMELESS:
            ctx.lost("The input has other rows than when you last typed here, "
                     "and no column tells which is which. So what you typed "
                     "stands in the order you typed it, from the first row on. "
                     "Check it. If a column does name the rows, choose it "
                     "under Rows are known by.")
        elif why == same_rows.NOT_YET:
            ctx.lost(f"The table has no {names(by)} on record yet, so its rows "
                     f"were matched without it this time. Check them: from "
                     f"your next entry on it goes by {names(by)}.")
        elif why == same_rows.TWICE:
            ctx.lost(f"{theirs} can't be told from others, such as '{name}': "
                     f"{known} {'is' if len(moved.names) == 1 else 'are'} the "
                     f"same in other rows, or blank. "
                     f"{they_were.capitalize()} matched from the top down. "
                     f"{check}")
        elif why == same_rows.ONLY_NAME:
            ctx.lost(f"{theirs} {'has' if one else 'have'} the same {known} "
                     f"as when you typed, and nothing else, such as '{name}'. "
                     f"{'It' if one else 'They'} may be another one by now. "
                     f"{check}")


def _say_what_is_out(ctx, moved, names):
    """What is typed for rows that the input doesn't have now, in amber only
    if there is something to do."""
    if not moved.absent:
        return
    count, (value, name) = sum(moved.absent.values()), moved.such
    one = count == 1

    def short(text, most=40):
        return text if len(text) <= most else text[:most - 1] + "…"
    typed = (f"{count:,} value{'' if one else 's'} typed in "
             f"{names(moved.absent)}")
    such = f"such as '{short(value)}'" + (f" beside '{name}'" if name else "")
    kept = (f"{typed} {'is' if one else 'are'} for rows that the input "
            f"doesn't have now, {such}. The table keeps "
            f"{'it' if one else 'them'} until those rows are back")
    if moved.other:
        column, then, now = moved.other
        rest = [each for each in moved.names if each != column]
        ctx.lost(f"All rows have '{now}' in {column!r} now, and had '{then}' "
                 f"when you typed, so they are other rows. {typed}, {such}, "
                 f"{'is' if one else 'are'} kept for those. If they are the "
                 f"same ones, choose {names(rest)} under Rows are known by.")
    elif moved.like:
        gone, new, same, cell = moved.like
        ctx.lost(f"{kept}. But '{short(cell)}' is still there, with "
                 f"'{short(new)}' as {names(moved.names)} now. If what you "
                 f"typed goes with the {same!r}, choose that under Rows are "
                 f"known by."
                 if moved.still else
                 f"{kept}. '{new}' is new and has the same {same!r} as "
                 f"'{gone}' had: if that is the same row under another name, "
                 f"type it again there.")
    elif moved.before:
        ctx.lost(f"{kept}.")
    else:
        ctx.log(f"{kept}, or you choose Import input into table on its menu")


def _stop_at_dates(sheet, result, linked):
    """Raise for a date the other way round, in a Date column or one that a
    formula went by: it is no fault of the formula it broke."""
    import pandas as pd
    from flograph.core import dates
    from flograph.core.losses import mark
    from flograph.core.sheet import cell_name

    asked = set(result.wrong_dates.values())
    for col, spec in enumerate(sheet.columns):
        cells = pd.Series([row[col] for row in result.values], dtype=object)
        if spec.type == "date":
            _dates(None, cells, spec.name)
        elif asked and any(isinstance(v, str) and v in asked for v in cells):
            if linked and spec.name in sheet.wired:
                dates.to_dates(cells, spec.name)
            _dates(None, cells, spec.name, "give the column the type Date, "
                   "and correct the dates the grid then shows in red")
    for cell, text in sorted(result.wrong_dates.items()):
        other = dates.one(text, dates.MONTH if dates.order() == dates.DAY
                          else dates.DAY)
        raise dates.DateOrderError(
            f"The formula in {cell_name(*cell)} has '{mark(text)}', which "
            f"can't be {dates.order()} first, the order this flow reads dates "
            f"in. Write it as {mark(f'{other:%Y-%m-%d}')}, or change the "
            f"flow's date order.", None, text)


def run(ctx, table=None, **helpers):
    # Helper tables (in2, in3, ...) only fill dropdown lists, which the grid
    # reads from the cache when it is shown. They are wires so that they
    # run first and a change to one re-runs this table; nothing here uses
    # their values.
    import pandas as pd
    from flograph.core.losses import unread
    from flograph.core.sheet import (cell_name, evaluate_sheet, format_value,
                                     parse_sheet, sheet_from_dataframe)
    from flograph.core.sheet.engine import exact_whole
    from flograph.core.sheet.schema import truth
    from flograph.core.sheet.values import read_number

    if table is not None:
        # linked mode: input columns refresh, user-added columns survive
        from flograph.core.headings import find_all
        from flograph.core.sheet import merge_linked_sheet
        from flograph.core.sheet.engine import MAX_LINKED_ROWS
        if len(table) > MAX_LINKED_ROWS:
            # Every row would become spreadsheet cells — held three times
            # over while the grid refreshes — which is gigabytes before
            # anything is drawn. Refusing is the kindest answer: the flow
            # stops on this node with a way forward, rather than the whole
            # app going down with the data still unseen.
            raise ValueError(
                f"a Table grid holds up to {MAX_LINKED_ROWS:,} rows, and this "
                f"input has {len(table):,}. Every row becomes spreadsheet "
                f"cells, which needs gigabytes of memory before anything is "
                f"drawn. Use Show Table to look at data this size, or filter "
                f"it down before the grid.")
        base = sheet_from_dataframe(table)
        if not len(table):
            base.rows = []          # the blank row is for the grid to show
        by = ctx.params.get("known_by")
        chosen = find_all(table, by, ctx)
        sheet = merge_linked_sheet(base, parse_sheet(ctx.params["data"]), by)
        _say_what_changed(ctx, sheet, base.column_names())
        if sheet.moved:
            _say_what_moved(ctx, sheet.moved, chosen)
        extra = sheet.n_cols - base.n_cols
        ctx.log(f"linked input: {len(table)} rows x {base.n_cols} columns"
                + (f" + {extra} of your column(s)" if extra else ""))
    else:
        sheet = parse_sheet(ctx.params["data"])
    if not sheet.columns:
        return pd.DataFrame()

    result = evaluate_sheet(sheet)
    if result.errors:
        _stop_at_dates(sheet, result, table is not None)
        cells = sorted(result.errors)
        names = ", ".join(cell_name(r, c) for r, c in cells[:5])
        if len(cells) > 5:
            names += f" and {len(cells) - 5} more"
        (r, c), why = cells[0], result.errors[cells[0]]
        if "#REF!" in sheet.rows[r][c]:
            why += (". It has lost the rows or columns that it read. Type it "
                    "again, or clear it")
        raise ValueError(f"formula error in {names}: {why}")

    # computed values in, blanks as None so typed columns get real NAs
    table = pd.DataFrame(
        [[None if v == "" else v for v in row] for row in result.values],
        columns=sheet.column_names(), dtype=object)

    for spec, col in zip(sheet.columns, table.columns):
        series = table[col]
        if spec.type == "auto":
            numeric = _coerce_auto(series.tolist())
            if numeric:
                exact = exact_whole(numeric)
                table[col] = numeric if exact is None else exact
                if table[col].dtype == object and any(
                        v is not None for v in numeric):
                    table[col] = table[col].astype("float64")
                _rounded(ctx, spec.name, numeric, table[col])
            else:
                # mixed content stays text, like the pre-formula node
                table[col] = series.map(
                    lambda v: v if v is None else format_value(v))
        elif spec.type == "text":
            table[col] = series.map(
                lambda v: v if v is None else str(v)).astype("string")
        elif spec.type in ("number", "integer"):
            # long whole numbers go in one by one: pandas would round them
            values = [n if isinstance(v, str)
                      and type(n := read_number(v)) is int else v
                      for v in series]
            typed = pd.to_numeric(pd.Series(
                [float(v) if type(v) is int else v for v in values],
                dtype=object), errors="coerce")
            if spec.type == "number":
                typed, kind = typed.astype("Float64"), "numbers"
                _rounded(ctx, spec.name, values, typed)
            else:
                typed, kind = typed.where(
                    (typed % 1 == 0) & (typed.abs() < 2.0 ** 63)
                    ).astype("Int64"), "whole numbers"
                long = {row: value for row, value in enumerate(values)
                        if type(value) is int
                        and -2 ** 63 <= value < 2 ** 63}
                if long:
                    typed.iloc[list(long)] = pd.array(list(long.values()),
                                                      dtype="Int64")
            unread(ctx, spec.name, series, typed, kind, _MEND)
            table[col] = typed
        elif spec.type == "date":
            table[col] = _dates(ctx, series, spec.name)
        elif spec.type == "bool":
            # a blank cell is an unticked box on the grid, so it is FALSE
            # here too — what the card shows and what flows on agree
            typed = series.map(
                lambda v: False if v is None
                else v if isinstance(v, bool)
                else truth(format_value(v)))
            unread(ctx, spec.name, series, typed, "TRUE or FALSE", _MEND)
            table[col] = typed.astype("boolean")

    ctx.log(f"{len(table)} rows x {len(table.columns)} columns")
    return table
