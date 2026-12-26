# Saving, loading and the node cache: what to change

Status: report and recommendations, 2026-12-22, against `919cf6e`. All
benchmark data was generated. Stage 1 was approved the same day, and pyarrow
for stage 2 on one condition: see the rule below. Stages 1 and 2 are built (see
"Stage 1 as built" and "Stage 2 as built", which is not what is proposed here);
"today" everywhere else in this report means before them.

**Rule for stage 2 (2026-12-22): pyarrow is a benefit, never a
requirement.** flograph uses it when it is there and falls back to pickle when
it is not. Opening, running and saving must all work without it. No code may
assume pyarrow is present, and the tests must cover both cases.

## Short summary

**You were right about the format family. For the cache, Arrow beats
Parquet.** The two are siblings and come from the same library (pyarrow). On a
1.5 GB step, Arrow cuts the save from 17.7 s to 1.2 s and the load from 3.3 s
to 0.7 s. Parquet makes a slightly smaller file but takes five times as long
as Arrow to save.

**The format is not the biggest problem, though.** Every save writes every
loaded result again, even when nothing about it changed. On a 680-node project,
moving one node costs a full 8.1 s save. Copying the unchanged results across
takes 0.4 s, and needs no new library.

**Two faults deserve fixing whatever we decide about formats:**

- A project file that loses its last 1% will not open at all, although the
  whole graph is still inside it.
- A table saved on a PC with pyarrow cannot be read on a base flograph
  install. The person you hand the flow to has to re-run it.

**Recommendation:** three stages.

| Stage | What you get | New library |
|---|---|---|
| 1. Safe and quick saves | Fast re-saves, damaged-file recovery, autosave of the graph | None |
| 2. Arrow for large tables | Large steps save about 15x faster and load about 5x faster; handed-over projects open anywhere | pyarrow |
| 3. Results survive a crash | Finished results are kept on disk as the run goes | None beyond stage 2 |

## How it works today

- A `.flograph` file is a zip. It holds `project.json` (the graph) and one
  pickle per cached node, compressed with zlib.
- Opening is already good. It reads a small index and loads only the results
  that visible cards need.
- Saving runs in the background and writes a new file beside the old one, then
  swaps it in. Killing flograph in the middle of a save left the old file
  intact.
- Between saves, new results exist only in memory.

## What I measured

Windows 11, Python 3.13, pandas 3.0.3, pyarrow 25. Read the ratios rather than
the seconds, since other machines will differ.

### One large step: 9.3M rows, 12 columns, 1.5 GB in memory

| Format | Save | Extra RAM to save | Load | Extra RAM to load* | File |
|---|---|---|---|---|---|
| Pickle + zlib (today) | 17.7 s | 1.19 GB | 3.3 s | 2.99 GB | 0.36 GB |
| Pickle + zstd | 4.4 s | 1.04 GB | 3.4 s | 2.99 GB | 0.31 GB |
| Parquet + zstd | 6.1 s | 0.06 GB | 0.7 s | 2.66 GB | 0.25 GB |
| **Arrow + zstd** | **1.2 s** | **0.08 GB** | **0.7 s** | **2.03 GB** | **0.31 GB** |

\* Includes the 1.5 GB table itself.

### Reading only part of a table: 1M rows

| Format | Whole table | 3 columns | First 1,000 rows |
|---|---|---|---|
| Pickle + zlib (today) | 0.25 s | 0.25 s | 0.25 s |
| Parquet + zstd | 0.07 s | 0.02 s | 0.006 s |
| Arrow + zstd | 0.08 s | 0.03 s | 0.007 s |

A pickle has to be read in full before you can see any of it. Arrow and Parquet
can show a preview of a large result without loading the rest.

### A whole project: 680 nodes, 1.1 GB of results

| Action | Today | Possible |
|---|---|---|
| Save after moving one node | 8.1 s, all 680 results pickled again | 0.4 s, copying unchanged results |
| Write only the graph | not done on its own | 5 ms, 0.37 MB |
| First full save | 8.0 s | 2.0 s with Arrow, 1.2 s on 4 threads |
| Load every result | 3.5 s | 1.9 s on 4 threads with today's format, 1.2 s with Arrow |

Two details matter here:

- **Arrow does not help small results.** A 1,000-row table loads in 0.9 ms as a
  pickle and 1.9 ms as Arrow. On one thread, loading the whole project with
  Arrow was no faster (3.7 s). Small results should stay as they are.
- **About 1.1 s of the 3.5 s load is waste.** The zip's index is read again for
  every node: 464,440 entries parsed for 680 nodes. That work grows with the
  square of the node count.

### Does the window freeze?

With pyarrow installed, no. The longest pause during today's save or load of a
1M-row table was 33 ms. Without pyarrow, pandas stores text as Python objects
and the pauses reach 136 ms at the same size. They should grow with the table,
though I did not test that at 1.5 GB.

### Does the data come back the same?

