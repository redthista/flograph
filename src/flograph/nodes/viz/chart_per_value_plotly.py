"""Chart per Value (Plotly)

One interactive chart for every distinct value of a column — the same plot
repeated across regions, products, months — shown as a stack on the card
and on a dashboard tile, each one with Plotly's own hover, zoom and pan.
The chart's **Color by**, **Color from column** and **Color map (JSON)**
settings work the same way as Show Plotly.

Set "Split by" to the column to loop over and set up the chart as you would
on Show Plotly. Each chart sees only that group's rows. The charts come in
the order of the values: by number and by date, also when those are held as
text. Rows with nothing in the Split by column are on no chart, and the step
says how many.

**Amounts and dates held as text.** Plain digits such as 1200.50 are drawn
as the numbers they are. A cell like 1,234.50, £5 or 12% stops the step,
which then offers to put a Convert Types step in front; words among the
amounts are left out, and the step says how many. A column of days held as
text is read in the flow's date order and drawn to scale, or by name, a place
for each day, in a histogram or density chart without Bins and where a setting
goes by places: sorted categories, a range from -0.5 to 2.5, a line at 2. Any
other label stays as it is written: months, quarters, times of day, and
days with a TBC or a Total among them.

This is the Plotly half of Chart per Value. The mechanism is identical and
is not special-cased in either node: the node returns a **list** of
figures, and flograph renders a list as a stack wherever a single one would
go. The only difference is what the list holds — matplotlib figures draw
onto a figure card, Plotly figures become HTML on a web-view card — and
both are laid out by the same rules, so a stack of either arranges the same
way on the canvas, on a dashboard and in a report.

**Every chart type and setting Show Plotly has**: twenty-eight chart kinds,
the encodings, facets, trendlines, bins, palettes and axis settings, each
one appearing only for the chart kinds that have it, in the same folding
sections, and the styling sections — legend, axis
titles, gridlines, tick formats, a reference line, a note, fonts,
backgrounds, and the **Layout / Traces / Interactivity (JSON)** escape
hatches that reach the rest of plotly — applied to every panel in the
stack. A setting added to one node has to be added to the other by hand —
see the note above `_figure_lock` below for why.

**Bar mode** only matters for bar and histogram. Plotly stacks multiple
series on top of each other by default; **group** stands them side by
side, which is what you want when the point is to compare them. **stack**
is Plotly's own default, for when the total is the thing being read, and
**overlay** draws them on top of one another.

**Same Y scale** bounds every chart by the whole table, so the panels can
be compared by eye. **Min Y / Max Y** override that with a number of your
own: leave one blank to pin only the other end, and leave both blank —
which is the default — for the derived scale. A pinned bound is used
exactly as typed, with none of the 5% headroom a derived one gets, so Min
Y 0 puts the axis on zero. They work with Same Y scale off too: there each
chart is still scaled to its own rows, but the end you pinned stays put.
(This is the one setting that means something different here than on Show
Plotly, where the two boxes are simply the axis range and both are needed.)
Box, violin, histogram and the other distribution kinds derive their own
value axis, as do pie, treemap and the rest with no Y axis at all, so the
shared scale is skipped for those.

**Fill** is the plain choice: all of them **down** the page, or all of them
**across** it. With Columns and Rows both at 0 that is exactly what you
get — one column, or one row that scrolls sideways.

**Columns / Rows** constrain it into a grid: Columns 3 gives three across
and as many rows as it takes; Rows 2 gives two down and as many columns.
Set both for a fixed grid — if there are more charts than cells it grows
along the fill direction rather than hiding any.

**Scale %** zooms the card's contents the way it does on the single-chart
nodes: below 100 the charts are drawn smaller and more of the stack fits
on the card, above 100 they are drawn larger and you scroll. Here it is
the embedded browser's own zoom, so the charts stay crisp rather than
being magnified. It changes how much you see, not how big the card is —
Width and Height do that.

Scale, Width, Height, Columns, Rows and Fill are all marked
`"cosmetic": True`, so resizing the card or re-arranging the charts
never marks the node dirty — re-running a slow split just to show it
smaller, or in two columns, would be absurd.

**The style input** takes a Plotly Style's **style** output, the way
Show Table takes a Table Style, and styles every panel with it. The style
is the base and this node's own settings go on top — anything set here
wins, anything left at its default comes from the style — except a style's
title, which would replace each panel's own.

"Max charts" is a guard, not a preference: splitting on a high-cardinality
column by accident would otherwise build thousands of figures and hang the
run. It logs when it trims. The default is lower here than on the
matplotlib node: the page carries plotly.js once and each extra chart adds
little to its size, but every one of them is a live, interactive plot in
the same document, and that is what gets expensive to draw.

**This node stands alone.** Every chart kind, every setting and the logic
that turns them into a `px.<kind>()` call live directly below rather than
in a shared `core` module, so the file can be copied into a user-nodes
folder on an older flograph and will work there — including sharing the
one figure lock with everything else, which it parks in `sys.modules` when
there is no `core.plotly_spec` to take it from.

**Show Plotly** carries an identical copy of everything from `_KINDS`
down to `_apply_styling` — the same 28 chart kinds, the same settings, and
the same styling block — by construction, not by sharing code, so anything
added here has to be added there too. That trade was deliberate: importing
this from a shared module used to keep the two in lockstep automatically —
see `tests/test_plotly_kinds.py` and `tests/test_plotly_styling.py`, which
check the two copies agree, and `tests/test_plotly_spec.py`, which checks
each copy's `_KIND_ARGS` table against the plotly actually installed.

Needs the optional 'plotly' extra; install it from Tools > Manage Packages
if it is missing.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Optional

NODE = {
    "label": "Chart per Value (Plotly)",
    "category": "Viz",
    "version": "2.6",
    "card": "webview",
    "inputs": [("table", "dataframe"),
               ("compare", "dataframe", {"optional": True}),
               ("style", "object",
                {"optional": True, "suggest": ["flograph.viz.plotly_style"]})],
    "outputs": [("figures", "any")],
}

#: Chart kinds in dropdown order — grouped by family, the everyday ones
#: first. Each name is the Plotly Express function that draws it, so what
#: the dropdown says is also what plotly's own documentation calls it.
_KINDS: tuple[str, ...] = (
    # x/y charts
    "line", "scatter", "bar", "area", "funnel", "timeline",
    # one variable's distribution
    "histogram", "box", "violin", "strip", "ecdf",
    "density_heatmap", "density_contour",
    # parts of a whole
    "pie", "funnel_area", "sunburst", "treemap", "icicle",
    # many variables at once
    "scatter_matrix", "parallel_coordinates", "parallel_categories",
    # three axes
    "scatter_3d", "line_3d",
    "scatter_polar", "line_polar", "bar_polar",
    "scatter_ternary", "line_ternary",
)

#: The kinds whose value axis is a count or a distribution the figure
#: derives itself, rather than a column that can be bounded. This node
#: skips its shared Y scale for these, and `_build()` fills in `x` rather
#: than `y` when nothing is chosen: a histogram of a column is what
#: "histogram" means, where filling `y` would make a two-dimensional one.
_DISTRIBUTION_KINDS: frozenset[str] = frozenset({
    "histogram", "box", "violin", "strip", "ecdf",
    "density_heatmap", "density_contour",
})

#: Arguments that name the columns a chart is built from, as opposed to the
#: ones that decorate it. `_build()` treats a missing role column as an
#: error worth naming, since the chart cannot be drawn without it.
_ROLE_ARGS: frozenset[str] = frozenset({
    "x", "y", "z", "x_start", "x_end", "names", "values", "path",
    "dimensions", "r", "theta", "a", "b", "c",
})

_KIND_ARGS: dict[str, frozenset[str]] = {
    'line': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_discrete_map', 'color_discrete_sequence',
        'custom_data', 'error_x', 'error_x_minus', 'error_y',
        'error_y_minus', 'facet_col', 'facet_col_spacing',
        'facet_col_wrap', 'facet_row', 'facet_row_spacing',
        'hover_data', 'hover_name', 'line_dash', 'line_dash_map',
        'line_dash_sequence', 'line_group', 'line_shape', 'log_x',
        'log_y', 'markers', 'orientation', 'range_x', 'range_y',
        'render_mode', 'symbol', 'symbol_map', 'symbol_sequence',
        'text', 'x', 'y'
    }),
    'scatter': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_continuous_midpoint', 'color_continuous_scale',
        'color_discrete_map', 'color_discrete_sequence', 'custom_data',
        'error_x', 'error_x_minus', 'error_y', 'error_y_minus',
        'facet_col', 'facet_col_spacing', 'facet_col_wrap', 'facet_row',
        'facet_row_spacing', 'hover_data', 'hover_name', 'log_x',
        'log_y', 'marginal_x', 'marginal_y', 'opacity', 'orientation',
        'range_color', 'range_x', 'range_y', 'render_mode', 'size',
        'size_max', 'symbol', 'symbol_map', 'symbol_sequence', 'text',
        'trendline', 'trendline_color_override', 'trendline_options',
        'trendline_scope', 'x', 'y'
    }),
    'bar': frozenset({
        'animation_frame', 'animation_group', 'barmode', 'base',
        'category_orders', 'color', 'color_continuous_midpoint',
        'color_continuous_scale', 'color_discrete_map',
        'color_discrete_sequence', 'custom_data', 'error_x',
        'error_x_minus', 'error_y', 'error_y_minus', 'facet_col',
        'facet_col_spacing', 'facet_col_wrap', 'facet_row',
        'facet_row_spacing', 'hover_data', 'hover_name', 'log_x',
        'log_y', 'opacity', 'orientation', 'pattern_shape',
        'pattern_shape_map', 'pattern_shape_sequence', 'range_color',
        'range_x', 'range_y', 'text', 'text_auto', 'x', 'y'
    }),
    'area': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_discrete_map', 'color_discrete_sequence',
        'custom_data', 'facet_col', 'facet_col_spacing',
        'facet_col_wrap', 'facet_row', 'facet_row_spacing', 'groupnorm',
        'hover_data', 'hover_name', 'line_group', 'line_shape', 'log_x',
        'log_y', 'markers', 'orientation', 'pattern_shape',
        'pattern_shape_map', 'pattern_shape_sequence', 'range_x',
        'range_y', 'symbol', 'symbol_map', 'symbol_sequence', 'text',
        'x', 'y'
    }),
    'funnel': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_discrete_map', 'color_discrete_sequence',
        'custom_data', 'facet_col', 'facet_col_spacing',
        'facet_col_wrap', 'facet_row', 'facet_row_spacing',
        'hover_data', 'hover_name', 'log_x', 'log_y', 'opacity',
        'orientation', 'range_x', 'range_y', 'text', 'x', 'y'
    }),
    'timeline': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_continuous_midpoint', 'color_continuous_scale',
        'color_discrete_map', 'color_discrete_sequence', 'custom_data',
        'facet_col', 'facet_col_spacing', 'facet_col_wrap', 'facet_row',
        'facet_row_spacing', 'hover_data', 'hover_name', 'opacity',
        'pattern_shape', 'pattern_shape_map', 'pattern_shape_sequence',
        'range_color', 'range_x', 'range_y', 'text', 'x_end', 'x_start',
        'y'
    }),
    'histogram': frozenset({
        'animation_frame', 'animation_group', 'barmode', 'barnorm',
        'category_orders', 'color', 'color_discrete_map',
        'color_discrete_sequence', 'cumulative', 'facet_col',
        'facet_col_spacing', 'facet_col_wrap', 'facet_row',
        'facet_row_spacing', 'histfunc', 'histnorm', 'hover_data',
        'hover_name', 'log_x', 'log_y', 'marginal', 'nbins', 'opacity',
        'orientation', 'pattern_shape', 'pattern_shape_map',
        'pattern_shape_sequence', 'range_x', 'range_y', 'text_auto',
        'x', 'y'
    }),
    'box': frozenset({
        'animation_frame', 'animation_group', 'boxmode',
        'category_orders', 'color', 'color_discrete_map',
        'color_discrete_sequence', 'custom_data', 'facet_col',
        'facet_col_spacing', 'facet_col_wrap', 'facet_row',
        'facet_row_spacing', 'hover_data', 'hover_name', 'log_x',
        'log_y', 'notched', 'orientation', 'points', 'range_x',
        'range_y', 'x', 'y'
    }),
    'violin': frozenset({
        'animation_frame', 'animation_group', 'box', 'category_orders',
        'color', 'color_discrete_map', 'color_discrete_sequence',
        'custom_data', 'facet_col', 'facet_col_spacing',
        'facet_col_wrap', 'facet_row', 'facet_row_spacing',
        'hover_data', 'hover_name', 'log_x', 'log_y', 'orientation',
        'points', 'range_x', 'range_y', 'violinmode', 'x', 'y'
    }),
    'strip': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_discrete_map', 'color_discrete_sequence',
        'custom_data', 'facet_col', 'facet_col_spacing',
        'facet_col_wrap', 'facet_row', 'facet_row_spacing',
        'hover_data', 'hover_name', 'log_x', 'log_y', 'orientation',
        'range_x', 'range_y', 'stripmode', 'x', 'y'
    }),
    'ecdf': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_discrete_map', 'color_discrete_sequence',
        'ecdfmode', 'ecdfnorm', 'facet_col', 'facet_col_spacing',
        'facet_col_wrap', 'facet_row', 'facet_row_spacing',
        'hover_data', 'hover_name', 'line_dash', 'line_dash_map',
        'line_dash_sequence', 'lines', 'log_x', 'log_y', 'marginal',
        'markers', 'opacity', 'orientation', 'range_x', 'range_y',
        'render_mode', 'symbol', 'symbol_map', 'symbol_sequence',
        'text', 'x', 'y'
    }),
    'density_heatmap': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color_continuous_midpoint', 'color_continuous_scale',
        'facet_col', 'facet_col_spacing', 'facet_col_wrap', 'facet_row',
        'facet_row_spacing', 'histfunc', 'histnorm', 'hover_data',
        'hover_name', 'log_x', 'log_y', 'marginal_x', 'marginal_y',
        'nbinsx', 'nbinsy', 'opacity', 'orientation', 'range_color',
        'range_x', 'range_y', 'text_auto', 'x', 'y', 'z'
    }),
    'density_contour': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_discrete_map', 'color_discrete_sequence',
        'facet_col', 'facet_col_spacing', 'facet_col_wrap', 'facet_row',
        'facet_row_spacing', 'histfunc', 'histnorm', 'hover_data',
        'hover_name', 'log_x', 'log_y', 'marginal_x', 'marginal_y',
        'nbinsx', 'nbinsy', 'orientation', 'range_x', 'range_y',
        'text_auto', 'trendline', 'trendline_color_override',
        'trendline_options', 'trendline_scope', 'x', 'y', 'z'
    }),
    'pie': frozenset({
        'category_orders', 'color', 'color_discrete_map',
        'color_discrete_sequence', 'custom_data', 'facet_col',
        'facet_col_spacing', 'facet_col_wrap', 'facet_row',
        'facet_row_spacing', 'hole', 'hover_data', 'hover_name',
        'names', 'opacity', 'values'
    }),
    'funnel_area': frozenset({
        'color', 'color_discrete_map', 'color_discrete_sequence',
        'custom_data', 'hover_data', 'hover_name', 'names', 'opacity',
        'values'
    }),
    'sunburst': frozenset({
        'branchvalues', 'color', 'color_continuous_midpoint',
        'color_continuous_scale', 'color_discrete_map',
        'color_discrete_sequence', 'custom_data', 'hover_data',
        'hover_name', 'ids', 'maxdepth', 'names', 'parents', 'path',
        'range_color', 'values'
    }),
    'treemap': frozenset({
        'branchvalues', 'color', 'color_continuous_midpoint',
        'color_continuous_scale', 'color_discrete_map',
        'color_discrete_sequence', 'custom_data', 'hover_data',
        'hover_name', 'ids', 'maxdepth', 'names', 'parents', 'path',
        'range_color', 'values'
    }),
    'icicle': frozenset({
        'branchvalues', 'color', 'color_continuous_midpoint',
        'color_continuous_scale', 'color_discrete_map',
        'color_discrete_sequence', 'custom_data', 'hover_data',
        'hover_name', 'ids', 'maxdepth', 'names', 'parents', 'path',
        'range_color', 'values'
    }),
    'scatter_matrix': frozenset({
        'category_orders', 'color', 'color_continuous_midpoint',
        'color_continuous_scale', 'color_discrete_map',
        'color_discrete_sequence', 'custom_data', 'dimensions',
        'hover_data', 'hover_name', 'opacity', 'range_color', 'size',
        'size_max', 'symbol', 'symbol_map', 'symbol_sequence'
    }),
    'parallel_coordinates': frozenset({
        'color', 'color_continuous_midpoint', 'color_continuous_scale',
        'dimensions', 'range_color'
    }),
    'parallel_categories': frozenset({
        'color', 'color_continuous_midpoint', 'color_continuous_scale',
        'dimensions', 'dimensions_max_cardinality', 'range_color'
    }),
    'scatter_3d': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_continuous_midpoint', 'color_continuous_scale',
        'color_discrete_map', 'color_discrete_sequence', 'custom_data',
        'error_x', 'error_x_minus', 'error_y', 'error_y_minus',
        'error_z', 'error_z_minus', 'hover_data', 'hover_name', 'log_x',
        'log_y', 'log_z', 'opacity', 'range_color', 'range_x',
        'range_y', 'range_z', 'size', 'size_max', 'symbol',
        'symbol_map', 'symbol_sequence', 'text', 'x', 'y', 'z'
    }),
    'line_3d': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_discrete_map', 'color_discrete_sequence',
        'custom_data', 'error_x', 'error_x_minus', 'error_y',
        'error_y_minus', 'error_z', 'error_z_minus', 'hover_data',
        'hover_name', 'line_dash', 'line_dash_map',
        'line_dash_sequence', 'line_group', 'log_x', 'log_y', 'log_z',
        'markers', 'range_x', 'range_y', 'range_z', 'symbol',
        'symbol_map', 'symbol_sequence', 'text', 'x', 'y', 'z'
    }),
    'scatter_polar': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_continuous_midpoint', 'color_continuous_scale',
        'color_discrete_map', 'color_discrete_sequence', 'custom_data',
        'direction', 'hover_data', 'hover_name', 'log_r', 'opacity',
        'r', 'range_color', 'range_r', 'range_theta', 'render_mode',
        'size', 'size_max', 'start_angle', 'symbol', 'symbol_map',
        'symbol_sequence', 'text', 'theta'
    }),
    'line_polar': frozenset({
        'animation_frame', 'animation_group', 'category_orders',
        'color', 'color_discrete_map', 'color_discrete_sequence',
        'custom_data', 'direction', 'hover_data', 'hover_name',
        'line_close', 'line_dash', 'line_dash_map',
        'line_dash_sequence', 'line_group', 'line_shape', 'log_r',
        'markers', 'r', 'range_r', 'range_theta', 'render_mode',
        'start_angle', 'symbol', 'symbol_map', 'symbol_sequence',
        'text', 'theta'
    }),
    'bar_polar': frozenset({
        'animation_frame', 'animation_group', 'barmode', 'barnorm',
        'base', 'category_orders', 'color', 'color_continuous_midpoint',
        'color_continuous_scale', 'color_discrete_map',
        'color_discrete_sequence', 'custom_data', 'direction',
        'hover_data', 'hover_name', 'log_r', 'pattern_shape',
        'pattern_shape_map', 'pattern_shape_sequence', 'r',
        'range_color', 'range_r', 'range_theta', 'start_angle', 'theta'
    }),
    'scatter_ternary': frozenset({
        'a', 'animation_frame', 'animation_group', 'b', 'c',
        'category_orders', 'color', 'color_continuous_midpoint',
        'color_continuous_scale', 'color_discrete_map',
        'color_discrete_sequence', 'custom_data', 'hover_data',
        'hover_name', 'opacity', 'range_color', 'size', 'size_max',
        'symbol', 'symbol_map', 'symbol_sequence', 'text'
    }),
    'line_ternary': frozenset({
        'a', 'animation_frame', 'animation_group', 'b', 'c',
        'category_orders', 'color', 'color_discrete_map',
        'color_discrete_sequence', 'custom_data', 'hover_data',
        'hover_name', 'line_dash', 'line_dash_map',
        'line_dash_sequence', 'line_group', 'line_shape', 'markers',
        'symbol', 'symbol_map', 'symbol_sequence', 'text'
    }),
}
#: Named colour sequences for a *categorical* colour, resolved against
#: `px.colors.qualitative` at build time. Plotly takes a list of colours
#: rather than a palette name, so the name has to be looked up.
_COLOR_SEQUENCES: tuple[str, ...] = (
    "Plotly", "D3", "G10", "T10", "Set1", "Set2", "Set3", "Dark2",
    "Pastel1", "Pastel2", "Antique", "Bold", "Pastel", "Prism", "Safe",
    "Vivid", "Alphabet", "Dark24", "Light24",
)

#: Named colour scales for a *continuous* colour. Plotly resolves these
#: from the name itself, so they are passed through untouched. Sequential
#: first, then the diverging ones, which are the ones worth a midpoint.
_COLOR_SCALES: tuple[str, ...] = (
    "Viridis", "Cividis", "Plasma", "Inferno", "Magma", "Turbo",
    "Blues", "Greens", "Reds", "Purples", "Oranges", "Greys",
    "YlGnBu", "YlOrRd", "Portland", "Electric", "Hot", "Jet", "Rainbow",
    "RdBu", "RdYlGn", "Spectral", "Balance", "Curl", "Delta", "Tealrose",
    "Temps", "Tropic", "Picnic", "Earth",
)

#: Figure themes. Plotly's own names — `template=None` is "default", which
#: means whatever plotly's global default is set to.
_TEMPLATES: tuple[str, ...] = (
    "default", "plotly", "plotly_white", "plotly_dark", "ggplot2",
    "seaborn", "simple_white", "presentation", "none",
)


#: Arguments every px function takes, so they are not in the per-kind
#: table and no chart kind hides them.
_UNIVERSAL_ARGS: frozenset[str] = frozenset({
    "title", "subtitle", "template", "labels", "width", "height",
})


def _kinds_taking(*args: str) -> list[str]:
    """The chart kinds whose px function accepts any of `args`.

    This is what makes a param's `visible_when` self-maintaining: a row
    that feeds `trendline` is shown for exactly the kinds that have a
    trendline, worked out from the signature table rather than from a list
    somebody has to remember to update.
    """
    if any(a in _UNIVERSAL_ARGS for a in args):
        return list(_KINDS)
    return [k for k in _KINDS if any(a in _KIND_ARGS[k] for a in args)]


# Every row below is a ParamSpec dict plus, at most, these three private
# keys, which `_params()` strips before handing the row to the node:
#
#   "arg"      the px argument this row feeds. Decides which kinds show it
#              (via _kinds_taking) and how _build() emits it.
#   "kinds"    an explicit kind list, for the few rows whose visibility
#              isn't a straight read of one px argument.
#   "advanced" a deeper setting. No longer read by the panel — sections
#              are `_SECTION_GROUPS` — but still a note of which rows are
#              everyday and which aren't.
#
# Order is the order of the properties panel: what the chart is made of,
# then what it is coloured and split by, then the shape of the chart
# itself, then axes, then theme, then the card.
_ROWS: list[dict[str, Any]] = [
    {"name": "kind", "type": "choice", "label": "Kind",
     "options": list(_KINDS), "default": "line"},
    # Once a tick that revealed the deeper two-thirds of the panel; those
    # rows sit in folded sections now (`_SECTION_GROUPS`). Kept, hidden, so
    # a flow saved with it still opens.
    {"name": "more", "type": "bool", "label": "More options",
     "default": False, "cosmetic": True, "hidden": True},

    # ---------------------------------------------------- what to plot
    {"name": "x", "type": "columns", "label": "X column", "multi": False,
     "default": "", "placeholder": "(index)", "arg": "x"},
    {"name": "y", "type": "columns", "label": "Y columns", "default": "",
     "placeholder": "comma separated; empty = all numeric", "arg": "y"},
    {"name": "z", "type": "columns", "label": "Z column", "multi": False,
     "default": "", "placeholder": "the value at each x/y", "arg": "z"},
    {"name": "x_start", "type": "columns", "label": "Start column",
     "multi": False, "default": "", "placeholder": "when each bar begins",
     "arg": "x_start"},
    {"name": "x_end", "type": "columns", "label": "Finish column",
     "multi": False, "default": "", "placeholder": "when each bar ends",
     "arg": "x_end"},
    {"name": "names", "type": "columns", "label": "Labels column",
     "multi": False, "default": "", "placeholder": "one slice per value",
     "arg": "names"},
    {"name": "values", "type": "columns", "label": "Values column",
     "multi": False, "default": "", "placeholder": "how big each slice is",
     "arg": "values"},
    {"name": "path", "type": "columns", "label": "Hierarchy",
     "default": "", "placeholder": "outermost level first, comma separated",
     "arg": "path"},
    {"name": "dimensions", "type": "columns", "label": "Dimensions",
     "default": "", "placeholder": "comma separated; empty = all numeric",
     "arg": "dimensions"},
    {"name": "r", "type": "columns", "label": "Radius column",
     "multi": False, "default": "", "arg": "r"},
    {"name": "theta", "type": "columns", "label": "Angle column",
     "multi": False, "default": "", "arg": "theta"},
    {"name": "a", "type": "columns", "label": "Corner A", "multi": False,
     "default": "", "arg": "a"},
    {"name": "b", "type": "columns", "label": "Corner B", "multi": False,
     "default": "", "arg": "b"},
    {"name": "c", "type": "columns", "label": "Corner C", "multi": False,
     "default": "", "arg": "c"},

    # -------------------------------------------- what to encode it by
    {"name": "color", "type": "columns", "label": "Color by", "multi": False,
     "default": "", "placeholder": "optional grouping column",
     "arg": "color"},
    {"name": "color_map_column", "type": "columns",
     "label": "Color from column", "multi": False, "default": "",
     "placeholder": "a column of colors: red, amber, #22c55e",
     "kinds": _kinds_taking("color_discrete_map"),
     "advanced": True},
    {"name": "size", "type": "columns", "label": "Size by", "multi": False,
     "default": "", "placeholder": "marker size from a column",
     "arg": "size"},
    {"name": "size_max", "type": "int", "label": "Largest marker",
     "default": 0, "min": 0, "max": 100, "arg": "size_max",
     "advanced": True},
    {"name": "symbol", "type": "columns", "label": "Symbol by",
     "multi": False, "default": "", "arg": "symbol", "advanced": True},
    {"name": "line_dash", "type": "columns", "label": "Dash by",
     "multi": False, "default": "", "arg": "line_dash", "advanced": True},
    {"name": "pattern_shape", "type": "columns", "label": "Pattern by",
     "multi": False, "default": "", "arg": "pattern_shape",
     "advanced": True},
    {"name": "line_group", "type": "columns", "label": "One line per",
     "multi": False, "default": "", "arg": "line_group", "advanced": True},
    {"name": "text", "type": "columns", "label": "Text labels",
     "multi": False, "default": "",
     "placeholder": "print a column on each mark",
     "arg": "text", "advanced": True},
    {"name": "text_auto", "type": "bool", "label": "Print the values",
     "default": False, "arg": "text_auto", "advanced": True},
    {"name": "hover_name", "type": "columns", "label": "Hover title",
     "multi": False, "default": "", "arg": "hover_name", "advanced": True},
    {"name": "hover_data", "type": "columns", "label": "Hover extras",
     "default": "", "placeholder": "more columns in the tooltip",
     "arg": "hover_data", "advanced": True},
    {"name": "labels", "type": "text", "label": "Rename axes",
     "default": "", "insert_columns": "mapping",
     "placeholder": "column = Label, one per line",
     "arg": "labels", "advanced": True},
    {"name": "facet_row", "type": "columns", "label": "Facet rows by",
     "multi": False, "default": "", "placeholder": "a panel per value, down",
     "arg": "facet_row"},
    {"name": "facet_col", "type": "columns", "label": "Facet columns by",
     "multi": False, "default": "", "placeholder": "a panel per value, across",
     "arg": "facet_col"},
    {"name": "facet_col_wrap", "type": "int", "label": "Facets per row",
     "default": 0, "min": 0, "max": 12, "arg": "facet_col_wrap",
     "advanced": True},
    {"name": "animation_frame", "type": "columns", "label": "Animate by",
     "multi": False, "default": "", "placeholder": "a frame per value",
     "arg": "animation_frame", "advanced": True},
    {"name": "animation_group", "type": "columns", "label": "Animation id",
     "multi": False, "default": "",
     "placeholder": "what makes a row the same row between frames",
     "arg": "animation_group", "advanced": True},
    {"name": "error_y", "type": "columns", "label": "Y error", "multi": False,
     "default": "", "arg": "error_y", "advanced": True},
    {"name": "error_y_minus", "type": "columns", "label": "Y error (down)",
     "multi": False, "default": "", "placeholder": "for an uneven error bar",
     "arg": "error_y_minus", "advanced": True},
    {"name": "error_x", "type": "columns", "label": "X error", "multi": False,
     "default": "", "arg": "error_x", "advanced": True},
    {"name": "error_x_minus", "type": "columns", "label": "X error (left)",
     "multi": False, "default": "", "arg": "error_x_minus",
     "advanced": True},
    {"name": "error_z", "type": "columns", "label": "Z error", "multi": False,
     "default": "", "arg": "error_z", "advanced": True},

    # ------------------------------------------ the shape of the chart
    {"name": "orientation", "type": "choice", "label": "Orientation",
     "options": ["auto", "vertical", "horizontal"], "default": "auto",
     "arg": "orientation", "advanced": True},
    {"name": "barmode", "type": "choice", "label": "Bar mode",
     "options": ["group", "stack", "overlay", "relative"], "default": "group",
     "arg": "barmode"},
    # px.bar is the one bar chart without a barnorm argument, so for that
    # kind _build() leaves it to _layout_updates(); layout.barnorm means
    # the same thing.
    {"name": "barnorm", "type": "choice", "label": "Bar totals",
     "options": ["none", "fraction", "percent"], "default": "none",
     "kinds": sorted(set(_kinds_taking("barnorm")) | {"bar"},
                     key=_KINDS.index),
     "advanced": True},
    {"name": "groupnorm", "type": "choice", "label": "Area totals",
     "options": ["none", "fraction", "percent"], "default": "none",
     "arg": "groupnorm", "advanced": True},
    {"name": "boxmode", "type": "choice", "label": "Series mode",
     "options": ["group", "overlay"], "default": "group", "arg": "boxmode",
     "advanced": True},
    {"name": "violinmode", "type": "choice", "label": "Series mode",
     "options": ["group", "overlay"], "default": "group",
     "arg": "violinmode", "advanced": True},
    {"name": "stripmode", "type": "choice", "label": "Series mode",
     "options": ["group", "overlay"], "default": "group",
     "arg": "stripmode", "advanced": True},
    {"name": "histfunc", "type": "choice", "label": "Summarise with",
     "options": ["count", "sum", "avg", "min", "max"], "default": "count",
     "arg": "histfunc"},
    {"name": "histnorm", "type": "choice", "label": "Normalise",
     "options": ["none", "percent", "probability", "density",
                 "probability density"],
     "default": "none", "arg": "histnorm", "advanced": True},
    {"name": "nbins", "type": "int", "label": "Bins", "default": 0,
     "min": 0, "max": 500, "arg": "nbins"},
    {"name": "nbinsx", "type": "int", "label": "X bins", "default": 0,
     "min": 0, "max": 500, "arg": "nbinsx", "advanced": True},
    {"name": "nbinsy", "type": "int", "label": "Y bins", "default": 0,
     "min": 0, "max": 500, "arg": "nbinsy", "advanced": True},
    {"name": "cumulative", "type": "bool", "label": "Running total",
     "default": False, "arg": "cumulative", "advanced": True},
    {"name": "marginal", "type": "choice", "label": "Marginal plot",
     "options": ["none", "rug", "box", "violin", "histogram"],
     "default": "none", "arg": "marginal", "advanced": True},
    {"name": "marginal_x", "type": "choice", "label": "Marginal (top)",
     "options": ["none", "rug", "box", "violin", "histogram"],
     "default": "none", "arg": "marginal_x", "advanced": True},
    {"name": "marginal_y", "type": "choice", "label": "Marginal (right)",
     "options": ["none", "rug", "box", "violin", "histogram"],
     "default": "none", "arg": "marginal_y", "advanced": True},
    {"name": "trendline", "type": "choice", "label": "Trendline",
     "options": ["none", "ols", "lowess", "rolling", "expanding", "ewm"],
     "default": "none", "arg": "trendline"},
    {"name": "trendline_scope", "type": "choice", "label": "Trendline over",
     "options": ["trace", "overall"], "default": "trace",
     "arg": "trendline_scope", "advanced": True},
    {"name": "trendline_window", "type": "int", "label": "Trendline window",
     "default": 0, "min": 0, "max": 1000, "arg": "trendline_options",
     "advanced": True},
    {"name": "points", "type": "choice", "label": "Points",
     "options": ["outliers", "all", "suspected outliers", "none"],
     "default": "outliers", "arg": "points", "advanced": True},
    {"name": "notched", "type": "bool", "label": "Notched", "default": False,
     "arg": "notched", "advanced": True},
    {"name": "box", "type": "bool", "label": "Box inside", "default": False,
     "arg": "box", "advanced": True},
    {"name": "ecdfnorm", "type": "choice", "label": "ECDF axis",
     "options": ["probability", "percent", "none"], "default": "probability",
     "arg": "ecdfnorm", "advanced": True},
    {"name": "ecdfmode", "type": "choice", "label": "ECDF counts",
     "options": ["standard", "complementary", "reversed"],
     "default": "standard", "arg": "ecdfmode", "advanced": True},
    {"name": "lines", "type": "bool", "label": "Draw the line",
     "default": True, "arg": "lines", "advanced": True},
    {"name": "markers", "type": "bool", "label": "Show markers",
     "default": False, "arg": "markers", "advanced": True},
    {"name": "line_shape", "type": "choice", "label": "Line shape",
     "options": ["auto", "linear", "spline", "hv", "vh", "hvh", "vhv"],
     "default": "auto", "arg": "line_shape", "advanced": True},
    {"name": "line_close", "type": "bool", "label": "Close the loop",
     "default": False, "arg": "line_close", "advanced": True},
    {"name": "hole", "type": "float", "label": "Hole", "default": 0.0,
     "min": 0.0, "max": 0.95, "arg": "hole"},
    {"name": "maxdepth", "type": "int", "label": "Levels shown",
     "default": 0, "min": 0, "max": 12, "arg": "maxdepth",
     "advanced": True},
    {"name": "dimensions_max_cardinality", "type": "int",
     "label": "Max values per dimension", "default": 0, "min": 0,
     "max": 500, "arg": "dimensions_max_cardinality", "advanced": True},
    {"name": "base", "type": "columns", "label": "Bars start at",
     "multi": False, "default": "", "arg": "base", "advanced": True},
    # Not "direction": this node already has one, for the way its stack
    # fills. A param name has to be unique within a node.
    {"name": "polar_direction", "type": "choice", "label": "Angles run",
     "options": ["counterclockwise", "clockwise"],
     "default": "counterclockwise", "arg": "direction", "advanced": True},
    {"name": "start_angle", "type": "int", "label": "Zero angle at",
     "default": 90, "min": -360, "max": 360, "arg": "start_angle",
     "advanced": True},
    {"name": "render_mode", "type": "choice", "label": "Draw with",
     "options": ["auto", "svg", "webgl"], "default": "auto",
     "arg": "render_mode", "advanced": True},

    # ------------------------------------------------------- the axes
    {"name": "log_x", "type": "bool", "label": "Log X", "default": False,
     "arg": "log_x"},
    {"name": "log_y", "type": "bool", "label": "Log Y", "default": False,
     "arg": "log_y"},
    {"name": "log_z", "type": "bool", "label": "Log Z", "default": False,
     "arg": "log_z", "advanced": True},
    {"name": "log_r", "type": "bool", "label": "Log radius",
     "default": False, "arg": "log_r", "advanced": True},
    # Strings, not floats: blank has to mean "not pinned", and a spin box
    # has no way to say that.
    {"name": "min_y", "type": "string", "label": "Min Y", "default": "",
     "placeholder": "(from the data)", "arg": "range_y"},
    {"name": "max_y", "type": "string", "label": "Max Y", "default": "",
     "placeholder": "(from the data)", "arg": "range_y"},
    {"name": "min_x", "type": "string", "label": "Min X", "default": "",
     "placeholder": "(from the data)", "arg": "range_x", "advanced": True},
    {"name": "max_x", "type": "string", "label": "Max X", "default": "",
     "placeholder": "(from the data)", "arg": "range_x", "advanced": True},
    {"name": "min_z", "type": "string", "label": "Min Z", "default": "",
     "placeholder": "(from the data)", "arg": "range_z", "advanced": True},
    {"name": "max_z", "type": "string", "label": "Max Z", "default": "",
     "placeholder": "(from the data)", "arg": "range_z", "advanced": True},
    {"name": "min_r", "type": "string", "label": "Min radius", "default": "",
     "placeholder": "(from the data)", "arg": "range_r", "advanced": True},
    {"name": "max_r", "type": "string", "label": "Max radius", "default": "",
     "placeholder": "(from the data)", "arg": "range_r", "advanced": True},
    {"name": "min_theta", "type": "string", "label": "Min angle",
     "default": "", "placeholder": "degrees", "arg": "range_theta",
     "advanced": True},
    {"name": "max_theta", "type": "string", "label": "Max angle",
     "default": "", "placeholder": "degrees", "arg": "range_theta",
     "advanced": True},

    # ------------------------------------------------ colour and theme
    {"name": "template", "type": "choice", "label": "Theme",
     "options": list(_TEMPLATES), "default": "default"},
    {"name": "color_sequence", "type": "choice", "label": "Palette",
     "options": ["default", *_COLOR_SEQUENCES], "default": "default",
     "arg": "color_discrete_sequence", "advanced": True},
    {"name": "color_map_json", "type": "text", "label": "Color map (JSON)",
     "default": "", "placeholder":
     '{"North": "red", "South": "amber", "East": "#22c55e"}',
     "kinds": _kinds_taking("color_discrete_map"),
     "advanced": True},
    {"name": "color_scale", "type": "choice", "label": "Color scale",
     "options": ["default", *_COLOR_SCALES], "default": "default",
     "arg": "color_continuous_scale", "advanced": True},
    {"name": "color_min", "type": "string", "label": "Color scale min",
     "default": "", "placeholder": "(from the data)", "arg": "range_color",
     "advanced": True},
    {"name": "color_max", "type": "string", "label": "Color scale max",
     "default": "", "placeholder": "(from the data)", "arg": "range_color",
     "advanced": True},
    {"name": "color_midpoint", "type": "string", "label": "Color midpoint",
     "default": "", "placeholder": "for a diverging scale",
     "arg": "color_continuous_midpoint", "advanced": True},
    {"name": "opacity", "type": "float", "label": "Opacity", "default": 1.0,
     "min": 0.05, "max": 1.0, "arg": "opacity", "advanced": True},

    # ------------------------------------------------------- the card
    {"name": "title", "type": "string", "label": "Title", "default": ""},
    {"name": "subtitle", "type": "string", "label": "Subtitle",
     "default": "", "advanced": True},
    {"name": "chart_rules", "type": "text", "label": "Chart rules",
     "default": "", "wizard": "chart", "insert_columns": "inline", "placeholder":
     'series total line thick blue as "Total"  \N{EM DASH}  one rule a line, '
     "F1 \N{RIGHTWARDS ARROW} Chart Rules for the language"},
]

#: Rows that feed a px argument, keyed by param name — used by _build().
_ARG_OF: dict[str, str] = {r["name"]: r["arg"] for r in _ROWS if "arg" in r}
_LABEL_OF: dict[str, str] = {r["name"]: r["label"] for r in _ROWS}
_DEFAULT_OF: dict[str, Any] = {r["name"]: r.get("default") for r in _ROWS}
_TYPE_OF: dict[str, str] = {r["name"]: r["type"] for r in _ROWS}
_MULTI: frozenset[str] = frozenset(
    r["name"] for r in _ROWS
    if r["type"] == "columns" and r.get("multi", True))

#: The two-box axis ranges, as param name -> (px argument, which end).
_RANGES: dict[str, tuple[str, int]] = {
    "min_x": ("range_x", 0), "max_x": ("range_x", 1),
    "min_y": ("range_y", 0), "max_y": ("range_y", 1),
    "min_z": ("range_z", 0), "max_z": ("range_z", 1),
    "min_r": ("range_r", 0), "max_r": ("range_r", 1),
    "min_theta": ("range_theta", 0), "max_theta": ("range_theta", 1),
    "color_min": ("range_color", 0), "color_max": ("range_color", 1),
}

#: The two ends of each range, by px argument, so a half-filled pair can
#: be reported by the names on the boxes rather than by the argument.
_RANGE_PAIRS: dict[str, tuple[str, str]] = {}
for _name, (_arg, _end) in _RANGES.items():
    _pair = _RANGE_PAIRS.setdefault(_arg, ["", ""])
    _pair[_end] = _name
_RANGE_PAIRS = {a: tuple(p) for a, p in _RANGE_PAIRS.items()}

#: Which log tick, if any, turns a range into exponents — see `_log_range`.
_RANGE_LOG: dict[str, str] = {
    "range_x": "log_x", "range_y": "log_y",
    "range_z": "log_z", "range_r": "log_r",
}

#: String params holding a number rather than text. Strings because blank
#: has to mean "not set", which no spin box can say.
_NUMERIC_TEXT: frozenset[str] = frozenset({"color_midpoint"})

#: Choice values whose displayed wording isn't what plotly wants. A value
#: of None means "don't pass this argument at all".
_CHOICE_VALUES: dict[str, dict[str, Any]] = {
    "orientation": {"auto": None, "vertical": "v", "horizontal": "h"},
    "render_mode": {"auto": None},
    "barnorm": {"none": None},
    "groupnorm": {"none": None},
    "histnorm": {"none": None},
    "histfunc": {"count": None},
    "marginal": {"none": None},
    "marginal_x": {"none": None},
    "marginal_y": {"none": None},
    "trendline": {"none": None},
    "points": {"suspected outliers": "suspectedoutliers", "none": False},
    "ecdfnorm": {"none": None},
    "line_shape": {"auto": None},
    "color_sequence": {"default": None},
    "color_scale": {"default": None},
}


def _params() -> list[dict[str, Any]]:
    """The PARAMS rows for every Plotly Express setting this node offers.

    Each row comes back with its `visible_when` filled in — the chart
    kinds that accept its argument — and with this module's private keys
    removed.
    """
    out = []
    for row in _ROWS:
        spec = {k: v for k, v in row.items()
                if k not in ("arg", "kinds", "advanced")}
        when: dict[str, list[str]] = {}
        kinds = row.get("kinds")
        if kinds is None and "arg" in row:
            kinds = _kinds_taking(row["arg"])
        if kinds is not None and len(kinds) < len(_KINDS):
            # A row every kind takes needs no gate; one no kind takes would
            # be a typo in an argument name, and is caught by the test that
            # checks this table against plotly itself.
            when["kind"] = list(kinds)
        if when:
            spec["visible_when"] = when
        out.append(spec)
    return out


def _column_list(value: Any) -> list[str]:
    """A comma-separated columns param as a list, blanks dropped."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v).strip()]
    return [c.strip() for c in str(value).split(",") if c.strip()]


