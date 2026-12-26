# Numbers, Dates and Blanks

Files from other systems hold numbers as text, dates in two orders and cells
with nothing in them. This page says how the steps read them, when a step
stops and what to click.

## Numbers held as text

`1,234.50`, `£20` or `(45)` in a CSV file often arrives as text. Text can't be
added up, and by the alphabet 320 comes before 95. So a step that adds up,
averages or ranks such a column stops, and its light turns red:

> 'revenue' is text, not numbers, such as '1,234.50'. Put a Convert Types
> step in front of this one, with Thousands mark ",".

Click **Put Convert Types in front**. The button is in the **Inspector** when
the step is selected; the same words are a link at the end of its line in the
**Log** and an entry in the step's right-click menu. flograph adds the step
with its settings filled in. Look at them, then press **Run**. Undo takes the
step out again. If a Convert Types with the same settings is there already,
and no other step reads it, the column is added to that one.

The button goes when you change the step, what comes into it, or the date
order of the flow. Press **Run** to see where the step stands now. A locked
step has no button: unlock it first. If the step runs only when asked, press
**Run Selected**; both steps are selected for you.

Sometimes you have to decide:

| The column holds | What you get |
| --- | --- |
| `19,910` beside `978` | It may be nineteen thousand or almost twenty. There are two buttons: **Read 19,910 as 19910** and **Read 19,910 as 19.91**. The Log and the right-click menu have both as well. |
| `007` | No button. As a number it would become 7. If that is right, add Convert Types yourself. |
| `12345678901234567890` | No button. A number that long would lose its last digits. |
| `TBC` among numbers | The button sets **On bad values** to *set missing*, which leaves that cell blank. Sort stops there too, if the alphabet has the amounts in the wrong order. |
| `12%` | The button says **Read 12% as 0.12**. From then on it is the number 0.12, so a condition such as *over 50* has to become *over 0.5*. |
| `12 kg` among numbers | No button. Correct the cell first. |

**Without converting**, you can count text, or take its first or last value.
Smallest, largest and rank of words go by the alphabet. So do those of numbers
held as text, if the alphabet has them in the right order: years, codes and
prices of one width, such as `007` and `012`, or codes such as `1002` and
`1002A`. A **Value columns** box left
empty takes the columns of numbers, and the Log names the text ones it left
out. Group By then counts TRUE as 1 and FALSE as 0. To sort numbers by the
alphabet on purpose, set **Numbers held as text** in Sort to *sort as text*.

**Some steps read plain digits by themselves**, such as `320` or `19.5`: the
charts and other drawn visuals, Sparkline Card, Goal Card, Status Light,
Plain-English Summary, Numeric Binning, Correlation Matrix, and in Window
Function the running average, the rolling sum and the rolling average. Its
running sum stops. Digits with a mark, such as `£320`, stop these too.

**Keys in a join** must be of one kind. If a key is a number in one table and
text in the other, Join, AsOf Join and Lookup Chooser stop and say so. There
is a button if no key would change by it. `001` would become 1, so that has
none. With a rules table, Lookup Chooser goes on without that file, and an
amber triangle says so.

## The date order of a flow

`03/04/2026` is 3 April to some people and 4 March to others. Each flow has
one order, and all its steps go by it.

To see or change it, click an empty spot on the canvas, so that nothing is
selected. The **Properties** panel shows **This flow**, with **Dates written
like 03/04/2026 are** *3 April (day first)* or *4 March (month first)*. The
same choice is under **Tools ▸ Dates Like 03/04/2026 Are**.

- **A new flow** takes the order this PC writes dates in. The order is saved
  in the file, so the figures are the same on any PC.
- **When you change it**, only results that went by such a date become out of
  date, with everything below them. Press **Run**. Cards and tables that
  show dates follow at once. Change it back while the flow is open, and those
  results are up to date again. A run that is under way finishes first, then
  does these steps once more by itself.
- **`2026-04-03` and `3 April 2026`** are never in doubt. They are read the
  same in both orders.
- **`04/25/2026` in a day-first flow** can't be right, so the step stops and
  names the date. Change the flow's order, or click **Put Convert Types in
  front** to convert that one column. If the column has a word such as `TBC`
  in it, the button sets **On bad values** to *set missing*, which leaves that
  cell blank. A column with dates in both orders gets no button: correct the
  odd ones where they come from.
