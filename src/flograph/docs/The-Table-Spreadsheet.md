# The Table Spreadsheet

The **Table** node (IO) is a spreadsheet you type into on the canvas. What you
type flows out as a table — numbers as numbers, dates as dates — and cells
that start with `=` are formulas. Drag the node onto a dashboard page and the
grid comes with it, still editable.

## The ribbon

Along the top of the grid is a ribbon, laid out like Excel's:

| Tab | What is on it |
| --- | --- |
| **Home** | Paste, cut, copy, *Paste Values*, *Paste Special*, *Copy + Headers*, *Format Painter*; Undo/Redo; Insert ▾ / Delete ▾ / Clear; **Font** (bold, italic, underline, fill and font colour, Wrap Text, alignment, Clear Formats); **AutoSum** ▾ (Sum, Average, Count Numbers, Max, Min), Fill Down, Fill ▾ (Right, Series…), Find & Select ▾ (Find, Replace, Go To, …) |
| **Insert** | **PivotTable…**; **Charts**: Recommended, Column, Line, Area, Pie, Scatter, Histogram — a chart node wired to the table (on a canvas card, a dashboard tile and the full editor) |
| **Rows & Columns** | Insert above/below/left/right, Delete, Move up/down/left/right, select whole rows or columns, use a row as the column names, rename; **Outline** (Group, Ungroup, Collapse All, Expand All) |
| **Data** | Filter, Sort A → Z / Z → A, Custom Sort…, Clear Filters; Conditional formatting and its rules; the Total Row; the column's **Type** ▾, its **Dropdown List**, **Text to Columns** and **Remove Duplicates**; **Validation** and **Next Problem** |
| **Review** | **New Note**, Delete Note, Next Note; Next Problem, select the problem cells or the cells with notes; **Excel File**, which saves the table as one |
| **View** | Freeze ▾ (panes, top row, first column, unfreeze), fit column widths, Row Height, Fit Rows, Show Formulas, the full editor; **Hide** ▾ (rows, columns, unhide) and Unhide All |
| **Formulas** | **AutoSum** ▾, Insert Function ▾ (grouped Maths / Logic / Text), the function reference; **Names** (Define Name, Name Manager); **Formula Auditing** (Trace Precedents, Trace Dependents, Remove Arrows, Show Formulas) |

