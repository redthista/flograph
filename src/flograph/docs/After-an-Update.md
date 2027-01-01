# After an Update

Now and then a new flograph corrects a step that gave a wrong result. The
results saved in your flows were worked out the old way, so some figures can
change. flograph tells you which ones before you run anything.

Version 0.1.32 corrects many steps at once: see
[[After an Update#Version 0.1.32: numbers, dates and blanks|below]].

## What you see when you open a flow

The line at the bottom says how many results are **from before the update**.
They stay on show, marked as out of date: a hollow green light on the canvas,
the word STALE on a dashboard. A Run never works from them: it works out
everything it needs again. Saving keeps them, and keeps them marked, so
nothing is lost if you open and save a flow without running it.

flograph then checks by itself which results the update changes. It works the
updated steps out again from the results saved in the file, and from the files
they read, in the background.
You can go on working, and you can press Run without waiting for it.

- **Nothing changes:** the results count as up to date again, so the next Run
  leaves them alone. A line at the bottom says so.
- **Something changes:** a notice in the corner says how many figures, with
  one as an example: *Total sales: 9,783,100.56 becomes 9,030,156.08 on the
  same data.* Click it to see them all.
- **A corrected step could not be checked:** the notice says that its figures
  may change. If you run and save the flow before the check has read the file,
  the old figures are gone, and the notice says that they may have been others.
- **A corrected step is frozen:** it keeps its old result, and **What
  Changed** says so. So does the notice, if it has nothing else to tell.

The notice comes once for each flow and each version of flograph. After that,
the line at the bottom is all you see. Closing the flow ends the check. It
starts again the next time you open the flow, unless you have run and saved it
by then.

To switch the check off, open **Settings ▸ General ▸ Updates** and untick
**Check which results change**. It doesn't start by itself for a file on a
network drive.

## What Changed

**Tools ▸ What Changed** lists what the check found:

- **What was corrected**, in a sentence for each kind of step.
- **On your pages**: the figures on your dashboards and reports that change,
  as saved and as they are now. Click one to go to its step.
- **Other results that change**, by the step where the change begins.
- **Now stops with an error**: a step that gave a result and no longer does.
- **Left out by a step**: what the steps say they left out, such as a date they
  couldn't read, whether the figure changed or not. Click a line to go to the
  step.
- **Not checked**: what could not be worked out again, and why.

The figures under **Now** are for the data as it was when you saved the file.
A Run reads your files again, so its figures are different if those have
changed. Press Run when you are happy with the list. To keep the old figures
as well, save a copy of the flow first.

**Check Again** repeats the check for the file as you last saved it. The check
that starts by itself leaves out big and slow steps, and ends after 30 seconds.
**Check Everything** has no such limits. **Copy** puts the list on the
clipboard as text.

## What isn't checked

The check compares with the results saved in the file. A flow saved without
results can't be checked.

The check runs steps that work on what they are given, and steps that read
files, such as Read CSV and Read Excel. A step that reads files is run only if
every file still has the size and time it had when your results were worked
out. Otherwise the new figures could come from newer data.

The check writes no files, sends nothing and doesn't touch your flow. So these
are left out:

| Step | Why |
| --- | --- |
| Reads a file that has changed since, also while the check was running, or isn't there now | The change would not be the update's |
| Would read another file now than the one its result is from, such as after the flow was moved | The change would not be the update's |
| Reads a database or a web address, also if it is Read CSV that does | The data may be newer, and the check asks nobody |
| Read SQLite, Read PDF, List Files, Wait for File | flograph can't tell that they would read the same again |
| Writes a file, sends or posts something | It would do so once more |
| Uses an AI or other paid service | It would cost you |
| Goes by today's date or the time, or picks at random | It is different every time |
| Network Graph, Sankey Flow, Mermaid Diagram, Calendar Heatmap and Circle Pack | They need a web library to draw with, and the check does without |
| Your own code: Python Script, edited steps, your own nodes and packs, and a formula that does more than arithmetic and text | flograph can't tell what it does |
| Run Flow | The other flow has results of its own: open and check that one |

These only matter if something above them changed, or the update changed the
step itself. What comes after one of them is then listed as not checked too.
Run Flow is always listed after an update, because the steps in the other flow
may have changed.
The exception is a step that saves a table to a file and hands the same table
on: what comes after it is checked, and only the file is not written.
flograph says that an update makes no difference only if everything could be
checked.

**Include My Own Code** runs your own code for the check as well. Code that
looks as if it writes files, sends something or changes a database is still
left out. That is a guess from its text: if yours does so in a way that
doesn't show, it really happens, and may happen twice.

A **frozen** step keeps the result it has, from before an update as well, and
the steps below it work from that. If the step was corrected, **What Changed**
says so: unfreeze it and run it to get the new result. When only frozen steps
have results from before the update, the check doesn't start by itself. Start
it in **Tools ▸ What Changed**.

A step set to **Run only when asked** keeps its old result on show as well, but
the steps below don't work from it. If the update changed that step or one
above it, they wait until you have run it.

A flow saved by a newer flograph than yours isn't checked. Update first.

## Version 0.1.32: numbers, dates and blanks

This version corrects how steps read numbers held as text, dates such as
03/04/2026 and blank cells.
[[Numbers Dates and Blanks|Numbers, Dates and Blanks]] says how they are read
now. These figures can change:

| Your data has | What was wrong in some steps |
| --- | --- |
| Amounts held as text | They were joined up, ordered by the alphabet or left out without a word, so totals, largest, smallest and ranks were wrong. |
| Dates such as `03/04/2026` held as text | One step read them day first and another month first, or sorted them by their first figures. |
| Blanks in a key | Join and the lookups matched a blank with a blank, which could add rows. |
| Times, months or percentages held as text | Filters and conditions compared them by the alphabet, so `9:30` came after `10:00`. |
| Text beside `and` or `or` in a formula, such as `amount > 1 and approved` | Every text counted as true, also *No*. The step now stops and says what to write. |
| CSV files with one value more in each row than there are headings | Every value stood under the heading to its left. |
| Figures typed in a Table beside rows from another step | They stood beside another row once that step had new rows, fewer, or another order. |

Tables can change shape too. Pivot and the matrix of Show Table no longer have
columns for combinations that don't occur, and Crosstab hands its row names on
as the first column.

**Before the first Run, look at the date order.** A flow from an earlier
version has none saved, so it opens with the one this PC uses. If its dates are
written the other way round, change it under **Tools ▸ Dates Like 03/04/2026
Are**.

**Steps that stop with "is text, not numbers"** gave a figure you could not
rely on. Click **Put Convert Types in front** in the Inspector, then press
**Run**. That is one click for each step. An amount such as `19,910` can be
read two ways, so there you have two buttons, **Read 19,910 as 19910** and
**Read 19,910 as 19.91**.

**Steps that add rows may add them once more.** Press Run, and a step below an
updated one runs again. If it adds to a file or a table, its rows go in a second
time. That goes for Write CSV and Write Text with **If file exists** set
to *append*, Write SQLite with **If table exists** set to *append*, and SQL
Write with **If exists** set to *append*, which is what it starts with. A step
doesn't run again if the check found that it is given the same rows as before,
so let the check finish before the first Run. If the check says the rows did
change, empty the file or table before that Run. Or **Deactivate** the step for
it, and activate it again when there are new rows to add.

**Write Parquet with Partition by filled in replaces now, and no longer adds.**
A run replaces the folders for the values in its table, with all that is in
them. That puts right a folder in which each run had added the same rows again.
But if you counted on it, and wrote a few new rows each day under the same
month, the first Run takes the earlier rows of that month away. Copy the folder
before that, and partition by day as well, into a new folder. After a run that
left a folder with fewer rows than it had, the step says so.

**Save Report, Save Report Markdown, Run Flow and Write Parquet run once more.**
They have changed in this version, so the first Run does them again, with
everything below them, also when nothing else has changed. If a step below one
of them sends the report, it sends it again. With **If the file exists** set to
*Add a number* there is one file more.

**Reports look a little different.** Numbers and dates stay on one line, and a
table too wide for the paper gets smaller letters, so pages can begin in other
places. A report ends with a line that says when its data was read, which can be
switched off. Links on a web page have the colour that its theme gives them,
and are blue on paper. And a report, or another file, whose name comes from a `${name}`
can have another name than before, such as `Beta- West.pdf` on Windows. See
[[Dashboards and Reports]].

## Many flows at once

```bash
flograph check month_end.flograph        # one flow, or several
flograph check "C:/flows/*.flograph"     # all that match
flograph check C:/flows                  # every flow in a folder, but not
                                         # in the folders inside it
flograph check month_end.flograph --own-code    # your own code as well
flograph check month_end.flograph --allow       # also if it is new to this PC
```

It prints one line for each flow, so you can see which need a look, and then
the details. Nothing is written.

To be checked, a flow has to be opened, and a flow is a program. So one that was
not saved on this PC and has not been opened here is not checked, and the line
says so. If you know who made it, open it in flograph once, or add `--allow`.

The exit code is **0** if no figure changes, **1** if one does or a step now
stops with an error, and **2** if not everything could be checked.

A [[Scheduled Flows|scheduled run]] works everything out afresh, so its first
one after an update gives the new figures. Its log begins with what the update
corrected in the steps of the flow, but it can't say which figures that changed.
So check those flows before you update the computer they run on: install the new
flograph on your own computer first, and check a copy of them there.
