"""The two Plotly nodes offer every chart kind, from two identical copies.

`test_plotly_spec.py` covers each node's own copy of the parameter set
(and checks the two agree). This is about the nodes that use it: that both
really do offer all of it, that they behave the same way where they
should, and that Chart per Value's shared Y scale still means what it
meant when it was the only thing those boxes did.
"""
import pandas as pd
import pytest

from flograph.core import NodeRegistry, compile_run
from tests.conftest import FakeContext

pytest.importorskip("plotly")

SHOW = "flograph.viz.show_plotly"
PER_VALUE = "flograph.viz.chart_per_value_plotly"

#: A copy of the dropdown order both nodes' own `_KINDS` are checked
#: against — see `TestBothNodesAgree` in `test_plotly_spec.py` for the
#: check that the two nodes' copies agree with *each other*.
KINDS = (
    "line", "scatter", "bar", "area", "funnel", "timeline",
    "histogram", "box", "violin", "strip", "ecdf",
    "density_heatmap", "density_contour",
    "pie", "funnel_area", "sunburst", "treemap", "icicle",
    "scatter_matrix", "parallel_coordinates", "parallel_categories",
    "scatter_3d", "line_3d",
    "scatter_polar", "line_polar", "bar_polar",
    "scatter_ternary", "line_ternary",
)


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def table():
    return pd.DataFrame({
        "region": ["n", "n", "s", "s", "e", "e"],
        "city": list("abcdef"),
        "units": [10, 20, 30, 40, 15, 25],
        "revenue": [100.0, 150.0, 300.0, 320.0, 90.0, 210.0],
    })


def run_node(registry, type_id, params=None, **inputs):
    spec = registry.get(type_id)
    values = spec.default_params()
    values.update(params or {})
    ctx = FakeContext(params=values)
    out = compile_run(spec.source, "test")(ctx, **inputs)
    return out, ctx


class TestBothNodesShareTheSameSettings:
    @pytest.mark.parametrize("type_id", [SHOW, PER_VALUE])
    def test_every_chart_kind_is_offered(self, registry, type_id):
        kinds = registry.get(type_id).param("kind").options
        assert kinds == list(KINDS)
        assert len(kinds) == 28

    @pytest.mark.parametrize("type_id", [SHOW, PER_VALUE])
    def test_the_shared_settings_are_all_there(self, registry, type_id):
        spec = registry.get(type_id)
        for name in ("size", "symbol", "facet_col", "trendline", "marginal",
                     "hover_data", "labels", "template", "color_sequence",
                     "log_y", "opacity", "animation_frame", "more"):
            assert spec.param(name) is not None, name

    @pytest.mark.parametrize("type_id", [SHOW, PER_VALUE])
    def test_no_setting_is_declared_twice(self, registry, type_id):
        names = [p.name for p in registry.get(type_id).params]
        assert len(names) == len(set(names))

    @pytest.mark.parametrize("type_id", [SHOW, PER_VALUE])
    def test_more_options_is_cosmetic(self, registry, type_id):
        """Revealing the rest of the panel must not re-run the chart."""
        assert registry.get(type_id).param("more").cosmetic


class TestShowPlotly:
    def test_the_old_settings_still_mean_what_they_did(self, registry,
                                                       table):
        """Graphs saved before this node grew: same names, same defaults."""
        spec = registry.get(SHOW)
        assert spec.param("kind").default == "line"
        assert spec.param("barmode").default == "group"
        assert spec.param("width").default == 420
        assert not spec.param("x").multi and spec.param("y").multi

    @pytest.mark.parametrize("kind,params", [
        ("pie", {"names": "region", "values": "units"}),
        ("treemap", {"path": "region,city", "values": "units"}),
        ("scatter_matrix", {}),
        ("scatter_3d", {"x": "units", "y": "revenue", "z": "units"}),
        ("bar_polar", {"r": "units", "theta": "region"}),
        ("ecdf", {"x": "revenue"}),
        ("funnel", {"x": "units", "y": "region"}),
    ])
    def test_a_new_kind_draws(self, registry, table, kind, params):
        out, _ = run_node(registry, SHOW, {"kind": kind, **params},
                          table=table)
        assert out["figure"].data

    @pytest.mark.parametrize("type_id", [SHOW, PER_VALUE])
    @pytest.mark.parametrize("kind", ["treemap", "sunburst", "icicle"])
    @pytest.mark.parametrize("saved", [
        {}, {"branchvalues": "remainder"}, {"branchvalues": "total"}])
    def test_a_group_is_as_big_as_its_parts(self, registry, table, type_id,
                                            kind, saved):
        """Plotly works a path out to whole totals. Told that they were what
        is left beside the parts, it drew every group twice as big as them
        (#284). Each flow saved before 0.1.33 says so, touched or not."""
        params = {"kind": kind, "path": "region,city", "values": "units"}
        if type_id == PER_VALUE:
            params["split_by"] = "region"
        out, ctx = run_node(registry, type_id, {**params, **saved},
                            table=table)
        figure = out["figures"][0] if type_id == PER_VALUE else out["figure"]
        trace = figure.data[0]
        assert trace.branchvalues == "total"
        sizes = dict(zip(trace.ids, trace.values))
        for group in (i for i, over in zip(trace.ids, trace.parents) if not over):
            assert sizes[group] == sum(
                sizes[i] for i, over in zip(trace.ids, trace.parents)
                if over == group)
        assert not any("no use for" in line for line in ctx.logs)

    def test_facets_and_encodings_reach_the_figure(self, registry, table):
        out, _ = run_node(registry, SHOW,
                          {"kind": "scatter", "x": "units", "y": "revenue",
                           "facet_col": "region", "size": "units"},
                          table=table)
        figure = out["figure"]
        assert figure.layout.xaxis3 is not None  # three facet panels
        assert figure.data[0].marker.size is not None

    def test_a_theme_reaches_the_figure(self, registry, table):
        out, _ = run_node(registry, SHOW,
                          {"y": "units", "template": "plotly_dark"},
                          table=table)
        assert out["figure"].layout.template.layout.paper_bgcolor

    def test_settings_the_kind_cannot_use_are_logged(self, registry, table):
        out, ctx = run_node(registry, SHOW,
                            {"kind": "line", "y": "units", "hole": 0.4},
                            table=table)
        assert out["figure"].data
        assert any("has no use for: Hole" in line for line in ctx.logs)

    def test_a_missing_role_column_names_the_box_to_fill(self, registry,
                                                         table):
        with pytest.raises(ValueError, match="needs names — set Labels"):
            run_node(registry, SHOW, {"kind": "pie"}, table=table)

    def test_bar_barnorm_goes_through_the_layout(self, registry, table):
        """px.bar has no barnorm argument; the layout attribute does."""
        out, _ = run_node(registry, SHOW,
                          {"kind": "bar", "x": "region", "y": "units",
                           "barnorm": "percent"}, table=table)
        assert out["figure"].layout.barnorm == "percent"