#: Multi-column params that must collapse to a bare name when only one
#: column is picked. A one-item list puts plotly into "wide" mode, where
#: the frame's own columns are the series — which fights every other role
#: column on the chart, so `px.scatter_3d(y=["revenue"], z="lat")` is
#: rejected outright. `path`, `dimensions` and `hover_data` are genuinely
#: lists to plotly and stay lists however few they hold.
_COLLAPSE_SINGLE: frozenset[str] = frozenset({"y"})


def _column_value(name: str, raw: Any) -> Any:
    """One columns param as plotly wants it: a list, a name, or None."""
    picked = _column_list(raw)
    if not picked:
        return None
    if name in _MULTI and not (name in _COLLAPSE_SINGLE and len(picked) == 1):
        return picked
    return picked[0]


#: Traffic-light and everyday names, as the colours they mean on a chart.
#: A name plotly already knows ("red") is still mapped so red, amber and
#: green read as one set — plotly has no "amber" at all. Anything not in
#: here (a CSS name, #hex, rgb()) goes to plotly as written.
_BASIC_COLORS = {
    "red": "#ef4444", "amber": "#f59e0b", "orange": "#f97316",
    "yellow": "#eab308", "green": "#22c55e", "blue": "#3b82f6",
    "purple": "#a855f7", "pink": "#ec4899", "brown": "#92400e",
    "black": "#000000", "white": "#ffffff", "gray": "#6b7280",
    "grey": "#6b7280",
}


