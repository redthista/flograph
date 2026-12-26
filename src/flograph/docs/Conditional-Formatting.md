# Conditional Formatting

A **Show Table** card paints itself from a plain-text list of rules — heatmaps,
data bars, traffic-light icons, highlighted cells and rows, per-column number
formats. Nothing is styled until you add a rule, and older projects open
exactly as they were.

Open **Show Table**'s Properties and write into the **Conditional formatting**
box, or press **Rules…** for a guided builder that reads and writes the same
text. The bundled **Open Example ▸ Conditional Formatting** flow shows every
rule type against one small table.

## The rule language

One rule per line. A blank line is skipped; `#` starts a comment — a whole
line, or trailing after a rule (`revenue scale green   # the money column`).
A rule is `columns  verb  argument`:

| verb | example | what it does |
| --- | --- | --- |
| `scale` | `revenue scale green` | 2- or 3-colour heatmap across the column's range |
| `bar` | `units bar blue` | in-cell data bar; a column with negatives splits from the centre |
| `icons` | `score icons traffic` | a 3-tier icon set (`traffic`, `arrows`, `check`), split at the column's thirds — add `reverse` to flip it |
| `iconmap` | `sla iconmap sla: ok=✓ green, breach=✗ red` | an icon per value; the glyph is any character or emoji, and a value may be a [[Conditional Formatting#value-patterns|pattern]] |
| `… => bg / fg / bold` | `score >= 90 => bg green, bold` | highlight the cell when the test passes |
| `… => row <colour>` | `status = fail => row red` | highlight the whole row |
| `icon` (in a `=>`) | `20* = 1 => icon ✓ green` | place one icon where the test passes |
| `iconmap` | `20* iconmap: 1=✓ green` | map a value to an icon — leave the source out to read the column it draws in |
| `colormap` | `status colormap: fail=red, ok=green` | map a value to a fill; the ink is worked out unless you give one |
| `autocolour` | `status autocolour` | every distinct value takes its own colour — nothing named in advance |
| `format` | `amount format $,.0f` | a Python / d3 number format for the column |
| `hide` | `hide helper_col` | keep a column in the data (a rule can still read it) but out of the view |
| `show` | `show region, revenue` | only these columns, in the order named |
| `tooltip` | `revenue tooltip note` | resting on the cell shows the matching value from another column |
| `only` | `units bar blue only` | draw the format **instead of** the value — Power BI's "bar only" / "icon only" |
| `width` | `revenue width 160` | a fixed column width in pixels (`width auto` gives the column back to the content) |
| `align` | `region align right` | `left`, `right` or `centre` — the header follows the column |
| `label` | `revenue label "Revenue (£)"` | the header text to show; the real column name is what every rule, sort and export still uses |
| `wrap` | `wrap` | let long text run onto more lines, growing the rows — the one rule that takes no columns |
| `sort` | `revenue sort desc` | the order the table *opens* in — on the card, in a tile and on paper |
| `total` | `total sum` · `price total average` | a total row — see [[Conditional Formatting#totals-and-groups|Totals and groups]] |
| `group` | `group region, product` | rows gathered under a header you can fold — see [[Conditional Formatting#totals-and-groups|Totals and groups]] |
| `on` (in a `=>`) | `profit < 0 => fg red, on totals` | draw on the total rows instead of (or as well as) the data rows |

Tests for a highlight: `> < >= <= = !=` (`==` and `<>` work too),
`between 10 and 20`, `contains`, `starts with`, `ends with`, `matches`
(regex), `is empty`, `is not empty`, `top N`, `bottom N`.
`=` and `!=` take a [[Conditional Formatting#value-patterns|pattern]] — `status = late* => bg red`.

A test goes by what a cell means, also when it is held as text: `> 1,000`
finds `£1,250`, `> 9:30` finds `10:15`, and `> 03/04/2026` reads the date in the
flow's date order. Write `50%`, not `50`, for a column that shows `12%`. A
code such as `007` is matched as you write it, and so are upper and lower
case. See
[[Numbers Dates and Blanks#How values are compared|how values are compared]].

A rule makes one test. For two, such as more than 1 and less than 3, put both
in a **Conditional Column** step and colour by the column it makes. When a
rule can't test a column, as with `amount > big`, the Log of the Show Table
says why.

**Best and worst.** `top 5` and `bottom 5` pick out the five largest and
smallest values of the whole column — or a share of it, `top 10%` — so a
product list shows its best and worst sellers without a Sort and a Filter:

    units top 5    => row green
    units bottom 5 => row red
    product if units top 3 => icon ★ amber

They are measured over the whole table, not the rows on screen, and a value
tied with the fifth is in too.

Colours are a preset — `green` `red` `amber` `blue` `grey` `purple` — or a
`#hex`. `bg` takes the preset as a dark fill that text reads on; `fg` (the
text colour) and an icon take it as a bright ink, so `profit < 0 => fg red`
is red text you can read on the dark grid. Scale presets: `green` `blue` `red` `red-green` `red-yellow-green`
`green-yellow-red` `diverging`. In the **Rules…** builder every colour box is
a swatch menu with a **Custom…** entry that opens the system colour picker.

A column name with a space just works (`unit price scale green`). Wrap it in
`"quotes"` if it contains a comma or reads like a keyword.

An `iconmap` glyph can be an emoji — `sla iconmap sla: breach=🔥, ok=✅` — and
the app hunts down a font that can draw it, so the same rules look the same on
Windows, macOS and Linux. If one still shows as a blank space, the machine has
no emoji font at all: install one (Noto Color Emoji, or Twemoji) and reopen the
project.

## Shaping the table

The same rule list sets the table's *layout*, not just its colours:

```
region    width 90
region    align centre
revenue   width 200
revenue   label "Revenue (£)"
note      width 240
wrap
revenue   sort desc
```

A `width` is an instruction, not a hint: the column is set to it and the
content stops having a vote, which is what makes a data bar or an icon
column read properly. `width auto` hands the column back to the auto-fit —
useful for exempting one column from a pattern rule like `FY* width 120`.

`align` beats the column's own habit (numbers right, text left), and the
header moves with it — as does a mark drawn *in place of* the value, so a
column of ticks can be lined up with the columns beside it (see
[[Conditional Formatting#showing-the-format-instead-of-the-value|showing the format instead of
the value]]). `label` changes only what is *printed* on the header:
rules, sorting, Ctrl+C and exports all still use the real column name, and
resting the cursor on the header shows it.

`wrap` is the one rule that names no columns. A row is as tall as its
tallest cell, so wrapping is a fact about the table however it is written —
pair it with a `width` on the column you want narrow. Rows grow as they are
scrolled into view, so it costs nothing on a long table.

`sort` names one column and a direction — `asc` / `desc` (or `up` / `down`,
or `a-z` / `z-a`) — and says what order the table is *first shown* in. Like
`wrap` it is a fact about the table rather than about a column, so a second
`sort` line replaces the first rather than adding a tie-break.

It is worth having as a rule rather than as a click because a click reaches
neither of the places that need it: a dashboard tile nobody clicks, and a
printed report, which has no header to click at all. Clicking a header
still wins on the card from then on — and the third click clears the sort
back to the table's own order rather than back to this one, because "clear"
means no sort. The default returns the next time the flow runs.

A sort by a rule or by a click puts dates, amounts, percentages and times held
as text in the order of what they mean, and dates such as 03/04/2026 in the
flow's date order. In a column with more than 200,000 different values, only
plain numbers are read. The rest goes by the alphabet.

**Show Table** and **Table Style** both offer it as **Sort by** with a
**Direction**, which is the same rule written for you; where both are set,
the dropdown wins. The row order of the `table` **output** is untouched
either way — sorting here is presentation, and **Sort** is the node that
reorders data.

Layout rules travel the `style` port and print in reports like every other
rule, so a table set up once looks the same on the canvas, on a dashboard
page and in the PDF.

## Row height

Rows are as tall as a line of text unless a rule says otherwise. **`height`**
says otherwise, in two places:

```
height 40                                  # every row 40px tall
status = late    => row #3a1e1e, height 48 # the rows a test picks
score  >= 90     => height 56              # a cell rule works too
```

On a line of its own it is **every row** — taller to give sparklines room,
or shorter (`height 16`) for a compact table of numbers. After `=>` it is
**the rows the test picks**, and it does not matter whether the rule
highlights a cell or the whole row: a row is one height across the table,
so either way the row grows. Where both apply, the picked rows take their
own height. It is pixels on the card, from 12 to 600, and `40px` is read the
same as `40`.

Because a row is one height, **`revenue height 40` is not a rule** — it
reads like a column's height and cannot be one, so it says so and points at
the two spellings that work.

A row is never cut shorter than what it carries: a mark placed `above` or
`below` a value, or a `tall` sparkline, still gets its line. A **sparkline**
standing in a cell, or beside a value, grows to fill the height it is given
— which makes `height` the way to get bigger sparklines.

On a **report page** the rows come out the same height. Qt's rich text has
no row height to set, so each cell of a tall row is given the padding that
makes it that tall; the text sits at the top of the extra room.

## Showing the format instead of the value

Add **`only`** to a `scale`, `bar`, `icons` or `iconmap` rule and the cell
draws the format on its own — no number, no text:

```
status  iconmap only sla: breach=🔥, ok=✅   # the icon is the column
units   bar blue only                       # a bar chart down a column
score   scale green only                    # a plain heatmap block
```

A mark standing in for the value is the cell's whole content, so it sits
where the column's [[Conditional Formatting#shaping-the-table|`align`]] rule puts it:

```
flag    iconmap only sla: breach=✗, ok=✓
flag    align right                         # the ticks line up on the right
```

Without an `align` it is centred, which is what it has always been. A
number column's automatic right-alignment is the dtype's doing rather than
a rule, and leaves the mark centred.

The value is only hidden, never lost: the column still **sorts** on it,
**Ctrl+C** still copies it, and an export still writes it. It works at
either end of the rule (`bar only blue`, `bar blue only`), a `by` clause and
all — and a highlight takes it as a style word, so `score < 0 => bg red,
only` blanks the failing cells and leaves the rest alone.

## Sparklines

A **sparkline** is a row's numbers drawn as a chart the size of a word —
twelve months of sales as one line, in the row they belong to. The numbers
are read **across the row**, from the columns named after `from`:

```
trend    spark from jan..dec                 # every column from jan to dec
trend    spark from q1, q2, q3, q4           # these four, in this order
trend    spark from sales_*                  # every numeric column matching
```

A **range** (`jan..dec`) takes the columns between its two ends in the
table's order, both ends included — reversed if you write it right to left.
A **pattern** takes the numeric columns it matches and never the column
the spark is drawn in, so `sales_total spark from sales_*` reads the months
and not the total. Text columns a pattern or range happens to cross are
left out; a column you name outright is always read.

### Where it goes

The column on the left of `spark` is where it is drawn, and what happens
depends on whether the table has it.

**A column the table doesn't have becomes one.** `trend spark from
jan..dec` adds a `trend` column with the spark standing in it on its own.
The column holds the row's **latest number** underneath, so sorting it
sorts by the most recent value and copying it copies that number. Place it
with `show`, name it with `label`, size it with `width` — it is a column
like any other.

**A column the table has keeps its value, and the spark sits beside it** —
the way an icon does. That is how a region's name gets its trend right
next to it:

```
region   spark area teal from jan..dec          # left of the name
region   spark right from jan..dec              # after it
region   spark below tall from jan..dec         # on a line of its own
revenue  spark in from jan..dec                 # instead of the value
```

`left` is the default beside a value; `right`, `above`, `below` and `in`
work as they do for [icons](#showing-the-format-instead-of-the-value).
Name a place on a **new** column and its latest number shows beside the
spark.

### The columns it reads

Leave the months showing, or say otherwise at the end of the line:

```
trend    spark from jan..dec hide        # the months are hidden
trend    spark from jan..dec replace     # hidden, and trend goes where they were
```

Hidden is a view, like `hide`: the months are still in the table leaving
the card, and every other rule can still read them.

### On total and group rows

A spark draws on the data rows only, unless the line ends in `totals`:

```
trend    spark from jan..dec totals          # every total and group row too
trend    spark from jan..dec hide totals     # …with the months hidden
trend    spark from jan..dec subtotals       # the groups, not the grand total
trend    spark from jan..dec groups          # a group's own row only
trend    spark from jan..dec grand           # the grand total only
```

In **Rules…** it is **Draw on**, on the Sparkline page. On a total row it
draws that row's months: the total the table prints
under each month where the months are totalled (`jan..dec total average`
makes it a line of averages), and their **sum** otherwise — worked out for
the spark alone, so a month that prints no total still has a point on the
line. A folded group's row keeps its spark, which is what makes a folded
table a table of trends.

### How it's drawn

Everything goes between `spark` and `from`, in any order:

| Word | What it does |
| --- | --- |
| `line` `area` `step` `bars` `winloss` `dots` | The kind. `line` is the default. `bars` grow from zero, so a negative hangs below; `winloss` shows only up or down. |
| `blue` `green` `red` `amber` `orange` `yellow` `purple` `teal` `pink` `grey` `white`, or `#hex` | The colour. |
| `negative red` | The colour of a bar below zero. |
| `first` `last` `high` `low` `ends` `points` | Marks. A dot on that point — or, on bars, that bar coloured. Each can take a colour of its own: `high green low red`. `points` marks every value. |
| `ref mean` `ref median` `ref 100` | A dashed reference line. |
| `shared` | One scale for the whole column. Without it each row is scaled to its own numbers, which shows every row's **shape** as clearly as it can; with it the lines can be compared by **height** too. |
| `smooth` | A curve through the points. It never rises above the highest point or dips below the lowest — at this size the height *is* the number. |
| `thick` | A heavier line and bigger dots. |
| `tall` | Twice the height — the row grows to fit. |
| `90px` | A fixed width. Beside a value a spark is 64px; standing alone it takes the column's width. |

```
trend    spark bars green negative red ref 0 from m01..m12
region   spark area teal smooth last high green low red right from 2024-*
change   spark winloss from wk_* replace
```

A **blank is a gap**, never a zero — a month nobody reported is not a
month that sold nothing — and a row with fewer than two numbers draws
nothing. Resting on a spark that stands on its own says what it drew:
where it started, where it ended, and its high and low, each with the
column it came from.

A spark prints on a **report page** as a picture, in colours darkened
enough to read on white, and in **Open in Browser** and exported HTML too.
In a [matrix](#a-matrix-rules-before-and-after-the-pivot) the columns the
pivot made are there to read: `trend spark from *` over a matrix of months
draws each row's months.

**Open Example ▸ Table Sparklines** is a worked flow: sparklines in columns
of their own, beside a value, on their own scale and on a shared one, with
row heights — on the canvas, a dashboard page and a report page.

## Pictures

A picture can go anywhere an icon goes — a logo beside a company's name, a
flag, a photo — as **base64 text**: a column of it, or one pasted into a
rule.

**A column of pictures.** `image` draws each value as the picture it is,
in place of the wall of text it was written as. With `from`, the picture
comes from another column and sits beside this one's value like an icon:

```
logo      image                                  # the column's own pictures
company   image from logo hide                   # the logo beside the name
company   image right 32px circle from logo      # after it, 32px, cut round
avatar    image circle on white 40px             # photos as round avatars
```

A value may be bare base64 (`iVBORw0KGgo…`), a `data:image/png;base64,…`
address, raw **SVG markup** (`<svg …>…</svg>`), or the bytes of a picture.
PNG, JPEG, GIF, WebP, BMP, ICO and SVG are all recognised from the bytes
themselves, so nothing has to say which it is. A cell whose value isn't a
picture shows its text as usual.

| Word | What it does |
| --- | --- |
| `left` `right` `above` `below` `in` | Where it goes. A column's own pictures go `in` place of the value; one from another column goes `left` of it. |
| `32px` | How tall it is drawn. Left out, a picture is as tall as its row — so a `height 48` line makes every picture bigger at once. A size taller than a line makes those rows taller. |
| `square` `rounded` `circle` | The shape it is cut to. A circle turns a square photo into an avatar. |
| `on white`, `on #1e1e1e` | A tile of that colour behind the picture, with the picture set in from its edge — for an icon drawn on a clear or plain ground. A tile is a rounded square unless a shape is named. |
| `only` | With `from`: the picture in place of this column's value. |
| `hide` | Put the picture column out of view. It is still read. |

**A picture pasted into a rule.** Anywhere a glyph is typed, base64 works
too, `data:` prefix or not:

```
status  iconmap circle: ok=iVBORw0KGgo…, late=iVBORw0KGgo… amber
status = late => icon iVBORw0KGgo… right 28px
```

A colour given to a pasted picture is its tile. In the Rules dialog you
don't need base64 at all: **paste a picture straight into an icon cell** of
the Icons page — a screenshot, an image copied from a browser, a picture
file copied in a file manager, or base64 / SVG markup — or **drop** a file
on it. It goes in shrunk to icon size (128 pixels on its longer side, so a
screenshot costs the flow a few KB, not megabytes) and stored in the rule,
so the flow carries it wherever it goes; an SVG is kept as it is. The cell
shows a preview, the rule text shows it as `‹picture · 2 KB›`, and **Picture
shape** cuts every pasted picture to a shape. The **Pictures** page makes an
`image` rule.

Pictures reach a dashboard tile, print on a **report page** — tile and shape
included — and appear in **Open in Browser** and exported HTML.

**Open Example ▸ Table Pictures** is a worked flow: logos beside names,
owner photos cut to circles, SVG badges, pasted icons in an icon map and
pictures on tiles — on the canvas, a dashboard page and a report page.

## Totals and groups

A total row is a row the table does not have, laid out among the rows it
does. The quick way is Show Table's **Total row** dropdown — `sum`,
`average`, `median`, `min`, `max`, `range`, `count` (cells with a value),
`rows` (blanks included), `distinct`, `std`, `variance`, `first`, `last` or
`mode` — which totals every number column, with **Total row at** (bottom,
top or both) and **Total label** beside it. In a table of more than 5,000 rows,
the total of a column of text can be blank for a moment. The rules box says the
same thing, and says more:

```
total sum                     # every number column, summed
total sum top "Grand total"   # …at the top, and called that
total average both            # top and bottom
price     total average       # one column totalled differently
region    total "All regions" # a column that says something instead
id        total none          # and one left blank
```

The dropdown comes first and the box refines it, a later line winning for
the columns it names — so "sum" in the dropdown and `price total average`
in the box sums everything but price.

Amounts held as text can't be added up. The cell stays blank and the Log names
the column: put a **Convert Types** step in front of the Show Table. The same
goes for a `min` or `max` that the alphabet has wrong, such as 95 over 320. The
other totals of the column are still shown. Counting works on any text, and
`min` and `max` of dates held as text go by the date. A true/false column has a
total only if you name it.

A total in the column's own units (a
sum, an average, a min) takes the column's `format`; a count does not, so
a money column's count never prints as `$12`.

**A total is left alone by the other rules.** It is always the biggest
number, so a heatmap it joined would go flat and `revenue > 1000 => bg red`
would always light it. It is not sorted either: clicking a header moves the
data rows and the totals stay where they are. To colour or mark a total by
its own value, aim a highlight at it with `on`:

```
profit < 0 => fg red, icon ▼ red, on totals    # every total row
profit > 0 => fg green, on total               # the grand total only
margin < 0.1 => bg amber, on subtotals         # the groups' subtotals
status = late => bg red, on all                # data rows and totals
total => bg #2a3550, bold                      # a whole kind of row
subtotal => fg #9aa0a6
```

`on` takes `totals` (every total row), `total` (the grand total), `subtotals`
(a group's row and the row under it), `groups` (group rows only), `data`
and `all`. In **Rules…** it is **Draw on**, on the Highlight page, beside
**Text colour**.

### Grouped rows

Set **Show as** to *grouped* and pick **Group by**: rows that share a value
gather under a header row showing the value and how many rows it holds.
Click a group's row, or its row number, to fold it; right-click the table
for **Expand All Groups** / **Collapse All Groups**. Several columns nest,
outermost first, and the grouping columns move into a group column of their
own at the front.

```
group region, product          # the rules-box spelling
group region closed            # start folded: open / closed / first
subtotal below                 # above (on the group's row) / below / both / none
subtotal both "Subtotal"       # …and what follows a group's name
```

Groups come in the order their first row appears, so sorting by a number
puts the group holding the biggest row first, and the rows within each
group are sorted too. Folding is a way of looking: a re-run keeps what you
folded, the table port carries every row, and **Groups start** says how a
freshly-opened table looks. A matrix is already grouped, so *grouped* and
*matrix* are two different **Show as** choices; a matrix still takes a
**Total row**, and its total is worked out from the rows behind each column,
not from the cells — the average of a mean matrix is the mean of its rows.

### Totals in the output

The totals are a way of *looking* at the table, so the table port carries
the rows that arrived. Tick **Totals in output** to write them in: a total
row indexed by its label, and — grouped — the groups in order with a
"North Total" row under each (a spreadsheet's Subtotal command writes the
same). A Show Table fed that table still totals it correctly: the style it
receives says which rows were written in, and they are taken back out before
the card lays out its own.

The totals print on a report page and in a dashboard tile exactly as on the
card, folded groups included.

## Column headings

Rows gather into groups you can fold; columns gather under **headings**
you can fold the same way. A heading is a line naming its columns:

```
jan, feb, mar   heading "Q1"               # three columns under one heading
apr, may, jun   heading "Q2" folded        # …starting folded
jul, aug, sep   heading "2024 › Q3"        # › nests: 2024 above Q3
```

The headings sit in rows above the column names, one row per level, each
spanning its columns; a column no heading covers runs the full height, as a
merged cell does in a spreadsheet. A heading's columns are gathered where
the first of them stood. `2024 > Q3` nests too (with spaces round the `>`,
so a heading can still say `>90 days`), and a column belongs to the last
heading that names it.

**Click a heading to fold it.** It folds to one column, always — what that
column holds is up to you:

```
jan, feb, mar  heading "Q1" sum            # the three added up, row by row
jan, feb, mar  heading "Q1" average        # any of the total row's words
heading "Q1" keep q1_total                 # a column the table already has
heading "2024" folded                      # set a heading already named
headings folded sum                        # every heading, at once
```

* Nothing more said: a narrow column headed `⋯`, there to be clicked open
  again.
* An aggregation — `sum`, `average`, `median`, `min`, `max`, `range`,
  `count`, `rows`, `distinct`, `std`, `variance`, `first`, `last`, `mode`:
  a **summary** worked out across each row of the columns it folds. It is
  headed by the aggregation and named after the heading, so a rule reaches
  it by that name (`Q1 scale green`), it sorts, and a **Total row** totals
  it like any column. If one of its columns holds amounts as text, the summary
  stays blank, because it would be too low without that column.
* `keep <column>`: that column alone. It is one of the heading's columns
  while the heading is open, and a heading above it does not count it
  twice — `2024 sum` adds up the months, not the months and the quarter
  totals the data came with.

Right-click the table for **Expand All Column Headings** / **Collapse All
Column Headings**; a re-run keeps what you folded. In **Rules…** the
**Column headings** page writes and reopens all three kinds of line — pick
the columns, name the heading, and choose what it folds to and how it
starts. *As set elsewhere* writes neither word, so that another line for the
same heading, or the one for every heading, decides. Like everything here the
headings are a view: the table leaving the `table` port has its columns in
their own order and no summary columns in it. They print on a report page
and a dashboard tile as they look on the card when it opens — a report has
nothing to click.

## Order of application

Rules compose **top to bottom, and a later line wins** any attribute it sets —
including a single-cell highlight beating an earlier whole-row one. So a
`=> bg green` line placed below a `=> row red` line turns that one cell green
on an otherwise-red row. Several rules can target the same column (a data bar
*and* an icon, say).

## Mapping a value

Three near-identical `=>` lines, one per value, is the long way round:

```
status    colormap: breach=red, watch=amber, ok=green
sla       iconmap: 1=✓ green, 0=✗ red
```

`colormap` fills the cell and picks readable ink for it; give a second
colour (`ok=green white`) to choose the ink yourself. `iconmap` places a
glyph. Both take `only` to draw the format *instead of* the value —
`status colormap only: fail=red` is a status block with no word in it. A
value on the left of an `=` may be a [[Conditional Formatting#value-patterns|pattern]]
(`late*=red`), so one line can stand for a family of values.

**Leave the source column out** — nothing before the colon — and each
column the rule draws in reads *its own* value. That is the only spelling
that means anything under a [[Conditional Formatting#column-patterns|pattern]]: `20* iconmap:
1=✓ green` ticks each year column on its own numbers, where naming one
source column would paint that column's answer into all of them. Name a
source (`product colormap severity: high=red`) when the decision really
does come from somewhere else.

For a single flag rather than a whole map, a highlight can place an icon:

```
20*    = 1 => icon ✓ green
```

An icon goes in a cell, so it cannot be combined with `row` — name the
columns on the left instead.

### Icon size

Add a size in pixels to any icon rule — a glyph, an emoji or a pasted
picture — and it is drawn that tall. A row grows to fit a big icon on its
own, so there is no `height` line to add:

```
owner  = Alice => icon ✓ green 24px
amount > 1000  => icon ▲ green right 20px
tags   iconmap all 26px: *fix*=🔧, *test*=🧪, *late*=🔥
score  icons traffic 22px
```

Left out, a glyph is set at the table's text size. The size is card
pixels; a report prints it at the same size. In the rule builder it is
**Icon size**, on the Icons page and beside a highlight's icon.

## Colouring by category, with nothing named

A `colormap` has to be written out, so it can only colour values somebody
has already seen. When the point is that you *haven't* — a status column
from a system that invents new ones, a site list that grows — point
`autocolour` at the column instead:

```
status    autocolour                 # a lozenge each, from the default palette
owner     autocolour vivid           # one of the chart palettes
region    autocolour earth fill      # flood the cell instead
product   autocolour cool text       # colour the text and nothing else
product   autocolour by severity     # categories read from another column
```

Every distinct value in the column gets its own colour. The palettes are
the same ones `Visual Style` and `Plotly Style` offer — `mixed` (the
default), `cool`, `warm`, `vivid`, `earth`, `grey` — so a table
auto-coloured beside a chart of the same categories reads as one picture.

Three things worth knowing:

**The colours are handed out in sorted order**, not in the order the
values turn up. A new row arriving at the top would otherwise repaint the
whole column, and a colour you cannot learn is worth less than one nobody
picked. Add a category in the middle of the alphabet and only the ones
after it shift.

**A pill is the default**, because that is the shape a category wants: a
lozenge round each value, rather than a column flooded with one of eight
saturated chart colours. `fill` and `text` ask for the other two, and
`text` colours are lifted until they are readable against the card —
several palette colours are darker than the grid, since they were built to
be grounds with text on top rather than the text itself.

**More values than the palette has colours and it wraps.** That is honest
rather than good: a column of two hundred categories cannot be told apart
by colour whatever anyone does. If that is the column, it probably wants a
`scale` or a `sort`, not a colour per value.

## Deciding on another column

A `scale`, `bar` or `icons` rule can take its deciding value from a **different
column** with a trailing `by` (or `from`) clause. The style still lands in the
columns on the left; the named column's own min / max / thirds drive it:

```
product   scale green by revenue      # shade the Product label by its revenue
product   bar blue    by units        # bar length reads units, drawn in Product
product   icons traffic by score
```

A highlight tests another column with an `if` (or `when`) clause:

```
product   if revenue < 0   => bg red         # flag the Product cell
product   if status = closed => row grey      # whole row, tested on status
```

Name the helper column in a `hide` line to keep it out of the view.

## Choosing the columns, and their order

`hide` is subtractive — name what to lose. `show` is the other half: name
what to **keep**, and they appear **in the order you named them**.

```
hide sla                            # drop one helper column
show region, revenue, product       # only these three, in that order
show 20*                            # every year column and nothing else
show region, revenue
hide revenue                        # keep-list first, then hide from it
```

The order is the point as much as the choice is: a `show` line is the only
way to reorder a table's columns without a **Select Columns** node in front
of it. Name none of them — the usual case — and every column shows, in the
table's own order.

Both are a **view**. The frame leaving the card's `table` port is the one
that arrived, every column of it, in its original order, because a Show
Table is a way of *looking* at a table rather than a way of changing one.
Put a **Select Columns** node upstream when the data itself should change
shape.

Naming a column the table does not have is reported on the Show Table
rather than leaving a gap where it would have been.

## Column patterns

A column entry containing `*` or `?` is a glob that selects **every matching
column** (case-sensitive):

```
FY*        scale green        # every fiscal-year column, one rule
*_qty      bar blue
hide _tmp_*                   # every scratch column
```

A pattern that matches nothing is reported on the Show Table, next to the data.

## Value patterns

The same wildcards work on the **value** side, wherever a rule compares what
is written with what is in the cell — the `=` and `!=` tests, and the keys of
an `iconmap` or `colormap`:

```
status  = late*        => bg red      # late-1, late-2, late whatever
code    != A?          => fg grey     # anything but A1, A2, AB …
ref     = [0-9]*       => bold        # starting with a digit

status  colormap: late*=red, on hold=amber, ok=green
code    iconmap: A*=▲ red, B*=■ amber, "10*"=★ green
```

`*` is any run of characters, `?` is any one, `[abc]` is one of a set.
Matching is **case-sensitive**, the same as a column pattern — `late*` does
not catch `LATE`.

Only `=` and `!=` read a pattern. `contains`, `starts with` and `ends with`
are already partial matches and take the text as typed, and `matches` is a
full regular expression, which is where to go for anything a glob cannot say.

A value that genuinely contains a `*`, `?` or `[` goes in `"quotes"`, which
means those characters and nothing else. That is the same quoting a column
name uses when it contains a comma or reads like a keyword.

In a map, a value named outright beats a pattern, and among patterns the
first line that matches wins — so an exception can be written above or below
the `*` rule that would otherwise catch it:

```
severity  colormap: critical=#7f1d1d, c*=red, w*=amber
```

An `iconmap` can give **every** match instead of the first: write `all`
among its other words (`first` is the default, and may be written too).
Each key that catches the value adds its icon, side by side, in the order
the keys are written — so a cell reading `fix, test` gets both marks:

```
tags    iconmap all: *fix*=🔧, *test*=🧪 green, *late*=🔥
tags    iconmap all right: *fix*=🔧, *test*=🧪     # after the value instead
```

Add `gap N` to set the space between the icons, in pixels on the card —
`gap 0` sets them touching, and the ordinary spacing is 4. It is the space
*between* icons; the one between the icons and the value stays as it is:

```
tags    iconmap all gap 0: *fix*=🔧, *test*=🧪, *late*=🔥
tags    iconmap all gap 10: *fix*=🔧, *test*=🧪, *late*=🔥
```

On a report's web page the gap is exact; on paper it is the nearest run of
spaces, since a printed table cannot be told a margin.

Two keys that hand over the same icon and colour give it once. In the rule
builder it is **show every matching icon** under the value table, with
**Gap between icons** beside it. A
[matrix](#a-matrix-rules-before-and-after-the-pivot) cell still takes one key, the first listed, because a
cell built from several rows already has to choose.

## A note that explains a cell

Some numbers need a sentence, and giving that sentence a column of its own
makes the table worse. `tooltip` puts it on the cell instead:

```
revenue   tooltip note          # rest on a revenue cell, read the note
revenue   tip note              # the short spelling
revenue   tooltip by note       # the `by` clause, if that is the habit
```

Every row reads its own note. A blank note is no note — the cell says
nothing rather than showing an empty popup.

The note column **keeps showing** unless you also hide it:

```
revenue   tooltip note
hide note
```

That is deliberate. A note column usually is a helper, but `hide` already
says so out loud, and a rule that quietly removed a column it never
mentioned is the sort of kindness people then have to work out how to
undo.

On a **report page** the note becomes the cell's `title`, so it is there
when the page is opened in a browser or exported as HTML. On paper it
prints as nothing, which is the honest answer — paper has no hover.

If the column is genuinely a keyword to you — a table with a column
actually called `tip` — quote it: `"tip" scale green`.

## Reading a value that did not fit

A column is fitted to its content and then clamped, so a long value is cut
short with an ellipsis. Hover it and the whole value appears — no rule, no
setting, and only on the cells that were actually cut. A cell you can read
in full says nothing, because a tooltip on every cell is what stops anyone
reading the ones that matter.

It counts what the formatting took: a cell carrying a mark beside its value,
or wearing a lozenge, has less room for text and so is cut sooner. A cell
whose value has been *replaced* — `only`, or a decoration placed `in` —
offers nothing, since its value was not shortened, it was deliberately not
shown. A `wrap`ping table offers nothing either: wrapping exists so that
nothing is cut.

**A cell can have both** — a note, and a value too wide for its column.
There is one tooltip, so it shows both: the note first, because that is
the thing somebody deliberately wrote, then the full value quoted
underneath. Showing either alone would lose the other, and losing the
value would put the papercut back on exactly the cells someone cared
enough to annotate.

## A matrix: rules before and after the pivot

Set a Show Table's **Show as** to *matrix* and it pivots the table itself:
**Rows** down the side, **Columns** across the top, **Values** in the
cells, combined by **Aggregation**. No Pivot node in front of it, and every
rule still applies.

What makes it worth having is that a rule can read the rows **before** the
pivot. A table that used to need a checker column beside every value, only
there to feed an icon, becomes one long table and one line:

```
# metric | quarter | value | status | note        (one row per metric and quarter)
value   iconmap status: breach=✗ red, watch=! amber, ok=✓ green
value   tooltip note
value   if status = breach => bold
```

Each cell gets what its own rows decide. The column a rule reads (`status`,
`note`) doesn't need to be in the matrix, and isn't; it is carried along
with the values, hidden. Where several rows build one cell:

| rule | the cell gets |
| --- | --- |
| a highlight (`if status = breach`) | the style, if **any** of its rows passes |
| a map (`iconmap`, `colormap`) | the value **listed first** in the map — write the worst first |
| a note (`tooltip`) | every row's note, each once |
| `scale` / `bar` / `icons` `by` a column | that column, aggregated like the values |

A rule about the value alone — `value > 90 => bg green`, `value scale
green` — is about each **cell**, so it tests the aggregated number. A
`scale`, `bar` or icon set is then measured across the **whole matrix**,
the way a heatmap of a pivot is read, rather than one column at a time.
Rules naming the row columns (`region bold`) work as they always did.

The columns are the combinations that occur in your rows. With **Columns**
`year, quarter` and no rows for the last quarter of 2026, there is no column
for it. Amounts held as text stop the matrix, with a button that puts Convert
Types in front.

Some things have nowhere to go in a matrix, and are left out with a note in
the log saying so: a rule drawing in a column the pivot used up (`status
colormap …` — carry it through the value instead), a `sort` or `label` on
the value (there is a column per quarter now), and `autocolour` by another
column, whose colours are picked per column and wouldn't agree across the
matrix. The table leaving the `table` port is the matrix, with the carried
columns in it.

**A matrix gets its column headings.** Pivot on two columns (**Columns**
`year, quarter`), or several **Values**, and the levels become
[column headings](#column-headings): `2024` over `Q1 Q2 Q3 Q4`, rather than
columns called `2024_Q1`. Fold a year and it shows the year worked out the
way the matrix was — the aggregation over the **rows** beneath it, so a
folded year of a mean matrix is the mean of that year's rows, not the mean
of its four quarters. Set **Column headings** to *flat* for the joined
names instead.

**Empty cells.** Where a row and a column never meet — no Latency figure
for Q2 — the cell has no value and shows a grey *NaN*. Set **Missing
values** to *blank* to leave it empty, or *—* for a dash. It works on any
Show Table, not only a matrix, and changes only what the card draws: the
table leaving the node still holds the cell as missing, and a report page
leaves it blank whichever you pick.

## Sharing one look across tables

The rules a Show Table applies come out on its **style** output, and a Show
Table also *accepts* a **style** input — so one table's formatting wires
straight into another. The **Table Style** node (Viz) is a bare rules holder
with no data input, for a look shared across several tables. An incoming style
is the base; the receiving card's own rule box layers on top.

Errors — a bad line, a column the table lacks, a pattern that matches nothing —
are always reported on the **Show Table** that *applies* the style, never where
it was typed.

## Where it works

Conditional formatting applies to the **Show Table** card and to table tiles on
a [[Dashboards and Reports|dashboard]]. It is skipped above 200,000 rows (the
per-cell pass is Python-level and nobody heatmaps a million rows). The **Table**
grid and **Plotly Table** have their own, separate styling.

`sort` is the exception to the row cap: it is one vectorised sort rather
than a per-cell pass, so it still applies to a table too big to heatmap.
