# Nodes and the Library

## The library dock

The **Node Library** dock (left) lists every node type by category. Type in
the search box to filter, or press **Tab** on the canvas for the same search
as a popup.

You needn't know what a node is called. Type what you would call it, or what
you want done: `vlookup` finds **Join**, `remove duplicates` finds
**Duplicate Row Filter**, `if` finds **Conditional Column**. The word a node
was found by stands beside its name. Nodes that have what you typed in their
own name come first, and `fr` or `filtr` is enough for **Filter Rows**.

When nothing matches, the search says so. It then lists the nearest, in case
of a typing slip (`vlokup`) or a whole sentence (`read all csv files in a
folder`), under **Nothing matches “…”. The nearest:**. If a node matches but
can't take the wire you dropped, it says that too. Nodes of your own and nodes
from a pack are found by their name and category.

Right-click a node ▸ **Add to Favorites** (or **Ctrl+Shift+F** on a selected
row) pins it in a **★ Favorites** section at the top. In the Tab popup your
favorites come first too, and once you type, first among nodes that match
equally well. The star button beside the search box narrows the tree to
favorites only. Favorites persist per machine.

## The Properties panel

Select a node and its settings show in **Properties**. One line at the top
says what the node does; **ⓘ** opens the whole description and the node's
version.

- **Sections.** Big nodes group their settings under headings: click one to
  fold it, use the **⇊ / ⇈** buttons beside the search box (or right-click) to expand or collapse them all.
  Each node type remembers which sections you left open. While you scroll
  through a long section its heading stays pinned at the top, and clicking
  it there folds the section.
- **Search.** Type in **Search properties** (**Ctrl+F** in the panel) to
  show only the settings that match — by label, by the setting's own name,
  by its hint, its choices or its section. Picking another node clears
  the search, so its settings all show.
- **Changed.** A setting you've changed from its default has a **bold**
  label, and a section's heading counts them. The **Changed** button shows
  only those — "what did I set on this chart?"
- **Reset.** Right-click a setting ▸ **Reset to Default**, or a heading ▸
  **Reset … to Defaults** for the whole section. Each is one undo step.
- **Scrolling.** The mouse wheel over a closed drop-down or a number box
  scrolls the panel rather than changing the setting, so scrolling down a
  long list never edits one on the way past. **Settings ▸ General ▸
  Scrolling over a setting** turns wheel-to-change back on.

## The standard library

**Input** — Slider, Between Slider, Number, Text, Date, Toggle, Choice and
Input Panel. **User Form** collects a typed record when submitted; **Form
from Table** writes a matching field schema from a DataFrame. You *set*
these rather than compute them; see [[Input Controls]] and
[[Dashboards and Reports]].

**IO** — **Read File** reads CSV, Excel, JSON/JSONL, Parquet and SQLite
through one node: pick the **Format** (or leave it *auto*) and the **Engine**
(*polars* parses in Rust and releases the GIL, so several readers genuinely
run at once). The single-format Read nodes are still there, as are Write
CSV/Excel/Parquet/JSON/SQLite and **Write Text**, and **Save Report** writes
a report page to HTML or PDF whenever the flow runs, by itself too if you
[[Scheduled Flows|schedule]] it. **Write Parquet** with **Partition by**
filled in makes a folder for each value, such as each month; a run replaces
the folders for the values in its table and leaves the others as they are.
With pyarrow, **Read Parquet** can read the top folder as one table. If some
rows have a blank partition value, they come back with that cell blank.
**Write Icon** turns any
picture into a Windows .ico with every size from 16 to 256 pixels. **Read … (Folder)** reads a
directory as one stacked table; **Watch Folder** hands on only the files
that arrived since its last run, and can wait for one to turn up (a file
counts as seen once every step below has finished, and two runs at the same
time never get the same one, see [[Running Headless]]);
**Read PDF** turns documents into a table,
one row per page. **Table** is a real spreadsheet you edit on the canvas,
with formulas, an Excel-style ribbon, dropdown lists, freeze panes and edits
held until you Submit — see [[The Table Spreadsheet]].

