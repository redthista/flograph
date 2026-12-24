# Running Headless

A `.flograph` project is also a batch job. `flograph run` executes the whole
graph with no window and exits non-zero if a node failed, so a scheduler
(cron, a Dataiku recipe, CI) can run a canvas project unattended.

## From a terminal

```bash
flograph run project.flograph                       # run to completion
flograph run project.flograph --var region=North    # override a Variables value
flograph run project.flograph --var a=1 --var b=2   # repeat per variable
python -m flograph run project.flograph             # equivalent
```

- Exit code **0** if everything that should run ran, **1** if something
  failed, **2** if nothing was started: a mistyped option, or a project that
  is missing, damaged or saved by a newer flograph. It says which.
- Each node's log lines and any failure go to stdout/stderr as the run
  proceeds.
- A step that worked but left something out, such as a date it couldn't read,
  says so in a line of its own that begins `[Its name] left something out:`.
  The last line counts these steps. The exit code stays 0. See
  [[Numbers Dates and Blanks#The amber triangle|the amber triangle]].
- `--var name=value` rewrites what the project's [[Flow Variables|Variables]]
  node declares, so one flow runs per region or per date with nothing edited
  in between. A name the flow does not declare is **refused**, not ignored,
  and so is one whose step is frozen, switched off or waiting to be asked:
  that step would go on giving its old value.

**What doesn't run.** Every step runs, whether or not its result is saved in
the project, except the ones Run All in the app would leave alone too:

- A step or a frame that is **switched off** is left out, with everything
  below it.
- A **frozen** step isn't run again. Its saved result is used, even if
  something above it has changed since. With no saved result it runs, every
  time, until the project is saved with one.
- A step set to **Run only when asked**, by itself or by its frame, isn't run
  either. The steps below it use its last saved result. If there is none, or
  the flow above it has changed since (a different `--var`, for example, or an
  update that corrected a step), it is left out with the steps that need it,
  and the run says which step and how many below it. To put that right, run it
  in the app and save the project. A step further down that is frozen, or waits to be asked
  itself, and has a saved result still answers with that. A step with
  **Drop Output** on never has a saved result, so switch that off for one
  that waits to be asked.

So save the project with its results if a scheduled run relies on a frozen
step or on one that waits to be asked. The last line accounts for every step:

```
5/14 nodes completed, 3 served from their saved results, 6 left out
```

At its end it also says how many steps failed, or left something out: `1 step
left something out`.

Which steps are in a frame is written into the project when you save it. If a
project from an older flograph has a frame that is switched off or runs only
when asked, the run stops before it starts, with exit code 2, and names the
frame. So does one where a script has moved or added steps since it was saved.
Open the project in flograph and save it once. For a `.flowf`, open it and use
**File ▸ Export Workflow** over the same file: saving makes a new `.flograph`
and leaves the `.flowf` as it was.

**Dates such as 03/04/2026** are read in the order saved in the project, on any
computer. A project from before version 0.1.32 has none saved. The run then
goes by the region settings of the computer it runs on, and says so first:

```
project.flograph doesn't say which way round its dates are, so they are read
day first, as this PC writes them: 03/04/2026 is 3 April. Open and save it in
flograph to settle it.
```

A server can have other region settings than your own PC. So open the project
once, check **Tools ▸ Dates Like 03/04/2026 Are**, and save it. See
[[Numbers Dates and Blanks#The date order of a flow|the date order of a flow]].

**Watching a folder.** Nothing in the app starts a run on its own, so to
pick up new files unattended, schedule `flograph run` (cron, Task Scheduler)
on a flow that starts with a **Watch Folder** node. Each run hands on only
the files that arrived since the last one. Its seen list lives in flograph's
user folder, so the scheduled runs and the app agree on what has been seen —
or name a **Seen list** file to share one explicitly.

A file counts as seen once every step below the Watch Folder has finished. If
one of them fails, or the run is stopped, the next run hands the same files
over again, so none is lost. Steps that had already finished then get them
twice: one that adds rows to a table may add them twice. Running only as far
as the Watch Folder itself uses nothing up, as long as a step below it would
run. A step that is switched off, frozen, or set to **Run only when asked** is
not waited for: a file the other steps have finished with counts as seen, and
that step isn't handed it later. If no step below would run, a file counts as
seen as soon as the Watch Folder has handed it on.

With **Already there on the first run** set to *Skip them*, the files to skip
are the ones the very first run finds and that have not changed for **Settled
for** seconds. One that is still being copied in at that moment is handed over
by a later run, like anything that arrives afterwards, even if that first run
failed further down.

`flograph` on its own, or with the path of a flow, opens the app.

## After an update

`flograph check project.flograph` says which of the saved results a new
flograph changes, and by how much, without running the flow or writing
anything. Exit code **0** if no figure changes, **1** if one does, **2** if not
everything could be checked. A scheduled run doesn't stop to tell you, so check
its flows before you update the computer it runs on: see [[After an Update]].

## Run one flow from another

Use **Flow Output** in the child project to mark a value that can travel back
to its parent. Give it a name, such as `result`. In the parent project, add a
**Run Flow** node, browse to the child `.flograph` or `.flowf`, and enter that
output name. Its `value` output carries the selected value into the parent
graph. A child can expose several values through Flow Output nodes with
different names.

Every Run of the parent looks at the child's project file and at the files the
child read last time. If none of them has changed, and neither have Run
Flow's own settings, it keeps the value it has and the child isn't started.
Otherwise the child hands back the result saved in its project file if that is
still current, and runs its whole flow if it isn't. A file the child read that
isn't there any more doesn't count as a change: the saved result stands, and
the Log says which file is missing.

Turn on **Always run child** to run the whole child flow every time. Do that
for a child that depends on something no file can show has changed: a
database, a web address, or a Watch Folder. A Watch Folder inside a child
counts its files as seen when the child finishes, whatever happens in the
parent afterwards.

Run Flow starts the child in a separate process, from the folder containing
the child project. It waits for the child flow to finish and returns the
named value; the **Timeout** setting bounds how long it may run. Optional
**Variables** are written as `name=value`, one per line, and passed as the
same `--var` overrides accepted by `flograph run`.

The child reads dates such as 03/04/2026 in its own order. If its project has
none saved, it uses the parent's. When a step in the child left something out,
Run Flow shows the amber triangle in the parent and says which step it was.

## From Python

```python
import flograph

flograph.run("project.flograph", variables={"region": "North"})
```

Runs the same way and raises `RuntimeError` if a node fails; returns `None`
on success. `import flograph` stays cheap and Qt-free — the Qt imports are
lazy.

## The one caveat

The engine runs on a Qt event loop, so **PySide6 must be installed** for a
headless run — but no display is needed. Only `flograph.core` is strictly
Qt-free.