def _named_color(text: str) -> str:
    return _BASIC_COLORS.get(text.strip().lower(), text.strip())


def _color_discrete_map(values: dict[str, Any], table,
                        kwargs: dict[str, Any], accepted: frozenset[str] | set[str],
                        ignored: list[str]) -> None:
    """Fill in `color_discrete_map` from a colour column and/or JSON.

    The column gives each Color by category the colour on its rows; with
    no Color by, the colour column is what the chart is coloured by, so a
    RAG column draws as red, amber and green on its own. JSON is applied
    on top, so it can correct one category the column got wrong.

    Keys are the table's own values, not their text: plotly matches a
    category by equality, so a year or a True/False would never match
    "2024" or "True". JSON keys are matched to them by their text.
    """
    map_column = _column_value("color_map_column",
                               values.get("color_map_column"))
    raw_json = str(values.get("color_map_json") or "").strip()
    if not map_column and not raw_json:
        return
    if "color_discrete_map" not in accepted:
        ignored.extend(_LABEL_OF[name]
                       for name in ("color_map_column", "color_map_json")
                       if values.get(name))
        return

    explicit: dict[str, Any] = {}
    if raw_json:
        try:
            explicit = json.loads(raw_json)
        except ValueError as exc:
            raise ValueError(
                f"Color map (JSON): not valid JSON — {exc}") from None
        if not isinstance(explicit, dict) or not all(
                isinstance(value, str) for value in explicit.values()):
            raise ValueError(
                'Color map (JSON): expected an object like '
                '{"North": "red", "South": "#22c55e"}')

    mapping: dict[Any, str] = {}
    if map_column:
        if map_column not in table.columns:
            raise ValueError(
                f"Color map column: column {map_column!r} not in table")
        kwargs.setdefault("color", map_column)
        color_column = kwargs["color"]
        if not isinstance(color_column, str) or color_column not in table.columns:
            raise ValueError("Color map column needs Color by to be a column")
        pairs = table[[color_column, map_column]].dropna().drop_duplicates()
        for category, color in pairs.itertuples(index=False, name=None):
            color = str(color).strip()
            if not color:
                continue
            color = _named_color(color)
            previous = mapping.setdefault(category, color)
            if previous != color:
                raise ValueError(
                    f"Color map column {map_column!r} gives {category!r} "
                    f"more than one color ({previous} and {color})")

    color_column = kwargs.get("color")
    by_text: dict[str, Any] = {}
    if isinstance(color_column, str) and color_column in table.columns:
        for category in table[color_column].dropna().unique():
            by_text.setdefault(str(category), category)
    for key, color in explicit.items():
        mapping[by_text.get(key, key)] = _named_color(color)
    if mapping:
        kwargs["color_discrete_map"] = mapping