- A CSV file read with **Encoding** left blank is taken as UTF-8, or else as
  Unicode (UTF-16) or Windows text. The Log says so if it wasn't UTF-8. If the
  file isn't in the encoding you name, the step stops with "this isn't utf-8
  text". Clear **Encoding** to have it worked out.
- If every row of a CSV file has one value more than there are headings, the
  values keep their places and the extra column is called *Unnamed: 2*, or
  whatever its number is, with an amber triangle. A first column that only
  counts 1, 2, 3, or holds the row names that R writes, is taken as row names
  and not as a column. The Log says so. To keep it, give it a heading in the
  file. For R's names in a folder of files, set **Index column** to 0 instead.
- **Write CSV** with **If file exists** set to *append* puts the values under
  the file's own headings, in whatever order your columns are. A title may
  stand above the headings, which are looked for in the first 20 lines. If the
  columns aren't the same it stops and writes nothing. For a file without
  headings turn **Write header** off, and the rows are added in the order your
  columns have. The step does that by itself, and says so in the Log, if your
  columns only have the numbers 0, 1, 2 for headings, or if the first line of
  the file holds a number or a date and none of your headings does. A year such
  as 2024 may be a heading, so there it stops. Rows can be added to a
  compressed `.csv.gz`, `.csv.bz2` or `.csv.xz`, but not to a `.zip` or `.tar`.
- **Several branches can write to one file:** Write CSV and Write Text with
  *append*, Write Excel with *add sheet* and Write SQLite take turns with it.
  Which branch comes first can differ from run to run. To fix the order, wire the steps'
  flow pins one after another.
- **Write Excel** and **Write Excel (Sheets)** write text as text, also if it
  begins with `=`. Tick **Text that begins with = is a formula** for a column of
  formulas. Excel keeps 15 digits of a number, so a column of whole numbers with
  a longer one, such as account numbers, goes in as text and in full. Excel
  doesn't add up text: divide very large measurements first, for example to
  millions, and they stay numbers. If the step fails or you stop it, the
  workbook that was there stays as it was.
- **Codes in a workbook:** a column with a code typed as text in it, such as
  `007` or `1E5`, stays text in every Excel step, and the Log says so. Other
  text that looks like a number, such as `1234`, is taken for a number by Read
  Excel, unless **Column types** says otherwise. Read Excel (Folder) keeps all
  text cells as text, `NA` too.
- **SQL Write** set to *upsert* stops if a row has nothing in a key column. A
  database never counts a blank key as a match, so that row would be added
  again on every run.
- **HTTP Request** doesn't send a POST or PATCH again if it may have arrived,
  so that no order is placed twice. It tries again only after a 429 or 503, or
  when there was no connection.
- **Dates in a JSON file** are often a count of seconds or milliseconds since
  1970. Read JSON and Read File work out which from its size, and the Log says
  what they took it for.
- **A separator of several characters** in a CSV file, such as `||`, works, but
  quotes round a value are not taken off then.

