# Getting Started

## Install

flograph is a normal pip package:

```bash
pip install flograph
```

That puts a `flograph` command on your PATH and makes `python -m flograph`
work. Individual nodes need extra packages — install the ones you want now,
or add them later from **Tools ▸ Manage Packages** without restarting:

```bash
pip install "flograph[matplotlib,plotly,excel]"
```

| Extra | For |
| --- | --- |
| `matplotlib` | Show Plot, Chart per Value |
| `plotly` | Show Plotly, Plotly Style, Plotly Table, Gantt Chart |
| `excel` | a faster reader for Excel files, which flograph reads and writes without it as well |
| `parquet` | Read/Write Parquet |
| `polars` | the fast polars engine on Read File |
| `geo` | folium / geopandas maps in a web-view node |
| `ai` | the local-LLM node assistant |

No install possible on a locked-down machine? `python scripts/build_onefile.py`
produces one self-contained `.py` that runs anywhere PySide6, pandas, jedi
and psutil already exist.

## Launch

```bash
flograph                          # after install
python -m flograph                # equivalent
```

It opens on the **start screen**: your favourite and recent workflows on
the right — each with its folder and when it was last edited, and a box to
search them — and **New Workflow**, **Open…** and the examples on the left.
Click a workflow to open it, or **Start on an Empty Canvas**. The panels,
the page tabs and the run buttons step aside while it shows and come back
as you left them. The star on a
row is the same one as in the title bar's project switcher. A workflow that
isn't there now, or whose drive can't be reached, is grey and says so. Opening a
file directly (`flograph sales.flograph`) skips the start
screen; **File ▸ Start Screen** brings it back at any time, and Settings ▸
General turns it off.

Did somebody send you a flow to read? [[A Flow Somebody Sent You]] is all you
need.

## Open an example

**File ▸ Open Example**, or the list on the start screen, has more than forty
worked projects — filter and
visualise, an aggregate dashboard, a scripted pipeline, join/group-by
comparisons, an interactive slicer dashboard, and walkthroughs of
[[Flow Variables]], order edges and report pages. They are the fastest way
in: open one, click a node to see the data on it, press **F5** to re-run.

## Your first flow

1. **Add a source.** Press **Tab** (or right-click the canvas) to open the
   node search, type `read`, pick **Read File**, and choose a CSV. Or just
   drag a file from your file manager onto the canvas — it arrives as the
   right reader, already configured.
2. **Add a transform.** Drag from the Read File node's output port and drop
   on empty canvas; the search popup offers compatible nodes. Pick **Filter
   Rows**. The wire is made for you.
3. **Configure it.** Select the Filter Rows node and, in the **Properties**
   panel on the right, pick a **Column**, how to **Match** (contains, `>`,
   equals, …) and a **Value** — say `price`, `> greater than`, `5`.
4. **See a result.** Add a **Show Table** or **Show Plot** node the same way.
   It becomes a live card on the canvas — the node *is* the view.
5. **Run.** **F5** runs everything; **F6** runs just the selection;
   right-click a node for *Run to this node*. Status lights read at a glance:
   grey idle, yellow queued, pulsing blue running, green done, hollow green
   done but out of date, red with a cross stopped. An amber triangle is done as
   well, but the step left something out: rest on it to read what.
6. **Save.** **Ctrl+S** writes a `.flograph` bundle containing the workflow
   and its saved results, so reopening can restore them without a re-run.
   If you choose **Save** before opening another project, creating a new
   one, opening an example or closing, flograph finishes the save first.
   A failed save keeps the current project open. **Stay in project** stops
   the switch while the background save continues.
   Code you typed for a step but did not **Apply** isn't in the file. The
   line at the bottom says so when you save, and flograph asks before it
   closes or opens another project.
   Whoever you hand the file to sees the saved tables too, with or without
   `pyarrow` on their PC. A table saved by an older flograph needs its step
   run again and the project saved before it opens without it.
   Someone with a flograph older than 0.1.32 should update it before opening
   the file: the large tables are missing there, and saving there can take
   them out of the file.

## Flows from elsewhere

