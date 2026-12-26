"""Regenerate src/flograph/docs/Themes.md: the hand-written guide below plus
a key table built from `themes/reference.py` and the reference theme, so the
handbook can never disagree with the code.

    python scripts/gen_theme_docs.py
"""
from pathlib import Path

from flograph.ui import themes
from flograph.ui.themes import reference

INTRO = """\
# Themes

A theme is a small text file of colours and a few drawing choices. flograph
ships **Dark**, **Light**, **Dark Slate**, **Daylight**, **Press**, **Light Steel**
and **Light Classic** (Light as it was before; `light` in a theme file); you can make your own, either
by hand or with the **Theme Customiser**, and switch between them from
**View ▸ Theme** or **Settings ▸ General ▸ Appearance**.

## The Theme Customiser

**Tools ▸ Theme Customiser…** edits every setting with the app following live:

- **Colours** — every setting with a swatch, a hex box and a ↺ button that puts
  the starting theme's value back. Select a setting to read what it does.
- **Text** — the whole theme as text in the code editor, each colour on a
  swatch of itself; double-click a colour to pick another. A wrong line is
  marked, and the app keeps the last good version until it is fixed.
- **Preview** — labelled examples: buttons, inputs and choices in their normal,
  default, focused, disabled and error states, a list, tabs, and a small canvas
  with nodes (normal, selected, broken, bypassed), every port colour, the
  three wire states and frames on a light and a dark colour.
- **⌖ Select element** — click any part of the app and the list jumps to the
  settings that style it.
- **Checks** — warnings, as you edit, for text, the keyboard-focus ring, wires,
  selection and code colours that are hard to see (WCAG contrast: 4.5:1 for
  text, 3:1 for things you must spot, 2:1 where a hairline only has to be
  visible). They are advice about a design choice: a theme with warnings still
  loads and works. Click one to go to the settings it is about.

Nothing is written until **Save theme**, which writes
`<your flograph folder>/themes/<name>.toml` listing only what differs from the
theme you started from. Closing without saving puts your saved theme back.

## A theme file

```toml
[meta]
label = "Light, warmer"
based_on = "light"        # inherits everything it does not set

[canvas]
CANVAS_BG = "#ece8e1"

[style]
node_corner_radius = 0    # square nodes
```

A key a theme does not set comes from `based_on` (default `dark`, which sets
every key). A file that cannot be read falls back to Dark rather than stopping
the app.

## Which setting wins

""" + reference.PRECEDENCE + """
## Interaction states

What a theme can say about states today, and where it comes from:

- **Selected** (nodes, wires, frames, tiles) — `canvas.SELECTION_OUTLINE`.
  Lists and menus use `ui.highlight`; the code editor `editor.SELECTION_BG`.
- **Keyboard focus** on a text input — `ui.input_focus`, `style.focus_width`
  thick (themes with `flat_controls`). Other controls use the style's own rim.
- **Hover** — the title bar and toolbar use `chrome.hover`/`pressed`; widgets
  with their own stylesheet use `surface.hover`/`pressed`; a wire or node under
  the pointer is drawn heavier in its own colour. Hover colours for nodes,
  ports and wires are not separate settings yet.
- **Disabled** — `ui.disabled_text`, `disabled_base`, `disabled_button`.
- **Bypassed / broken** — `canvas.BYPASS`; `NODE_HEADER_BROKEN` and
  `NODE_BORDER_BROKEN`.
- **Wire being dragged** — `WIRE_PENDING` (no target), `WIRE_VALID` (compatible
  port), `WIRE_INVALID` (incompatible).

## Colour is not the only signal

A broken node also carries a ⚠ in its title; a wire being dragged to an
incompatible port is dashed as well as red; a node's state shows in a light
*and* in its position in the run. The light of a step that stopped has a cross
on it, one that is out of date is hollow, and one that left something out is a
triangle. The others are told apart by colour only, and so is a stopped step on
the minimap: if that matters to you, the Preview and the contrast checks help
you pick colours that differ in lightness as well as hue.

## The redesign's palette

**Light Classic** and **Dark Slate** follow the palette of the 2026 UI redesign
(`docs/design/ui-ux-redesign-2026/`). **Dark** is the original dark theme,
unchanged, and remains the default. The redesign names its colours by role;
this is where each role lives in a theme file:

| Redesign colour | Theme keys | Light Classic | Dark Slate |
| --- | --- | --- | --- |
| App background | `ui.window`, `ui.dock_title`, `chrome.bar_bg` | `#f4f6fa` | `#202a39` / `#141922` |
| Canvas | `canvas.CANVAS_BG` | `#e3e8ef` | `#111821` |
| Panel | `ui.panel`, `ui.base`, `surface.base` | `#ffffff` | `#202a39` / `#1a2230` |
| Node / card | `canvas.NODE_BODY`, `canvas.NODE_HEADER` | `#ffffff` | `#273344` |
| Border | `ui.line`, `ui.panel_border`, `surface.border` | `#d8e0ea` | `#364559` |
| Primary text | `ui.text`, `ui.window_text`, `canvas.NODE_TEXT` | `#1d2939` | `#e6edf7` |
| Secondary text | `ui.mid`, `canvas.NODE_SUBTEXT`, `surface.text_dim` | `#5b6b7d` | `#a7b7cb` |
| Accent | `ui.accent`, `ui.highlight`, `canvas.SELECTION_OUTLINE` | `#2869e8` | `#7aa9ff` |
| Default wires | `wires.dataframe`, `wires.series` | `#4f8696` | `#60899a` |

Light Classic's canvas is a shade darker than the redesign's `#eef2f7`, which was too
close to white for a white node to stand off it.

## Every setting

Defaults are the reference theme's (Dark). "Only when `flat_controls` is on"
means the setting has no effect in a theme that leaves that choice off.

"""

OUTRO = """
## Notes

- `category_colours` uses a fixed set of category colours chosen by flograph
  (io blue, transform violet, viz amber …); a theme turns them on or off but
  does not recolour them. They affect a node's outline and a thin tint, never
  its header.
- `FRAME_*` values are alphas. A frame's own colour is set on the frame
  (right-click ▸ colour), so overlapping frames mix.
- A `pin` in `PIN_STALE` / `PIN_HELD` is a node's **freeze** pin — the amber
  or cyan badge on a frozen node — not a port.
"""


def build() -> str:
    return INTRO + reference.markdown_tables(themes.load("dark")) + OUTRO


if __name__ == "__main__":
    target = (Path(__file__).resolve().parent.parent
              / "src" / "flograph" / "docs" / "Themes.md")
    target.write_text(build(), encoding="utf-8")
    print("wrote", target)