**Connect** — SQL Query and SQL Write (any database SQLAlchemy reaches),
DuckDB SQL (files named in its **Files** box are read again when they change,
a path written in the SQL isn't noticed), HTTP Request and REST Paginate, and
the **Dataiku** trio:
**Dataiku Source** (read a DSS dataset, run SQL on a DSS connection, list a
project's objects, or download a managed-folder file), **Dataiku Upload**
(replace a file in a DSS flow — overwrite one path in a managed folder, or
add to an uploaded-files dataset — then pass the table on), and **Dataiku
Action** (run a scenario, build a dataset or folder, or set a project
variable, on an order edge after the upload). Each Dataiku node has one
**Operation** dropdown that shows only the fields that operation needs; leave
**API key** blank to read `$DKU_API_KEY`. Needs `dataiku-api-client`. A CSV,
JSON or Parquet file that Dataiku Source downloads is read as the same file
would be from your disk.

**Transform** — Select Columns, Filter Rows, Sort, Join, Group By,
AsOf Join (match on the nearest timestamp), Expression (new columns by formula:
sums, `if`, `round`, joining text), Concatenate,
Missing Values, Duplicate Row Filter, Rename
Columns, Pivot, Unpivot, Row Sampling, Convert Types, String Manipulation,
Statistics, Data Profile, Numeric Binning (fixed-width, quantile or
hand-named buckets), Crosstab (a two-way frequency matrix), Period
Comparison (prior period / year-ago deltas and change), Cohort Analysis
(first-seen cohorts and the retention matrix). What they do with numbers held
as text, dates such as 03/04/2026 and blank cells is in
[[Numbers Dates and Blanks|Numbers, Dates and Blanks]].

**Group By** gives one row for each group. **Results** says what to work out,
a line to each: a name, a calculation and a column.

```
Revenue = sum of amount
Orders = rows
Average price = mean of unit price
Customers = distinct count of customer
First order = min of day
```

The calculations are `sum`, `mean`, `median`, `min`, `max`, `std`, `count`,
`distinct count`, `first` and `last`. `rows` is the number of rows and takes
no column; `count` is the cells of a column that have something in them.
`first` and `last` go by the order of the rows and pass over blank cells. The
column is all that follows "of", with its spaces and commas. A name or a
heading that has an `=` in it goes in backticks: `` sum of `a = b` ``. Without
a name the heading is the line itself, such as *sum of amount*. A line that
starts with `#` is a note.

**Set Up Results…** under the box shows the same lines as a grid, where you
choose the calculation and the column in each row. It writes what you would
type, as one undo step, and leaves notes and lines it can't read as they are.

While **Results** has text in it, **Aggregation** and **Value columns** are
out of sight and play no part. Empty the box and they are back, with what
they were set to: one calculation for all the value columns.

A flograph older than 0.1.32 doesn't know **Results** and works out the one
**Aggregation** instead, which gives other figures. Update every PC that runs
the flow.

Pivot and Crosstab put their rows and columns in the order in which the names
first appear in the table, until you set the order to *sorted*. With several
fields in a Pivot, the first one groups the others.

**ML** — Train/Test Split, Feature Scaler, One-Hot Encode, Label Encode,
Correlation Matrix, Train Model, Predict, Model Evaluation, Cross-Validation,
K-Means Clustering, Outlier Detection. A trained model, a fitted scaler or an
encoder flows on like any other value — wire it into a second node and the
test rows are treated exactly as the training rows were. A typical chain:
Train/Test Split → One-Hot Encode / Feature Scaler → Train Model on
**train**, then Predict and Model Evaluation on **test**. Fitting a model
needs scikit-learn (Manage Packages); the rest don't. With no columns named,
these steps use the columns of numbers. K-Means, Outlier Detection, Train
Model and Cross-Validation then count true/false columns as 1 and 0.
Correlation Matrix and Feature Scaler do so only if you name them. If the
target holds amounts as text, such as `9.50`, Train Model and Cross-Validation
stop, with the button to convert them. To take the values as classes instead,
set **Task** to *classification*. **File ▸ Open Example ▸ 38 Machine learning**
walks through all of it as a tutorial.

**Viz** — Show Table, Show Plot (matplotlib), Show Plotly (an interactive
plotly.js chart on the canvas, in any of the 28 Plotly Express chart types),
Plotly Style, Plotly Table, Show Web View (anything that produces HTML —
folium, altair, bokeh, your own template), Card (a KPI number), Chart per
Value, Gantt Chart (a project plan that works its own dates out), Image, PDF
Viewer, Report. Any web-view node has **Open in Browser** on its right-click
menu. For dashboards: Sparkline Card, Goal Card (against a target or last
year), Status Light (green / amber / red), Alert List (a "needs attention"
tray — put a Filter Rows in front) and Plain-English Summary (the number as
a sentence). In a table, `top 5` / `bottom 5` rules pick out the best and
worst rows — see [[Conditional-Formatting]].

**Util** — Constant, Reroute, Note, Action Button, Page Links, Goto, From,
Variables, As-of Stamp.

**Automation** — Notify, Shell Command, Wait for File (asked again on Run once
a newer file matches), File Operations
(copy, move, rename, zip or delete; **Dry run** to check first), and
**Draft Emails**, which opens one new email per row of a table (to, cc, bcc,
subject, body) in your default email app for you to read and send — see
example 43.

**Scripting** — Python Script, **Run Flow** and **Flow Output** for running a
child project and returning a named value (again whenever the child, or a file
it read, has changed) or for running it once for each row of a table, such as
[[Running Headless#One run for each row|one report for each customer]] (examples
46 and 47), plus Node Template and Control
Template to fork when writing your own.

## Every node is Python

Double-click any node to read or fork its code in the built-in editor —
syntax highlighting, jedi completion, find/replace, error markers on the
failing line. There is no privileged built-in tier: the Group By node is a
file you can open and change. **[[Writing a Node]]** is the full contract —
the `NODE` dict, every param type, the `run` context, cards, and where node
files live.

## Packages

**Tools ▸ Manage Packages** installs, upgrades and uninstalls pip packages in
flograph's own environment. Nodes run in-process, so a new install is
importable from `run()` immediately — no restart. flograph's own core
dependencies are protected from uninstall. To install a package from a file, type
its full path.

**A private index.** Settings ▸ Packages takes an **Index URL** — a JFrog,
Artifactory, Nexus or devpi mirror's `simple/` address — and any **Trusted
hosts**, for a mirror with an internal certificate. Left blank, pip's own
settings are used (`pip.conf`, `PIP_INDEX_URL`), and flograph hands the same
index to `uv` when uv is the installer, because uv doesn't read pip's
settings. Manage Packages says which index an install will use and where
that came from, and the update check asks the same one.

**An index that needs a login.** Only with a private index set does any
of this appear; installing from PyPI never asks for anything. When the
index asks for a user name and password, as JFrog and Artifactory usually
do, Manage Packages stops the install and opens a **Sign In** window. Sign
in and the install runs again. You can also sign in ahead of time with
**Sign In…** beside the index line.

**Use a token rather than your password.** The **Password or token** box
takes either, but a token is the better choice. It opens only JFrog, not
everything your password does. It can be revoked without changing your
password. And a wrong one can't lock your Windows account the way repeated
wrong passwords can, when JFrog signs in through the company directory.
In JFrog, open **Edit Profile** and choose **Generate an Identity Token**
(or use a reference token your administrator gives you). Put your JFrog
user name in **User name** and paste the token below it. JFrog's older
**API keys** work the same way, where your JFrog still has them, but JFrog
has retired them and newer versions can't create them.

How the password is kept safe:

- It is kept in memory until flograph closes, one per index, and never
  written to settings or to disk. **Sign Out** forgets it.
- It goes to pip or uv in their environment, which only your own account
  can read. It is never put on their command line, which other programs,
  and the security software many companies run, can see and record.
- The log shows it as `****`.
- The Sign In window warns before you type, if the index is `http://` (not
  encrypted) or a trusted host (its certificate isn't checked).

One exception is pip's own doing: when pip has to build a package from
source rather than download a ready-made wheel, it starts a second pip
with the index address, login included, on that pip's command line, for
as long as the build takes. uv doesn't do this. (A command window lets you
type the login when pip asks for it; that can't work here, because on
Windows pip reads the password from the console, not from flograph, and
uv never asks.)

**What a flow needs.** **Tools ▸ What This Flow Needs** lists the Python
packages a flow's nodes import and the web libraries its visuals load, read
from each node's own code, with anything this machine is missing marked and
the nodes that use it named. **Install Missing Packages…** puts the names in
Manage Packages' install box for you to check and install; **Web
Libraries…** opens the library store. An import name isn't always the name
you install — `import sklearn` is `scikit-learn` — so the common mismatches
are known, and anything else is marked as a guess. An import with a fallback
(inside `try … except ImportError`) is listed as optional. Opening a flow
that needs something missing shows a small notice in the corner that goes
away by itself; Settings ▸ Packages turns it off. What one of flograph's own
steps needs for the settings you chose is listed as well: openpyxl or
python-calamine for a workbook, pyarrow or fastparquet for Parquet, the driver
of a database whose address is written out. Where any one of several will do,
one you have is enough. A flow that a **Run Flow** step starts isn't looked into.