I tried 37 table shapes: pivots, categories, time zones, mixed columns, lists
in cells and so on.

| Format | Exact | Changed without warning | Refused |
|---|---|---|---|
| Pickle | 37 | 0 | 0 |
| Plain Parquet | 22 | 10 | 5 |
| Plain Arrow | 24 | 8 | 5 |
| **Hybrid (prototype)** | **37** | **0** | **0** |

So we cannot simply swap pickle for Parquet. Most of the changes are small,
such as a text column's type, but lists in cells and mixed column names really
do come back different. The hybrid stores the columns Arrow handles exactly as
Arrow, and pickles only the odd ones along with the table's index and headings.

## Faults found

1. **A damaged ending loses the whole project.** With the last 1% missing, the
   file fails with `BadZipFile`. `open_path` does not catch that error, so no
   "Open failed" message is shown. A simple scan of the same damaged file got
   the full graph back.
2. **Projects saved with pyarrow do not travel to a base install.** Every table
   was lost, including one holding only numbers, because even its column names
   are stored through pyarrow. flograph re-runs those nodes, which fails if the
   recipient does not have your source files. This breaks the promise that a
   handed-over project opens with its results.
3. **On Windows, a save fails if anything is reading the file.** The final swap
   gives `PermissionError`. That could be flograph loading a result, a second
   window, a sync tool or a virus scanner. The old file is safe, but the save is
   lost and a full-size `.tmp` file is left behind.
4. **A power cut may leave an empty file.** The save never forces the data to
   disk before the swap. I found this by reading the code and have not
   reproduced it.
5. **A crash loses all work since the last save**, both edits and results. The
   edits half is already card #1.

## Recommendations

### Stage 1: safe and quick saves (no new library)

- **Copy unchanged results instead of pickling them again.** flograph already
  does this for results it has not loaded, so this extends it to loaded ones.
- **Recover damaged files.** Offer to open the graph from what is left, with a
  clear message.
- **Retry the final swap** for a few seconds on Windows, tidy up the `.tmp`, and
  force the data to disk first.
- **Autosave the graph** to a separate recovery file shortly after each edit.
  At 5 ms and 0.37 MB this is cheap. For card #1, I suggest restoring the latest
  unsaved flow with a fresh undo history, and leaving saved undo history out.
- **Open the zip once per load** rather than once per node.

