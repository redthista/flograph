# flograph

A visual node-based Python environment: dataflow on an infinite,
Blueprint-style canvas where every node is real, editable Python — and the
same graph also gives you interactive dashboards and printable reports. One
file, three surfaces, no export step between them.

This handbook is the everyday reference. It opens from **Help ▸
Documentation** or **F1**.

## Pages

- **[[A Flow Somebody Sent You]]** — if you were given a flow and have never
  seen flograph: open it, bring it up to date, take a table along.
- **[[Getting Started]]** — install, launch, open an example, build and run
  your first flow.
- **[[The Canvas]]** — nodes, wires, ports, frames, panning, the shortcuts
  that matter.
- **[[Themes]]** — light, dark and your own; the Theme Customiser; what every
  setting does and which one wins.
- **[[Nodes and the Library]]** — finding nodes, the standard library,
  optional-extra packages.
- **[[Numbers Dates and Blanks|Numbers, Dates and Blanks]]** — numbers held
  as text, the order of dates such as 03/04/2026, blank cells, and what an
  amber triangle means.
- **[[Writing a Node]]** — the full node contract: `NODE`, params, the `run`
  context, cards, where node files live.
- **[[Node Cookbook]]** — complete nodes to copy, what `run` may return, and
  a checklist and error table for when one won't load.
- **[[Dashboards and Reports]]** — turning a flow into a dashboard for
  someone else, or a report that prints to PDF, and giving it to them.
- **[[Conditional Formatting]]** — the Show Table rule language: heatmaps,
  data bars, icons, highlights, and patterns.
- **[[Flow Variables]]** — `${name}` settings, the Variables node, and
  secrets that stay out of the project file.
- **[[Scheduled Flows]]** — have a flow run by itself, every morning or once a
  month, and save its report. Off until you turn it on.
- **[[Running Headless]]** — run a `.flograph` from a terminal, another flow or
  another Python program, and one report for each row of a table.
- **[[After an Update]]** — which saved figures a new flograph changes, and
  why.
- **[[Keyboard Shortcuts]]** — the full default binding list.

## The shape of it

- **Nodes are Python scripts.** Every node — the shipped library included —
  is one small module with a `NODE` dict, an optional `PARAMS` list, and a
  `run(ctx, **inputs)` function. There is no privileged built-in tier: the
  Group By node is a file you can open and change.
- **Dataflow semantics.** Data flows through typed ports; a run is a
  topological walk of the *dirty* subgraph on background threads, so a re-run
  only recomputes what changed, files on disk included. Independent branches
  run at the same time.
- **A project is one file** (`.flograph`) — a bundle of the graph and its
  node output caches, so reopening (or handing the file to someone) restores
  every result without a re-run. **File ▸ Export Workflow…** writes a
  `.flowf` instead: the graph alone, plain JSON, small and diffable — for
  committing to version control or sharing "just the workflow".