- **A word such as `TBC` among the dates** comes last in Sort, and is left out
  of the earliest and latest date. The step says so with an amber triangle.
  `n/a` counts as a blank. If fewer than half of the different values are dates,
  the column is taken as words and goes by the alphabet.
- **Months, quarters and years**: `Apr 2026`, `Apr-26`, `04/2026`, `2026-Q2`
  and a column of years such as `2026` stand for their first day, and are
  sorted by time. A chart shows them as they are written.
- **`Apr-26`** may be a month of 2026 or a day in April, and the whole column
  decides. `Apr-26` and `May-26` are months. `Jan-31` and `Feb-28`, or
  `Apr 25` beside `Apr 3`, are days. If a column read as months could hold
  days, the Log says so. Write the year in full, and nothing is in doubt.
- **Days without a year**, such as `25-Apr`, can't be put in order by time.
  Sort goes by the alphabet and says so with an amber triangle. Date Part
  gives their month, quarter and day. A step that needs the year, such as
  Convert Types, stops and asks for it.
- **Times** such as `9:30` go by the clock: `9:30` is before `10:15`. Convert
  Types, Gantt Chart and **Parse dates** in the file readers put a time without
  a date on 1 January 2000. The hours between two of them are right, and the
  Log says so.
- **Lengths of time**: if a column has a time of 24 hours or more, such as
  `37:30` or `112:00`, all of it goes by length, and `8:15` is the shortest.
- **Parse dates** takes a column of whole years, such as 2024 and 2025, as
  1 January of each, and reads days such as `20260105`. Other plain numbers,
  such as `202601`, stop the step. Take the column out of Parse dates and use
  Convert Types: for `202601`, set **Date format** to *custom...* and **Custom
  pattern** to `%Y%m`.
- **A tick for one step.** Convert Types, Date Part, Date Arithmetic and
  Complete Date Range have **Day first, whatever the flow's order**.
- **Years with two figures**: 00 to 68 are 2000 to 2068, 69 to 99 are 1969 to
  1999.
- **Numbers aren't dates**, except whole ones such as `20260403`. For Excel's
  day numbers, such as 46115, the button sets **Date format** to *Excel serial
  days*. For years, such as 2024, it sets **Date format** to *custom...* and
  **Custom pattern** to `%Y`.
- **A child flow** goes by its own order. One that has none saved uses the
  order of the flow that runs it. For a file without one in a terminal, see
  [[Running Headless]].

## Blanks

| Where | What a blank does |
| --- | --- |
| Join, AsOf Join, Fuzzy Join, Lookup Chooser | It matches nothing, not even another blank. With several keys, one blank is enough. In Join you can tick **Blank keys match each other**. |
| Group By, Pivot, a Show Table matrix | Rows without a value form a group of their own. |
| *count* in Group By | Not counted. For all the rows of a group write `rows` in **Results**. A cell with only spaces or an empty text in it is counted. |
| A group with only blanks | In Group By its sum is 0. Its average, smallest and largest are blank. |
| Crosstab | They are left out and the Log says how many. Tick **Keep missing** to give them the last row and column. |
| Totals and averages | Skipped. An average is over the filled cells. |
| Card | With nothing to work out, such as the largest of no rows, it shows **No value**. |
| Filter Rows, Conditional Column, colour rules | A blank passes only the tests for a blank, for *not equal* and for *does not contain*. |
| Formulas | The same for a comparison: only `isblank(a)`, `a <> 1` and `a != 1` let a blank pass. A `not` turns that round: `not (a > 1)` lets a blank pass, and `a <= 1` doesn't. One older case differs, see **Blanks** under *Functions* below. |
| Data Quality Gate | It passes every check but `not_null` and `unique`. Two blanks are a repeat. |

## How values are compared

Filter Rows, Conditional Column, Data Quality Gate and the colour rules of
Show Table go by what a value means, also when it is held as text:

| Kind | Example |
| --- | --- |
| Numbers | `1,000` or `£1,000` typed beside a column of numbers is 1000. |
| Dates | `3 April 2026` finds `2026-04-03`, at any time of that day. `April 2026` and `2026` stand for all their days. If the column has a cell `April 2026` itself, only that cell is meant. |
| Months | `Apr-26` is later than `Aug-25`. |
| Times and lengths of time | `9:30` is before `10:15`, `2 days` is less than `12 days`. |
| Percentages | In a colour rule write `50%`, not `50`, for a column that shows `12%`. For a column of numbers that holds 0.12, write `0.5`. |
| Amounts with a unit | `12 kg` is more than `5 kg`, if the unit is the same. |
| Codes | `007`, `1.10`, `1E5` and `+44` in a column of text match only themselves. The same goes for text in a list or table wired into Filter Rows. |

Where a column holds `£1,200` or `12%` as text, comparing it with a number
stops the step, with the button to convert it. Only colour rules read such
text as it is.

*is one of* takes a list with commas. `1,000` is one number there, but `1,250`
is read as 1 and 250, and the Log says so. Leave the comma out.

A date you type must fit the flow's order too. `04/25/2026` in a day-first
flow stops the step, which says how to write it. With a colour rule, nothing
is coloured and the Log says why. Only *equals* in a column of text goes on:
it looks for exactly what you typed, and the Log says so.

If a step goes by the alphabet where that puts numbers or dates in the wrong
order, the Log says so and names two of the cells.

**Formulas**, in Expression and in the **Query expression** of Filter Rows,
read a date in quotes as the conditions above do. In a column of dates,
`day == '2026-04-03'` finds that day, and `day <= '2026-04-03'` takes all of
it. `'03/04/2026'` goes by the flow's order, and `'Apr-26'`, `'Q2 2026'` and
`'today'` work too. Two columns of dates or of times are compared by time,
also when they are held as text.

In a column of dates held as text, a date in quotes is only a word. With `<`,
`<=`, `>` or `>=` the step stops, and has the button, where the alphabet has the
dates in another order or would leave out part of the day, month or year you
typed. So `stamp <= '2026-01-31'` stops if a cell says `2026-01-31 10:30`. `==`,
`!=` and `in` don't stop. They look for exactly the text you typed. If Convert
Types has given a column an order of its own, such as Dec-25, Jan-26, Feb-26,
`month >= 'Feb-26'` goes by that order.

With amounts held as text the step stops, and has the button, where a formula

- multiplies, divides or subtracts them, or takes their `sum()` or `mean()`;
- compares them with a number, as in `cost > 90`, or with a column of numbers;
- takes their `max()`, `min()` or `rank()`, or asks which of two columns is
  larger, and the alphabet gives the wrong answer.

There is no button where the formula first makes something else of the column,
and the message says what to add. After `size.str.replace(' kg', '')`, for
example, put `.astype('float')` before `.max()`.

A `+` between two of them doesn't stop. It joins `10` and `5` to `105`, and
the step shows an amber triangle. Where one of the columns looks like codes,
because its numbers begin with 0 or all have the same number of digits, there
is no triangle, and only the Log shows what came out.

**Functions** in a formula work out one value for each row. Capitals make no
difference, except that `LOG` is refused: in Excel that is `log10`.
Expression's bigger editor offers the functions as you type:

| Write | For |
| --- | --- |
| `if(qty >= 100, "big", "small")` | One value where the test is passed, another where it isn't |
| `and(a > 1, b > 1)`, `or(…)`, `not(…)` | Excel's way to write `a > 1 and b > 1` |
| `round(price, 2)`, `floor`, `ceil`, `abs`, `sqrt`, `exp` | Numbers |
| `log10(a)`, `log(a)` | What Excel calls `LOG`, and the natural logarithm |
| `max(price, 5)`, `min(start, end)` | The larger or smaller in each row. For a whole column, write `price.max()` |
| `left(code, 3)`, `right(code, 2)`, `mid(code, 2, 3)`, `len(code)` | Part of a text, or how long it is |
| `upper(name)`, `lower(name)`, `trim(name)` | Capitals, small letters, no spaces too many |
| `isblank(price)`, `coalesce(price, 0)` | Is it blank? The first value that isn't |
| `year(day)`, `month(day)`, `day(day)` | Part of a date, as a number |