class TestChartPerValuePlotly:
    def _run(self, registry, table, params=None):
        values = {"split_by": "region", "x": "city", "y": "units"}
        values.update(params or {})
        return run_node(registry, PER_VALUE, values, table=table)

    def test_one_chart_per_value(self, registry, table):
        out, _ = self._run(registry, table)
        assert len(out["figures"]) == 3

    def test_each_chart_is_titled_by_its_group(self, registry, table):
        out, _ = self._run(registry, table)
        assert [f.layout.title.text for f in out["figures"]] == [
            "region: e", "region: n", "region: s"]

    def test_a_title_is_kept_in_front_of_the_group(self, registry, table):
        out, _ = self._run(registry, table, {"title": "Sales"})
        assert out["figures"][0].layout.title.text == "Sales — region: e"

    def test_the_split_column_is_not_charted_by_accident(self, registry):
        """"Every numeric column" must not include the numeric column the
        node is splitting on."""
        table = pd.DataFrame({"year": [1, 1, 2, 2], "units": [1, 2, 3, 4]})
        out, _ = run_node(registry, PER_VALUE, {"split_by": "year"},
                          table=table)
        figure = out["figures"][0]
        assert len(figure.data) == 1          # units, and not year as well
        assert list(figure.data[0].y) == [1, 2]

    def test_the_shared_scale_still_bounds_every_panel(self, registry,
                                                       table):
        out, _ = self._run(registry, table, {"shared_scale": True})
        ranges = {tuple(f.layout.yaxis.range) for f in out["figures"]}
        assert len(ranges) == 1

    def test_min_y_still_pins_without_a_max(self, registry, table):
        """On this node the two boxes cooperate with the shared scale, so
        one end alone is a real thing to ask for — unlike Show Plotly,
        where a range needs both."""
        out, _ = self._run(registry, table, {"min_y": "0"})
        assert out["figures"][0].layout.yaxis.range[0] == 0

    def test_a_distribution_kind_keeps_its_own_scale(self, registry, table):
        out, _ = self._run(registry, table,
                           {"kind": "histogram", "x": "units", "y": ""})
        assert out["figures"][0].layout.yaxis.range is None

    def test_a_kind_with_no_y_axis_is_not_bounded(self, registry, table):
        out, _ = self._run(registry, table,
                           {"kind": "pie", "names": "city",
                            "values": "units", "x": "", "y": ""})
        assert len(out["figures"]) == 3

    def test_a_categorical_y_is_not_measured_for_a_shared_scale(self,
                                                                registry,
                                                                table):
        """A funnel's Y is stage names, a timeline's is task names. The
        shared scale used to assume every Y column was a number, which is
        a crash inside pandas rather than a chart."""
        out, _ = self._run(registry, table,
                           {"kind": "funnel", "x": "units", "y": "city"})
        assert len(out["figures"]) == 3
        assert out["figures"][0].layout.yaxis.range is None

    def test_a_timeline_splits_without_measuring_its_task_names(self,
                                                                registry):
        frame = pd.DataFrame({
            "team": ["a", "a", "b"],
            "task": ["one", "two", "three"],
            "start": pd.to_datetime(["2024-01-01"] * 3),
            "finish": pd.to_datetime(["2024-02-01"] * 3),
        })
        out, _ = run_node(registry, PER_VALUE,
                          {"split_by": "team", "kind": "timeline",
                           "x_start": "start", "x_end": "finish",
                           "y": "task"}, table=frame)
        assert len(out["figures"]) == 2

    def test_max_charts_still_guards(self, registry, table):
        out, ctx = self._run(registry, table, {"max_charts": 2})
        assert len(out["figures"]) == 2
        assert any("Max charts" in line for line in ctx.logs)

    def test_the_stack_layout_params_survived(self, registry):
        spec = registry.get(PER_VALUE)
        for name in ("columns", "rows", "direction", "shared_scale",
                     "max_charts"):
            assert spec.param(name) is not None
        assert spec.param("direction").options == ["down", "across"]


