# The Canvas

The **model canvas** is where the pipeline is built. It is an infinite
Blueprint-style surface.

## Getting around

| Action | Binding |
| --- | --- |
| Pan | middle-drag, or hold **Space** and drag |
| Zoom | mouse wheel |
| Frame the whole graph in view | **F** |
| Nudge the selection | arrow keys |

Two of those can be swapped for the other tradition in **Settings ▸ Canvas**,
if the canvas you are used to is a map or a whiteboard rather than a node
editor. **Left-drag on empty canvas** can *move the canvas* instead of
drawing a selection band — hold **Ctrl** or **Shift** to draw a band for
that one drag. **Mouse wheel** can *scroll up and down* instead of zooming,
with **Shift**+wheel going sideways; **Ctrl**+wheel zooms whichever way that
is set, so it is the one that always works. Both apply to dashboard pages
too, and neither changes what a press on a node, a tile, a wire or a frame's
title bar does — only the canvas between them moves.

A **minimap** (toggle in Settings ▸ Canvas) and a status-bar resource
monitor keep the scale of a large graph legible.

**Scroll bars** (also in Settings ▸ Canvas) span the flow plus a margin, so
a bar pixel moves about a canvas pixel. They never fence a pan in: drag, or
scroll with the wheel, as far past the flow as you like and the bars grow to
follow, then shrink back as you return.

## Adding and connecting nodes

