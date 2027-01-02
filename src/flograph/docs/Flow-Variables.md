# Flow Variables

A **Variables** node names settings once so the rest of the flow can refer to
them. It is the settings counterpart of a [[The Canvas|Goto/From]] pair.

## Declaring and using

Add a **Variables** node (Util category) and write assignments, one per line:

```
data_dir = C:/data
region   = North
min_rows = 20
```

Then write `${data_dir}` into any text box in the **Properties** panel — a
file path, a filter expression, a title — or read `ctx.vars` in a Python
Script node:

```python
def run(ctx, table):
    return table[table["region"] == ctx.vars["region"]]
```

Change a value in the Variables node and **everything that reads it re-runs**.
A `${name}` reference is a real edge in the graph — it participates in run
ordering and cache invalidation exactly as a wire does. This is why a `--var`
override on a [[Running Headless|headless run]] is identical to opening the
project and typing the value in.

To see every step that uses a variable, press **Ctrl+F** on the canvas and
type its name ([[The Canvas]] ▸ Finding things).

## Input controls as variables

Any [[Input Controls|input control]] can publish its value as a variable:
open its **Behaviour** settings and type a **Variable name** — `threshold`,
say. Now `${threshold}` works anywhere a Variables node's names do, with no
wire, and moving the slider re-runs everything that reads it.

```
price > ${threshold}            a Filter's query
${data_dir}/${region}.csv       a Read CSV path, two variables at once
```

In a formula, put quotes round a variable that stands for a text:
`region == "${region}"`. The value is taken as it is, so it can have quotes or a
backslash in it, such as *O'Brien*. Without quotes the value is a part of the
formula, as if you had typed it. A list (from a control that picks several) is
written as a list and needs no quotes: `region in ${regions}`. To type one
yourself, give the variable the value `["North", "South"]`.

In a setting for a file or a folder, anything in the value that a name can't
hold becomes a dash: on Windows, `out/${customer}.csv` with *Beta: West* is
`Beta- West.csv`, both in the step that writes it and in one that reads it. Linux
and macOS take a colon in a name, so there it stays. A full path at the start,
such as `C:/data`, is left as it is, and so is a web address. A `/` in the value
stays and stands for a folder: *Fjord A/S* is `S.csv` in a folder `Fjord A`. In a
table wired into Run Flow it becomes a dash. Where a step reads, a `*` stays as
well, for steps that take a pattern such as `2026-*`.

**Between** publishes three names: `price_low`, `price_high`, and `price`
as the pair `[low, high]`.

A control that holds its change until **Apply** keeps its variable on the
value as last applied, like everything else downstream.

## Variables in number, tick-box, dropdown and date settings

A number box cannot hold `${threshold}` inside other text, but it can be
**bound** to a variable outright. Right-click the setting's row in
Properties ▸ **Use Variable** ▸ pick the name. The row then shows what it is
bound to and its current value; **✕** (or right-click ▸ **Stop Using
Variable**) puts it back to its default.

At each run the variable's value is converted to the setting's type: `"40"`
becomes 40 (kept inside the setting's own minimum and maximum), `yes`/`no`
and `true`/`false` become a tick, a date becomes `YYYY-MM-DD`, and a dropdown
must be given one of its own options. A value that cannot be converted stops
the node with a message saying which setting and what it got.

## Secrets

Secrets stay **out of the project file**. Write `${env:NAME}` in any text box
and it reads from a `.env` file you manage under **Tools ▸ Secrets…**. The
project stores only the path to that file, never the value.

```
${env:DB_PASSWORD}
${env:API_TOKEN}
```

The `.env` file lives in your flograph user directory by default. It is per
machine and never travels with the project.

**Typed one straight into a step?** A line below the setting says that it is
saved with the flow, where whoever you send the flow to can read it. Dots in
the box don't change that. Press **Keep it in Secrets** there: flograph adds
the password to the `.env` file, under a name such as `DB_PASSWORD`, and writes
`${env:DB_PASSWORD}` in its place. Of a database address only the password
moves. Then save the flow. **Ctrl+Z** puts back what you typed, and the `.env`
file keeps its copy.

If you have sent the flow to somebody before, change the password as well:
their copy still has it.

**Name a secret for what it is**: `DB_PASSWORD`, `CLIENT_SECRET`, `API_KEY`.
flograph goes by the name to tell a secret from an ordinary setting such as
`REGION`. Where the name leaves it open, as with `MAPS_KEY` or `PROJECT_KEY`,
the value has to look like a key too: letters and digits mixed, not
`SALES_2024` or `raw/2024/orders.csv`. A value used where a password or key
goes, such as a password box or an `Authorization` line, counts whatever its
name is.

A result that holds a secret is not saved in the project, so that step runs
again the next time you open it. Flo sends a mark, `<hidden 1>`, in its place (see
[[Flo Assistant]]). Neither works for a value shorter than six characters, for
one that is an ordinary word, a name like `order_date` or a number, or for one
your code has changed, for instance by encoding it.

An **LLM Config** node with its key box left blank reads the key from your
machine's environment, and the project keeps the variable's name, not the
key.

## Overriding without opening the app

`flograph run project.flograph --var region=South` rewrites the Variables
node's declaration for that run only. A name published by an input control
sets that control's value instead, as moving it would. A name the flow does not declare is
**refused, not ignored** — a typo that silently ran the default would be
worse than a stop. A value that the step then changes, such as one past the end
of a slider, stops the run as well. See [[Running Headless]].

A [[Scheduled Flows|schedule]] can have values of its own for the variables of
its flow. And a table wired into **Run Flow** sets the variables of another
flow, row by row: see [[Running Headless#One run for each row|here]].