class TestThePropertiesPanel:
    """The gating has to hold in the panel, not only in the spec: a
    hundred rows is unusable if they all show at once."""

    def _panel(self, qtbot, registry, kind):
        from PySide6.QtGui import QUndoStack

        from flograph.core import Graph
        from flograph.ui.properties.params_panel import ParamsPanel

        graph = Graph()
        node = graph.add_node(registry.instantiate(SHOW))
        graph.set_param(node.id, "kind", kind)
        panel = ParamsPanel(graph, QUndoStack())
        qtbot.addWidget(panel)
        panel.set_node(node.id)
        return panel

    def _rows(self, panel):
        """The rows in view as the panel opens: top-level ones, and those
        in a section that starts open. A folded section is one heading,
        not the rows inside it."""
        return {label for label, item in panel.rows().items()
                if not item.isHidden()
                and (item.parent() is None or item.parent().isExpanded())}

    def test_a_line_chart_shows_a_readable_handful(self, qtbot, registry):
        rows = self._rows(self._panel(qtbot, registry, "line"))
        # 21 since the axis and legend titles joined the open Title section
        assert 10 <= len(rows) <= 24
        assert {"Kind", "X column", "Y columns", "Color by"} <= rows

    def test_a_pie_chart_shows_pie_things_not_axis_things(self, qtbot,
                                                          registry):
        rows = self._rows(self._panel(qtbot, registry, "pie"))
        assert {"Labels column", "Values column", "Hole"} <= rows
        assert not rows & {"X column", "Y columns", "Log Y", "Bins"}

    def test_the_deeper_settings_wait_in_folded_sections(self, qtbot,
                                                         registry):
        panel = self._panel(qtbot, registry, "scatter")
        rows = panel.rows()
        assert "More options" not in rows
        assert "Symbol by" in rows
        assert not rows["Symbol by"].parent().isExpanded()
        assert "Symbol by" not in self._rows(panel)

    def test_no_kind_opens_on_a_wall_of_rows(self, qtbot, registry):
        for kind in KINDS:
            rows = self._rows(self._panel(qtbot, registry, kind))
            assert len(rows) < 25, (kind, len(rows))

    def test_every_setting_has_a_section(self, registry):
        # a row left out of _SECTION_GROUPS would sit loose at the top
        for type_id, loose in ((SHOW, {"kind"}),
                               (PER_VALUE, {"kind", "split_by"})):
            for spec in registry.get(type_id).params:
                if spec.hidden or spec.name in loose:
                    continue
                assert spec.section, (type_id, spec.name)


class TestGraphsSavedBeforeThis:
    """A .flograph written when these nodes had eight settings.

    Loading merges the spec's defaults under the file's own params
    (`serialization`), so the node arrives complete — but `build()` must
    also stand on its own with keys simply absent, which is what a direct
    run and a headless call look like.
    """

    OLD_SHOW = {"kind": "bar", "barmode": "stack", "x": "region",
                "y": "units,revenue", "color": "", "title": "Old",
                "width": 420, "height": 320, "scale": 100}

    def test_show_plotly_draws_from_the_old_params_alone(self, registry,
                                                         table):
        spec = registry.get(SHOW)
        run = compile_run(spec.source, "test")
        figure = run(FakeContext(params=dict(self.OLD_SHOW)),
                     table=table)["figure"]
        assert len(figure.data) == 2
        assert figure.layout.barmode == "stack"
        assert figure.layout.title.text == "Old"

    def test_chart_per_value_draws_from_the_old_params_alone(self, registry,
                                                             table):
        spec = registry.get(PER_VALUE)
        run = compile_run(spec.source, "test")
        old = {"split_by": "region", "kind": "line", "barmode": "group",
               "x": "city", "y": "units", "color": "", "shared_scale": True,
               "min_y": "", "max_y": "", "max_charts": 20, "columns": 0,
               "rows": 0, "direction": "down", "width": 460, "height": 380,
               "scale": 100}
        figures = run(FakeContext(params=old), table=table)["figures"]
        assert len(figures) == 3

    def test_loading_fills_the_new_settings_with_their_defaults(self,
                                                               registry):
        """What `serialization` does to an old file's node."""
        spec = registry.get(SHOW)
        loaded = {**spec.default_params(), **self.OLD_SHOW}
        assert loaded["kind"] == "bar"          # the file's own value
        assert loaded["trendline"] == "none"    # a setting it never had
        assert loaded["more"] is False
