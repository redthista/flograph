# A Flow Somebody Sent You

Somebody made a flow with flograph and gave you the file, such as `Monthly
sales.flograph`. It has pages with figures, charts and tables, and it can bring
them up to date. You need flograph on your PC ([[Getting Started]] says how to
get it), but you don't need to know how the flow is made.

1. **Open the file.** Start flograph and press **Open…**.
2. **Say that you know who it is from.** flograph asks that once about a flow
   that was not saved on your PC. If you know who made it, press **Open It**.
3. **Read the pages.** Their names are at the top. The line under **Refresh**
   says when their data was read.
4. **Press Refresh** for new figures. The line then says what came of it.
5. **Choose and type.** Tick a region, move a slider, type a target into a
   table, and the pages follow. On a page you can't move or delete anything by
   accident.
6. **Take a table along.** Right-click it and choose **Save as Excel…**.
   **Export** does it for a whole page.
7. **Close it.** If there is something new in it, such as fresher figures,
   flograph asks whether to keep it. Until you save, the file stays as you got
   it.

If something is missing, a yellow line over the page says what, and has a
button that helps. If you can't put it right, press **Copy Details...** and send
them to whoever made the flow.

The rest of this page is for when you want to know more.

## The question when you open it

A flow is a program. Once it is open, it can do on your PC whatever you can, and
flograph can't tell whether one is safe. So open it only if you know who made
it. If you aren't sure, press **Don't Open** and ask them.

The page says where the file lies and when it was last changed, and what the
flow does as far as flograph can read it from the file:

- **Runs code of its own**: how many steps have code that somebody wrote for
  this flow.
- **Outside the flow**: what it sends, which servers it asks, how many files it
  writes.
- **Uses your secrets**: which of the passwords and keys kept on your PC it
  uses, and where they go.

**See What It Runs** has the whole list, and **Show the Code** the code itself.
Nothing runs while you read it.

You are asked once for each flow, and for one from the internet once for each
download. Below the buttons you can tick that every flow in that folder opens
without asking. That is for a folder you share with people you trust: from then
on a flow that anybody puts there opens straight away.

## The pages

If there are many pages, some are in a list at the end of the row, such as **3
more**. An amber dot beside a name means that something on that page is out of
date.

- **Data read on 28 December 2026 at 07:02** is when the flow last read its
  files or databases. *Newest file saved* is the day of the newest file among
  them. If that is some time ago, no newer file has come.
- **STALE** on a tile means that its figure is older than it should be, and
  **STOPPED** that something went wrong when it was worked out. The yellow line
  over the page says why.
- The small square in the corner of a tile makes it fill the window. **Esc**
  puts it back. Some pages don't have it.

## What Refresh does

**Refresh** (**F5**) looks at the files the pages are made from and reads those
that have changed. It asks databases and web addresses again, and works out
what follows from them, for all pages. While it is going, the button says
**Stop**.

| The line under it | What it means |
| --- | --- |
| *Refreshed at 14:10* | There was something new, and the pages show it. |
| *Looked at 14:10: nothing new, sales.csv is still the one of 5 January* | No file has changed. If you expect newer figures, the new file isn't there yet. |
| *Refreshed at 14:10, but 2 of 9 tiles are still from 5 January* | Something could not be read or worked out. The yellow line on the page says what. |
| *Stopped at 14:10: 5 of 9 tiles are still from 5 January* | You pressed Stop before it was done. |
| *Prices was not asked again, last read on 3 December* | Refresh leaves this step alone, because the flow is made that way. |

A figure that can't be brought up to date stays as it was, and is marked. What
another button on a page does is up to whoever made the flow.

## When something is missing

The yellow line over a page says what is wrong and from when its figures are.

- **A file isn't there.** It was moved or renamed, or the flow was made on a PC
  with other folders. Press **Choose File...** and show flograph where it is.
  Every part of the flow that reads it takes the one you choose.
- **A password or key is missing.** Press **Enter It...**. It is kept on your PC
  and not in the flow, so nobody gets it with the file.
- **A package is missing**, which is a part of Python that the flow needs.
  Press **Install...**.
- **Anything else.** **Copy Details...** shows a text about what went wrong, for
  you to send to whoever made the flow. Passwords and keys that flograph knows
  are left out of it. Read it before you send it: it can have names of files and
  folders in it.

**Files This Flow Reads…**, in the menu at the top left, lists all of them,
with their folders and the day each was saved. **Choose Another...** has the flow
read another one.

Some lines can stay as they are, until you press **OK** or **Not Now**:

- *Opened from a temporary folder*, or from a zip file or an e-mail. What you
  save there can be gone later. **Save As...** puts the flow in a folder of your
  own.
- *Made with a newer flograph.* Some of it may look or work differently in
  yours.
- Files are read from the folder the flow was in before, and there are files of
  the same names beside yours. **Use Those Beside This Flow** takes yours, and
  **Go On** leaves it as it is.
- The file beside the flow is older than the one its figures are from. The line
  says so and from when it is. If it is the right one all the same, press
  **Use the Older File**, or **OK** if it has been read already.

## Choosing and typing

What you only look at is forgotten when you close the flow: a tick in a slicer,
the order of a table, a tile that fills the window. The next time, the page is
as it was made.

What you put in counts, and flograph asks whether to keep it: a slider, a date,
a file you chose, a form, figures in a table. **Ctrl+Z** takes back the last
thing you did, of either kind.

**In a table you can type into**, type over the figures that are there, clear
them, or paste some from Excel. If the table has a **Submit** button, the page
follows once you press it. You can't add rows or columns, write formulas or
change a cell that holds one: a small message says so. That is for whoever made
the flow.

## Keep it or not

When you close the flow or open another one, flograph asks **Keep the new
figures?** if a Refresh brought newer ones or you put something in. If you
didn't, it doesn't ask.

- It lists what you put in, such as *Target: 70 (was 50)*. Take the tick off
  what you don't want to keep.
- **Save** puts it into the file. Others who open the same file see it too.
  **Don't Save** leaves the file as it was. **Cancel** goes back to the pages.
- **Save** at the top does the same without a question. It is there only if
  there is something to keep.

**If somebody else has saved the same file meanwhile**, a line says so and
offers **Open the Newer One**. If only the figures are different, Save keeps
the newest of both. If they changed something in it, flograph asks. **Save Mine
as a Copy…** is safe: both stay.

**If the folder can't be reached**, nothing is lost yet. **Try Again** when it
is back, or **Save a Copy on This PC…**.

## Take figures along

- **One table:** right-click it and choose **Save as Excel…**. The file has the
  figures themselves and not the rounded ones on show. Rows that are filtered
  out aren't in it, nor are hidden columns. A second sheet, *About*, says when
  the data was read and what was chosen on the page.
- **A whole page:** **Export ▸ Tables as Excel…** makes one workbook with a
  sheet for each table. **PDF…** and, on a dashboard, **Picture…** save the page
  as it looks. A report has **HTML…** as well, which opens in a browser.
- **A few cells:** select them, press **Ctrl+C**, and paste them into Excel.
- **One figure:** right-click it and choose **Copy Value**.

## If it doesn't look like that

If you see boxes joined by lines instead of pages, the flow is open for editing.
Press **App**, beside the flow's name at the top, to see its pages. If **App** is
grey, the flow has none.

That is how a flow opens unless whoever made it has set it to
[[Dashboards and Reports#Give it to somebody else|open as an app]]. **Run All**
does what Refresh does here, and more: it runs the whole flow.

**Edit**, beside **App**, shows how a flow is made. Looking around changes
nothing, and **App** brings you back.
