# Scheduled Flows

A flow can run by itself, such as every morning before you are at your desk,
and have its report ready. Windows starts the flow at the time you choose, and
flograph need not be open. On Linux and macOS cron does it: see
[[Scheduled Flows#On Linux and macOS|below]].

## Turn it on

**Schedules are off until you turn them on**, under **Settings ▸ General ▸
Schedules**: tick **Let flows run by themselves**. **Run ▸ Schedule…** is there
from then on. While they are off, flograph makes no task in Windows and shows
nothing of schedules.

Each schedule is a task in Windows Task Scheduler, and a work computer may not
let you make one. See [[Scheduled Flows#If Windows won't have it|below]] for
what you can do then. You don't need a schedule to have reports saved: a
**Save Report** step does that each time you run the flow, in the app or with
[[Running Headless|flograph run]].

To turn schedules off again, first remove the ones on this PC, under
**All on This PC**. As long as there is one, they stay on, so that no flow runs
by itself with nothing in flograph to show it.

## Set one up

1. **Save the flow.** A schedule runs the file as you last saved it, so it
   needs a `.flograph` file, and a change counts once it is saved.
2. **Open Run ▸ Schedule… and say when.** Every day, every weekday, on certain days of the week, or once
   a month, and at what time. Once a month can be the 1st to the 28th, or the
   last day.
3. **Look at What it makes.** It names the files a run saves, with their folder,
   and the steps that send something, or the first twenty of each and how many
   more there are. A file whose name has no folder is saved beside the flow, or,
   for an older flow that reads its files from another folder, in that one.
   What your own code writes or sends it can't tell, and says so. If it says
   **No step saves the report page**, press **Add a Save Report Step** and save
   the flow.
4. **Press Run Now.** It runs the saved flow the way the schedule will, and
   says how it went. What the flow sends is really sent.
5. **Press Start Schedule.** The window says that the flow runs by itself once
   Windows has confirmed it. The button is off for a flow in which no step
   saves a file, sends something or runs your own code: a run of it would
   leave nothing behind.

What you change in the window later counts once you press **Save Schedule**.
Until then the flow runs as it was saved there, and a line above the buttons
says so. If you open another flow before that, your changes are lost, and a line
tells you.

A report page has a **Schedule…** button too, beside **Export PDF…**. It opens
the same window.

**The PC has to be on, and you signed in to Windows.** The screen may be
locked. If the PC is off or asleep at that time, the run is made up for once it
is back on, unless you untick **If the PC is off or asleep then, run as soon as
it is back on**. Windows can take some ten minutes to get round to it. **Wake
the PC for it** wakes it from sleep. A PC that is off stays off, and some are
set never to be woken by a timer.

The saved flow isn't changed by its runs. Opening it shows the results you
saved last, not those of this morning.

## Values for the schedule alone

**With these values** lists the [[Flow Variables|variables]] of the flow. Type
a value under **For this schedule** to have the scheduled runs use another one,
and leave it empty for the flow's own. A date you type there, or in the flow,
stays the same at every run, and the window points that out.

Passwords and keys aren't taken there. Keep them in **Tools ▸ Secrets**.

## What a scheduled run leaves out

A run with nobody there leaves alone what Run All leaves alone too. **What does
not run as usual** lists it, with the files that aren't made because of it:

- A **frozen** step goes on using its saved result. If that belongs to other
  settings than the run has, such as another value under **For this schedule**,
  the run is amber, and Windows tells you the first time. If only the file it
  came from has changed since, the run stays green, and its result names the
  day of the saved one.
- A step that is **switched off**, or set to **Run only when asked**, isn't
  run. [[Running Headless]] has the details, under *What doesn't run*.

A schedule counts on the files that its runs have made so far. If you switch
off or delete the step that makes one, the next run is amber and says that it
was not made. If you meant to, press **Save Schedule**: from then on it counts
on what the flow makes now.

Two steps work a little differently with nobody there:

- **Watch Folder** counts the files that a run takes as seen. You won't see
  them as new when you open the flow.
- **Draft Emails** opens its drafts in your email app. They stay there, unsent,
  until you come and send them.

## When a run fails

The steps after the one that failed don't run, and the files they make stay as
they were. You are told in these places:

- **Windows** shows a notification at once, also when a run made nothing, or
  left out something that it didn't the last time.
- **flograph** says it in the corner the next time you open it, once for each
  failure and each time that was missed. Its start screen says it too.
- **All on This PC** says which step stopped and why. **Open Log** has the
  whole run.
- **The people who read the report** find a small text file beside it, ending
  in `NOT UPDATED`, that says how old the report is. It goes away by itself
  when the report is made again. If a step makes a report for each customer and
  more than three in one folder are late, one note names them all. A note that
  somebody has written something into is left as it is. Untick
  **Put a note beside the old report** for a folder where it would be in the way.

A run is stopped after 4 hours. **Stop it after** changes that, or takes the
limit away.

If flograph itself can't start, as it may not in the middle of an update, there
is no log of a run. The notification then opens `last-start.txt`, in the folder
`runs` of flograph's user folder, which says why.

The clock beside the flow's name in the title bar shows how it stands: green
when the last run worked, amber when something was left out, red when it
failed, made nothing or did not run, and grey while it is paused, has yet to
run, or Windows can't be asked. It is also red or amber when something keeps the
flow from running by itself, such as a task that is gone or switched off in
Windows, or a run that was still going on when the next one was due. Rest on it
to see what. Click it for the schedule.

## All on This PC

The second tab lists every flow that has a schedule, with its last run, how
that went and when the next one is. Select one for what it made, what went
wrong, and its earlier runs. Double-click one of those to open its log.

- **Pause** keeps a schedule and lets it miss its runs until you press
  **Resume**. A run that is going on ends by itself all the same. **Stop**, in
  the place of **Run Now**, ends that one.
- **Remove** ends the schedule. The flow and its logs stay. While a run is going
  on, stop that first, or wait until it is over.
- **The flow is gone**: it was moved, renamed or deleted. **Find…** points the
  schedule at the file.
- **No longer in Windows**: somebody deleted the task. **Start Again** makes it
  again. So it does where the list says **Can't be read in Windows**.
- **Not in Windows yet**: its task was saved as a file, and nobody has imported
  that so far. See [[Scheduled Flows#If Windows won't have it|below]].
- **Switched off in Windows**: somebody switched off the task there, or only its
  times. **Switch It On** puts that right.
- **This PC has another name now**: the schedule was made under the old one. It
  doesn't run, because it could be another PC's. **Run It on This PC** starts
  it again.
- **Runs another flograph**: the task starts another copy than the one you have
  open, such as an older one. **Use This One** changes that. With the one-file
  build every version is a file of its own, so look here after an update.
- **Its flograph is gone**: that copy was moved or deleted, so nothing runs.
  **Use This One** puts that right as well.
- **Its schedule has moved**: flograph's user folder is in another place now, and
  Windows still looks for the schedule in the old one, so nothing runs. **Start
  Again** puts that right.
- **Made by a newer flograph**: this one can't change it. Update this one, or go
  on with the newer one.

If the window says that **Windows can't be asked just now**, Task Scheduler does
not answer, and nobody can tell whether the flows still run. flograph asks again
when you come back to it or open the window.

A schedule belongs to one file and to one PC, and a file has one schedule there.
It isn't in the project, so whoever you send the flow to doesn't get it. After
**Save As** it still runs the old file.

## If Windows won't have it

On some computers only an administrator may make a task. The window then gives
Windows' reason, and nothing has changed. **Save the Task as a File…** writes
the task for whoever looks after the PC. In Windows Task Scheduler, they make a
folder called `flograph`, select it and choose **Import Task…**. Until then the
flow does not run by itself, and the window says so. **Ask Windows Again** tries
it from the window once more.

Where no tasks are allowed at all, your company may have a scheduler of its own.
It can run the flow without this window, on any computer that has flograph and
can reach the flow's files:

```bash
flograph run "C:/flows/weekly sales.flograph" --unattended
```

[[Running Headless]] says what that does. Or run the flow yourself: its reports
are saved then too.

flograph's tasks are ordinary ones, in that same folder of Task Scheduler. If
somebody changes the times there, or sets a later start date, that is what
counts, and the window says so. **Save Schedule** replaces it with what the
window has.

## On Linux and macOS

The window gives the line for cron there. Press **Copy**, type `crontab -e` in
a terminal and put the line at the end. When you change the times, copy the
line again and put it in place of the old one. When you change only the values,
press **Copy** again and leave the line in cron as it is.

Nobody need be signed in for cron. A time at which the computer is off or
asleep is left out, and the last day of the month can't be chosen.

If the computer gets another name, its schedules stop until you press **Run It
on This PC** in the window. A Mac can get another name from a network. The line
in cron can stay as it is. Where several computers share your home folder, each
one says the same of the schedules that belong to the others: leave those as
they are.

## See also

- [[Running Headless]] — the same run from a terminal, with a log and a time
  limit, and one report for each row of a table.
- [[Dashboards and Reports#Saving a report from the flow|Saving a report]] — the
  step that saves a report page.
