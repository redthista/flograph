"""A chart's page script survives the cache.

Show Plotly, Plotly Table and Gantt put their click / lasso / zoom /
double-click handling on the figure as `_flograph_post_script`. A plotly
figure pickles by rebuilding itself from its data, which drops that
attribute — so a chart reopened from a saved project (or read back after a
spill) came up with none of it: the saved lasso still filtered, and a
double-click only zoomed out. See cache_persistence._OutputsPickler.

Its Interactivity (JSON), `_flograph_config`, went the same way (flograph
issue #158), and a chart saved by Plotly 6 didn't load under 7 at all (#157).
"""
import io
import pickle
from pathlib import Path

import pandas as pd
import pytest

from flograph.core import Graph, NodeRegistry
from flograph.engine import cache_persistence
from flograph.engine.cache import OutputCache
from flograph.engine.cache_persistence import register_cache, save_cache

SCRIPT = "gd.on('plotly_doubleclick', function () {});"


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


def _figure(script=SCRIPT):
    go = pytest.importorskip("plotly.graph_objects")
    fig = go.Figure(go.Scatter(x=[1, 2], y=[3, 4]))
    if script:
        fig._flograph_post_script = script
    return fig


def test_a_reopened_project_gives_the_chart_its_script_back(registry, tmp_path):
    graph = Graph()
    const = graph.add_node(registry.instantiate("flograph.util.constant"))
    cache = OutputCache()
    cache.set(const.id, {"value": _figure()}, wall_time=0.01)
    path = tmp_path / "proj.flograph"
    save_cache(graph, cache, path)

    fresh = OutputCache()
    assert register_cache(graph, fresh, path) == [const.id]
    figure = fresh.outputs_for(const.id)["value"]
    assert figure._flograph_post_script == SCRIPT
    assert list(figure.data[0].x) == [1, 2]


def test_everything_else_pickles_as_before():
    buffer = io.BytesIO()
    cache_persistence._dump({"plain": _figure(script=None),
                             "frame": pd.DataFrame({"a": [1, 2]}),
                             "text": "hello"}, buffer)
    back = pickle.loads(buffer.getvalue())
    assert not hasattr(back["plain"], "_flograph_post_script")
    assert back["frame"]["a"].tolist() == [1, 2]
    assert back["text"] == "hello"


def _again(value):
    """`value` written to a project and read back."""
    held = io.BytesIO()
    cache_persistence._dump(value, held)
    held.seek(0)
    return cache_persistence._load(held)


@pytest.mark.parametrize("script", [SCRIPT, None])
def test_a_reopened_chart_keeps_its_interactivity_settings(script):
    from flograph.core.html import to_html
    figure = _figure(script)
    figure._flograph_config = {"scrollZoom": True}
    # one of several, as Chart per Value hands them on
    back = _again({"value": [figure, _figure(None)]})["value"]
    assert back[0]._flograph_config == {"scrollZoom": True}
    assert getattr(back[0], "_flograph_post_script", None) == script
    assert '"scrollZoom": true' in to_html(back[0])
    assert not hasattr(back[1], "_flograph_config")


def test_a_chart_an_older_flograph_saved_still_has_its_script():
    figure = _figure()
    old = pickle.dumps(_Old(figure), 5)
    back = cache_persistence._load(io.BytesIO(old))
    assert back._flograph_post_script == SCRIPT
    assert back.to_dict() == figure.to_dict()


class _Old:
    """Pickles as a figure with a script did before flograph issue #158."""

    def __init__(self, figure):
        self.figure = figure

    def __reduce__(self):
        return (cache_persistence._with_post_script,
                (self.figure.__reduce__(), self.figure._flograph_post_script))


def test_an_older_flograph_reads_a_chart_this_one_saves():
    # it reads with pickle itself
    figure = _figure()
    figure._flograph_config = {"scrollZoom": True}
    held = io.BytesIO()
    cache_persistence._dump(figure, held)
    assert pickle.loads(held.getvalue())._flograph_post_script == SCRIPT


def test_a_chart_plotly_6_saved_opens_whichever_plotly_is_here():
    pytest.importorskip("plotly")
    saved = Path(__file__).parent / "data" / "bar_chart_by_plotly_6.pickle"
    figure = cache_persistence._load(io.BytesIO(saved.read_bytes()))
    assert [(bar.type, bar.name, list(bar.x), list(bar.y)) for bar in figure.data] == [
        ("bar", "a", ["Jan", "Mar"], [1.5, 3.25]), ("bar", "b", ["Feb"], [2.0])]
    look = figure.layout.template
    assert look.layout.plot_bgcolor == "#E5ECF6"
    assert look.data.bar[0].marker.line.color == "#E5ECF6"


class _Saved:
    """A chart as a Plotly that knew other names would have written it."""

    def __init__(self, **props):
        self.props = props

    def __reduce__(self):
        import plotly.graph_objects as go
        return (go.Figure, (self.props,))


def test_names_plotly_does_not_know_go_from_the_look_and_nowhere_else():
    pytest.importorskip("plotly")
    look = {"data": {"nosuchchart": [{"type": "nosuchchart"}],
                     "bar": [{"type": "bar", "opacity": 0.5}]},
            "layout": {"paper_bgcolor": "#abcdef"}}
    bar = {"type": "bar", "x": ["Jan"], "y": [3]}
    back = _again(_Saved(data=[bar], layout={"template": look, "title": {"text": "T"}}))
    assert back.data[0].y == (3,) and back.layout.title.text == "T"
    assert back.layout.template.data.bar[0].opacity == 0.5
    assert back.layout.template.layout.paper_bgcolor == "#abcdef"

    # of a kind that is gone, or saying something that can't be said any more:
    # not a chart with a hole in it, the step has to run again
    for props in ({"data": [{"type": "nosuchchart"}], "layout": {"template": look}},
                  {"data": [bar], "layout": {"template": look, "nosuchthing": 1}},
                  {"data": [{**bar, "nosuchthing": 1}], "layout": {}},
                  {"data": [{**bar, "nosuchthing": 1}]}):
        with pytest.raises(ValueError):
            _again(_Saved(**props))