| Action | How |
| --- | --- |
| Add a node | **Tab** or right-click — both open the search palette — or drag from the [[Nodes and the Library]] dock |
| Connect | drag from a port; drop on empty canvas to pick a compatible node — the node the port is usually fed by first (a style input's style node), then an exact type match, then dimmed nodes that only fit loosely. Typing searches the same list by name |
| Splice into a wire | drop a library node onto the wire — it lights green while it will take; hold **Alt** to drop without connecting |
| Replace a node | drop a library node onto it — wires that fit the new node's ports come across |
| Reroute dot | double-click a wire; double-click the dot again to name it |
| Comment frame | **Ctrl+G** around the selection |

Hold **Q** over the canvas to float every port's name for as long as you
hold it.

Select a node and its own wires come forward — full strength and a little
thicker — while every other wire steps back, so what feeds it and what it
feeds can be read at a glance. With nothing selected, wires are drawn
quietly, so the nodes read first.

## Nodes

A node that is only a step in the pipeline draws as a fixed **60×60 square** —
a mark inside, its name floating above, its status light below — so a graph
of them reads as a pipeline, not a row of mismatched boxes. Nodes that show
data ([[Dashboards and Reports|cards]]) keep their own size.

- **Double-click** a node for its properties, its code, or a rename — your
  choice in Settings. **Ctrl+double-click** opens both in a window of its own
  you can leave open beside another node.
- **Right-click ▸ Appearance…** is one live dialog for everything about how a
  node looks: shape, colour, port names, and its mark (the category default,
  a drawn mark, a few characters of text, or a picture carried inside the
  project file).
- Select several nodes and right-click one: the menu acts on the whole
  **selection** — run, freeze, bypass, lock, deactivate, *Run only when
  asked*, appearance, add to a page — one undo step each.

### What Run does

**Run All** brings the whole flow up to date and runs only what needs it: a
node you changed, everything below it, and a node whose **file has changed**.
Each time you press Run, flograph looks at the files and folders your nodes
read. One that was replaced, or a folder with a file added, edited or taken
away, is read again, and what is below it follows.

- **Nothing to do?** The line at the bottom says so: *Everything is up to
  date. Sources last read 09:12.*
- **A file that isn't there** doesn't stop the run. The node keeps its last
  result, and the line at the bottom names it.
- **A refresh that fails** leaves the last results on show, marked as out of
  date, until a later run replaces them, and the line at the bottom says what
  could not be read. That is still so after saving and reopening the project.
  On the canvas the mark is a **hollow green** light, on the minimap a green
  outline, on a dashboard the word STALE, and in a report a note beside the
  figure saying when it is from.
- **A step that worked but left something out**, such as a date it couldn't
  read, shows an **amber triangle** in place of its green light. Rest on the
  node to read what. The line at the bottom counts these steps at the end of
  the run. See
  [[Numbers Dates and Blanks#The amber triangle|the amber triangle]].
- **A moved slider or slicer** runs what it feeds by itself, on the data the
  last Run read. It doesn't go looking for new files. If a source could not
  be read, a control works on the last data that was, and the result is
  marked as out of date. Moved while the flow is running, it isn't lost: the
  nodes that had already used the old setting run again.
- **A node that runs every time**, such as **Watch Folder**, looks once in
  each run. A file that lands after it has looked waits for the next Run.
- **Any other setting** you change marks its node, and everything below it, as
  out of date. They wait for the next Run, also when you change it while the
  flow is running.
- **The flow's date order** marks only the results that went by a date such as
  03/04/2026. See
  [[Numbers Dates and Blanks#The date order of a flow|the date order of a flow]].
- On a slow network drive the line says *Checking source files…* and the
  window stays usable. **Stop** calls it off.

flograph can't tell that a **database** or a **web address** has something
new, or a file whose path is written inside a node's code or a **DuckDB SQL**
query. Reset the node (**Reset Selected Caches**) to ask it again. A query that
takes its password from **Secrets** is never saved, so it runs again, with
everything below it, the first time you press Run after opening the project.

A slow or paid-for step doesn't have to follow every change above it: see
**Freeze** and **Run only when asked** below.

### Skipping a node for a while

Four right-click switches take a node out of the normal run. A node is in
one of them at a time: picking one clears the other three.

| Switch | The node | The nodes below it |
| --- | --- | --- |
| **Deactivate** | doesn't run | don't run either |
| **Freeze** | doesn't run again | run on its last result |
| **Run only when asked** | runs only when you run it | run on its last result |
| **Bypass** (**Ctrl+B**) | doesn't run | run on its *inputs*, as if it weren't there |

**Freeze** keeps its last result even if its inputs change. The pin then
turns **amber**, including when you swap input wires or choose another output
from the same source, and stays amber after saving and reopening. The line at
the bottom says so when you press Run. Unfreeze and run the node to refresh
it.

**Bypass** keeps the node's wires and settings and hands each input straight
on to an output: the one with the same name, or else the first of the same
type. A pink line through the faded node shows which goes where. An output
no input matches comes out empty, and a node below that needs it **fails**,
so a bypass never quietly takes part of the flow with it. A node with no
inputs, or none that match an output, can't be bypassed.

### Drop Output

A step that only prepares data for the next one doesn't need to hold on to
it. Tick **Right-click ▸ Drop Output** and the node runs as usual, hands its result to the nodes that read it, and drops
it from memory once they have finished. It isn't saved in the project file
either, which keeps big intermediate tables out of it.

Its light stays **green**: it ran, and it worked. A **struck-through
cylinder** beside it says the output wasn't kept — grey until the node has
run, green once its result has been dropped. Hover the node for the
explanation. The node runs again on its own when a node that reads it has
to re-run; **Run To This Node** runs it and keeps the result so you can look
at it in the Inspector.

A node whose output is on show — its own card, a dashboard tile, a report —
always keeps it, so the option is greyed out there. Drop Output doesn't go
with Freeze or *Run only when asked* (both exist to serve a kept value):
turning one on clears the other. The saving is in what's held *after* a run; while
the next node is reading it the table still has to exist.

## Light and dark

**Settings ▸ General ▸ Appearance ▸ Theme** switches the whole window between
**Dark** (the default), **Light**, **Dark Slate**, **Daylight**, **Press**,
**Light Steel**, **Light Classic** and
**Follow the system**, live, without re-running anything. The canvas changes
with it: in Light it is a neutral grey inside a dark violet frame, and each
node's title strip is filled with its category's colour, which still shows
when you zoom right out. Daylight is a calmer light theme in slate; Press is
black lines and square corners, the highest contrast of them. No theme draws
drop shadows; a dashboard tile gets one only when its Format turns Shadow
on. Dark Slate is the same design in navy. A chart still on Plotly's own default look
is drawn dark on a dark theme's cards; a chart you styled keeps its look. Wire colours, status lights, frames and the minimap are all
re-tuned for the lighter ground. A colour you pick for a node, frame or page is
yours and stays as you set it.

### Your own theme

A theme is a small text file. Put a `.toml` file in the `themes` folder of
your flograph user folder and it appears in the Theme list under its file
name. It only needs the colours it changes; everything else comes from the
theme it is `based_on`:

```toml
[meta]
label = "Light, warmer"
based_on = "light"

[canvas]
CANVAS_BG = "#ece8e1"
```

The built-in `dark.toml` lists every colour there is to set, grouped into
sections (`ui`, `chrome`, `canvas`, `status`, `wires`, `editor`, `syntax`, …),
with a comment on each. A file that can't be read falls back to Dark rather
than stopping the app. **Tools ▸ Theme Customiser…** edits all of it with
colour pickers and live preview — see [[Themes]], which also says what every
setting does and which one wins when two could colour the same thing.

## Panels

The panels round the canvas (the Library on the left, Properties, Code and Log
on the right, the Inspector along the bottom) are separated from it by a thin
line. Drag that line to resize a side. Drag it nearly to the edge of the
window and let go, and that whole side folds away; a thin bar is left at the
window's edge in its place. Drag the bar back out, or double-click it, to
bring the side back (it lights up under the mouse). Double-clicking the line
folds a side away too, and
**Ctrl+Shift+H** folds away every side at once. A panel's own **×** still
closes just that panel; for panels sharing a spot as tabs, right-click a tab
to float or close that panel.

With nothing selected the Inspector says how the last run went; click a
node's name in the Log to jump to that node.

## Frames

**Ctrl+G** wraps the selection in a comment frame. Drag a frame by its
**title bar** and its contents come with it. Frames can also gate execution
(*run only when asked*, *run on its own*) from their right-click menu.

What is inside a frame that is switched off, or runs only when asked, is saved
with the project, so [[Running Headless|`flograph run`]] holds back the same
steps as the app.

## More canvas tabs

A big flow does not have to be worked on all at once.

- **Right-click a frame's title bar ▸ Open in New Tab** gives the frame a
  tab of its own. Only the frame shows: the rest of the canvas is out of
  view and out of reach, so a click, **Ctrl+A** or a drag-select only ever
  lands on what is in it. A wire that leaves the frame ends at its edge
  with a label naming the node at the other end — click the label to go
  there on the **Model** tab.
  It is the same canvas, not a copy: an edit there is an edit to the flow.
  A jump to a node outside the frame — Find Node, the Navigator — goes back
  to the **Model** tab to show it, and **Close Tab** on the tab leaves the
  frame exactly where it is.
- **+ ▸ Model canvas** on the page bar adds a canvas *of its own*: another
  surface, with its own nodes, for a part of the work that does not belong
  in the middle of everything else. Nodes you add while it is showing land
  on it, and the **Model** tab does not draw them.

One flow either way. A wire is only ever drawn between two nodes on the
same canvas, but nothing else stops at the edge: **Goto / From** picks a
value up on any canvas, `${variables}` reach everywhere, a report page
embeds `![[Any Node]]` wherever it lives, and **Run All** runs the lot.
Copy and paste moves work from one canvas to another. A Goto or From's
right-click **Go to…** takes you to the other end on whichever tab it is
on — opening a box's tab again if you had closed it.

Every canvas tab keeps its own zoom and place and is saved with the
project. Right-click one for **Rename**, a colour, a group, **Duplicate**
(a canvas of its own is copied with everything on it) and **Delete**,
which takes the canvas's nodes with it after asking. One **Ctrl+Z** brings
the whole canvas back. A tab that only looks at a frame or a box says
**Close Tab** instead: closing it changes nothing on the canvas.

Canvas tabs belong to the **Model** tab, which is their header: click the
chevron on it to fold them away when the bar gets busy, and again to bring
them back. The count on the tab says how many are put away, and whichever
one you are looking at stays on the bar. Canvas tabs stay with the Model
tab: they are not offered a group of their own, and dragging one reorders
it among the other canvases rather than moving it out.

**Right-click the Model tab** — or any group's header, a page tab, or the
empty strip past the last tab — to read what it holds, go straight to one
of them, or add a page with **New ▸**. The list is there whether the
section is folded or not, so a page you know the name of is one
right-click away rather than an unfold and a hunt.

**The bar opens the way you left it.** Which sections are folded away,
whether the Model tab's canvases are, and the zoom and place of every
canvas tab are all kept in the project, so a flow handed to somebody else
opens on what you were looking at. They are saved by a **save** — folding
a section or panning a canvas is not itself a change to the project and
never marks it as one, so a fold you make and never save is a fold you
keep for that session only.

## A frame as a model canvas

A frame can stop being a region and become a **box**: right-click it ▸
**Turn into a Model Canvas**. What was inside moves onto a canvas of its
own, and the frame draws where it stood as a node-sized box standing for
it — a block of the flow in one square. **Double-click the box** to open
that canvas; its tab is only a view of it, so **Close Tab** puts the view
away and changes nothing, and double-clicking the box opens it again.
**Turn back into a Frame** brings the contents out to the canvas the box
sits on, laid out from the box's own corner — down and to the right — with
the region grown to hold them. One **Ctrl+Z** undoes either conversion
whole.

Inside the box's canvas, each declared port draws a pill beside the port
it names — `sales →` on the way in, `→ totals` on the way out — so a wire
that leaves the canvas says where it goes.

The box's edges are its **inputs and outputs**. Every wire that crossed
the frame's edge becomes a declared port, named after the port it lands
on; right-click ▸ **Inputs and Outputs…** chooses which ports the box
shows and what each is called. A wire to a declared port is a real wire to
the node behind it — the name only decides what the box calls it — so
nothing about how the flow runs changes, and **Run All** still runs
everything inside.

Ordinary frames are untouched by all this: a frame still gathers whatever
sits inside it, still folds to a box with **Collapse frame**, and still
gates a run.

Resting on a folded frame's chevron **outlines where it would reopen to**,
in the frame's own colour, so what it is about to grow back over — and take
in — is visible before you click rather than after.

A frame **reopening does not rearrange the canvas**. It grows back over
whatever has been put in the space it vacated, and anything the region now
covers is inside the frame — drawn inside it, and folded into it next time
it folds, which one Ctrl+Z undoes. The one thing that gives way is a frame
this one is *inside*: a parent stretches to hold a child that comes back
bigger than the room it is in, and stays that size afterwards.

## Wires without wires

**Goto / From** nodes carry a value across the canvas without a line: name it
at the Goto, pick it up at any number of Froms. A **Variables** node does the
same for settings — see [[Flow Variables]].

## Order edges

Sometimes order matters but no data passes — write a file, *then* read it
back. Every node has a small **flow pin** off each upper corner; drag one to
another node's and you have said "that one first". The dashed arc carries
nothing but is a real dependency: the dependent re-runs when its prerequisite
changes, and is held back if the prerequisite fails or is switched off.

The pins stay hidden until something is wired to them. Bring them up by
holding **Q**, via **Settings ▸ Canvas ▸ Show flow pins**, or per node from
its Appearance dialog. Right-click a dashed arc for **What is this?**

## Running

| Action | Binding |
| --- | --- |
| Run all | **F5** |
| Run selected | **F6** |
| Cancel | **Esc** |
| Run to this node | right-click a node |
| Find the pages that show a node | right-click it ▸ **Where Is This Used?** |

Execution is a topological walk of the *dirty* subgraph on background
threads. Independent branches run at the same time, up to a worker limit
(**Settings ▸ General ▸ Nodes to run at once**, Auto by default). A node that
cannot share the process declares `NODE["exclusive"] = True` and runs alone.
Cancellation is cooperative and stops every node in flight.

**Ctrl+Z** undoes anything — every graph mutation is on the undo stack.

See [[Keyboard Shortcuts]] for the complete list.
