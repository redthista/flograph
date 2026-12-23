# After an Update

Now and then a new flograph corrects a step that gave a wrong result. The
results saved in your flows were worked out the old way, so some figures can
change. flograph tells you which ones before you run anything.

## What you see when you open a flow

The line at the bottom says how many results are **from before the update**.
They stay on show, marked as out of date: a hollow green light on the canvas,
the word STALE on a dashboard. A Run never works from them: it works out
everything it needs again. Saving keeps them, so nothing is lost if you open
and save a flow without running it.

flograph then checks by itself which results the update changes. It works the
updated steps out again from the results saved in the file, in the background.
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

The check runs only steps that work on what they are given and nothing else.
It writes no files, sends nothing and doesn't touch your flow. So these are
left out:

| Step | Why |
| --- | --- |
| Reads a file, a database or a web address | It might read newer data, and that change would not be the update's |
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

A flow saved by a newer flograph than yours isn't checked. Update first.

## Many flows at once

```bash
flograph check month_end.flograph        # one flow, or several
flograph check "C:/flows/*.flograph"     # all that match
flograph check C:/flows                  # every flow in a folder, but not
                                         # in the folders inside it
flograph check month_end.flograph --own-code    # your own code as well
```

It prints one line for each flow, so you can see which need a look, and then
the details. Nothing is written.

The exit code is **0** if no figure changes, **1** if one does or a step now
stops with an error, and **2** if not everything could be checked.

[[Running Headless|A scheduled run]] works everything out afresh, so its first
one after an update gives the new figures without a word. Check those flows
before you update the computer they run on: install the new flograph on your
own computer first, and check a copy of them there.
