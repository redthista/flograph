# Running Headless

A `.flograph` project is also a batch job. `flograph run` executes the whole
graph with no window and exits non-zero if a node failed, so a scheduler
(cron, a Dataiku recipe, CI) can run a canvas project unattended. flograph can
also have your own PC run a flow every morning, if you turn that on: see
[[Scheduled Flows]].

## From a terminal

```bash
flograph run project.flograph                       # run to completion
flograph run project.flograph --var region=North    # override a Variables value
flograph run project.flograph --var a=1 --var b=2   # repeat per variable
flograph run project.flograph --unattended          # keep a log, note late reports
flograph run project.flograph --timeout 2h          # end it if it takes longer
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
  that step would go on giving its old value. If a step then gives another
  value than the one you asked for, because something is wired into it or a
  slider's limits stop it, the run ends there with exit code 1 and says both.
- A file whose name has no folder, such as `rows.csv`, is looked for in the
  folder you type the command in. If nothing the flow reads is there, it is
  looked for in the folder the flow starts from in the app, mostly its own:
  see [[Dashboards and Reports#The files it reads|The files it reads]]. What
  the flow writes goes to the same folder. A scheduled run begins in the folder
  of the project.
- A flow is a program, and `flograph run` doesn't ask who it is from. Run only
  flows whose maker you know.

**Reports.** **Save Report** and **Save Report Markdown** save the same report
as in the app, with nothing on the screen. How to set them up is under
[[Dashboards and Reports#Saving a report from the flow|Saving a report]].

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
step or on one that waits to be asked. For each saved result that is used, the
run says from which day it is, and whether a file it came from has changed
since. The last line accounts for every step:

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

**Watching a folder.** To pick up new files with nobody there, start the flow
with a **Watch Folder** node and [[Scheduled Flows|schedule]] it. Each run hands
on only the files that arrived since the last one. Its seen list lives in flograph's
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

`flograph` on its own, or with the path of a flow, opens the app. To say how
the flow is to open, write `flograph open`:

```bash
flograph open sales.flograph           # as it is set, or as you left it
flograph open sales.flograph --app     # its pages only, with Refresh
flograph open sales.flograph --edit    # for editing
```

[[Dashboards and Reports#Give it to somebody else|Give it to somebody else]]
says what a flow looks like that opens as an app.

## With nobody there

`--unattended` is for a run that nobody watches, such as one that another
program starts. The schedules of the app use it too. On top of what `flograph
run` does:

- **It keeps a log** of what each step did and which files it made. The
  command prints where the log is, in the folder `runs` of flograph's user
  folder. The last 30 runs of a flow are kept, and always the last one that
  worked. If you run it with other values each time, that is one for each of
  the last 30 sets of values. If the logs of all flows come to more than 50 MB,
  the oldest go first.
- **Windows shows a notification** when a run fails, makes nothing, or leaves
  out something that it didn't the last time. It also does the first time a
  frozen step's saved result belongs to other settings than the run has. Windows
  has to know flograph for that, so it does so only on a PC where you have made
  a schedule in the app, and [[Scheduled Flows|those are off]] until you turn
  them on. Without one, go by the exit code, the log and the note beside the
  report.
- **A note is put beside a report** that could not be made again. The file
  `weekly - NOT UPDATED.txt` says from when the old `weekly.pdf` is, and goes
  away once the report is made again. A `weekly.html` shares it, and the note
  then names the one that is late. If somebody has written something into a
  note, it is left as it is. `--no-note` leaves notes out.
- **The date in a report is the day the run began**, on its pages and in a name
  with `{date}`. So the report of 23:58 has the right day, also if it is done
  after midnight.
- **It doesn't run twice at once.** If the same flow is running already with
  the same values, the second one stops with exit code **2**.
- **Making nothing counts as a failure.** If a flow has steps that save
  something and none of them ran, the exit code is **1**.

`--timeout` takes a time such as `2h`, `90m`, `1h30m` or `45s`, and makes the
run an unattended one as well. A run that takes longer is ended, with
everything it started, and the exit code is **1**. Without it there is no
limit. A run that is done, but is kept by something a step has left behind, is
ended after 30 seconds. That is no failure.

If flograph was updated since the last run, the log begins with that, and with
what the update corrected in the steps of this flow.

## After an update

`flograph check project.flograph` says which of the saved results a new
flograph changes, and by how much, without running the flow or writing
anything. Exit code **0** if no figure changes, **1** if one does, **2** if not
everything could be checked. A flow that was not saved on this PC and has not
been opened here isn't checked, unless you add `--allow`. A scheduled run isn't
held up by an update, so check its flows before you update the computer it runs
on: see [[After an Update]].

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
Run Flow shows the amber triangle in the parent and says which step it was. It
does the same for a frozen step whose saved result belongs to other settings
than the run has.

Your own code in the child can import a Python file that lies beside its
project, such as `prices.py`. Python's own modules and the installed ones come
first, so a `random.py` there does no harm.

### One run for each row

Wire a table into Run Flow and the child is run once for each row, such as to
save one report for each customer. A column gives its values to the variable of
the same name in the child. For a column with another heading, write a line in
**Variables**:

```
customer = {Customer Name}
title = Statement for {Customer Name}
year = 2026
```

A line without a column, such as the last one, gives every row the same value.
A heading that is nearly right, such as `Customer` for `customer`, stops the
step, and it says which line to write. Other columns are only handed on.

What comes out is your table, with these columns after your own: `report`, the
file that was saved; `status`, which is *done*, *failed* or *not run*;
`message`, which says why; and `seconds`. If the child has a Flow Output with
the **Output name**, its result is in the column `value`.

- **Every row needs a file of its own**, so put the variable in **Save to**,
  such as `C:/Statements/${customer}`. What a file name can't hold becomes a
  dash: *Fjord A/S* is saved as `Fjord A-S.pdf`. If two rows come out with the
  same name, the second one fails and says so. It never saves over the first.
  On Windows and macOS, *Acme* and *ACME* are the same name. Rows that want the
  same in a file may share it, such as one file for each region.
  If all rows would be saved to one file, or replace one table in a database,
  nothing is run, and the step says which setting needs the variable.
- **Each file needs figures of its own as well.** If the variable is only in
  its name, every customer would get the same, so nothing is run. The same goes
  for a filter that is bypassed, and for two rows that would get one report
  under two names. What a page shows that is the same for everybody, such as a
  total of all customers, is named in the Log.
- **A row with a blank in a column that is used isn't run**, because a filter
  takes a blank for everybody. Fill in the blanks first, such as with **Missing
  Values**, if there is something that can stand there.
- **Set Match to *equals* in Filter Rows.** With *contains*, a report for *Ann*
  would have the rows of *Joanna* in it, and so it would with *matches pattern*.
  With *is one of*, *Acme, Inc.* is a list of two names. And *Acme* finds the rows of *ACME* too, until you tick **Match
  case**. Such a row isn't run, and `message` says why. A `*` in a cell stands for
  any text and a `?` for any one letter, so a row with only `*` gets everybody's.
- **Put quotes around the variable under Conditions**, as in
  `customer = "${customer}"`. Without them, *Smith or Jones* is read as two names.
  In a **Slicer**, write `["${customer}"]` in **Selected values**, or *Acme, Inc.*
  is two names there as well. A row whose name would be taken apart isn't run.
- **Only the names in your table are compared.** If *Joanna* is in the data and
  not in your table, nobody tells you that *contains* finds her for *Ann*. So
  *equals* is the way. Run Flow also doesn't look into a query, into your own
  Python, into the file patterns of a step that reads a folder, or into the
  filters of another flow that the child runs.
- **A space before or after a name is taken away.** If your data has one there
  too, a filter doesn't find that name and its report is empty. Run Flow shows
  the amber triangle for it. Take the space away in both, with **String
  Manipulation** set to *strip*.
- **A cell is a name and not a folder**, also where the child reads a file for
  each row. So type the folder in the child's setting, as in
  `data/${region}.csv`, or have the full path in the cell.
- **The child reads its data once**, for all rows, so all the reports go by the
  same figures. A step with the variable in it, such as a query for one
  customer, reads for each row. If a file was saved again in between, Run Flow
  says so. Rows that ask for the same are run once.
- **A frozen step gives all rows its saved result.** The Log says from which day
  that is.
- **With no rows at all nothing is run**, and Run Flow shows the amber triangle.
  Of a scheduled run, Windows tells you the first time.
- **A row that fails doesn't stop the others.** Run Flow then shows the amber
  triangle, and the next Run does all the rows again. What is wrong for every
  row, such as a file that is missing, ends it at once.
- **The Timeout is for each row.** After a row that takes longer, or that ends
  the child, the child is started again for the next one and reads its data
  again. If that happens to three rows one after the other, the rest is left.
  What the child adds to a file, or sends, once for all rows is then done a
  second time, and Run Flow says which step did so.
- **A name comes onto a page through a step**: `![[Customer]]` shows what a
  **Text** control with the label *Customer* gives. In a **Report** card on the
  page you can write `${customer}`. Typed on the page itself it stays as it is.

**A report for each customer, step by step.** The two flows are in **File ▸
Open Example** as *Report For One Customer* and *Report For Every Customer*.

1. Make the flow for one customer. Give it a variable `customer`, with a
   **Text** control or a **Variables** node. Have a **Filter Rows** look for
   `${customer}`, with **Match** set to *equals*. Build the report page from
   what it keeps, and add a **Save Report** with `${customer}` in **Save to**.
   Run it and look at the report. Save the flow.
2. In a second flow, read or type a table with one row for each customer. Wire
   it into **Run Flow** and browse to the first flow under **Project**.
3. Press **F5**, and wire a **Show Table** to Run Flow to see what was saved.

To do only the failed rows again, put right what `message` says, then put a
**Filter Rows** behind it that keeps the rows where `status` equals `failed`,
and wire that into a second Run Flow with the same settings. What that one adds
is in `report.1`, `status.1` and so on. Don't do so for a row that failed because
its file name was taken: the second Run Flow doesn't know the files of the first
one, and would save over them. Such a row needs something else in its name.

To have it done every month, [[Scheduled Flows|schedule]] the second flow. If
some rows fail, the notification says so each time, and the old report of each has
a `NOT UPDATED` note beside it. More than three late reports in one folder share a
note, `Reports - NOT UPDATED.txt`, that names them.

Open one or two of the reports and look at the figures before you send the first
lot.

## From Python

```python
import flograph

flograph.run("project.flograph", variables={"region": "North"})
```

Runs the same way and raises `RuntimeError` if a node fails; returns `None`
on success. `import flograph` stays cheap and Qt-free — the Qt imports are
lazy. A program that has a `QCoreApplication` of its own can't save a report
this way: give it a `QApplication`, or none.

## The one caveat

The engine runs on a Qt event loop, so **PySide6 must be installed** for a
headless run — but no display is needed. Only `flograph.core` is strictly
Qt-free.

A report is drawn with the fonts of the computer it is made on, so it can look
a little different on a server. A computer without any fonts can't save one,
and the step says so. A bare Linux server also wants the system libraries that
Qt draws with, such as `libegl1`, `libgl1`, `libxkbcommon0` and `libnss3` on
Ubuntu.