def _default_columns(table, values: dict[str, Any],
                     exclude: Iterable[str] = (), ctx=None) -> list[str]:
    """The numeric columns to plot when the user named none.

    Anything already spoken for — the x axis, the colour, the facets — is
    left out, since plotting a column against itself is never what was
    meant. `exclude` is for a column the node itself has claimed and this
    table knows nothing about — here, the Split by column.
    """
    spoken_for = set(exclude)
    for name in _ARG_OF:
        if _TYPE_OF.get(name) == "columns":
            spoken_for.update(_column_list(values.get(name)))
    try:
        from flograph.core.chart_rules import number_columns
    except ImportError:         # an older flograph
        return [c for c in table.select_dtypes("number").columns
                if c not in spoken_for]
    return number_columns(table, spoken_for, ctx)


def _as_bound(value: Any) -> Optional[float]:
    """A manual axis bound as a float, or None when it isn't one.

    A copy of `core.chart_scale.as_bound` rather than an import of it, to
    keep this node self-contained — see the note above `_figure_lock`.
    Unreadable is the same as blank on purpose: half-typed text in an axis
    box should leave the chart alone, not fail the run.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


#: Headroom added to a *derived* Y extent, as a fraction of its span.
#: Manual bounds (Min Y / Max Y) skip it.
_PAD = 0.05


def _data_extent(frame, columns, stacked: bool = False, log: bool = False
                 ) -> Optional[tuple[float, float]]:
    """(low, high) covering `columns` of `frame`, padded, or None if the
    data has no numbers in it.

    A copy of `core.chart_scale.data_extent` — see `_as_bound` above for
    why this node carries its own rather than importing it. `stacked`
    bounds by the row totals instead of the individual values, with the
    positive and negative piles measured separately so a negative series
    doesn't eat into the height of the positive ones. A `log` axis shows
    amounts above 0 only, and is padded in powers of ten.
    """
    import math

    if not len(columns):
        return None
    values = frame[list(columns)].apply(lambda s: s.astype("float64"), axis=0)
    if values.empty:
        return None
    if log:
        values = values.where((values > 0) & (values < math.inf))
        low = float(values.min().min())
        high = values.sum(axis=1) if stacked else values.max()
        high = float(high.max())
    elif stacked:
        low = float(values.clip(upper=0).sum(axis=1).min())
        high = float(values.clip(lower=0).sum(axis=1).max())
    else:
        low, high = float(values.min().min()), float(values.max().max())
    if low != low or high != high:      # NaN — nothing numeric to bound
        return None
    if log:
        low, high = math.log10(low), math.log10(high)
    pad = (high - low) * _PAD or 1.0
    if log:
        return (10.0 ** (low - pad), 10.0 ** (high + pad))
    return (low - pad, high + pad)


def _y_limits(extent: Optional[tuple[float, float]],
             min_y: Optional[float] = None,
             max_y: Optional[float] = None
             ) -> Optional[tuple[float, float]]:
    """The range to pin the axis to: `extent` with either end replaced by
    the manual bound given for it.

    A copy of `core.chart_scale.y_limits`. None when an end is left
    without a value — a half-known range is not something plotly can be
    handed, so the chart keeps its own autoscale instead.
    """
    low = min_y if min_y is not None else (extent[0] if extent else None)
    high = max_y if max_y is not None else (extent[1] if extent else None)
    if low is None or high is None:
        return None
    return (low, high)


def _build(values: dict[str, Any], table, px,
          exclude: Iterable[str] = (),
          ctx=None) -> tuple[dict[str, Any], list[str]]:
    """Keyword arguments for `px.<kind>(table, **kwargs)`.

    `px` is `plotly.express`, passed in rather than imported, so this
    function stays out of the way until `run()` actually needs plotly. It
    is used only to resolve a named colour palette, which plotly takes as
    a list of colours rather than by name.

    Returns the kwargs and the labels of any settings the chosen chart
    kind has no use for, so the node can say so in its log rather than
    silently ignoring them — switching kind on a chart that was set up as
    something else is the normal way to end up here.

    `exclude` names columns the node has claimed for its own purposes, so
    that "plot every numeric column" doesn't pick them up.

    Raises ValueError if a named column isn't in the table, or if the
    chart needs a column that hasn't been given.
    """
    kind = str(values.get("kind") or "line")
    if kind not in _KIND_ARGS:
        raise ValueError(f"unknown chart kind {kind!r}")
    accepted = _KIND_ARGS[kind] | _UNIVERSAL_ARGS

    columns = set(table.columns)
    kwargs: dict[str, Any] = {}
    ignored: list[str] = []
    ranges: dict[str, list[Optional[float]]] = {}

    for name, arg in _ARG_OF.items():
        raw = values.get(name, _DEFAULT_OF[name])
        ptype = _TYPE_OF[name]
        untouched = raw == _DEFAULT_OF[name]

        # what the user actually asked for, in plotly's own vocabulary
        if name in _RANGES or name in _NUMERIC_TEXT:
            value = _as_bound(raw)
        elif ptype == "columns":
            value = _column_value(name, raw)
        elif ptype == "choice":
            value = _CHOICE_VALUES.get(name, {}).get(raw, raw)
        elif ptype == "bool":
            value = bool(raw)
        elif ptype in ("int", "float"):
            value = _number(raw, _DEFAULT_OF[name])
        else:
            value = str(raw).strip() or None
        if value is None:
            continue
        # A number or a tick left where it was says nothing: passing it
        # would override a px default that may not be the same value. The
        # value is what counts, not the box: an unreadable number has
        # already fallen back to the default and is equally silent.
        if ptype in ("bool", "int", "float") and value == _DEFAULT_OF[name]:
            continue

        if arg not in accepted:
            # Only a setting somebody actually changed is worth reporting.
            # A chart kind sees dozens of arguments it has no use for and
            # saying so for every one of them would bury the one that
            # matters.
            if not untouched:
                ignored.append(_LABEL_OF[name])
            continue

        if name in _RANGES:
            arg, end = _RANGES[name]
            ranges.setdefault(arg, [None, None])[end] = value
        elif name == "labels":
            kwargs["labels"] = _mapping(value)
        elif name == "trendline_window":
            kwargs["trendline_options"] = {"window": int(value)}
        elif name == "color_sequence":
            kwargs["color_discrete_sequence"] = getattr(
                px.colors.qualitative, str(value))
        else:
            kwargs[arg] = value

    _color_discrete_map(values, table, kwargs, accepted, ignored)

    # A half-given range is no range: plotly wants both ends, and there is
    # nothing sensible to put in the other one — an axis pinned at the
    # bottom and free at the top is a thing to want, but not a thing to
    # ask plotly for.
    for arg, (low, high) in ranges.items():
        if low is not None and high is not None:
            kwargs[arg] = _log_range([low, high], arg, values)
        elif arg in accepted:
            lo_name, hi_name = _RANGE_PAIRS[arg]
            given, absent = ((lo_name, hi_name) if low is not None
                             else (hi_name, lo_name))
            ignored.append(f"{_LABEL_OF[given]} without "
                           f"{_LABEL_OF[absent]}")

    _fill_defaults(kwargs, values, table, kind, accepted, exclude, ctx)
    _check_columns(kwargs, columns, kind)
    # Every px function takes these, so they are outside the per-kind
    # table and never reported as ignored.
    if values.get("title"):
        kwargs["title"] = values["title"]
    if values.get("subtitle"):
        kwargs["subtitle"] = values["subtitle"]
    template = values.get("template", "default")
    if template and template != "default":
        kwargs["template"] = template
    return kwargs, sorted(set(ignored))


def _log_range(bounds: list[float], arg: str,
               values: dict[str, Any]) -> list[float]:
    """A pinned range as plotly wants it for that axis.

    A log axis takes its range in *exponents* — `[0, 3]` means 1 to 1000 —
    which is not what anyone types into a box labelled "Max Y". Plotly
    Express works those out itself, so the numbers go in as typed.

    Zero and negatives have no logarithm, and plotly fails deep inside
    itself on them (a bare "math domain error"), so they are refused here
    by the name of the box that holds them.
    """
    log_param = _RANGE_LOG.get(arg)
    if not log_param or not values.get(log_param):
        return bounds
    for bound, name in zip(bounds, _RANGE_PAIRS[arg]):
        if bound <= 0:
            raise ValueError(
                f"{_LABEL_OF[name]} is {bound:g}, which a log axis has no "
                f"room for — pin it above zero or turn "
                f"{_LABEL_OF[log_param]} off")
    return bounds


def _number(raw: Any, default: Any) -> Any:
    """A spin box value as a number, or the default if it is not one.

    Params come back from a saved file, which is only as well-formed as
    the last thing that wrote it; a chart should not fail to draw over an
    unreadable bin count.
    """
    try:
        return type(default)(raw)
    except (TypeError, ValueError):
        return default


def _mapping(text: str) -> dict[str, str]:
    """`column = Label` lines as a dict. Blank and # lines are skipped. A
    column with a = in its name goes in backticks."""
    import re

    out = {}
    for line in str(text).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        named = re.match(r"`([^`]+)`\s*=(.*)", line)
        key, label = named.groups() if named else line.split("=", 1)
        out[key.strip()] = label.strip()
    return out


def _fill_defaults(kwargs, values, table, kind, accepted,
                   exclude=(), ctx=None) -> None:
    """Plot every numeric column when the user named none.

    Which axis gets them depends on the chart: a distribution chart with
    nothing chosen is a distribution *of* those columns, so they go on x;
    everything else plots them against whatever x is, so they go on y. A
    chart that names its columns some other way — a pie's values, a
    treemap's hierarchy — is left alone and will say what it is missing.
    """
    if "dimensions" in accepted and "dimensions" not in kwargs:
        # parallel_categories plots categories, not magnitudes, so every
        # column is a candidate there; the other two are numeric.
        picked = ([c for c in table.columns if c not in set(exclude)]
                  if kind == "parallel_categories"
                  else _default_columns(table, values, exclude, ctx))
        if picked:
            kwargs["dimensions"] = picked
        return
    if kind in _DISTRIBUTION_KINDS:
        if "x" in kwargs or "y" in kwargs:
            return
        axis = "x"
    else:
        if "y" in kwargs or "y" not in accepted:
            return
        axis = "y"
    picked = _default_columns(table, values, exclude, ctx)
    if not picked:
        raise ValueError("no numeric columns to plot — choose the columns "
                         "to chart, or feed this node a table with numbers "
                         "in it")
    kwargs[axis] = picked if len(picked) > 1 else picked[0]


def _check_columns(kwargs, columns, kind) -> None:
    """Every column named must exist, and the chart's own columns must be
    named at all — px would otherwise draw an empty figure or raise from
    inside itself, neither of which says which box to fix."""
    missing = []
    for arg, value in kwargs.items():
        if arg not in _ROLE_ARGS and arg not in _COLUMN_ARGS:
            continue
        for name in (value if isinstance(value, list) else [value]):
            if isinstance(name, str) and name not in columns:
                missing.append(name)
    if missing:
        raise ValueError(f"columns not in table: {sorted(set(missing))}")
    needed = _REQUIRED_ARGS.get(kind, ())
    absent = [a for a in needed if a not in kwargs]
    if absent:
        raise ValueError(
            f"a {kind} chart needs {' and '.join(absent)} — "
            f"set {' and '.join(_ROLE_LABELS.get(a, a) for a in absent)}")


#: Arguments other than the role columns whose value is a column name, so
#: a typo in one is caught here rather than inside plotly.
_COLUMN_ARGS: frozenset[str] = frozenset({
    "color", "size", "symbol", "line_dash", "pattern_shape", "line_group",
    "text", "hover_name", "hover_data", "facet_row", "facet_col",
    "animation_frame", "animation_group", "error_x", "error_x_minus",
    "error_y", "error_y_minus", "error_z", "base",
})

#: What a kind cannot be drawn without. Everything else px can work out or
#: do without, so this is deliberately short.
_REQUIRED_ARGS: dict[str, tuple[str, ...]] = {
    "timeline": ("x_start", "x_end", "y"),
    "pie": ("names",),
    "funnel_area": ("names",),
    "sunburst": ("path",),
    "treemap": ("path",),
    "icicle": ("path",),
    "scatter_polar": ("r", "theta"),
    "line_polar": ("r", "theta"),
    "bar_polar": ("r", "theta"),
    "scatter_ternary": ("a", "b", "c"),
    "line_ternary": ("a", "b", "c"),
    "scatter_3d": ("x", "y", "z"),
    "line_3d": ("x", "y", "z"),
}

_ROLE_LABELS: dict[str, str] = {r["arg"]: r["label"] for r in _ROWS
                                if r.get("arg") in _ROLE_ARGS}


def _layout_updates(values: dict[str, Any], kind: str) -> dict[str, Any]:
    """Figure-layout settings that aren't px arguments for this kind.

    One case, kept general because it is the sort of gap that reappears:
    every bar chart plotly draws can be normalised to fractions or
    percentages, but `px.bar` alone has no `barnorm` argument. The layout
    attribute of that name does the same job, so the setting is offered
    for bar charts too and applied here.
    """
    out: dict[str, Any] = {}
    barnorm = values.get("barnorm", "none")
    if barnorm != "none" and "barnorm" not in _KIND_ARGS.get(kind, ()):
        out["barnorm"] = barnorm
    return out


def _figure_lock():
    """The process-wide lock that serialises Plotly figure building.

    Building a figure is not thread-safe and node bodies share the
    process, so every node that builds one has to take the *same* lock —
    see `core.plotly_spec.FIGURE_LOCK` for what goes wrong otherwise.

    Prefers flograph's own, so this node queues behind the other built-in
    chart nodes rather than beside them. Falls back to one parked in
    `sys.modules` when there isn't one, which is what makes this file
    droppable into an older flograph: node scripts are executed in
    separate namespaces and so cannot share a module-level lock, but they
    do share `sys.modules`. `setdefault` is atomic, so two nodes racing to
    create the fallback still end up holding the same lock.
    """
    try:
        from flograph.core.plotly_spec import FIGURE_LOCK
        return FIGURE_LOCK
    except ImportError:
        import sys
        import threading
        import types

        name = "_flograph_plotly_figure_lock"
        module = sys.modules.get(name)
        if module is None:
            candidate = types.ModuleType(name)
            candidate.lock = threading.Lock()
            module = sys.modules.setdefault(name, candidate)
        return module.lock


# ----------------------------------------------------------------------------
# The styling pass — "how the figure looks", the whole Plotly Style node
# folded in so this one node masters what plotly offers. It runs after px
# has drawn the figure: everything here is figure *layout* that Plotly
# Express has no argument for — a legend's position, a gridline, a tick
# format, a reference line, a corner note. Overlapping settings that px
# *does* express — theme, palette, axis range, log scale, the title — stay
# with the px arguments above and are not repeated here.
#
# Every row has a "keep"/blank default, so the whole Styling drawer is
# inert until touched, and a graph saved before this node grew loads with
# every one of them at its keep position.
#
# The standalone **Plotly Style** node still exists, for styling a figure
# this node did not draw — a Gantt chart, a Python Script's figure, or a
# whole Chart per Value stack from one node. This block and that node's
# body are kept in step by hand; `tests/test_plotly_styling.py` checks the
# two plotly nodes carry an identical copy.
_KEEP = "keep"

#: Where a legend sits, as the plotly anchoring that puts it there. The
#: inside positions float it over the plot area, which buys back the width
#: a right-hand legend costs on a narrow card.
_LEGEND_POS: dict[str, dict[str, Any]] = {
    "right": {"orientation": "v", "yanchor": "auto", "y": 1,
              "xanchor": "left", "x": 1.02},
    "top": {"orientation": "h", "yanchor": "bottom", "y": 1.02,
            "xanchor": "right", "x": 1},
    "bottom": {"orientation": "h", "yanchor": "top", "y": -0.2,
               "xanchor": "center", "x": 0.5},
    "inside top left": {"orientation": "v", "yanchor": "top", "y": 0.98,
                        "xanchor": "left", "x": 0.02},
    "inside top right": {"orientation": "v", "yanchor": "top", "y": 0.98,
                         "xanchor": "right", "x": 0.98},
    "inside bottom left": {"orientation": "v", "yanchor": "bottom",
                           "y": 0.02, "xanchor": "left", "x": 0.02},
    "inside bottom right": {"orientation": "v", "yanchor": "bottom",
                            "y": 0.02, "xanchor": "right", "x": 0.98},
}

#: A legend click toggles the entry and a double-click isolates it, by
#: default. "isolate one" swaps that round; "off" freezes the legend,
#: which is what a dashboard handed to someone who shouldn't be hiding
#: series by accident wants. Values are (itemclick, itemdoubleclick).
_LEGEND_CLICK: dict[str, tuple] = {
    "toggle one": ("toggle", "toggleothers"),
    "isolate one": ("toggleothers", "toggle"),
    "off": (False, False),
}
_LEGEND_ORDER = {"reversed grouped": "reversed+grouped"}
_LEGEND_ITEM_SIZE = {"from the trace": "trace", "uniform": "constant"}

#: A note's paper-coordinate anchor for each corner: (x, y, xanchor, yanchor).
_NOTE_POS: dict[str, tuple] = {
    "top left": (0.01, 0.99, "left", "top"),
    "top right": (0.99, 0.99, "right", "top"),
    "bottom left": (0.01, 0.01, "left", "bottom"),
    "bottom right": (0.99, 0.01, "right", "bottom"),
}

#: The styling rows used to hang off one "Styling options" tick. They sit in
#: folded sections now (see `_SECTIONS`); the tick stays as a hidden param so
#: a flow saved with it still opens, but it no longer hides anything.

_STYLE_ROWS: list[dict[str, Any]] = [
    {"name": "styling", "type": "bool", "label": "Styling options",
     "default": False, "cosmetic": True, "hidden": True},

    {"name": "title_align", "type": "choice", "label": "Title position",
     "options": [_KEEP, "left", "center", "right"], "default": _KEEP},
    {"name": "x_title", "type": "string", "label": "X axis title",
     "default": "", "placeholder": "blank leaves it as plotted"},
    {"name": "y_title", "type": "string", "label": "Y axis title",
     "default": "", "placeholder": "blank leaves it as plotted"},
    # Blank above keeps plotly's own axis title (the column name); these
    # take it away, on every axis a faceted chart has.
    {"name": "axis_titles", "type": "choice", "label": "Axis titles",
     "options": [_KEEP, "hide X", "hide Y", "hide both"], "default": _KEEP},
    {"name": "legend_title", "type": "string", "label": "Legend title",
     "default": "", "placeholder": "blank leaves it as plotted"},
    {"name": "hide_legend_title", "type": "bool", "label": "Hide legend title",
     "default": False},
    {"name": "colorbar_title", "type": "string", "label": "Color bar title",
     "default": "", "placeholder": "blank leaves it as plotted"},
    {"name": "hide_colorbar", "type": "bool", "label": "Hide color bar",
     "default": False},

    {"name": "legend", "type": "choice", "label": "Legend",
     "options": [_KEEP, "show", "hide"], "default": _KEEP},
    {"name": "legend_pos", "type": "choice", "label": "Legend position",
     "options": [_KEEP, "right", "top", "bottom", "inside top left",
                 "inside top right", "inside bottom left",
                 "inside bottom right"],
     "default": _KEEP},
    {"name": "legend_orientation", "type": "choice", "label": "Legend layout",
     "options": [_KEEP, "vertical", "horizontal"], "default": _KEEP},
    {"name": "legend_click", "type": "choice", "label": "Legend clicks",
     "options": [_KEEP, "toggle one", "isolate one", "off"], "default": _KEEP},
    {"name": "legend_x", "type": "string", "label": "Legend X", "default": "",
     "placeholder": "0 left – 1 right (1.02 = just outside)"},
    {"name": "legend_y", "type": "string", "label": "Legend Y", "default": "",
     "placeholder": "0 bottom – 1 top"},
    {"name": "legend_order", "type": "choice", "label": "Legend order",
     "options": [_KEEP, "normal", "reversed", "grouped", "reversed grouped"],
     "default": _KEEP},
    {"name": "legend_item_size", "type": "choice", "label": "Legend marker size",
     "options": [_KEEP, "from the trace", "uniform"], "default": _KEEP},
    {"name": "legend_font_size", "type": "int", "label": "Legend text size",
     "default": 0, "min": 0, "max": 36},
    {"name": "legend_bg", "type": "string", "label": "Legend background",
     "default": "", "placeholder": "e.g. #f5f5f5 or rgba(0,0,0,.05)"},
    {"name": "legend_border", "type": "string", "label": "Legend border",
     "default": "", "placeholder": "e.g. #ccc"},
    {"name": "legend_border_width", "type": "int", "label": "Legend border width",
     "default": 0, "min": 0, "max": 10},

    {"name": "hovermode", "type": "choice", "label": "Hover",
     "options": [_KEEP, "closest", "x", "y", "x unified", "y unified", "off"],
     "default": _KEEP},

    {"name": "grid_x", "type": "choice", "label": "X gridlines",
     "options": [_KEEP, "on", "off"], "default": _KEEP},
    {"name": "grid_y", "type": "choice", "label": "Y gridlines",
     "options": [_KEEP, "on", "off"], "default": _KEEP},
    {"name": "tick_labels", "type": "choice", "label": "Tick labels",
     "options": [_KEEP, "hide X", "hide Y", "hide both"], "default": _KEEP},
    # the line, ticks, labels, title and gridlines all go — for a chart
    # that is only its shape, like a sparkline
    {"name": "hide_axis", "type": "choice", "label": "Hide whole axis",
     "options": [_KEEP, "hide X", "hide Y", "hide both"], "default": _KEEP},
    {"name": "x_format", "type": "string", "label": "X tick format",
     "default": "", "placeholder": ",.0f  or  %b %Y"},
    {"name": "y_format", "type": "string", "label": "Y tick format",
     "default": "", "placeholder": ",.0f  or  .1%"},
    {"name": "tick_angle", "type": "string", "label": "X tick angle",
     "default": "", "placeholder": "degrees, e.g. -45"},
    {"name": "category_order", "type": "choice", "label": "Sort categories",
     "options": [_KEEP, "as plotted", "category ascending",
                 "category descending", "total ascending",
                 "total descending"],
     "default": _KEEP},
    {"name": "range_slider", "type": "bool", "label": "Range slider",
     "default": False},

    {"name": "line_at", "type": "string", "label": "Reference line",
     "default": "", "placeholder": "a value, e.g. 0 or 100"},
    {"name": "line_axis", "type": "choice", "label": "Reference line on",
     "options": ["y", "x"], "default": "y"},
    {"name": "line_label", "type": "string", "label": "Reference label",
     "default": "", "placeholder": "e.g. Target"},
    {"name": "line_color", "type": "string", "label": "Reference color",
     "default": "", "placeholder": "e.g. crimson or #b00"},
    # Not "line_dash": that name is already a column-encoding row on these
    # nodes ("Dash by"). Plotly Style, which has no encoding rows, calls the
    # same setting line_dash.
    {"name": "ref_dash", "type": "choice", "label": "Reference style",
     "options": ["dash", "solid", "dot", "dashdot"], "default": "dash"},

    {"name": "note", "type": "text", "label": "Note", "default": "",
     "placeholder": "text to place on the chart"},
    {"name": "note_pos", "type": "choice", "label": "Note position",
     "options": ["top left", "top right", "bottom left", "bottom right"],
     "default": "top left"},

    {"name": "font_family", "type": "string", "label": "Font", "default": "",
     "placeholder": "e.g. Georgia, Inter, sans-serif"},
    {"name": "font_size", "type": "int", "label": "Font size", "default": 0,
     "min": 0, "max": 48},
    {"name": "font_color", "type": "string", "label": "Text color",
     "default": "", "placeholder": "e.g. #333 or slategray"},
    {"name": "plot_color", "type": "string", "label": "Plot background",
     "default": "", "placeholder": "e.g. #fff or rgba(0,0,0,0)"},
    {"name": "paper_color", "type": "string", "label": "Card background",
     "default": "", "placeholder": "e.g. #fff"},
    {"name": "margin", "type": "string", "label": "Margins", "default": "",
     "placeholder": "0 for none, or left,right,top,bottom in px"},

    # The escape hatch. Everything above is a shortcut for a setting people
    # reach for; these three boxes are the rest of plotly, verbatim. A JSON
    # object here goes straight into plotly with nothing in between — the
    # whole layout reference, every trace property, the render config — so
    # there is nothing plotly can do that this node can't.
    {"name": "layout_json", "type": "text", "label": "Layout (JSON)",
     "default": "", "placeholder":
     '{"bargap": 0.25, "barmode": "overlay"}  —  plotly.com/python/reference'
     "/layout"},
    {"name": "traces_json", "type": "text", "label": "Traces (JSON)",
     "default": "", "placeholder":
     '{"marker_line_width": 1, "textposition": "outside"}  —  applied to '
     "every trace"},
    {"name": "config_json", "type": "text", "label": "Interactivity (JSON)",
     "default": "", "placeholder":
     '{"scrollZoom": true, "displayModeBar": false, "staticPlot": false}'},
]

# Every styling dropdown keeps a "leave it alone" option — that is what
# makes the drawer inert until used — but the bare word reads like a real
# choice. Show it as "default" instead; the stored value is untouched.
for _row in _STYLE_ROWS:
    if _row.get("type") == "choice" and _row.get("default") == _KEEP:
        _row["unset_label"] = "default"


def _apply_styling(fig, params: dict[str, Any]) -> None:
    """The "how it looks" pass — everything px has no argument for.

    Mirrors the Plotly Style node. Runs after px has built the figure and
    after `_layout_updates`, and mutates `fig` in place — safe, because it
    is the figure this node just made and nothing else holds it yet. Every
    setting has a keep/blank default, so this is a no-op until the Styling
    drawer is used. Theme, palette, axis range, log scale and the title are
    px's job above and are not touched here.
    """
    layout: dict[str, Any] = {}
    _style_titles(params, layout)
    _style_legend(params, layout)
    _style_fonts(params, layout)
    if params.get("hovermode", _KEEP) != _KEEP:
        mode = params["hovermode"]
        layout["hovermode"] = False if mode == "off" else mode
    if layout:
        fig.update_layout(**layout)

    _style_axes(params, fig)
    _style_reference_line(params, fig)
    _style_note(params, fig)
    if params.get("colorbar_title"):
        fig.update_coloraxes(colorbar_title_text=params["colorbar_title"])
    _hide_parts(params, fig)
    _apply_raw(params, fig)


#: A "hide X / hide Y / hide both" choice as the axes it names.
_HIDDEN_AXES = {"hide X": ("x",), "hide Y": ("y",), "hide both": ("x", "y")}


def _hide_parts(params, fig) -> None:
    """Take titles, tick labels, whole axes and the color bar away.

    Runs after every other axis setting, so hiding wins over a title typed
    into X axis title. `update_xaxes` walks every x axis the figure has, so
    each panel of a faceted chart loses it too, and a chart with no
    cartesian axes (a pie) is left as it is.
    """
    updates = {"x": fig.update_xaxes, "y": fig.update_yaxes}
    for name, settings in (("axis_titles", {"title_text": ""}),
                           ("tick_labels", {"showticklabels": False}),
                           ("hide_axis", {"visible": False})):
        for axis in _HIDDEN_AXES.get(params.get(name, _KEEP), ()):
            updates[axis](**settings)
    if params.get("hide_colorbar"):
        # px puts a continuous colour on a shared coloraxis; a trace drawn
        # some other way carries its own scale, on itself or its marker
        fig.update_coloraxes(showscale=False)
        for trace in fig.data:
            if "showscale" in trace:
                trace.showscale = False
            marker = getattr(trace, "marker", None) if "marker" in trace else None
            if marker is not None and "showscale" in marker:
                marker.showscale = False


def _apply_raw(params, fig) -> None:
    """The escape hatch: the three JSON boxes, straight into plotly.

    Runs last, so an explicit override always wins over a toggle above it.
    `layout_json` is merged with `update_layout` (which merges, so it lands
    on top of everything set so far), `traces_json` with `update_traces`
    across every trace, and `config_json` is stashed for the web-view card
    to hand to plotly.js. Between them they reach all of plotly's layout,
    trace and config surface — the node is not limited to the rows above.
    """
    layout = _raw_dict(params.get("layout_json"), "Layout (JSON)")
    if layout:
        fig.update_layout(**layout)
    traces = _raw_dict(params.get("traces_json"), "Traces (JSON)")
    if traces:
        fig.update_traces(**traces)
    config = _raw_dict(params.get("config_json"), "Interactivity (JSON)")
    if config:
        fig._flograph_config = {**getattr(fig, "_flograph_config", {}),
                                **config}


def _raw_dict(text, what: str) -> dict:
    """A JSON object from one of the escape-hatch boxes, or {} if blank.

    A typo should say what is wrong, not draw a broken chart, so bad JSON
    or a value that is not an object raises with the box named.
    """
    text = str(text or "").strip()
    if not text:
        return {}
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{what}: not valid JSON — {exc}") from None
    if not isinstance(value, dict):
        raise ValueError(
            f'{what}: expected a JSON object like {{"bargap": 0.3}}, got '
            f"{type(value).__name__}")
    return value


def _style_titles(params, layout) -> None:
    align = params.get("title_align", _KEEP)
    if align != _KEEP:
        layout["title_x"] = {"left": 0.0, "center": 0.5, "right": 1.0}[align]
        layout["title_xanchor"] = align
    if params.get("legend_title"):
        layout["legend_title_text"] = params["legend_title"]
    if params.get("hide_legend_title"):
        layout["legend_title_text"] = ""


def _style_legend(params, layout) -> None:
    legend = params.get("legend", _KEEP)
    if legend != _KEEP:
        layout["showlegend"] = legend == "show"

    # Everything below lands in one legend dict. update_layout merges it
    # into whatever the figure already had, so a position preset and a
    # single tweak on top of it both take.
    spec: dict[str, Any] = {}
    position = params.get("legend_pos", _KEEP)
    if position != _KEEP:
        spec.update(_LEGEND_POS[position])
    orientation = params.get("legend_orientation", _KEEP)
    if orientation != _KEEP:
        spec["orientation"] = "h" if orientation == "horizontal" else "v"
    x = _as_bound(params.get("legend_x"))
    if x is not None:
        spec["x"] = x
    y = _as_bound(params.get("legend_y"))
    if y is not None:
        spec["y"] = y
    order = params.get("legend_order", _KEEP)
    if order != _KEEP:
        spec["traceorder"] = _LEGEND_ORDER.get(order, order)
    item_size = params.get("legend_item_size", _KEEP)
    if item_size != _KEEP:
        spec["itemsizing"] = _LEGEND_ITEM_SIZE[item_size]
    click = params.get("legend_click", _KEEP)
    if click != _KEEP:
        spec["itemclick"], spec["itemdoubleclick"] = _LEGEND_CLICK[click]
    size = int(params.get("legend_font_size") or 0)
    if size:
        spec["font"] = {"size": size}
    if params.get("legend_bg"):
        spec["bgcolor"] = params["legend_bg"]
    if params.get("legend_border"):
        spec["bordercolor"] = params["legend_border"]
    width = int(params.get("legend_border_width") or 0)
    if width:
        spec["borderwidth"] = width
    if spec:
        layout["legend"] = spec


def _style_fonts(params, layout) -> None:
    font: dict[str, Any] = {}
    if params.get("font_family"):
        font["family"] = params["font_family"]
    if int(params.get("font_size") or 0):
        font["size"] = int(params["font_size"])
    if params.get("font_color"):
        font["color"] = params["font_color"]
    if font:
        layout["font"] = font
    if params.get("plot_color"):
        layout["plot_bgcolor"] = params["plot_color"]
    if params.get("paper_color"):
        layout["paper_bgcolor"] = params["paper_color"]
    margin = _style_numbers(params.get("margin"))
    if len(margin) == 1:
        margin *= 4          # one number is every side — 0 for none
    if len(margin) == 4:
        left, right, top, bottom = margin
        layout["margin"] = {"l": left, "r": right, "t": top, "b": bottom}


def _style_axes(params, fig) -> None:
    """The axis *look* — titles, gridlines, tick formats, category order.

    Log scale and pinned ranges are px arguments on this node, so they are
    not repeated here. `update_xaxes` walks every x axis the figure has, so
    a faceted grid is styled whole, and it does nothing on a figure with no
    cartesian axes rather than failing on one.
    """
    for axis, update in (("x", fig.update_xaxes), ("y", fig.update_yaxes)):
        settings: dict[str, Any] = {}
        title = params.get(f"{axis}_title")
        if title:
            settings["title_text"] = title
        grid = params.get(f"grid_{axis}", _KEEP)
        if grid != _KEEP:
            settings["showgrid"] = grid == "on"
        fmt = params.get(f"{axis}_format")
        if fmt:
            settings["tickformat"] = fmt
        if settings:
            update(**settings)

    angle = _as_bound(params.get("tick_angle"))
    if angle is not None:
        fig.update_xaxes(tickangle=angle)
    order = params.get("category_order", _KEEP)
    if order != _KEEP:
        fig.update_xaxes(
            categoryorder="trace" if order == "as plotted" else order)
    if params.get("range_slider"):
        fig.update_xaxes(rangeslider_visible=True)


def _style_reference_line(params, fig) -> None:
    at = _as_bound(params.get("line_at"))
    if at is None:
        return
    line = {"line_dash": params.get("ref_dash", "dash")}
    if params.get("line_color"):
        line["line_color"] = params["line_color"]
    if params.get("line_label"):
        line["annotation_text"] = params["line_label"]
    try:
        if params.get("line_axis", "y") == "y":
            fig.add_hline(y=at, **line)
        else:
            fig.add_vline(x=at, **line)
    except ValueError:
        # a pie, treemap or other domain-type plot has no cartesian axis to
        # pin a line to — the setting just doesn't apply, like a gridline
        pass


def _style_note(params, fig) -> None:
    text = str(params.get("note") or "").strip()
    if not text:
        return
    x, y, xanchor, yanchor = _NOTE_POS[params.get("note_pos", "top left")]
    fig.add_annotation(text=text.replace("\n", "<br>"), showarrow=False,
                       xref="paper", yref="paper", x=x, y=y,
                       xanchor=xanchor, yanchor=yanchor, align="left")


def _style_numbers(text) -> list:
    """A comma-separated list of numbers, or [] if it isn't cleanly one."""
    parsed = [_as_bound(part) for part in str(text or "").split(",")]
    return [] if None in parsed else parsed