The main risk is copying a result that is out of date, which is what caused the
old mid-run save bug (card #31). To prevent it, the "unchanged" mark must belong
to the result itself and disappear as soon as the node runs again. Each file
also needs its own save ID, so a result is only copied from the file it was
written to.

#### Stage 1 as built

The same 680-node, 1.11 GB project, before and after:

| | Before | After |
|---|---|---|
| Save again, nothing re-run | 8.1 s, 680 results pickled | 0.5 s, 0 pickled |
| Save after re-running one 300,000-row step | same work as above (not timed) | 0.8 s, 1 pickled |
| Reload every result | 3.5 s, zip directory read 680 times | 2.3 s, read once |
| Recovery copy, time on the window's thread | none kept | 2 to 3 ms, 0.4 MB |

- **The save ID belongs to each result, not each file.** Every stored result
  has its own stamp (`blob_id` in the manifest). A node that runs again gets a
  new result with no stamp, so an old copy can't stand in for it. This also
  makes Save As and a second window on the same file safe.
- **Found on the way: a result over 2 GB was silently left out of the file**,
  because of a zip default. Fixed, and checked with a real 2.2 GB result.
- **With compression turned off, copying isn't quicker for purely numeric
  tables**: 1.2 s against 0.8 s to pickle 600 MB. It is on by default.
- **Recovery copies** live in `recovery/` in the user folder, one per window
  (`core/recovery.py`, `ui/recovery.py`).

### Stage 2: Arrow for large tables (adds pyarrow)

- **Tables over about 1 MB:** the hybrid Arrow format, compressed with zstd. The
  exact cut-off needs tuning.
- **Small tables, charts, lists and everything else:** stay as pickles.
- **Save and load several results at once**, with a cap so it does not compete
  with a run for memory.
- **Preview large results without loading them** in the inspector.
- **Without pyarrow, everything is saved as a pickle,** as today. A project
  that holds Arrow results still opens there, and the nodes whose results can't
  be read run again. That is no worse than now, because a table pickled on a PC
  with pyarrow already can't be read without it.
- **Existing projects keep opening.** Old results are read as they are now, and
  convert as they are saved again. Leave the cache version number alone: raising
  it would make older flographs discard the whole cache. They would instead
  re-run only the results they cannot read.

#### Stage 2 as built

Not Arrow tables. A large result (1 MB in memory or more) is still flograph's own
pickle, but its arrays are handed over apart from it, and everything is packed in
pieces of 1 MB on up to 8 threads (`engine/blobs.py`). Most of the time was
going into packing on one thread, not into pickle.

The same tables of 12 columns, before and after:

| | Before | After |
|---|---|---|
| Save, 212 MB | 2.7 s | 0.4 s |
| Load, 212 MB | 0.5 s | 0.2 s |
| Save, 691 MB | 9.6 s | 1.3 s |
| Load, 691 MB | 1.9 s | 0.8 s |
| Extra memory to save 691 MB | 388 MB | 59 MB |
| Extra memory to load 691 MB, the table included | 1.38 GB | 1.01 GB |
| File | the same | the same |

- **Every table comes back exactly**, because it is the same pickle: there is no
  list of types that are safe. `tests/test_blobs.py` holds some seventy awkward
  shapes, each in every form.
- **It needs no library.** zstd from pyarrow would save another 0.2 s on the
  212 MB table, but such a result would not open without pyarrow.
- **Text is written so that it opens without pyarrow**, in small results as well.
  That was fault 2 above, and it took in every table, for its headings. A PC with
  pyarrow gets its text back in pyarrow. Only columns whose own type is Arrow's
  (`int64[pyarrow]`) still need it.
- **Nothing is written again because flograph was updated.** A result keeps its
  old form until its step runs again, so a file from before this has to be run
  and saved once before its tables open without pyarrow.
- **An older flograph** opens the small results. The large ones are out of date
  there and run again.
- Not measured or judged large: a chart. Only tables, arrays and what holds them
  have a size worth the name (`cache.estimate_size`).
- Left out: a preview of a large result without loading it, and saving several
  results at once.

### Stage 3: results survive a crash

- Write each large finished result to a local folder in the background during
  the run. After a crash, offer to restore them.
- Save then mostly copies files that already exist.
- It needs a disk limit and a clean-up rule: one large flow could take many
  gigabytes.
- Nodes that read `${env:...}` secrets must stay out, as they do today.

## Is pyarrow worth adding to the base install?

**Yes, in my view.** It is the only new library I recommend.

| | Download (Windows) | Installed |
|---|---|---|
| Today's main libraries (PySide6, pandas, numpy) | about 270 MB | about 740 MB |
| pyarrow | 28 MB | 86 MB |
| Increase | about 10% | about 12% |

Reasons for:

- It fixes the handover fault properly, because every install can read every
  project.
- It provides Arrow, Parquet and zstd in one package.
- pandas already uses it for text when it is present. Base installs would get
  smaller text columns and shorter pauses without any other change.
- Read Parquet and Write Parquet would work without an extra install.

Reasons against:

- **There is no Windows on ARM version** in the release we lock to, while
  PySide6 and pandas both have one. We would need to leave it out there and keep
  the pickle path as a fallback.
- The Linux download is larger, at 50 MB.

**If you would rather not add it,** stages 1 and 3 still work, with stage 3
writing pickles. The handover fault can be fixed without it too: I confirmed
that converting text to pandas' own storage before saving makes the file
readable everywhere. That costs time and memory on every save of a table with
text.

### Alternatives considered

| Option | Verdict |
|---|---|
| fastparquet (about 2.5 MB) | Much smaller, but changed the type of 4 of 12 columns, and saved 8x slower than Arrow |
| DuckDB (13 MB) | Kept the types, but saved 9x and loaded 11x slower than Arrow |
| Polars (53 MB, 189 MB installed) | Twice the size of pyarrow; not benchmarked |
| zstd on its own | Saves 4x faster, loads no faster. Built into Python only from 3.14, and we support 3.11 |
| SQLite as the project file | Python's copy limits one value to 1 GB, so a 1.5 GB step would need splitting |
| Memory-mapping the project file | Windows refuses to replace a mapped file, so every save would fail |

## What this does not change

- **Opening someone else's project still runs their code.** Pickle can run code
  when it loads, and so do the node scripts stored in the file. Arrow removes
  part of the first but none of the second, so it is not a security fix.
- **Upgrades still discard results below a changed node.** That is card #31,
  which you have set aside.
- **flograph still never drops results from memory by itself.** Stage 3 would
  make that possible later, but I am not proposing it.

## Limits of these tests

- One PC, generated data, and files already in the system's disk cache. A slow
  or network drive will narrow the gap between formats.
- The 680-node project held 1.1 GB. Your largest flows may hold far more, and
  saves grow with that total.
- The hybrid is a prototype outside the repo, checked on 37 shapes. It would
  need those as permanent tests.
- I tested the base install by blocking pyarrow in this environment, not on a
  separate clean install.
- I did not test projects moving between pandas versions, or run the app's own
  test suite, since no product code changed.

## Decisions

1. Stage 1: approved 2026-12-22.
2. pyarrow for stage 2: approved 2026-12-22, provided flograph falls back
   without it.
3. Crash recovery: stage 1 restores the latest unsaved flow with a fresh undo
   history, as recommended.
4. Stage 2: built 2026-12-25, without Arrow tables: see "Stage 2 as built".
5. Still open: when to start stage 3.
