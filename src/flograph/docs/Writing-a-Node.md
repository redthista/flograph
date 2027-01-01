# Writing a Node

Every node — the shipped library included — is one Python module loaded as
text. Double-click any node to read or fork its code in the built-in editor
(syntax highlighting, jedi completion, find/replace, error markers on the
failing line). This page is the full contract; the [[Node Cookbook]] has
complete nodes to copy, a checklist, and what each load error means.

## Anatomy

```python
"""My Node

The first paragraph of this docstring shows in the properties panel.
"""
NODE = {
    "label": "My Node",
    "category": "Transform",
    "inputs":  [("table", "dataframe")],
    "outputs": [("result", "dataframe")],
}
PARAMS = [
    {"name": "factor", "type": "float", "default": 1.0},
]

def run(ctx, table):
    ctx.log(f"scaling by {ctx.params['factor']}")
    return {"result": table * ctx.params["factor"]}
```

Three things: a `NODE` dict, an optional `PARAMS` list, and a `run` function.
Top-level code is *executed* every time the node is loaded — to read `NODE`
and `PARAMS` — so it should only declare. Everything else goes inside `run`.

## The NODE dict

| Key | Required | Meaning |
| --- | --- | --- |
| `label` | yes | Name in the palette and on the node. |
| `category` | yes | Library section: `IO`, `Transform`, `Viz`, `Input`, `Util`, `Scripting`, or your own. |
| `inputs` | yes | List of `(name, type)` tuples — see Ports. |
| `outputs` | yes | List of `(name, type)` tuples. |
| `version` | no | The node *type's* version, e.g. `"2.0"`. Bump it when params or behaviour change so a copy of the file elsewhere can be told apart from the current one. Shows in the properties panel and the library tooltip. |
| `exclusive` | no | `True` = this node runs with nothing else in flight. See Concurrency. |
| `bypass` | no | What the node passes on when a user bypasses it: `{"output": "input"}` for the outputs the automatic match (same name, then same type) gets wrong, `None` for an output that should come out empty, or `False` if bypassing the node makes no sense. |
| `card` | no | Makes the node a live card — see Cards. |
| `control` | no | With `"card": "control"`, the widget shape — see Cards. |
| `interactive` | no | With `"card": "webview"`, lets the page write this node's params from JavaScript — see Interactive views. |
| `reads_report` | no | Names one of the node's `page_ref` params. The node then runs after every node that report page embeds, and again when one of them or the page changes, as Save Report does. |

Unknown keys are ignored, so a newer node file still loads on an older
flograph.

## Ports

Port types: `any`, `dataframe`, `series`, `number`, `string`, `bool`,
`object`, `figure`. A wire is allowed when the types are compatible (`any`
fits anything).

```python
"inputs": [
    ("table", "dataframe"),
    ("extra", "dataframe", {"optional": True}),   # may be left unconnected
],
"outputs": [("kept", "dataframe"), ("dropped", "dataframe")],
```

- An **unconnected optional input arrives as `None`**. A required input that
  is unconnected keeps the node from running.
- `{"suggest": ["flograph.viz.table_style"]}` on an input names the node
  types that usually feed it. A wire dragged off the port and dropped on the
  canvas lists them first in the palette; it never limits what may be wired.
- `run` receives each input as a **keyword argument** named for the port.
- `run` returns a **dict keyed by output port name**. A bare value is
  accepted when there is exactly one output.

Every node also has hidden **flow pins** for order edges (`[[The Canvas]]`);
you do not declare those.

## PARAMS

Each entry is a dict that becomes one widget in the properties panel. Its
value arrives in `run` via `ctx.params[name]`.