`=` compares, as `==` does, so `north = region = 'North'` gives true or false.
`<>` is not equal, and `^` is to the power of.

- **Tests.** What stands in `if`, `and`, `or` and `not` is a test, a column of
  true and false, or one of 1 and 0, or of -1 and 0. With text, a date or
  another number there the step stops. Write `paid = "Yes"` and not `paid`, and
  `a = 1 or a = 4` and not `a = 1 or 4`. A text that reads TRUE isn't true
  either: write `paid = "TRUE"` and not `paid = TRUE`.
- **Joining text.** `first & " " & last` joins texts, numbers and dates, and a
  blank adds nothing. A decimal is written with up to 15 digits, as in Excel.
  With `+` the answer is blank where one of the texts is. To join two columns
  of numbers, put a text between them: `a & "" & b`. Put what you join in
  brackets to compare it: `(house & flat) = "12a"`.
- **Quotes in a text.** Type the quote twice, as in Excel, or use the other
  kind of quotes around the text: `'O''Neil'` or `"O'Neil"`.
- **Blanks.** `max` and `min` skip them. A blank passes only `isblank` and *not
  equal*. A `not` round another comparison turns that round: `not (price > 10)`
  is true for a blank price, so write `price <= 10` to leave it out. In a column
  of true and false, a blank or true is true, a blank and false is false, and a
  test that is still open doesn't pass. For a blank cell, leave out the last
  value of `if` or write `None`. In Excel an empty cell equals `""`. Here it
  doesn't, so write `isblank(region)`. One case is older than that: with none
  of the functions, `=`, `<>` or `^` in the formula, a blank in a column of
  whole numbers with gaps doesn't pass `!=` or `not (n > 10)`. Write `<>` for
  `!=`.
- **Dates.** A formula doesn't add days to a date. The **Date Arithmetic** step
  does, and finds how far apart two dates are.
- **Long numbers.** Beside decimals, a whole number of more than 15 digits can
  lose the last ones. The step shows an amber triangle then. Write `id & ""` to
  keep all of them, as text.
- **Text in some rows and numbers in others**, as in `if(qty > 0, price, "none")`,
  makes a column of both. Each cell stays what it is, and the Log says so.
- **Rounding.** `round(2.5, 0)` gives 3, and `round(1.005, 2)` gives 1.01, as in
  Excel. `price.round(1)` still goes by pandas' rule, where a half goes to the
  even number.

All of this works in the **Query expression** of Filter Rows as well:
`left(code, 2) = "UK" and round(price, 0) > 10`.

**Upper and lower case.** Filter Rows and Conditional Column take `North` and
`north` as the same until you tick **Match case**. Join, Group By, Data
Quality Gate and colour rules tell them apart.

**TRUE and 1 in one column.** Filter Rows and Conditional Column keep them
apart. Group By, Pivot, Crosstab, Join and Duplicate Filter take them as the
same.

## Headings

- A heading `2025` is found whether the file holds it as a number or as text.
- A space before or after a heading doesn't count. Upper and lower case do,
  and the message suggests the heading you may have meant.
- In a list, put a heading with a comma in quotes: `region, "Net, GBP"`.
- In **Rename Columns**, and in **Rename axes** of the Plotly charts, put a
  heading that has a `=` in it or starts with `#` in backticks:
  `` `a=b` = Total ``. The column picker does it for you.
- Transpose makes headings out of a column. A whole number there gives `1001`,
  not `1001.0`, and a blank gives a name by its place, such as *Column2*.
- If two columns have the same name, a step that needs one of them stops and
  says which columns they are. Rename one where the table is made.

## The amber triangle

An amber triangle with a **!** in place of the green light means that the step
worked, but its result **leaves something out**: a date it couldn't read, a
cell that isn't a number. The steps below run as usual. You decide whether it
matters.

- Rest the pointer on the step to read what it left out, or select it and look
  in the **Inspector**.
- In the **Log** these lines have an amber ▲, and the end of the run says how
  many steps left something out.

The line says how many cells, in which column, with an example:

> 1 of 4 values in 'due' can't be read as dates and was left blank, such as
> 'TBC'.

Correct them where they come from, or carry on without them. Rows you filter
out yourself and cells that were blank before don't count.