#: Properties-panel sections, in the order the panel shows them: (title,
#: starts folded, the rows in it). The open ones are what nearly every chart
#: is built from; the folded ones are where the rest waits, a heading each,
#: until someone opens one — the panel remembers which, per node type. Rows
#: a chart kind has no use for are still left out per kind, so an open
#: section on a bar chart is a handful of rows, not every row plotly has.
#: A row missing from here would sit loose at the top of the panel, which
#: the tests refuse.
_SECTION_GROUPS: list[tuple[str, bool, tuple[str, ...]]] = [
    ("What to plot", False, (
        "x", "y", "summarise", "z", "x_start", "x_end", "names", "values",
        "path", "dimensions", "r", "theta", "a", "b", "c")),
    ("Colour and grouping", False, (
        "color", "color_map_column", "size", "facet_row", "facet_col",
        "facet_col_wrap")),
    ("Chart shape", False, (
        "orientation", "barmode", "barnorm", "groupnorm", "boxmode",
        "violinmode", "stripmode", "histfunc", "histnorm", "nbins", "nbinsx",
        "nbinsy", "cumulative", "points", "notched", "box", "ecdfnorm",
        "ecdfmode", "lines", "markers", "line_shape", "line_close", "hole",
        "maxdepth", "dimensions_max_cardinality", "base",
        "polar_direction", "start_angle", "render_mode")),
    ("Charts per value", False, (
        "shared_scale", "max_charts", "columns", "rows", "direction")),
    ("Titles", False, (
        "title", "subtitle", "title_align", "x_title", "y_title",
        "axis_titles", "labels")),
    ("Chart rules", False, ("chart_rules",)),
    ("Click to filter", True, ("on_click", "selected", "view_range")),
    ("Axes and gridlines", True, (
        "log_x", "log_y", "log_z", "log_r", "min_x", "max_x", "min_y",
        "max_y", "min_z", "max_z", "min_r", "max_r", "min_theta",
        "max_theta", "hide_axis", "tick_labels", "grid_x", "grid_y",
        "x_format", "y_format",
        "tick_angle", "category_order", "range_slider")),
    ("Palette and theme", True, (
        "template", "color_sequence", "color_map_json", "color_scale",
        "color_min", "color_max", "color_midpoint", "opacity")),
    ("Labels and hover", True, (
        "text", "text_auto", "hover_name", "hover_data", "hovermode")),
    ("Markers and lines", True, (
        "symbol", "size_max", "line_dash", "pattern_shape", "line_group")),
    ("Trendlines and marginals", True, (
        "trendline", "trendline_scope", "trendline_window", "marginal",
        "marginal_x", "marginal_y")),
    ("Error bars", True, (
        "error_y", "error_y_minus", "error_x", "error_x_minus", "error_z")),
    ("Animation", True, ("animation_frame", "animation_group")),
    ("Legend", True, (
        "legend", "legend_title", "hide_legend_title", "legend_pos",
        "legend_orientation",
        "legend_click", "legend_x", "legend_y", "legend_order",
        "legend_item_size", "legend_font_size", "legend_bg", "legend_border",
        "legend_border_width", "colorbar_title", "hide_colorbar")),
    ("Reference line", True, (
        "line_at", "line_axis", "line_label", "line_color", "ref_dash")),
    ("Note", True, ("note", "note_pos")),
    ("Text and background", True, (
        "font_family", "font_size", "font_color", "plot_color", "paper_color",
        "margin")),
    ("Plotly JSON", True, ("layout_json", "traces_json", "config_json")),
    ("Card", True, ("width", "height", "scale")),
]
_SECTION_OF: dict[str, tuple[int, int, str, bool]] = {
    name: (order, place, title, folded)
    for order, (title, folded, names) in enumerate(_SECTION_GROUPS)
    for place, name in enumerate(names)
}