| `type` | Widget |
| --- | --- |
| `string` | single-line text |
| `text` | multi-line text |
| `int` | spin box |
| `float` | spin box (decimals) |
| `bool` | checkbox |
| `choice` | dropdown — needs `"options": [...]` |
| `columns` | comma list of column names, with a ▾ picker of the input's columns |
| `date` | calendar picker, stores `"YYYY-MM-DD"` |
| `color` | swatch + colour picker, stores `"#rrggbb"` (`""` = the theme's own colour) |
| `password` | masked entry with a reveal toggle |
| `file_open` / `file_save` / `folder_open` | text + a browse button |
| `node_ref` | dropdown of other nodes in the graph, stores a node id |
| `page_ref` | dropdown of the project's pages, stores a page id |

Extra keys, all optional:

| Key | For | Meaning |
| --- | --- | --- |
| `label` | any | Row label (defaults to a title-cased `name`). |
| `default` | any | Starting value. |
| `placeholder` | text-like | Grey hint shown when empty. |
| `options` | `choice` | The dropdown values. May also be supplied at runtime by wiring a column into the node. |
| `unset_label` | `choice` | A friendlier label for the option that means "leave this alone" — so a sentinel like `keep` doesn't read as a real choice. The stored value is unchanged. |
| `min` / `max` | `int`, `float` | Spin-box bounds. |
| `multi` | `columns`, `page_ref` | `False` = pick one column instead of a list. A `page_ref` is one page unless it says `True`, when it becomes ticks over the pages, stored as a comma list of ids — nothing ticked means every page. |
| `ref_kind` | `node_ref`, `page_ref` | Restrict the dropdown: to nodes with this card kind, or to pages of this kind (`"report"`, `"dashboard"`). |
| `visible_when` | any | `{"format": ["csv", "auto"]}` — show this row only while another param holds one of those values, or with `""` while a box is empty. Presentational only: `run` still gets every param. |
| `insert_columns` | `text` | Offer a column-name picker for a box that is *about* columns but isn't a plain list — `"inline"` inserts at the cursor, `"mapping"` treats the box as `column = value` lines, and writes a name that has a `=` in it or starts with `#` in backticks. |
| `wizard` | `text` | Which builder sits beside the box: `"table"` for the conditional-formatting rules manager (`[[Conditional Formatting]]`), `"chart"` for the chart-rules one (`[[Chart Rules]]`). The Input Panel and Group By have theirs too (`"panel"`, `"results"`), which know that node's lines and no other's. `rule_wizard: True` is the older spelling of `"table"`. |
| `hidden` | any | Not shown in the panel (edited elsewhere). |
| `cosmetic` | any | Changing it does **not** mark the node dirty — its cached output survives. For things that only affect arrangement, like how a list of charts is laid out. |
| `section` | any | `"Legend"` — put the row under a heading of that name in the Properties panel, which folds. Rows sharing a section gather under its first heading; rows with none stay at the top. A node that declares no sections shows a plain list. |
| `folded` | any | `True` on any row of a section starts that section folded, until someone opens it (the panel remembers each section's fold per node type). |

Flow variables work in any text param: write `${data_dir}` and it resolves
from a `[[Flow Variables|Variables]]` node.

## run(ctx, \*\*inputs)

`ctx` is the engine's run context — a small, stable API:

| | |
| --- | --- |
| `ctx.params` | current param values (dict) |
| `ctx.vars` | the flow's `${name}` variables, read-only, for a script that wants one directly |
| `ctx.log(msg)` | write a line to the Log dock, which keeps the last 5,000 |
| `ctx.lost(msg)` | say that something that came in is not in the result: the step is done, but shows an amber triangle — see Numbers, dates and headings |
| `ctx.progress(f)` | `0..1` through this node's own work — fills the ring in the node's status LED and the status-bar line. Call it as often as you like; it is throttled for you. A node that never calls it just pulses. |
| `ctx.check_cancelled()` | raise if the user hit Cancel — call it in long loops |
| `ctx.node_id` | this node instance's id |

`print()` is safe whoever else is printing — output is routed back to the
node that wrote it and lands in the Log dock, with a traceback mapped to the
line in *your* script. When your script stops, the **Inspector** shows that
line under the reason, and **Show in Code** opens the Code tab at it.

Print as much as you like: the window stays usable, and the Log keeps the
last 5,000 lines and says in its first one how many came before. It cuts a
line at 2,000 characters, and shows the last state of a progress bar that
draws itself over and over on one line. [[Running Headless|`flograph run`]]
prints every line, whole.

**What Stop does to your node.** Stop ends the run at once — it does not
wait for your `run()` to return. Your node ends at the next thing it says —
a `print()`, `ctx.log`, `ctx.lost` or `ctx.progress`, and that line still
reaches the Log — or at its next `ctx.check_cancelled()`. A `finally` runs to
its end and may print, so that is the place to delete a lock or a half-written
file. (Closing flograph is harder: a `finally` can then end at the next thing
it says, so print after the work and not before.) Say nothing between two actions that belong together, such as deleting
an old file and writing the new one: your node could end there. One long call
(a database read, a big pandas merge) cannot be interrupted, so it is left to
finish on its own thread: its light keeps running, the status bar names it,
and whatever it returns is thrown away. The node stays dirty and runs properly
next time, and it is not started again until that old call has returned — so
in a long loop that says nothing outside a `finally`, calling
`check_cancelled()` is still what makes Stop *stop* the work rather than just
stop waiting for it.

## Numbers, dates and headings

Tables from other systems hold numbers as text and dates in either order, and
a heading may be the number `2025`. pandas doesn't mind: it joins "320" and
"280" to "320280", and guesses from the first cell whether 03/04/2026 is 3 April
or 4 March. These helpers do what every shipped node does, and stop with a
message and a button when a column can't be read:

```python
RATES = {"GBP": 1.0, "EUR": 0.86}


def run(ctx, table):
    from flograph.core.amounts import amounts
    from flograph.core.dates import to_dates
    from flograph.core.headings import find, find_all

    by = find_all(table, ctx.params["by"], ctx)     # region, "Net, GBP"
    amount = find(table, ctx.params["amount"])      # one heading
    due = find(table, ctx.params["due"])

    out = table.copy(deep=False)
    out[due] = to_dates(table[due], due, ctx)
    rate = table["currency"].map(RATES)
    out[amount] = amounts(table[amount], amount, "sum", ctx) * rate

    unknown = table["currency"][rate.isna()].dropna()
    if len(unknown):
        ctx.lost(f"{len(unknown):,} of {len(table):,} rows have a currency "
                 f"without a rate and are not in the total, such as "
                 f"'{unknown.iloc[0]}'. Add its rate to this step.")
    late = out[out[due] < "2026-05-01"]
    return {"totals": late.groupby(by, dropna=False)[amount].sum().reset_index()}
```

- `find(table, name)` gives the table's own label for a heading somebody
  typed or picked: `"2025"` finds the number 2025, and a stray space doesn't
  matter. Use the label it returns, not the text. `find_all(table, setting,
  ctx)` does so for a comma list, and gives `[]` for a blank box. Both raise a
  message that lists the headings if one isn't there.
- `amounts(series, column, how, ctx)` gives numbers, or stops and offers
  Convert Types. `how` says what you do with them, for the message: `"sum"`,
  `"mean"`, `"min"`, `"max"`, `"rank"`, `"chart"`. Add `plain=True` to read
  digits held as text; words among them are then left out and said.
- `to_dates(series, column, ctx)` reads a column in the flow's date order.
  Don't call `pd.to_datetime` on text yourself.
- `ctx.lost(message)` is for what came in and is not in the result. The step
  counts as done, with an amber triangle, and the message stays with the
  result. Say how many of how many, in which column, an example in quotes
  after *such as*, and what to do. Not for rows a setting asks to leave out,
  nor for cells that were blank. `amounts` and `to_dates` call it for you.
  With **Drop Output** on for this step, or for one it reads from, the saved
  file holds only that something was left out, not your words.

What a user sees of all this is in
[[Numbers Dates and Blanks|Numbers, Dates and Blanks]].

## The rules that matter

**Treat inputs as read-only.** Outputs are cached and shared by reference, so
a write that escapes your node rewrites what every other branch reads. The
engine guards what it can for free:

- a pandas input arrives as a **copy-on-write shallow copy** — assigning a
  column or filtering lands on your copy;
- a **list, dict, set or bytearray** is rebuilt one level deep — appending is
  safe;
- a **numpy array** arrives read-only and raises if you write to it — take
  `arr = arr.copy()` first.

Reaching *through* an input (`rows[0]["x"] = 1`), and anything else passed
between nodes — a figure, a connection — stay yours to copy.

**Concurrency.** Branches that do not depend on each other run at the same
time, so your `run` may execute beside another node's. Anything
process-wide — a module-level variable, a file you write, the working
directory, a library that isn't thread-safe — is a race. Keep to the
arguments and the return value and there is nothing to think about; when you
can't, set `NODE["exclusive"] = True` and the node runs with nothing else in
flight.

**Heavy imports go inside `run`.** The script is executed to read `NODE` and
`PARAMS`, so a top-level `import pandas` runs at library-load time — and on a
machine without the package the node loads as a broken placeholder instead of
working. An import inside `run` costs nothing until the node runs, and a
missing package then fails only that node with a message saying what to
install.

**matplotlib: the OO API only** — `matplotlib.figure.Figure()`, never
`pyplot`. pyplot isn't thread-safe from a worker.

**A list output renders as a stack.** Return a list of figures and every
surface that draws one figure draws them stacked. That is the whole "one
chart per value" mechanism — the loop lives in your script, not in a
faceting UI.

## Cards

Add `"card": <kind>` and the node becomes a live card on the canvas and a
tile on a dashboard — the node *is* the view.

`figure`, `webview`, `table_viewer`, `kpi`, `grid`, `image`, `pdf`,
`slicer`, `button`, `note`, `report`, `control`, plus the structural
`reroute`, `goto`, `from`, `vars`.

`form` is a submit-only record editor. Its schema rules live in the Qt-free
`core.form`; the shared `FormControl` host is used on the canvas and on
dashboard tiles. See [[Input Controls]].

For an input control, `"card": "control"` plus `"control": <shape>` —
`slider`, `range`, `number`, `text`, `date`, `toggle`, `choice`. One host
renders every control from that declaration plus your `PARAMS`, so a new
control node is usually just a script.

## Interactive views

A `webview` node that adds `"interactive": True` gets a `flograph` object in
its page's JavaScript, so a click inside the visual can reach the graph:

```js
flograph.select(["north", "south"])  // writes the "selected" param
flograph.set("depth", 3)             // writes any param the node declares
flograph.ready(function (api) {})    // runs once the channel is live
flograph.connected                   // false outside flograph
```

A write commits as one undo step and re-runs the node and everything
downstream — the same thing a Slicer tick does, from inside your own HTML.
Read the value back in `run()` from `ctx.params`, redraw from it, and the
page and the graph stay in step without any state of their own.

The rules:

- **Declared params only.** A page can write what the node lists in
  `PARAMS`, and nothing else. Anything else is reported in the status bar.
- **Only after a click or a key.** Somebody has to have clicked or typed in
  the page since it was loaded. Before that a write changes nothing, and the
  status bar says so: a run can send things, so no page starts one by itself.
- **Typed.** Values are coerced to the param's declared type and clamped to
  its declared `min`/`max`.
- **A cosmetic param commits without re-running**, like every other
  cosmetic param.
- **Writing the value it already has does nothing** — no undo step, no run.
  That is what stops a page that restores its own selection on load from
  re-running the flow forever.

`flograph.set` is a no-op outside the app, so the same page still works in
Open in Browser and in an exported file — it simply isn't live there. Ask
`flograph.ready()` rather than reading `connected` as the page loads; the
channel connects asynchronously, and calls made before it does are queued
and delivered on connect.

Fork **Show Web View** for the smallest working example, or **Web View
Template** for the full thing — a runnable visual whose comments carry every
rule that matters, including the ones that only bite in a report, a browser
or a differently-shaped tile. Or set **On click** on a Show Plotly node to
get click-to-filter without writing any JavaScript at all.

### What a page may read

A page can load from the web, and it gets the web libraries you installed. It
gets **no other file of your PC**: a page is made of what a flow and its data
hold, and could send on what it finds. If yours asks for one, the card names
it. Put a picture into the page itself instead:

```python
def run(ctx, table):
    import base64
    from pathlib import Path
    picture = base64.b64encode(Path(ctx.params["logo"]).read_bytes()).decode()
    return f'<img src="data:image/png;base64,{picture}">'
```

Values that go into the page's script need `for_script`, or a cell can end
the script it stands in. Use `html.escape` for those that go between tags:

```python
from flograph.core.html import for_script
page = f"<script>var ROWS = {for_script(rows)};</script>"
```

## Drawing with a web library

A `webview` node can draw with D3, ECharts, Leaflet, Mermaid and friends.
Install one from **Tools ▸ Web Libraries**, then ask for it by name:

```python
def run(ctx, table):
    from flograph.weblibs import markup
    return f"<html><head>{markup('echarts')}</head><body>…</body></html>"
```

**Nothing is ever loaded from the internet when a visual renders.** A CDN is
where a library is *installed from*, once; from then on the page reads it off
your disk. That is what keeps a visual working on a train, on a locked-down
network, and in a year when that CDN URL has moved — and it is why `markup()`
raises `MissingLibrary` (naming the fix) rather than quietly reaching out
when a library isn't installed. Treat it exactly like a missing Python
package: the node reports what to install.

Anything not in the catalogue can be added from a URL in the same dialog, and
behaves identically afterwards. Behind a corporate mirror, set
`FLOGRAPH_WEBLIB_BASE_URL` and installs are fetched from
`<base>/<library>/<version>/<file>`.

If the machine blocks flograph's own download but a browser gets through —
the usual shape of a locked-down work PC — **Copy Links** gives you the
addresses to open in that browser, and **Install from File…** takes the
files it saved and puts them in the store. Files are matched by checksum
first, so a browser that saved `d3.min(1).js` is still recognised as D3, and
a catalogue library's pin is enforced just as it is on a download.

Right-click a view to get it out of flograph: **Save View as HTML…** writes
one self-contained file with the libraries embedded, and **Export View as Web
Folder…** writes the page plus an `assets/` folder with relative links, for a
share or a static host.

## Drawing with no library at all

A page that is HTML and CSS rather than a chart needs nothing installed, and
it sidesteps every trap above: nothing to measure, no canvas to lose, nothing
animating into a snapshot. `flograph.core.visual_style` is the house design
token set, and it will build the page for you:

```python
def run(ctx, table, style=None):
    from flograph.core import visual_style as vs
    tok = vs.tokens(style)            # a Visual Style node's payload, or None
    body = f"<div class='sheet'><div class='card'>"
    body += f"<div class='label'>Rows</div><div class='big'>{len(table)}</div>"
    body += "</div></div>"
    return {"html": vs.page(body, tok)}
```

`page()` returns a complete document with the stylesheet inlined — the kit of
class names (`sheet`, `grid`, `card`, `big`, `label`, `muted`, `track`/`bar`,
`chip`, `c1`…`c8`) and the variables behind them. Taking a `style` input and
passing it through `tokens()` is what lets one **Visual Style** node set the
look of every visual on a board. **HTML Template** is this idea with a
template language on top; read it if you want the worked version.

### Drawing a chart, not a page

For an actual chart, `flograph.core.svgplot` does the arithmetic and hands
you finished SVG to put in the same page. Python decides every coordinate,
so there is no library to install and nothing left for the browser to work
out:

```python
def run(ctx, table, style=None):
    from flograph.core import svgplot as sp, visual_style as vs
    tok = vs.tokens(style)
    bars = "".join(
        f"<rect x='{sp.num(i * 20)}' y='0' width='16' height='60' "
        f"fill='{sp.cycle(tok['palette'], i)}'/>" for i in range(6))
    drawing = sp.svg_open(120, 60) + bars + "</svg>"
    return {"html": sp.chart_page(drawing, tok, title="Six bars")}
```

`chart_page()` gives every drawn visual the same heading, legend and
click behaviour, and its stylesheet is where the report trap is handled:
the height chain starts at `100vh`, because a **percentage height resolves
to zero** inside the print-to-PDF a report page takes its picture with, and
a drawing taller than the page is moved whole to a page of its own — which
comes out as a heading with nothing under it. Viewport *units* work there
even though viewport *measurement* does not.

The rest of the module is the arithmetic worth having: `allocate()` shares
a hundred squares out without losing any, `rank_within()` ranks each period
on its own, `spread()` nudges colliding labels apart, `smooth_path()` runs
a curve through points, `readable_on()` picks ink that can be read on a
fill, and `text_of()` turns a cell into a label without letting a blank
become the word "nan". **Waffle**, **Slope Chart**, **Bump Chart** and
**Tile Map** are the worked versions — example 26 wires all four to one
Visual Style node.

### Taking somebody else's page as an input

A visual's `html` output is a **whole document** — its own `:root`
variables, its own `body` rules — so a node that shows several of them at
once cannot paste them together. The **Story** node takes up to six on
`scene1`…`scene6` and seals each in an `<iframe srcdoc>`, which is the only
container that keeps six pages from treading on each other. It buys
something better than isolation too: an iframe **is a viewport**, so a
scene written against `100vh` fills the pane it is given rather than the
window it cannot see.

`flograph.core.story` is the model under it, and the pattern it uses is
worth stealing for anything that behaves differently on a screen and on
paper:

- **The markup is the fallback, and the script is the upgrade.** What the
  node writes is an ordinary illustrated article that reads top to bottom
  with no JavaScript at all. A few lines of script then move the scenes
  into a sticky pane and add one class, and the same document is a
  scrolling story. Nothing is written twice, and the paper version is not a
  degraded mode somebody had to design separately.
- **`window.innerHeight` says which one you are in.** A report snapshot
  lays the page out in a view that was never shown, where the viewport
  measures **zero** — the same zero that makes a self-fitting page
  impossible there. So the script checks it and returns, leaving the
  article alone. The trap is the switch.

Example 27 is the worked version.

## Where nodes live

- **Builtin:** `src/flograph/nodes/<category>/<name>.py` (from a checkout).
- **User:** your nodes directory — `<user data>/flograph/nodes/`. A file at
  the top level is `user.<stem>`; in a subfolder it is
  `user.<folder>.<stem>` and the folder is the library group.

New `.py` files appear in the library on next launch. **Save as user node…**
in the editor writes the current node's code to your library, asking for a
name and group. A node whose import is missing loads as a **broken
placeholder** that keeps its code and params — install the package, re-apply
the code, and it repairs itself.

Fork **Node Template**, **Control Template** or **Web View Template**
(Scripting category) for a commented starting point, or copy a finished one
from the [[Node Cookbook]]. Node Template carries this whole page in its
comments, and declares one row of every param type under two folded
Reference sections — open them in the Properties panel to see each widget,
then delete the rows you don't want.

## Editing with AI (optional)

**Tools ▸ AI Assistant Settings** points flograph at a chat server — a
local one (Ollama, LM Studio, llama.cpp) or an online one (a work gateway,
Anthropic, OpenAI, OpenRouter), in either the OpenAI or the Anthropic API
format. Keep as many named connections as you like and pick the one in use;
the badge says whether it is on this PC or online, and API keys are kept in
your system keychain, not in a settings file. Describe a change in English
and get a rewritten script. It is never applied automatically — the reply
lands in the editor and **Apply** stays a separate action. Nothing leaves
your machine unless you point it somewhere that isn't local. The same
connections drive the [[Flo Assistant]], which builds and changes flows.

## Trying it headless

`ctx.progress` and `ctx.log` are no-ops-safe outside the GUI, so a node runs
the same under `[[Running Headless|flograph run]]`. That is the quickest way
to exercise a node in a loop or from a test.