Hover any button for what it does, in a sentence, and its shortcut. Under the ribbon is the **formula bar**: the selected cell's name and what it holds as written (`=[@Units]*[@Price]`, not its result) — type there to edit it, or click **fx** for every function. **Open Full Editor…** is also on the right-click menu of the node and of every cell, row number and column header. On a
canvas card the ribbon is one line of icons to leave the grid room; in the
full editor (**View ▸ Full Editor**, the card's expand button, or the window
button in the card's header, just left of its status light) and on a
wide dashboard tile each group has labelled buttons and its name underneath.
The full editor is a window of its own: maximize it from its title bar, or
press **F11** to fill the screen and again to come back.
Double-click a tab to fold the ribbon down to its tabs; click a tab to open
it again.

## Right-click

Every part of the grid has its own menu, grouped under small headings:

- **a cell** — clipboard, insert/delete, clear, fill, sort and filter by this
  value, the column's type and dropdown list, find, freeze.
- **a row number** — insert above/below, delete, move up/down, clear, use the
  row as column names, freeze the top row.
- **a column header** — sort, filter, insert left/right, delete, move,
  rename, type, dropdown list, fit width, freeze the first column.

Right-click outside the selection and the selection moves there first, as in
Excel; inside it, the menu acts on all of it. The labels say how many: *Delete
3 Rows*.

## On a locked page

On a [[Dashboards and Reports#Dashboard pages|locked dashboard page]], and for
everybody who has a flow [[A Flow Somebody Sent You|open as an app]], a Table
takes figures and nothing else. In place of the ribbon there is one line of
buttons.

- **You can** type over the cells that are there, clear them, paste into them
  from Excel or Sheets, pick from a dropdown list, undo, and **Submit** or
  **Discard** what is waiting. You can also find, filter, copy, and save the
  table as Excel.
- **You can't** add, delete, move or rename rows and columns, change formats,
  type a formula, or change a cell that holds one. Text that begins with `=` is
  refused. A small message says why, and what you typed is still there to put
  right.
- **A paste goes in as a whole or not at all.** If one of its cells would land
  on a formula, or outside the table, nothing is changed.

To change more than figures, unlock the page or use the Table on the canvas.

## Selecting

Click a column header or a row number to select it; drag across headers, or
Shift/Ctrl-click, for several. A command acts on what is selected: select
three rows and **Insert Rows Above** adds three. With whole rows selected,
column commands mean the column of the current cell (and the other way
round), so selecting a row and inserting a column adds one column, not one per
cell.

### Find & Select

**Home ▸ Find & Select ▾** (or right-click a cell ▸ **Select**) picks cells
for you:

- **Go To…** (**Ctrl+G**) jumps to what you type — `B4`, a range `B2:D10`,
  whole columns `B:D`, whole rows `3:5`, a row number, or a column's name —
  or to a column picked from the list.
- **Go To Special…** selects every cell of one kind: formulas, constants
  (values typed in), blanks, errors, problem cells (the red ones), the
  *current region* (the block of data around the current cell) or the last
  cell with data. Formulas and constants can be narrowed to numbers, text,
  TRUE/FALSE or errors.
- **Select Formulas / Constants / Blanks / Errors / Problem Cells** do the
  same in one click.

With more than one cell selected these look only inside the selection;
with one, at the whole table. Rows a filter hides are left out. A note by
the cell says how many were found.

**Ctrl+Enter** puts what you have typed into *every* selected cell, as one
undo step, and stays where it is. Together with **Select Blanks** it fills
the gaps in a column in two steps: select the blanks, type `0` (or `n/a`,
or `=B2*2` — a formula shifts for each cell), press Ctrl+Enter.

## The fill handle

The selection has a blue outline with a small square at its bottom-right
corner. Drag the square down, up, left or right: a dashed outline shows where
the fill goes and a tooltip shows what lands in the last cell. Let go and it
fills, as one undo step, the way Excel does:

- **formulas** copy with their references shifted (`=A1*2` → `=A2*2`, …);
- **two or more numbers** carry on their step (1, 3 → 5, 7); a lone number
  is copied — hold **Ctrl** as you let go to count on by 1 instead;
- **dates** go on a day at a time, or by the step of the dates selected;
- **text ending in a number** counts on (`Item 1` → `Item 2`, `Q08` → `Q09`);
- **day and month names** carry on round the week or year (`Mon`, `Tue`, …);
- anything else repeats.

Drag past the last row or column and the table grows to take the fill. Near
the edge of the grid it scrolls. **Esc** cancels a fill mid-drag. With panes
frozen, the outline and the handle work on the frozen cells too: fill down
from a frozen column, or across out of it into the rest of the table.

## Wrap text and row height

**Home ▸ Font ▸ Wrap Text** (or right-click ▸ Format ▸ Wrap Text) lets long
text in the selected cells run onto more lines, and the row grows to fit —
a note column stays a sensible width instead of stretching across the
screen. Wrapping keeps the column's width; drag the column wider or
narrower and the row follows. Fitting columns to their content leaves a
wrapped column at its own width.

**Alt+Enter** while typing in a cell starts a new line inside it, as in
Excel; Enter still finishes the cell. The editor grows down over the cells
below as you add lines, and a cell given a line break turns Wrap Text on
so both lines show. The formula bar shows a line break as **↵**, and
Alt+Enter there types one. Text pasted from Excel with a line break inside
a cell stays in that one cell.

Drag the border under a row number to make a row taller or shorter, or
right-click the row number ▸ **Row Height…** for a height in pixels.
**AutoFit Row Height** — or a double-click on that border — puts the row
back to its usual height, or tall enough for its wrapped text. Heights are
saved with the table and follow their rows through sorts and inserts; a
frozen pane shows the same heights. Like everything about how the table
looks, none of this re-runs the flow.

## Hiding rows and columns

Right-click a row number ▸ **Hide Rows** (**Ctrl+9**), or a column header ▸
**Hide Columns** (**Ctrl+0**), to put them out of sight; **View ▸ Hide ▾**
has the same. They are still in the table and still go down the flow — a
helper column you don't need to look at, a row of notes. A short blue
double bar on the header marks where they are, and the row numbers or
column letters skip them.

To bring them back, select the rows or columns either side (or just one
next to them) and **Unhide Rows** (**Ctrl+Shift+9**) / **Unhide Columns**
(**Ctrl+Shift+0**) — or **double-click the blue mark** on the header edge,
or **View ▸ Unhide All**. At least one row and one column always stay in
sight.

Hidden rows and columns are saved with the table. Like rows a filter
hides, they are left alone: copying, cutting, clearing, filling and pasting
take only the rows and columns on show, and so do Remove Duplicates, Go To
Special, Ctrl+Enter and the Total Row. Deleting columns or rows on either
side of them leaves them in the table. **AutoSum** is the exception: its
formula covers a whole range of rows, and a note says so when some of them
are out of sight.

### Changing how a table looks re-runs nothing

Hiding a column, freezing a pane, widening a column, a note, a cell's
colour, a number format, a dropdown list, a group — none of these change
what the Table sends on, so none of them mark the flow out of date or
start a run, and with **Auto-apply** off they go straight in rather than
waiting for Submit. Only the values, the column names and the column
types do that.

## Grouped rows

Select some rows and click **Rows & Columns ▸ Group** (or right-click a row
number ▸ Group Rows) to group them — the detail rows under a summary, the
way Excel's outline works. A margin opens left of the row numbers with a
bracket down the group and a **−** on the row just after it (just before,
for a group at the very end). Click the − — or anywhere on the bracket — to
fold the rows away; the button turns to **+** to bring them back. Groups go
inside groups, up to seven deep, each in its own column of the margin;
they can't partly overlap.

**Hide Detail** / **Show Detail** (right-click) fold or unfold the group
the current row is in; **Collapse All** / **Expand All** do every group;
**Ungroup** takes the selected rows out of one level; **Clear Outline**
removes every group, leaving the rows.

Groups are saved with the table and grow or shrink as rows are inserted
or deleted inside them. Folding is a way of looking, like a filter: it is
not an edit, so it re-runs nothing and leaves nothing on the undo list,
and a table opens with its groups unfolded. Rows folded away are treated
like rows a filter hides — copying, filling, pasting, Remove Duplicates,
Go To Special, Ctrl+Enter and the Total Row leave them out — and, like
filtered rows, they still go down the flow.

### Fill Series

**Home ▸ Fill ▾ ▸ Series…** (or right-click ▸ Fill Series…) is Excel's
Series dialog. Select the cells to fill — the first one holds the start —
and choose:

- **Linear** — add the step: 1, 3, 5, 7 …
- **Growth** — multiply by the step: 2, 4, 8, 16 …
- **Date** — move on by the step in **days**, **weekdays** (Saturday and
  Sunday skipped), **months** or **years**. A month on from 31 January is
  28 February, then 31 March — month-ends stay month-ends.
- **AutoFill** — the fill handle's rules: Mon → Tue, Item 1 → Item 2.

A **stop value** ends the series early; with only one cell selected it
says how far to go, and the table grows to fit. **Series in** fills down
each column or across each row of the selection, each from its own first
cell. The dialog guesses the type from the first cell and shows the values
before anything changes; one undo step.

## Dragging rows and columns

Select whole rows or columns (click their numbers or names), then drag one
of the selected headers. The pointer becomes a hand, a blue line — through
the header strip, with a marker at its end — shows where they will land, and they move there when you let go — still selected, so you
can drag again. A row's formulas go with it, as after a
[[The Table Spreadsheet#formulas-and-moving-things|sort]]. A drag that
starts on a header that isn't selected selects a range instead, as before.
The rows and columns of a table's input
[[The Table Spreadsheet#in-a-table-with-an-input|can't be dragged]].

## Holding edits until Submit

On a big flow, a Table near the start means every edit re-runs everything
after it. Turn off **Auto-apply** (the ⚡ button on the ribbon's tab strip, or
set **Apply edits** to *submit* in Properties) and edits are *held*:

- the flow keeps using the table as it was last submitted, and nothing is
  marked out of date;
- an amber strip under the ribbon says how many changes are waiting, with
  **Discard** and **Submit** beside it;
- **Submit** (**F9**, as Excel's *Calculate Now*) sends them in as one undo
  step and re-runs what depends on the table; **Discard** goes back to the
  submitted table (Undo brings the edits back).

Held edits are saved with the project and undo like any other edit. Running
the flow while edits are held says so in the status bar. Turning Auto-apply
back on submits whatever is waiting.

## Bold, colours and alignment

Select cells and use **Home ▸ Font** — **B** / *I* / U (**Ctrl+B**,
**Ctrl+I**, **Ctrl+U**), **Fill Colour ▾**, **Font Colour ▾** and the three
alignment buttons — or right-click ▸ **Format**. Each button lights up when
the current cell has that look, and clicking it again takes it off. The
colour lists have **No Fill** / **Automatic** and **More Colours…**;
clicking the button itself (from a menu or a shortcut) repeats the last
colour. **Clear Formats** puts a cell back to plain, its value untouched.

**Format Painter** (Home ▸ Clipboard, or right-click) copies a look
from one place to another: select the cells that have it, click Format
Painter — the pointer turns into a roller — then click a cell or drag over
a range. A two-cell source (bold, then yellow) paints its pattern over and
over down a longer range. Double-click Format Painter to paint several
places in a row; **Esc** or the button again stops. Only the look moves —
values stay, and a column's number format, which belongs to the whole
column, is left alone. One undo step per paint.

A fill without a font colour of its own gets text that reads on it. A
conditional-formatting rule paints over a cell's own format, and a number
format's red negatives still show red, as in Excel.

Formats belong to the cell: they follow it through sorts, moves, inserts
and deletes, save with the table, and undo like any edit. **Copy** and
**Paste** inside the grid bring them along (a plain cell pasted over a
bold one makes it plain); **Paste Values** and text from outside leave a
cell's format as it was, and **Paste Special ▸ Formats only** pastes just
the look. Like everything on this page, formats are for reading — they
never change a value or what the Table sends on.

Cells that were copied as text, such as the codes `007` or `1-2` in a result
table or a column with Excel's *Text* format, stay text: a column of type
*auto* that is still empty becomes one of type *text* when they are pasted
into it, and the status line says so.

## Number formats

A column's format is how its values *read*, never what they are — the cell,
its formulas and what the Table sends on keep the full value, and the
formula bar and the cell editor show it as it is. Excel's rule, so a format
can be changed at any time without losing anything.

- **Home ▸ Number**: **Format ▾** lists General, Number, Currency, Percent,
  Scientific and the date styles, each with a sample; the quick buttons set
  Currency (in your computer's currency), Percent and Thousands, and show
  more or fewer decimal places.
- **Format Cells…** (**Ctrl+1**, or right-click ▸ Number Format): decimal
  places, the thousands separator, the currency symbol, how negatives look
  (`-1,234.10`, `(1,234.10)`, or either in red) and how dates are written,
  with a live sample taken from the column.
- A formatted column takes what its format looks like: type `£1,200` into a
  currency column and it stores 1200, `25%` into a percent column stores
  0.25, `(40)` stores -40.
- A number typed or pasted the way your computer writes it, such as `45,000`,
  is stored as 45000 in a Number or Integer column, and in an Auto column that
  holds only numbers. Anywhere else it stays the text you typed.

Halves round away from zero, as in Excel: 2.5 at no decimals reads 3.

## The Total Row

**Data ▸ Total Row** (**Ctrl+Shift+T**) puts a row of totals under the grid,
as Excel's tables have. Each column chooses its own — **None, Sum, Average,
Median, Min, Max, Range, Count, Rows, Distinct, Std, Variance, First, Last,
Mode** — from **Data ▸ Total ▾**, the column header's right-click menu, or
by clicking the total itself. Turned on for the first time, the last
number column gets a Sum.

- With a filter on, a total counts only the rows the filter shows (Excel's
  SUBTOTAL), and its tooltip says so.
- A total in the column's units (a sum or average of money) is shown in the
  column's number format; a count is just a count.
- It is a view: the table the node sends on has no total row, and Show
  Table's own totals are unaffected.

## Conditional formatting

The Table uses **Show Table's rule system** — the same language, the same
**Rules…** builder, the same colour scales, data bars, icon sets and
highlights — so a rule written for one works in the other. See
[[Conditional Formatting]] for the full language.

- **Data ▸ Conditional ▾** (or right-click a cell or column header ▸
  Conditional Formatting) offers Excel's presets for the selected columns:
  **Colour Scale**, **Data Bar**, **Icon Set**, and **Highlight Cells**
  (greater than, less than, between, equal to, contains, blank…) with a
  fill, bold, or the whole row. Each preset adds one rule line.
- **Manage Rules…** lists every rule to add, edit, reorder and remove.
- The rules live in the node's **Conditional formatting** box in
  Properties, one per line — type them there directly if you prefer:

```
Units  scale red-yellow-green
Total  bar blue
Status = Late => row red
Band = High => bg green, bold
```

Rules only paint the grid: values, formulas and what the Table sends on are
untouched, and changing a rule re-runs nothing. Lower lines win where two
rules touch the same cell. Show Table's layout rules (widths, sorting,
totals) are left to Show Table — the grid has its own.

## Dropdown lists

**Data ▸ Dropdown List…** gives a column a list of values. The current cell of
that column shows a ▾: click it, or press **Alt+Down**, to pick from the list.
Typing still works. **Fill From Column** starts the list from the values
already there. Tick **Only allow values on the list** and anything else turns
red, like a word in a number column.

### Lists from other tables

A list can come from another table instead of being typed. At the bottom of
the Table node is an empty **helper** port: wire any table into it — a list of
regions, of products, of people — and it becomes a port of its own (`in2`)
with a fresh empty one below, as on Concatenate. Wire in as many helper
tables as the sheet needs.

Then in **Dropdown List…** set **Values from** to the helper and pick its
column. The list is that column's distinct values, blanks left out, in the
helper's own order (so a column sorted *by list* follows it), and it fills
the moment you pick the column. A helper that hasn't run yet has no columns
to pick from: **Run Helpers** in the dialog runs just the helpers (never the
Table itself) and fills them in, without closing the dialog or the editor.
Change the helper and run, and the list follows — the Table needn't run for
its lists to catch up. **Only allow values on the list** works
as for a typed list.

Helpers feed only the lists: what the Table sends on is exactly its own
cells. Because a helper is a wire, it runs before the Table, and a change to
it re-runs the Table — no list ever reads a table the flow hasn't worked out
yet. Unwire a helper and its lists keep the values they last showed (one
Ctrl+Z puts the wire back). A list shows at most 1,000 values.

## Data validation

**Data ▸ Validation…** (or right-click a cell or a column header) says what a
column will take, as Excel's Data Validation does:

| Allow | For example |
|---|---|
| **Whole number** | between 1 and 100 |
| **Decimal number** | greater than 0 |
| **Date** | on or after `today`, between `today-7` and `today+7`, before 2027-01-01 |
| **Text length** | at most 10 characters, exactly 6 |
| **Any value** | no limit — for *Required* on its own, or just a hint |

- **Required** — a row with anything in it must fill this cell. Wholly
  empty rows are left alone.
- **Hint when selected** shows beside a cell of the column when you select
  it.
- **Error message** replaces the generated explanation.
- **When a value breaks the rule**: *Flag it red* keeps the value (it still
  flows on) and its tooltip says what is wrong; *Turn it away* sends a
  typed value back into the cell to fix, with the reason beside it — **Esc**
  leaves the cell as it was. Paste and fill are never turned away, as in
  Excel; what they bring in is flagged.

The foot of the dialog says the rule in words and how many cells already
break it. **Data ▸ Next Problem** steps through every red cell and formula
error, saying what is wrong with each. The rule only checks typed values,
never a formula's result — that is what conditional formatting is for.

## Notes

Right-click a cell ▸ **New Note…** (or **Shift+F2**, or **Review ▸ New
Note**) to write a note on it — why a figure is what it is, who to ask,
what still needs checking. A small red corner marks the cell; rest the
pointer on it to read the note. **Edit Note…** changes it, **Delete Note**
takes it off every selected cell, and **Next Note** steps through them all.
**Find & Select ▸ Select Notes** selects every cell that has one.

A note stays with its cell: sort the table, move or insert rows and
columns, and it goes where the cell goes; delete the row or column and the
note goes with it. Notes are saved with the table and undo like any edit.
They are for people — a note never changes the value and is not part of
what the Table sends on.

## Freeze panes

**View ▸ Freeze ▾**: *Freeze Panes* keeps the rows above and the columns left
of the selected cell in place; *Top Row* and *First Column* do the obvious.
The frozen part does not scroll at all — the rest scrolls beside it, so no
row is ever hidden underneath. The freeze is saved with the table.

## Sort and filter

Every column header has a ▾. It opens Excel's sort-and-filter box: sort the
table by the column, or tick the values to show (with how many rows hold
each, and a search box). A filtered column's ▾ turns blue. **Filtering only
hides rows in the grid** — the Table still sends every row on. To filter what
flows on, put a **Filter Rows** node after it. Sorting does reorder the table
itself (Undo puts it back). A filter stays with its column when you move,
insert or delete others. What you do to a selection, such as clearing, filling
or pasting, is done to the rows on show, and the hidden ones in between stay
as they are.

### Sorting by several columns

**Data ▸ Custom Sort…** (also on a cell's and a column header's right-click
menu, and the ⇅ in the ▾ box) opens Excel's Sort dialog. Each line is a
*level*: **Sort by** Region, **then by** Total, **then by** Ordered. Rows
are put in order by the first level; where rows tie on it, the next level
decides, and so on down.

- The **Order** list speaks the column's type: *Smallest to Largest* for a
  number, *Oldest to Newest* for a date, *A to Z* for text. A date such as
  03/04/2026 is read in the
  [[Numbers Dates and Blanks#The date order of a flow|flow's date order]].
- A column of formulas is sorted by its answers, not by the text of the
  formulas. What happens to the formulas is under
  [[The Table Spreadsheet#formulas-and-moving-things|Formulas and moving things]].
- A column with a **dropdown list** can also sort in the list's own order —
  North, South, East, West rather than alphabetical (Excel's custom list).
  Values not on the list come after the listed ones.
- **Add Level** puts a new line under the selected one, **Copy Level**
  duplicates it, the arrows move it up (it then counts for more) or down.
- Blank cells always go last, whichever way round.
- The dialog remembers its levels for the next time it opens on that grid,
  and the whole sort is one undo step — **Undo Sort** works too.

### Splitting a column

**Data ▸ Text to Columns…** (or right-click ▸ Text to Columns…) splits the
current column into several, Excel's wizard in one dialog:

- **At a character** — comma, semicolon, tab, space, or your own under
  *Other* (a `|`, or ` - `). *Treat repeated separators as one* reads
  `Ann  Lee` as two parts, not three; *Keep "quoted, text" together* keeps
  `"Smith, Jr"` in one piece. The dialog picks the separator most rows
  contain to start with.
- **At fixed positions** — *Break after characters* `2, 6` turns
  `GB-LON-0042` into `GB`, `-LON`, `-0042`.

The new columns go to the right of the original. Unless *Keep the original
column* is ticked, the first part replaces it (the column becomes plain
text — its type, format, list and rule are cleared). *Names* takes the new
columns' names, separated by commas; the preview shows the first rows as
they will land. One undo step; formulas and notes move along with the
columns, and a formula's `[@Name]` follows a renamed column.

### Removing duplicates

**Data ▸ Remove Duplicates…** (or right-click ▸ Remove Duplicates…) takes
out rows that repeat an earlier one. Tick the columns that make two rows
"the same" — all of them, or just *Region* and *Item* — and the dialog says
how many rows will go and which. The first row of each set stays.

Rows are compared by what their cells show, ignoring case and spaces at
either end: `North` and `north ` match, and so do `2` and `2.0`. With a
filter on, only the rows shown are compared and removed. **Select Them**
selects the duplicates instead, to look at before anything goes. Removing
is one undo step; formulas and notes adjust as for any deleted row.

### In a table with an input

The rows and columns of the input come in again with every run, in the input's
order. So the grid doesn't let you sort, move or delete those rows, insert a
row among them, or remove duplicates from them. Nor can you delete, rename or
split the input's columns, or put one of your own in front of them. A note says
so. Do that in a step before the Table, or sort and filter in one after it.
Filtering in the grid and hiding still work.

Your own columns can be moved, renamed and deleted, and one that you add beside
the input's stays even while it is blank. Rows that you add below the input's
aren't shown after the next run.

#### What you type stays with its row

When you first type something beside a row, flograph picks the column that
names each row, such as the invoice number, and marks it with a small key.
What you type stays with that invoice from then on, wherever its row goes:
values, formulas, notes, colours, row heights and groups.

**Look at the key once.** If it is in the wrong column, choose a better one
under **Rows are known by** in Properties. You can choose two or three
together, such as building and room. From then on only those count.

- flograph takes a code or a number such as that of an invoice, else a name,
  else the number or date in the first column. If no column does it alone, it
  takes two or three together. An amount or a status never has the key.
- Choose another column if a date or a running number has the key, if two rows
  can have the same name, or if a number belongs to something else after a
  while, such as the berth of a boat.
- Capitals and leading zeros make no difference: ACME is Acme, and 0816 is 816.

**Rows that come and go.** A new row has nothing typed beside it. What you typed
beside a row that isn't there now is kept, and comes back with the row. The Log
says what is kept. To let go of it, right-click the step ▸ **Import input into
table**.

**An amber triangle** comes if flograph can't be sure of a row, and says what to
check: two rows have the same name, a row that is gone may be there under
another one, a machine is still there but with another job, or all rows belong
to something else, such as another warehouse. If the value beside a row is
right, type it again, which settles that row. If not, type the right one, or
choose a column that tells the rows apart.

If nothing names the rows, there is no key. What you typed then stands in the
order you typed it, and an amber triangle says so once the rows change.

A flow from before version 0.1.32 whose rows have moved may show the triangle
when it runs. Check the rows: with your next entry flograph marks the column it
goes by.

#### Formulas beside the rows

- A total of a whole column, such as `=SUM([Net])`, stays at the top of your
  column. So do a few of them with their labels on the left.
- In a formula that is filled down, a `$` on the first or the last row means
  whichever row is first or last now, as for the gap to the leader. On any
  other row it follows that row. If that row isn't in the input now, the Table
  stops and names it.
- A total over all rows, such as `=SUM(C$1:C$12)`, goes on taking in all of
  them.
- A list to look up in, such as steps and their rates, stays where it is if it
  has two columns and only lookups such as VLOOKUP read it. If the input may
  have fewer rows than the list, put the list in a Table of its own and bring
  it in with a Join.

#### When the input's columns change

If the input brings a column more or a column fewer, or in another order, your
formulas go on reading the columns they read before, with letters such as `B1`
too. A range such as `B1:D1` also takes in a column that comes between its
ends, so list the cells one by one if it must not. If another order would tear
a range apart, the table keeps the order it has.

If the input has as many columns as before, the letters keep their places in
two cases. One is a column that only has another name now. The other is a table
that moves on: with Jan, Feb and Mar in columns `B` to `D`, `=SUM(B1:D1)` adds
up Feb, Mar and Apr once the input has those. It works for months, days, also
across a weekend, years and numbered headings. Codes that go up by the same
step, such as 10, 20 and 30 and then 20, 30 and 40, look just like that. So does
a week that starts on Sunday and then on Monday. `[@Price]` always goes by the
name. The Log says when formulas read other columns.

A column that the input no longer has leaves the table, unless a formula of
yours reads it. Then it stays, with `#REF!` in its cells, and the Table stops
and names it. It works again once the input has the column back.

You can try a step in front of the Table and take it out again. Once the wire
is back, the table goes on as you left it, with everything you typed, even if
that step took out rows or columns. If you type in the table while nothing is
connected, it goes on from there instead.

If you unplug the input, its columns stay in the table. The columns of the next
input take their place, unless you have typed in the table since. Then a column
that the next input doesn't have stays with its old figures, and an amber
triangle says so until you type in the table again. A table saved
by a version before 0.1.32 goes by the places of the columns until you edit it.

## Functions

About a hundred of Excel's functions, grouped on the ribbon's **Formulas ▸
Insert Function** list and in the **Function Reference**, each with what it
does and an example:

| Group | Functions |
| --- | --- |
| Maths | SUM, AVERAGE, MIN, MAX, COUNT, ROUND, ROUNDUP/ROUNDDOWN, INT, PRODUCT, SUMPRODUCT, MEDIAN, STDEV, LARGE/SMALL, RANK, LOG, … |
| Conditional | SUMIF(S), COUNTIF(S), AVERAGEIF(S), MAXIFS, MINIFS, COUNTBLANK |
| Lookup | VLOOKUP, XLOOKUP, HLOOKUP, INDEX, MATCH, CHOOSE |
| Logic | IF, IFS, SWITCH, IFERROR, IFNA, AND/OR/NOT/XOR, ISBLANK, ISNUMBER, ISERROR, … |
| Text | CONCAT, TEXTJOIN, SUBSTITUTE, FIND, SEARCH, REPLACE, TEXT, VALUE, PROPER, LEFT/MID/RIGHT, … |
| Date | TODAY, NOW, DATE, YEAR/MONTH/DAY, WEEKDAY, WEEKNUM, EDATE, EOMONTH, DAYS, DATEDIF, NETWORKDAYS |

Criteria work as in Excel: `5`, `"North"`, `">100"`, `"<>done"`, `"N*"`
(`*` and `?` are wildcards), `">=2026-01-01"`. `">1,000"` and `">£1,000"` mean
more than 1000. As in Excel, VLOOKUP's
fourth argument defaults to an approximate match — put `FALSE` there for an
exact one, or use XLOOKUP, which is exact by default.

Dates are kept as text (`2026-10-07`) and do sums like Excel's: `=[@Due]+7` is
a week later, `=[@End]-[@Start]` the days between, and `=MAX([Due])` the
latest. MIN, MAXIFS and MINIFS give a date as well, if there are no numbers
among the cells. Two dates compare as dates, also when they are written
differently. `03/04/2026` is read in the
[[Numbers Dates and Blanks#The date order of a flow|flow's date order]]. If a
formula goes by a date that can't be in that order, the step stops and names
it, whatever the column's **Type**, and IFERROR doesn't hide it.

`12-05-26` and `2026.4.3` may be codes, so they are labels unless the column
has the **Type** *date*, or the formula needs a date there, such as `=A1+7`.
`2026-04`, `Q1 2026` and `Dec 25` are labels too.

In a column of **Type** ▾ *date*, *number*, *integer* or *bool*, a cell that
doesn't fit is red in the grid and goes on as a blank. The step then shows an
[[Numbers Dates and Blanks#The amber triangle|amber triangle]] and says how
many. Two kinds are different. A date that can't be in the flow's order stops
the step. A whole number of 16 digits or more can be too long for a *number*
column, and then goes on with other last digits: use *integer* for up to 18
digits, or *text*. If you type or paste dates in a way of your own, such as
`07-Mar-12`, add it in **Settings ▸ Table Node ▸ Custom date formats**: such a
date is then stored as year-month-day straight away.

## Totals at a glance: the summary and AutoSum

Select two or more cells and the right end of the formula bar shows their
**Average**, **Count** and **Sum**, as Excel's status bar does — no
formula needed. Count is every filled cell; the others read the numbers
only, so a label in the selection doesn't spoil them. Rows that are
filtered, folded or hidden are left out. Right-click it to choose what
shows: Average, Count, Numerical Count, Min, Max, Sum.

**AutoSum** (**Alt+=**, the Σ on **Home** and **Formulas**) writes the
total for you:

* **One cell selected** — the editor opens on `=SUM(B2:B9)`, the range
  being the numbers straight above the cell (or, with none above, to its
  left). The range is selected: press Enter to accept, or drag across
  other cells to change it.
* **A range selected** — a total goes under each column of numbers at
  once: in the selection's empty last row if it has one, else in the
  first empty row below. With no empty row, one is added at the bottom —
  it flows on with the data, so for totals that don't, use
  **Data ▸ Total Row**. A selection one row tall is totalled to its
  right.

The Σ ▾ list has **Average**, **Count Numbers**, **Max** and **Min** too.

## Formula auditing: where a number comes from

Select a formula and press **Formulas ▸ Trace Precedents**: a blue arrow
runs into it from every cell it reads, and every range it reads gets a
box with an arrow from its edge — so `=D4*B5` shows where both numbers
come from. Press it again to go a level further back: the formulas among
those cells get their arrows too, until only plain values are left.

**Trace Dependents** goes the other way: arrows from the selected cell to
every formula that reads it, then — pressed again — to what reads those.
Select a price and press it a few times to see everything a change to it
would move.

**Remove Arrows** clears them; editing the table does too, as in Excel.
**Ctrl+[** selects the cells the current formula reads, **Ctrl+]** the
formulas that read the current cell. All of these are on the right-click
menu under **Formula Auditing**.

## Pointing at cells while typing a formula

Type `=` and click a cell: its reference is typed in for you — `=B3`.
Click a different cell straight away and it replaces that reference
instead of adding a second, so a wrong click costs nothing. **Drag**
across cells, or **Shift+click** a second cell, for a range: `=SUM(` then
a drag down a column gives `=SUM(B2:B9`. The cells you pointed at get a
dashed green box while you type.

A click points wherever a reference could go next — straight after the
`=`, an opening bracket, a comma or an operator (`+ - * / ^ & < > :`). So
`=B3+` then a click adds a second reference, and `=B3*2` then a click
ends the edit and moves to the clicked cell, as it always did. Clicking a
column or row header, or the empty space past the last cell, ends the
edit too. Frozen cells can be pointed at like any other.

## Pinning a reference: F4

While typing a formula, **F4** cycles the reference at the cursor
through `B2` → `$B$2` → `B$2` → `$B2` → `B2`. A `$` keeps that part fixed
when the formula is filled or copied: `$B$2` always means B2, `B$2` keeps
the row, `$B2` the column. A range (`B2:B9`) changes as one; with text
selected, every reference in it changes together. Works in the cell and
in the formula bar.

## Paste Special

**Home ▸ Paste Special…** (**Ctrl+Alt+V**, or right-click a cell) pastes
with choices, as Excel's dialog does:

- **Paste** — *Formulas and values* brings formulas along, adjusted to
  where they land (what plain Paste does); *Values only* brings what the
  copied cells showed. A copy from outside the app is only values.
- **Operation** — *Add*, *Subtract*, *Multiply* or *Divide* the copied
  numbers into the numbers already in the cells. To raise every price by
  10%: type `1.1` in a spare cell, copy it, select the prices, Multiply.
  One copied cell works across the whole selection. Text is left alone; a
  formula stays live (`=B2*C2` becomes `=(B2*C2)*1.1`); Add and Subtract
  move a date on by that many days; an empty cell counts as 0 for Add and
  Subtract and stays empty for Multiply and Divide.
- **Skip blanks** — where a copied cell is empty, keep what is under it.
- **Transpose** — the copied rows land as columns. **Paste Transposed** on
  the right-click menu does just this in one click.

A sentence says what the choices will do and a preview shows the first
cells as they will be, the changed ones highlighted (hover one for what it
was). The paste is one undo step.

## PivotTable

Select the columns to summarise — say Region, Month and Sales — and pick
**Insert ▸ PivotTable…** (or right-click ▸ PivotTable…). With a single
cell selected, every column is offered. A dialog says where each column
goes, already guessed:

* **Rows** run down the side — one line for each different value;
* **Columns** run across the top — one column for each value;
* **Values** are the numbers combined where they meet, by **Summarise
  values by**: Sum, Average, Count, Min, Max or Median;
* **Leave out** keeps a column out of it.

A sentence says what you'll get and a **preview** shows it, with the
grand total row, before anything is added. **Insert PivotTable** adds a
**Show Table** beside the table on the canvas, wired to it — on a
dashboard, as a tile beside the table's too. Show Table *is* flograph's
PivotTable:

* with **Columns** chosen it opens in **matrix** mode — Region down the
  side, a column per Month, Sales in the cells;
* with only **Rows**, in **grouped** mode, folded: one line per Region
  with its subtotal, and clicking one unfolds the rows behind it.

Change it afterwards in the Show Table's Properties (Show as, Rows,
Columns, Values, Aggregation, Total row) — and colour it with
conditional formatting like any Show Table. A matrix passes the pivoted
table on to whatever is wired after it; a grouped one passes the rows.

## Charts from a selection

Select the columns to chart — a column of labels or dates and one or more
columns of numbers — and pick a chart from the **Insert** tab, or
right-click ▸ **Insert Chart**. **Recommended** (**Alt+F1**) chooses for
you: a column chart of numbers by label, a line over dates, a scatter of
two number columns, a histogram of one.

The chart is a **Show Plotly** node, added beside the table on the canvas
and wired to it, with the columns already picked; on a dashboard it also
gets a tile beside the table's tile. It runs straight away. One undo step
takes it all back.

It charts whole **columns**, not just the selected cells: every row of
those columns, rows added later included, so the chart follows the table
as it grows. Labels that repeat are added up — one bar per region, not
one per row — and a total row of your own would be charted like any other
row, so leave it out of the data or filter it off downstream. Hidden
columns are left out. Change the chart afterwards in the node's
Properties: kind, columns, colours and everything else Show Plotly has.

A Table with edits held for **Submit** charts the table as last
submitted; submit to chart your latest edits.

## Named ranges

A name stands for a cell or a range, so a formula can say `=SUM(Sales)`
instead of `=SUM(B2:B40)`, or `=[@Price]*(1+TaxRate)` instead of pinning
`$F$1`. Select the cells and type a name into the **Name Box** — the
address box left of the formula bar — then press Enter; or use **Formulas
▸ Define Name**. A name is letters and `_`, with digits only at the end
(`Sales`, `Tax_rate`, `Week52`), and can't be a cell address or a
function's name.

The Name Box's ▾ lists every name: pick one to select its cells, or type
a name or an address (`B4`, `B2:D10`) to go there. When the selected cells
are exactly a named range — or a named cell — the Name Box shows the name
instead of the address. **Go To** (Ctrl+G)
knows the names too, and typing in a formula offers them alongside the
functions. **Formulas ▸ Name Manager** shows each name, the cells it
stands for and what they hold now; change, rename or delete one there.

A name moves with its cells when rows or columns are inserted or deleted;
if its cells are deleted it shows `#REF!`. Renaming a name rewrites the
formulas that use it. Names are saved with the table.

## Formulas and moving things

Inserting or deleting rows and columns keeps formulas pointing at the same
cells, as Excel does: delete row 1 and `=A3` becomes `=A2`; a formula that
pointed into a deleted row shows `#REF!`. Column-name references
(`[@Price]`, `[Total]`) never need rewriting.

**Sorting or moving rows** takes a row's formulas along, as Excel does. If row
2 becomes row 5, `=B2*C2` becomes `=B5*C5`, so every row keeps its own total.
References to other rows, to a range such as `C1:C9` and those with a `$` keep
their address. A column with one formula filled down that works from the row
above, such as a running balance, stays where it is and works from the new
order. It has to be that formula all the way down: only the first cell may
have another one. With a typed figure in the column, such as an opening
balance, the balance can be wrong after a sort.

**Moving columns** takes their letters along: every formula and name goes on
reading the columns it read. A range such as `B1:D1` can't follow a column
that is dragged out of it or dropped into it, and the grid then names a cell
to check. So does a range that ends in a name, such as `=SUM(B1:LastCell)`. In a
table with an input, the input's columns stay in front.

**Show Formulas** (**Ctrl+`**) shows every cell's formula instead of its
result, for checking a sheet over.

### Big tables

A typed edit only works out again the formulas that depend on that cell, so
a table of tens of thousands of rows stays quick to type into. A column of
`SUMIF([Region], [@Region], [Total])`, `COUNTIF` or `VLOOKUP`/`XLOOKUP`/
`MATCH` with an exact match is worked out in a few passes over the column,
not one per row — 20,000 rows of SUMIF take under a second, where they took
fourteen.

## Keys

| Action | Key |
| --- | --- |
| Submit held edits | **F9** |
| Edit the cell | **F2**, or just type |
| Commit and move down / up | **Enter** / **Shift+Enter** |
| Clear the selected cells | **Del** |
| Fill down / right | **Ctrl+D** / **Ctrl+R** |
| Paste values only | **Ctrl+Shift+V** |
| Paste Special | **Ctrl+Alt+V** |
| Copy with headers | **Ctrl+Shift+C** |
| Select whole rows / columns | **Shift+Space** / **Ctrl+Space** |
| Insert / delete rows (columns when whole columns are selected) | **Ctrl++** / **Ctrl+-** |
| Move rows up/down, columns left/right | **Alt+Shift+arrows** |
| Jump to the edge of the data (Shift: select to it) | **Ctrl+arrows** |
| Find / replace | **Ctrl+F** / **Ctrl+H** |
| Go To | **Ctrl+G** |
| Hide rows / columns | **Ctrl+9** / **Ctrl+0** |
| Unhide rows / columns | **Ctrl+Shift+9** / **Ctrl+Shift+0** |
| Bold / italic / underline | **Ctrl+B** / **Ctrl+I** / **Ctrl+U** |
| New line inside a cell | **Alt+Enter** |
| New or edit a note | **Shift+F2** |
| Type into every selected cell | **Ctrl+Enter** |
| Filter this column | **Ctrl+Shift+L** |
| Open a cell's dropdown list | **Alt+Down** |
| Format cells (number format) | **Ctrl+1** |
| Total Row on / off | **Ctrl+Shift+T** |
| Show formulas | **Ctrl+`** |
| Recommended chart of the selected columns | **Alt+F1** |
| AutoSum | **Alt+=** |
| Select what a formula reads / what reads the cell | **Ctrl+[** / **Ctrl+]** |
| Pin a reference (`B2` → `$B$2` → `B$2` → `$B2`) | **F4**, while typing a formula |
| Put a cell's reference in a formula | **Click** it (drag or **Shift+click** for a range), after `=`, `(`, `,` or an operator |

See also [[Nodes and the Library]] and [[Keyboard Shortcuts]].