A flow is a program: once it is open, it can do whatever you can on this PC. So
flograph asks before it opens one that was not saved here: **Do you know who
this flow is from?** The page says which steps run code of their own, what the
flow sends, asks and writes, and which of your secrets it uses and where they
go. **See What It Runs** has the whole list, and **Show the Code** the code
itself. Nothing runs while you read. flograph can't tell whether the code does
harm, so press **Open It** only if you know who made the flow.

- You are asked once for each flow, or once for each download. Flows you have
  saved or opened here open straight away, and so does a copy of one, unless
  Python files lie beside the copy.
- **Settings ▸ General ▸ Opening flows** has the folders that need no question.
  Add one only if you trust everybody who can put a flow there. You can switch
  the question off there as well.
- Steps you paste or drag in from another program are asked about too, unless
  they were copied in flograph on this PC. A colleague's steps from an email or a
  web page are code like a flow is, and can run as soon as they are pasted. A
  single node from the docs on flograph.org is one you have already, without any
  settings, so it needs no question.
- A flow on a slow network drive doesn't hold you up: a line says *Opening
  Sales.flograph…* until the drive has answered.

## When somebody else saves the same file

Several people can use one file on a shared drive. If somebody has saved it
since you opened it, a line says *This file was saved again at 14:32*, and
**Open the Newer One** shows theirs. When you save:

- **If they only ran the flow**, there is no question. Your changes go into the
  file, and of each result the newest is kept, yours or theirs. A line says
  *Newer figures that were saved at 14:32 are in this window now.*
- **If they changed something in it**, flograph names the steps and asks. **Save
  Mine as a Copy…** keeps both. **Replace Theirs with Mine** puts yours into the
  file, and what they changed is gone. **Cancel** changes nothing.
- flograph goes by the clocks of both PCs to tell which figure is newer. If one
  is wrong by some minutes, an older figure can stay. A Run puts that right.

**If the folder can't be reached** when you save, nothing is lost. **Try Again**
when the drive is back, or **Save a Copy on This PC…**.

## If something goes wrong

- **A run ends with errors.** The line at the bottom says how many steps
  stopped, and how many more wait for them. **F8** goes to the first one that
  stopped, and to the next each time you press it. The **Inspector** says why.
  For a step in a folded frame, or in a box whose tab is closed, it selects
  the frame or the box and shows the step in the panels. A grey step below one
  names the step it waits for: click the name to go there. If it wouldn't run
  anyway, because a step is switched off or runs only when asked, it says that
  instead. With nothing selected the Inspector lists every step that stopped,
  except those you have switched off.
- **A step stops with "is text, not numbers"**, or says that a date can't be
  day first. Select it and click the button in the **Inspector**, such as
  **Put Convert Types in front**, then press **Run**. See
  [[Numbers Dates and Blanks|Numbers, Dates and Blanks]].
- **flograph closed before you saved.** A copy of unsaved changes is kept
  within a few seconds of each edit. Next time flograph starts it lists what
  was left: **Restore** opens it as unsaved work, **Delete** throws it away,
  **Not Now** asks again next time. Restoring changes no file until you save.
  It brings back the flow and any saved results that still match it, but not
  the undo history, code you had not applied, nor results from runs since your
  last save. If the project file has been saved, moved or deleted since, the
  restored flow opens as a separate copy.
- **A project file is damaged**, by a copy or sync that never finished, say.
  If the flow inside can still be read, flograph offers to open it as a new
  copy. The saved results are lost, so run it again. The damaged file is left
  as it is. If only a file that was kept in the flow can't be read any more,
  flograph says which one and offers to open the rest as a new copy.
- **"Made with a newer flograph"** over a page means that some of the flow may
  look or work differently in yours. Update yours to be sure.
- **"Another program is using" the project file.** On Windows a save waits a
  few seconds for a sync tool or virus scanner to let go of the file. If it
  doesn't, the save is stopped and your last save is untouched. Wait a moment
  and save again.

## Where to go next

- [[The Canvas]] for how to move around and edit the graph.
- [[Nodes and the Library]] to see what is available and how to change a
  node's code.
- [[Numbers Dates and Blanks|Numbers, Dates and Blanks]] before you rely on a
  total, if your files come from another system.
- [[Dashboards and Reports]] once the flow works and you want to hand it to
  someone.
- [[Scheduled Flows]] when it should run every morning without you.