def _sectioned(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows in panel order, each given its section.

    Rows in no section (the chart kind) come first; the rest follow
    `_SECTION_GROUPS`, section by section and row by row. Copies, so the shared row
    tables are never written to. Order is only the panel's: params are
    stored and read by name.
    """
    loose, placed = [], []
    for row in rows:
        where = _SECTION_OF.get(row["name"])
        if where is None:
            loose.append(row)
            continue
        order, place, title, folded = where
        placed.append((order, place,
                       {**row, "section": title, "folded": folded}))
    return loose + [row for _, _, row in sorted(placed, key=lambda t: t[:2])]


PARAMS = _sectioned([
    {"name": "split_by", "type": "columns", "label": "Split by",
     "multi": False, "default": "",
     "placeholder": "column to make one chart per value of"},
    # Every chart type and every Plotly Express setting, an identical copy
    # of Show Plotly's own. Min Y / Max Y come from here too but are read
    # below rather than passed to plotly, because on this node they
    # cooperate with the shared scale instead of being a plain axis range.
    *_params(),
    *_STYLE_ROWS,
    {"name": "shared_scale", "type": "bool", "label": "Same Y scale",
     "default": True},
    {"name": "max_charts", "type": "int", "label": "Max charts",
     "default": 20, "min": 1, "max": 200},
    # Layout of the stack, read by every host that shows it (canvas card,
    # dashboard tile, report/PDF). 0 = work it out; see core.chart_grid.
    {"name": "columns", "type": "int", "label": "Columns",
     "default": 0, "min": 0, "max": 12, "cosmetic": True},
    {"name": "rows", "type": "int", "label": "Rows",
     "default": 0, "min": 0, "max": 12, "cosmetic": True},
    {"name": "direction", "type": "choice", "label": "Fill",
     "options": ["down", "across"], "default": "down", "cosmetic": True},
    {"name": "width", "type": "int", "label": "Width",
     "default": 460, "min": 260, "max": 4000, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height",
     "default": 380, "min": 200, "max": 4000, "cosmetic": True},
    # Cosmetic here, unlike the single-chart nodes: zooming the card is
    # presentation, and re-running a slow split to show it smaller would be
    # as absurd as re-running it to show it in two columns.
    {"name": "scale", "type": "int", "label": "Scale %",
     "default": 100, "min": 25, "max": 400, "cosmetic": True},
])


def _stacks(kind, barmode):
    """Whether this kind piles its series on top of one another.

    px.area sets a stackgroup unconditionally, so it always does; bars only
    when asked to. Either way the Y scale has to bound the row totals.
    """
    return kind == "area" or (kind == "bar" and barmode in ("stack",
                                                            "relative"))



def _named(ctx, table, kind: str, exclude=()) -> tuple:
    """(the settings with their columns looked up, the table to draw from).

    A column is found by how its heading reads, and the table's headings are
    made text that Plotly can take. `exclude` names the settings of this
    node's own that hold a column.
    """
    values = dict(ctx.params)
    accepted = _KIND_ARGS.get(kind, frozenset()) | _UNIVERSAL_ARGS
    settings = {name: (values.get(name), name in _MULTI)
                for name, arg in _ARG_OF.items()
                if _TYPE_OF[name] == "columns" and arg in accepted}
    if "color_discrete_map" in accepted:
        settings["color_map_column"] = (values.get("color_map_column"), False)
    settings.update((name, (values.get(name), False)) for name in exclude)
    try:
        from flograph.core.chart_rules import headed
    except ImportError:         # an older flograph
        return values, table
    table, found = headed(table, settings, ctx)
    values.update((name, columns) for name, columns in found.items()
                  if columns or name in exclude)
    return values, table


def _measured(ctx, table, kwargs: dict, kind: str, how: str = "",
              settings=None):
    """The rows with their amounts as numbers and days held as text on an axis
    as dates, unless `settings` go by the places of names; stops on amounts
    that only Convert Types can read. A column that is a colour or a label too
    keeps its cells for that, in a copy that `kwargs` then names."""
    try:
        from flograph.core.chart_rules import measured
    except ImportError:         # an older flograph
        import pandas as pd

        across = "x" if kwargs.get("orientation") == "h" else "y"
        return table.assign(**{
            column: pd.to_numeric(table[column], errors="coerce")
            for column in _column_list(kwargs.get(across))
            if how not in ("", "count")})
    return measured(table, kwargs, kind, ctx, how, settings=settings)


def _settings_alone(params, layers, rules: str):
    """An empty figure with a chart's own styling and rules on it, and those
    of the style that is wired in."""
    import plotly.graph_objects as go

    fig = go.Figure(layout={"xaxis": {}, "yaxis": {}})
    _apply_style_layers(fig, layers)
    _style_scale(params, fig)
    _apply_styling(fig, params)
    chart_rules = _chart_rules()
    if chart_rules is None:     # an older flograph
        return fig
    found, _ = chart_rules.parse(f"{rules}\n{params.get('chart_rules') or ''}")
    chart_rules.apply_rules(fig, [rule for rule in found if rule.kind in (
        "axis", "refline", "layout")])
    return fig


def _resolve_log(values, layers, rules: str) -> dict[str, bool]:
    """Let Plotly Express see the final scale before it sets the bounds.

    A log range is stored in powers of ten, a linear one in amounts.
    Where no scale is set later, the chart's own log tick stands.
    """
    if not (rules or values.get("chart_rules") or values.get("layout_json")
            or any("log_x" in layer or "log_y" in layer
                   or "layout_json" in layer for layer in layers)):
        return {}
    if not (values.get("shared_scale") or any(
            _as_bound(values.get(name)) is not None for name in _RANGES)):
        return {}
    # The chart's Min and Max are the bounds to convert. Only a range
    # supplied by the style, layout or rules should replace them.
    params = {key: value for key, value in values.items() if key not in _RANGES}
    settings = _settings_alone(params, layers, rules)
    accepted = _KIND_ARGS.get(values.get("kind", "line"), ())
    facets = {}
    for axis, select in (("x", settings.select_xaxes),
                         ("y", settings.select_yaxes)):
        name = f"log_{axis}"
        if name not in accepted:
            continue
        scale = settings.layout[f"{axis}axis"].type
        if scale is not None:
            values[name] = scale == "log"
        # Express takes one scale per direction. A facet with its own type
        # needs the same bounds in different units. Leave a right axis alone.
        if values.get("facet_col") or values.get("facet_row"):
            other = "linear" if values.get(name) else "log"
            for facet in select(selector={"type": other}):
                if not facet.overlaying and facet.range is None:
                    facets[facet.plotly_name] = other == "log"
    return facets


def _facet_ranges(fig, facets, ranges) -> None:
    """Pin a facet on its own scale before explicit style and rule ranges win."""
    import math

    for key, log in facets.items():
        arg = f"range_{key[0]}"
        if key not in fig.layout or arg not in ranges:
            continue
        bounds = ranges[arg]
        if log and bounds is not None:
            _log_range(bounds, arg, {_RANGE_LOG[arg]: True})
            bounds = [math.log10(end) for end in bounds]
        fig.layout[key].range = bounds


def _keep_names(fig, table, kwargs: dict, known: dict) -> None:
    """A row of names along an axis stays one, also where Plotly would take
    some of them for dates and leave out the rest."""
    try:
        from flograph.core.chart_rules import keep_names
    except ImportError:         # an older flograph
        return
    keep_names(fig, table, kwargs, known)


def _no_rows(values: dict):
    """A chart of a table without rows: its title, and that there are none."""
    import plotly.graph_objects as go

    hidden = {"visible": False}
    fig = go.Figure(layout={"xaxis": hidden, "yaxis": hidden})
    fig.add_annotation(text="No rows to draw", showarrow=False, x=0.5, y=0.5,
                       xref="paper", yref="paper")
    if values.get("title"):
        fig.update_layout(title_text=values["title"])
    if values.get("subtitle"):
        fig.update_layout(title_subtitle_text=values["subtitle"])
    if values.get("template", "default") != "default":
        fig.update_layout(template=values["template"])
    return fig


def _panels(ctx, table, split_by: str, by) -> list:
    """[(value, its rows)], in order: text dates by date and digits held as
    text by number, not by alphabet. Rows without a value get no chart, which
    is said. `by` is the column as it came, for the titles."""
    blank = int(by.isna().sum())
    if blank:
        lost = getattr(ctx, "lost", ctx.log)
        lost(f"{blank:,} of {len(table):,} rows are on no chart, because "
             f"{split_by!r} is blank there. Fill it in with Missing Values "
             f"to give them one.")
    groups = list(table.groupby(by, sort=True, observed=True))
    try:
        from flograph.core.chart_rules import value_order
    except ImportError:         # an older flograph
        return groups
    return [groups[at] for at in value_order([v for v, _ in groups],
                                             split_by)]


def _panel_rows(compare, split_by: str, value):
    """The compare table cut to this panel, when it has the split column.

    A compare table without it is used whole — a single historic total is a
    reasonable thing to draw on every panel.
    """
    try:
        from flograph.core.chart_rules import rows_for
    except ImportError:         # an older flograph
        if compare is None or split_by not in compare.columns:
            return compare
        return compare[compare[split_by] == value]
    return rows_for(compare, split_by, value)


# ----------------------------------------------------------------------------
# The style input — a Plotly Style node's settings wired in, the way a Table
# Style wires into Show Table. One Style node can then give a whole
# dashboard's charts the same margins, legend and theme without standing in
# front of each of them. Kept here rather than imported, like the rest of
# the styling pass, so this file still stands alone.

#: What a Plotly Style's style output says it is (see plotly_style.py), so a
#: Table Style or Visual Style wired in by mistake is named, not half-used.
_STYLE_KIND = "flograph.plotly_style"

#: Boxes that add up rather than one replacing the other: the style's go
#: first and this chart's own land on top of them.
_STYLE_MERGED = frozenset({"chart_rules", "layout_json", "traces_json",
                           "config_json"})


def _incoming_style(params, style, skip=()) -> tuple[list, str]:
    """The style input as layers to apply, and the Chart rules it carries.

    This chart's own settings win, as a Show Table's own rules win over a
    Table Style's: anything this node has changed from its default is
    dropped from every layer, so a house style fills in what a chart left
    alone and never overrides what it set. `skip` names settings the style
    never gets to make here. The rules boxes are lifted out, to be read in
    one pass with this chart's own — the style's lines first — because that
    pass has the chart's rows and so can draw a `series` rule too.
    """
    if style is None:
        return [], ""
    if not (isinstance(style, dict) and style.get("kind") == _STYLE_KIND
            and isinstance(style.get("layers"), list)):
        raise TypeError(
            f"the style input holds a {type(style).__name__} that is not a "
            f"Plotly Style — wire a Plotly Style's style output into it (a "
            f"Table Style or Visual Style styles something else)")
    defaults = {row["name"]: row.get("default") for row in PARAMS}
    own = {name for name, default in defaults.items()
           if name not in _STYLE_MERGED
           and params.get(name, default) != default}
    own.update(skip)
    layers, rules = [], []
    for layer in style["layers"]:
        if not isinstance(layer, dict):
            continue
        layer = dict(layer)
        # Plotly Style calls the reference line's dash "line_dash"; here
        # that name is taken by px's per-series dash column.
        if "line_dash" in layer:
            layer["ref_dash"] = layer.pop("line_dash")
        text = str(layer.pop("chart_rules", "") or "").strip()
        if text:
            rules.append(text)
        kept = {name: value for name, value in layer.items()
                if name not in own}
        if kept:
            layers.append(kept)
    return layers, "\n".join(rules)


def _apply_style_layers(fig, layers) -> None:
    """Each layer onto the figure, oldest first, as Plotly Style applies it.

    The styling pass above does most of a layer; what it leaves to px on
    this node — theme, palette, title, log scale and range — is done here.
    Under the figure lock, because stamping a theme onto a figure is the
    half of the race `_figure_lock` exists for that happens after px.
    """
    if not layers:
        return
    import plotly.express as px

    with _figure_lock():
        for layer in layers:
            layout: dict[str, Any] = {}
            if layer.get("template", _KEEP) != _KEEP:
                layout["template"] = layer["template"]
            colorway = layer.get("colorway", _KEEP)
            if colorway != _KEEP:
                layout["colorway"] = getattr(px.colors.qualitative, colorway)
            if layer.get("title"):
                layout["title_text"] = layer["title"]
            if layer.get("subtitle"):
                layout["title_subtitle_text"] = layer["subtitle"]
            if layout:
                fig.update_layout(**layout)
            _style_scale(layer, fig)
            _apply_styling(fig, layer)


def _style_scale(layer, fig) -> None:
    """A layer's log scale and pinned range, in Plotly Style's terms: log
    is on/off/keep, and a range needs both ends, typed as the numbers to
    read off the axis even when it is a log one."""
    for axis, update in (("x", fig.update_xaxes), ("y", fig.update_yaxes)):
        settings: dict[str, Any] = {}
        log = layer.get(f"log_{axis}", _KEEP)
        if log in ("on", "off"):
            settings["type"] = "log" if log == "on" else "linear"
        low = _as_bound(layer.get(f"min_{axis}"))
        high = _as_bound(layer.get(f"max_{axis}"))
        if low is not None and high is not None:
            if settings.get("type") == "log" and low > 0 and high > 0:
                import math
                low, high = math.log10(low), math.log10(high)
            settings["range"] = [low, high]
        if settings:
            update(**settings)


def _chart_rules():
    """The chart-rules language, or None on a flograph too old to have it.

    Like `_figure_lock` below, this node is meant to drop into an older
    flograph and still draw — so the box is simply not applied there, with
    a line in the log saying why, rather than the node failing to load.
    """
    try:
        from flograph.core import chart_rules
    except ImportError:
        return None
    return chart_rules


def _apply_chart_rules(ctx, fig, frame, raw, compare, kwargs, kind,
                       inherited="") -> None:
    """The Chart rules box: extra series, and styling beyond the rows.

    Runs last, so a rule wins over a setting. A line that cannot be read, or
    names a column that isn't there, is logged and skipped, and the chart
    still draws; a series over amounts like 1,200 held as text stops it.
    `inherited` is the rules a wired Plotly Style carries; they are read
    first, so this box's own win.
    """
    text = "\n".join(part for part in (
        inherited, str(ctx.params.get("chart_rules", "") or "")) if part)
    chart_rules = _chart_rules()
    if chart_rules is None:
        if text.strip():
            ctx.log("Chart rules need a newer flograph — the box was skipped")
        return

    rules, problems = chart_rules.parse(text)
    if not len(frame):
        rules = [rule for rule in rules if rule.kind != "series"]
    if rules:
        x = kwargs.get("x") if isinstance(kwargs.get("x"), str) else ""
        ys = kwargs.get("y") or ()
        problems += chart_rules.apply_rules(
            fig, rules, frame=frame, raw=raw, compare=compare, x=x,
            ys=(ys,) if isinstance(ys, str) else tuple(ys), ctx=ctx)
    for problem in problems:
        ctx.log(f"chart rule skipped \N{EM DASH} {problem}")


def run(ctx, table, compare=None, style=None):
    import importlib.util
    import math

    if importlib.util.find_spec("plotly") is None:
        raise RuntimeError(
            "Chart per Value (Plotly) requires the optional plotly extra. "
            "Install it with `pip install flograph[plotly]` or "
            "Tools > Manage Packages > plotly.")

    import plotly.express as px

    if not (ctx.params.get("split_by") or "").strip():
        raise ValueError("set 'Split by' to the column to make one chart per")
    kind = ctx.params.get("kind", "line")
    # From here on `table` is the table as the charts read it: same rows,
    # headings as text, amounts as numbers.
    values, table = _named(ctx, table, kind, exclude=("split_by",))
    split_by = values["split_by"]
    split_by = split_by[0] if isinstance(split_by, list) else split_by.strip()
    if split_by not in table.columns:
        raise ValueError(f"no column {split_by!r} in the input")
    barmode = ctx.params.get("barmode", "group")
    # Each panel is titled with its value, and a style's one title on every
    # panel would take that away.
    style_layers, style_rules = _incoming_style(ctx.params, style,
                                                skip=("title",))
    facets = _resolve_log(values, style_layers, style_rules)
    # The two range boxes are this node's own shared-scale controls, so
    # they are kept away from the figure's plain axis range below.
    values.update(min_y="", max_y="")
    kwargs, ignored = {}, []
    if len(table):
        kwargs, ignored = _build(values, table, px, [split_by], ctx)
    by = table[split_by]            # the charts' X may be the same column
    table = _measured(ctx, table, kwargs, kind, settings=lambda: _settings_alone(
        ctx.params, style_layers, style_rules))

    # Only the numeric part of Y can be measured for a shared scale. It
    # used to be all of it, back when the seven kinds all plotted numbers
    # up the Y axis — a timeline's Y is task names and a funnel's is
    # stages, and asking for the extent of those raises inside pandas.
    numeric = set(table.select_dtypes("number").columns)
    y = kwargs.get("y") or []
    y = [c for c in ([y] if isinstance(y, str) else y) if c in numeric]
    limit = int(ctx.params.get("max_charts", 20))
    groups = _panels(ctx, table, split_by, by)
    if len(groups) > limit:
        ctx.log(f"{len(groups)} values in {split_by!r} — charting the first "
                f"{limit}. Raise 'Max charts' or filter upstream.")
        groups = groups[:limit]

    min_y = _as_bound(ctx.params.get("min_y"))
    max_y = _as_bound(ctx.params.get("max_y"))
    pinned = min_y is not None or max_y is not None
    log = bool(kwargs.get("log_y"))
    for name, bound in (("Min Y", min_y), ("Max Y", max_y)):
        if log and bound is not None and bound <= 0:
            raise ValueError(
                f"{name} is {bound:g}, which a log axis has no room for — "
                f"pin it above zero or turn Log Y off")
    stacked = _stacks(kind, barmode) and len(y) > 1
    # Only a chart with a Y axis made of columns can be bounded: a
    # distribution derives its own value axis, and a pie has none.
    scalable = bool(y) and kind not in _DISTRIBUTION_KINDS
    shared = bool(ctx.params.get("shared_scale", True)) and scalable

    mixed_y = any(key.startswith("y") for key in facets)

    def limits_for(frame, use_log):
        # Each scale needs its own padding at a free end. Even when the
        # chart has no extent to measure, both ends can be pinned by hand.
        extent = (_data_extent(frame, y, stacked, use_log)
                  if frame is not None else None)
        return _y_limits(extent, min_y, max_y)

    # One scale across every chart, so the panels can be compared by eye.
    rows = table if shared else None
    limits = limits_for(rows, log)
    other_limits = limits_for(rows, not log) if mixed_y else None

    title = str(ctx.params.get("title") or "").strip()
    # The stack sizes each cell itself; a figure that insists on its own
    # pixel height would overflow the cell it was given.
    layout = dict(_layout_updates(ctx.params, kind),
                  autosize=True,
                  margin={"t": 40, "b": 30, "l": 40, "r": 20})
    plot = getattr(px, kind)
    figures, known = [], {}
    for index, (value, group) in enumerate(groups):
        ctx.check_cancelled()
        ctx.progress(index / len(groups))
        panel = f"{split_by}: {value}"
        kwargs["title"] = f"{title} — {panel}" if title else panel
        # Per chart rather than around the loop: building is not
        # thread-safe (see _figure_lock), but holding the lock across a
        # forty-chart split would stall every other plotly node in the
        # flow for the whole of it.
        with _figure_lock():
            figure = plot(group, **kwargs)
        _keep_names(figure, table, kwargs, known)
        if scalable and not shared and pinned:
            # each chart keeps its own scale, but the pinned end holds —
            # measured on this group's rows, since there is no shared
            # extent to take the free end from
            limits = limits_for(group, log)
            if mixed_y:
                other_limits = limits_for(group, not log)
        if limits is not None:
            figure.update_yaxes(range=[math.log10(end) for end in limits]
                                if log else list(limits))
        if facets:
            _facet_ranges(figure, facets, dict(kwargs, range_y=other_limits))
        figure.update_layout(**layout)
        # The wired style is the base; this node's own styling and rules
        # go on top of it, so what is set here wins.
        _apply_style_layers(figure, style_layers)
        _apply_styling(figure, ctx.params)
        # Each panel's own rows, and the matching slice of `compare`, so a
        # "total from compare" line follows the split the same way.
        _apply_chart_rules(
            ctx, figure, group, group,
            _panel_rows(compare, split_by, value), kwargs, kind,
            style_rules)
        figures.append(figure)

    ctx.log(f"{len(figures)} chart(s), one per value of {split_by!r}")
    if not figures:
        with _figure_lock():
            figures = [_no_rows(values)]
        _apply_style_layers(figures[0], style_layers)
        _apply_styling(figures[0], ctx.params)
    if ignored:
        ctx.log(f"a {kind} chart has no use for: {', '.join(ignored)}")
    return {"figures": figures}
