"""The Image node: its run(), its canvas card, and pasting from the clipboard.

Fixtures build real image files (Qt writes them) rather than shipping
binaries, so the suite stays text-only and the formats are whatever the
running Qt actually supports.
"""
import base64

from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter
from PySide6.QtWidgets import QLineEdit

from flograph.core import NodeRegistry
from flograph.ui.canvas.image_card import (
    CardImage, MAX_DECODE_PIXELS, is_svg, target_size,
)
from flograph.ui.canvas.node_item import IMAGE_TYPE, NodeItem, card_kind

# ------------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _app(qapp):
    """QPixmap and QMovie both need a QGuiApplication, and most tests here
    build one or the other without ever going near a widget."""
    return qapp


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


def _solid(width: int, height: int, colour: str = "#3366cc") -> QImage:
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(QColor(colour))
    return image


@pytest.fixture
def png_file(tmp_path):
    path = tmp_path / "solid.png"
    assert _solid(200, 100).save(str(path), "PNG")
    return str(path)


@pytest.fixture
def big_png_file(tmp_path):
    """Deliberately larger than any card it will be shown on."""
    path = tmp_path / "big.png"
    assert _solid(2400, 1600, "#cc3366").save(str(path), "PNG")
    return str(path)


@pytest.fixture
def svg_file(tmp_path):
    path = tmp_path / "mark.svg"
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="60">'
        '<rect width="120" height="60" fill="#22aa55"/></svg>')
    return str(path)


# A hand-built 4x4 two-frame animated GIF89a (red frame, blue frame, looping).
# Embedded rather than generated because Qt ships a GIF *reader* but not
# always a GIF writer, and the animated path is exactly what needs covering.
ANIMATED_GIF = base64.b64decode(
    "R0lGODlhBAAEAIAAAP8AAAAA/yH/C05FVFNDQVBFMi4wAwEAAAAh+QQAMgAAACwAAAAABAAE"
    "AAACBwQAAAAAACgAIfkEADIAAAAsAAAAAAQABAAAAgdMkiRJkiQpADs=")


@pytest.fixture
def gif_file(tmp_path):
    """A two-frame animated GIF on disk."""
    if "gif" not in [bytes(f).decode()
                     for f in QImageReader.supportedImageFormats()]:
        pytest.skip("this Qt build has no GIF image plugin")
    path = tmp_path / "loop.gif"
    path.write_bytes(ANIMATED_GIF)
    return str(path)


def _make_item(registry, **params):
    node = registry.instantiate(IMAGE_TYPE, pos=(0.0, 0.0))
    node.params.update(params)
    return NodeItem(node)


def _render(item, width=400, height=340) -> QImage:
    """Paint a NodeItem into an offscreen image and hand back the pixels."""
    canvas = QImage(width, height, QImage.Format_ARGB32)
    canvas.fill(Qt.transparent)
    painter = QPainter(canvas)
    from PySide6.QtWidgets import QStyleOptionGraphicsItem
    item.paint(painter, QStyleOptionGraphicsItem(), None)
    painter.end()
    return canvas


def _has_colour(image: QImage, colour: str, tolerance: int = 24) -> bool:
    want = QColor(colour)
    for y in range(0, image.height(), 3):
        for x in range(0, image.width(), 3):
            got = QColor(image.pixelColor(x, y))
            if got.alpha() == 0:
                continue
            if (abs(got.red() - want.red()) <= tolerance
                    and abs(got.green() - want.green()) <= tolerance
                    and abs(got.blue() - want.blue()) <= tolerance):
                return True
    return False


# ------------------------------------------------------------------ the node

class TestImageNodeSpec:
    def test_registers_as_an_image_card(self, registry):
        spec = registry.get(IMAGE_TYPE)
        assert spec.card == "image"
        assert [p.name for p in spec.outputs] == ["image"]
        # the optional input is what lets an upstream node supply the picture
        assert spec.inputs[0].name == "source"
        assert spec.inputs[0].optional

    def test_declares_the_params_the_card_reads(self, registry):
        names = {p.name for p in registry.get(IMAGE_TYPE).params}
        assert {"path", "fit", "scale", "animate", "background",
                "width", "height"} <= names

    def test_card_kind_resolves(self, registry):
        node = registry.instantiate(IMAGE_TYPE, pos=(0, 0))
        assert card_kind(node) == "image"


class TestImageNodeRun:
    def _run(self, registry, fake_ctx, params, **inputs):
        source = registry.get(IMAGE_TYPE).source
        namespace = {}
        exec(compile(source, "<test>", "exec"), namespace)
        return namespace["run"](fake_ctx(params), **inputs)

    def test_reads_a_png_and_reports_its_mime(self, registry, fake_ctx,
                                              png_file):
        out = self._run(registry, fake_ctx, {"path": png_file})["image"]
        assert out["mime"] == "image/png"
        assert out["path"] == png_file
        assert out["bytes"].startswith(b"\x89PNG")
        assert out["data_uri"].startswith("data:image/png;base64,")

    def test_data_uri_round_trips(self, registry, fake_ctx, png_file):
        import base64
        out = self._run(registry, fake_ctx, {"path": png_file})["image"]
        encoded = out["data_uri"].split(",", 1)[1]
        assert base64.b64decode(encoded) == out["bytes"]

    def test_svg_is_sniffed_by_content(self, registry, fake_ctx, svg_file):
        out = self._run(registry, fake_ctx, {"path": svg_file})["image"]
        assert out["mime"] == "image/svg+xml"

    def test_wired_source_beats_the_param(self, registry, fake_ctx, png_file,
                                          svg_file):
        out = self._run(registry, fake_ctx, {"path": svg_file},
                        source=png_file)["image"]
        assert out["path"] == png_file

    def test_no_source_is_a_helpful_error(self, registry, fake_ctx):
        with pytest.raises(ValueError, match="no image given"):
            self._run(registry, fake_ctx, {"path": ""})

    def test_missing_file_is_a_helpful_error(self, registry, fake_ctx):
        with pytest.raises(FileNotFoundError, match="not found"):
            self._run(registry, fake_ctx, {"path": "/nope/absent.png"})

    def test_accepts_bare_base64(self, registry, fake_ctx, png_file):
        import base64 as b64
        raw = open(png_file, "rb").read()
        out = self._run(registry, fake_ctx,
                        {"path": b64.b64encode(raw).decode()})["image"]
        assert out["bytes"] == raw
        assert out["mime"] == "image/png"
        assert out["path"] is None   # it never was a file

    def test_accepts_a_data_uri(self, registry, fake_ctx, png_file):
        import base64 as b64
        raw = open(png_file, "rb").read()
        uri = f"data:image/png;base64,{b64.b64encode(raw).decode()}"
        out = self._run(registry, fake_ctx, {"path": uri})["image"]
        assert out["bytes"] == raw
        assert out["path"] is None

    def test_echoes_the_source_back_for_the_card(self, registry, fake_ctx,
                                                 png_file):
        out = self._run(registry, fake_ctx, {"path": ""},
                        source=png_file)["image"]
        assert out["source"] == png_file


# ------------------------------------------------------------------- sizing

class TestTargetSize:
    NATURAL = QSize(200, 100)
    BOX = QSize(300, 300)

    def test_fit_stays_inside_the_box(self):
        size = target_size(self.NATURAL, self.BOX, "Fit")
        assert size.width() <= self.BOX.width()
        assert size.height() <= self.BOX.height()
        assert size == QSize(300, 150)  # aspect kept

    def test_fill_covers_the_box(self):
        size = target_size(self.NATURAL, self.BOX, "Fill")
        assert size.width() >= self.BOX.width()
        assert size.height() >= self.BOX.height()
        assert size == QSize(600, 300)  # aspect kept, overflows

    def test_stretch_matches_the_box_exactly(self):
        assert target_size(self.NATURAL, self.BOX, "Stretch") == self.BOX

    def test_original_ignores_the_box(self):
        assert target_size(self.NATURAL, self.BOX, "Original size") == self.NATURAL

    def test_scale_multiplies_whichever_mode(self):
        assert target_size(self.NATURAL, self.BOX, "Fit", 0.5) == QSize(150, 75)
        assert target_size(self.NATURAL, self.BOX, "Original size", 2.0) == \
            QSize(400, 200)

    def test_scale_is_clamped(self):
        huge = target_size(self.NATURAL, self.BOX, "Original size", 99.0)
        assert huge == QSize(800, 400)  # SCALE_MAX = 4.0

    def test_is_svg(self):
        assert is_svg("/x/a.svg") and is_svg("/x/A.SVGZ")
        assert not is_svg("/x/a.png")


# --------------------------------------------------------------- decoding

class TestCardImageDecode:
    def test_natural_size_read_without_decoding(self, png_file):
        image = CardImage(lambda: None)
        image.set_source(png_file, "Fit", True)
        assert image.natural_size() == QSize(200, 100)
        assert not image.error

    def test_big_image_decodes_at_card_size_not_source_size(self, big_png_file):
        """The whole point of the card: a 2400x1600 source on a small card
        must not allocate a 2400x1600 buffer."""
        image = CardImage(lambda: None)
        image.set_source(big_png_file, "Fit", True)
        image._ensure(QSize(320, 200), 1.0)
        decoded = image._pixmap
        assert decoded is not None
        assert decoded.width() <= 340   # card-sized, not source-sized
        assert decoded.height() <= 220

    def test_decode_is_cached_between_paints(self, png_file):
        image = CardImage(lambda: None)
        image.set_source(png_file, "Fit", True)
        image._ensure(QSize(320, 200), 1.0)
        first = image._pixmap
        image._ensure(QSize(320, 200), 1.0)
        assert image._pixmap is first  # same object: no re-decode

    def test_changing_size_re_decodes(self, png_file):
        image = CardImage(lambda: None)
        image.set_source(png_file, "Fit", True)
        image._ensure(QSize(320, 200), 1.0)
        first = image._pixmap
        image._ensure(QSize(640, 400), 1.0)
        assert image._pixmap is not first

    def test_original_size_respects_the_memory_budget(self, big_png_file):
        image = CardImage(lambda: None)
        image.set_source(big_png_file, "Original size", True)
        image._ensure(QSize(100, 100), 4.0)
        decoded = image._pixmap
        assert decoded is not None
        assert decoded.width() * decoded.height() <= MAX_DECODE_PIXELS

    def test_missing_file_reports_an_error(self, tmp_path):
        image = CardImage(lambda: None)
        image.set_source(str(tmp_path / "gone.png"), "Fit", True)
        image.natural_size()
        assert image.error

    def test_svg_is_kept_as_vectors(self, svg_file):
        image = CardImage(lambda: None)
        image.set_source(svg_file, "Fit", True)
        assert image.natural_size() == QSize(120, 60)
        image._ensure(QSize(400, 400), 1.0)
        assert image._svg is not None
        assert image._pixmap is None  # never rasterised into a buffer


class TestAnimation:
    def test_still_image_is_not_animated(self, png_file):
        image = CardImage(lambda: None)
        image.set_source(png_file, "Fit", True)
        assert not image.is_animated()

    def test_paused_movie_stops_costing_frames(self, gif_file):
        image = CardImage(lambda: None)
        image.set_source(gif_file, "Fit", True)
        image._ensure(QSize(80, 80), 1.0)
        if image._movie is None:
            pytest.skip("single-frame GIF — nothing to animate")
        image.set_playing(False)
        from PySide6.QtGui import QMovie
        assert image._movie.state() != QMovie.Running


# ------------------------------------------------------------------- card

class TestImageCardPainting:
    def test_card_draws_the_picture(self, registry, png_file):
        item = _make_item(registry, path=png_file, width=300, height=240)
        assert _has_colour(_render(item), "#3366cc")

    def test_card_without_a_file_draws_the_hint_not_a_crash(self, registry):
        item = _make_item(registry, path="")
        _render(item)  # must not raise

    def test_missing_file_paints_an_error_not_a_crash(self, registry, tmp_path):
        item = _make_item(registry, path=str(tmp_path / "absent.png"))
        _render(item)

    def test_svg_card_draws(self, registry, svg_file):
        item = _make_item(registry, path=svg_file, width=300, height=240)
        assert _has_colour(_render(item), "#22aa55")

    def test_geometry_follows_the_size_params(self, registry, png_file):
        item = _make_item(registry, path=png_file, width=500, height=400)
        assert item.width == 500
        assert item.body_height == 400

    def test_card_is_resizable(self, registry, png_file):
        assert _make_item(registry, path=png_file)._resizable()

    def test_changing_the_path_param_reloads_without_a_run(self, registry,
                                                           png_file, svg_file):
        item = _make_item(registry, path=png_file, width=300, height=240)
        _render(item)
        item.node.params["path"] = svg_file
        item.on_params_changed()
        assert _has_colour(_render(item), "#22aa55")

    def test_lod_flattening_pauses_playback(self, registry, png_file):
        item = _make_item(registry, path=png_file)
        item._card_image()          # force the artwork into existence
        item.set_lod(True)
        assert not item._image_should_play()
        item.set_lod(False)
        assert item._image_should_play()

    def test_preview_disabled_pauses_playback(self, registry, png_file):
        item = _make_item(registry, path=png_file)
        item._card_image()
        item.node.canvas_preview_enabled = False
        assert not item._image_should_play()

    def test_artwork_is_lazy(self, registry, png_file):
        """A card never painted never decodes — which is what keeps opening a
        zoomed-out project full of images cheap."""
        item = _make_item(registry, path=png_file)
        assert item._image is None

    def test_a_wired_source_reaches_the_card(self, registry, png_file):
        """With nothing in the param, the card can only learn the source from
        the run — that is the whole point of set_image_result."""
        item = _make_item(registry, path="", width=300, height=240)
        item.set_image_result(png_file)
        assert item._image_source() == png_file
        assert _has_colour(_render(item), "#3366cc")

    def test_picking_a_file_by_hand_overrides_the_last_run(self, registry,
                                                           png_file, svg_file):
        item = _make_item(registry, path="", width=300, height=240)
        item.set_image_result(png_file)
        item.node.params["path"] = svg_file
        item.on_params_changed()
        assert item._image_source() == svg_file

    def test_card_draws_a_base64_param(self, registry, png_file):
        """Base64 in the param renders exactly like a file would."""
        import base64 as b64
        blob = b64.b64encode(open(png_file, "rb").read()).decode()
        item = _make_item(registry, path=blob, width=300, height=240)
        assert _has_colour(_render(item), "#3366cc")

    def test_card_draws_a_data_uri(self, registry, png_file):
        import base64 as b64
        blob = b64.b64encode(open(png_file, "rb").read()).decode()
        item = _make_item(registry, path=f"data:image/png;base64,{blob}",
                          width=300, height=240)
        assert _has_colour(_render(item), "#3366cc")

    def test_card_animates_a_base64_gif(self, registry):
        """The bytes path has to keep its QBuffer alive for as long as the
        movie reads from it — getting that wrong is a segfault, not a test
        failure, so this exercises it deliberately."""
        import base64 as b64
        item = _make_item(registry, path=b64.b64encode(ANIMATED_GIF).decode(),
                          width=200, height=200)
        _render(item)
        image = item._card_image()
        if not image.is_animated():
            pytest.skip("no GIF plugin")
        assert image._movie is not None
        image.set_playing(True)
        image.set_playing(False)

    def test_rubbish_source_paints_an_error_not_a_crash(self, registry):
        item = _make_item(registry, path="not a file and not base64!!")
        _render(item)
        assert item._card_image().error


class TestTitleBar:
    """"Title bar" off: the card is the picture, and the picture drags."""

    def _top_strip_is_picture(self, item) -> bool:
        image = _render(item)
        got = QColor(image.pixelColor(int(item.width / 2), 10))
        return got.name() == "#3366cc"

    def test_declared_and_on_by_default(self, registry):
        spec = registry.get(IMAGE_TYPE)
        param = spec.param("title_bar")
        assert param is not None and param.default is True
        assert spec.version == "1.1"

    def test_off_the_picture_fills_where_the_bar_was(self, registry,
                                                     png_file):
        item = _make_item(registry, path=png_file, fit="Stretch",
                          width=300, height=240)
        assert not self._top_strip_is_picture(item)
        item.node.params["title_bar"] = False
        item.on_params_changed("title_bar")
        assert self._top_strip_is_picture(item)

    def test_off_with_no_background_too(self, registry, png_file):
        item = _make_item(registry, path=png_file, fit="Stretch",
                          width=300, height=240, background=False,
                          title_bar=False)
        assert self._top_strip_is_picture(item)

    def test_off_with_a_background_draws_no_bar_either(self, registry,
                                                       png_file):
        # Fit leaves a band above a wide picture, where the bar would show
        item = _make_item(registry, path=png_file, fit="Fit",
                          width=300, height=240, title_bar=False)
        header = QColor(item._header_color()).name()
        image = _render(item)
        assert image.pixelColor(int(item.width / 2), 10).name() != header
        item.node.params["title_bar"] = True
        image = _render(item)
        assert image.pixelColor(int(item.width / 2), 10).name() == header

    def test_other_cards_keep_painting_their_bar(self, registry):
        # the Table grid card shares the chrome code the switch went into
        node = registry.instantiate("flograph.io.table", pos=(0.0, 0.0))
        _render(NodeItem(node))

    def test_the_whole_picture_is_the_drag_bar(self, registry, png_file):
        for bar in (True, False):
            item = _make_item(registry, path=png_file, title_bar=bar)
            assert item._header_h() == item.body_height

    def test_no_hidden_fold_chevron_without_a_bar(self, registry, png_file):
        item = _make_item(registry, path=png_file)
        assert item._fold_toggle_rect() is not None
        item.node.params["title_bar"] = False
        assert item._fold_toggle_rect() is None


class TestConnectors:
    """"Connectors" off: unwired pins hide, wired ones stay, all come back
    while a wire is being dragged."""

    @pytest.fixture
    def env(self, qtbot, registry):
        from PySide6.QtGui import QUndoStack
        from flograph.core import Graph
        from flograph.ui.canvas.scene import NodeGraphScene
        graph = Graph()
        scene = NodeGraphScene(graph, QUndoStack(), registry=registry)
        node = registry.instantiate(IMAGE_TYPE, pos=(0.0, 0.0))
        graph.add_node(node)
        return graph, scene, scene.node_items[node.id]

    @staticmethod
    def _shown(item):
        return ({n for n, p in item.input_ports.items() if p.isVisible()},
                {n for n, p in item.output_ports.items() if p.isVisible()})

    def _hide(self, item):
        item.node.params["connectors"] = False
        item.on_params_changed("connectors")

    def test_declared_and_on_by_default(self, registry):
        param = registry.get(IMAGE_TYPE).param("connectors")
        assert param is not None and param.default is True

    def test_off_hides_unwired_pins_and_on_brings_them_back(self, env):
        _graph, _scene, item = env
        assert self._shown(item) == ({"source"}, {"image"})
        self._hide(item)
        assert self._shown(item) == (set(), set())
        item.node.params["connectors"] = True
        item.on_params_changed("connectors")
        assert self._shown(item) == ({"source"}, {"image"})

    def test_a_wired_pin_stays(self, env, registry):
        graph, _scene, item = env
        self._hide(item)
        picker = registry.instantiate("flograph.input.file_pick",
                                      pos=(-300.0, 0.0))
        graph.add_node(picker)
        out = picker.spec.outputs[0].name
        conn, _replaced = graph.connect(picker.id, out, item.node.id, "source")
        assert self._shown(item) == ({"source"}, set())
        graph.disconnect(conn.id)
        assert self._shown(item) == (set(), set())

    def test_a_wire_drag_reveals_them(self, env, registry):
        graph, scene, item = env
        self._hide(item)
        picker = registry.instantiate("flograph.input.file_pick",
                                      pos=(-300.0, 0.0))
        graph.add_node(picker)
        out = scene.node_items[picker.id].output_ports[
            picker.spec.outputs[0].name]
        scene.begin_wire_drag(out)
        assert self._shown(item) == ({"source"}, {"image"})
        scene.cancel_wire_drag()
        assert self._shown(item) == (set(), set())

    def test_other_nodes_never_hide(self, env, registry):
        graph, _scene, _item = env
        picker = registry.instantiate("flograph.input.file_pick",
                                      pos=(-300.0, 0.0))
        picker.params["connectors"] = False   # not its param: no effect
        graph.add_node(picker)
        assert not _scene.node_items[picker.id].connectors_hidden()


class TestEmbeddedPictureInProperties:
    """An embedded picture is megabytes of base64. The "Image file" box
    shows a one-line summary instead of laying it all out — which took
    seconds every time the node was selected — and leaves it untouched."""

    BIG = "data:image/gif;base64," + "R0lGODlh" * 400_000   # ~3.2M chars

    @pytest.fixture
    def panel(self, qtbot, registry):
        from PySide6.QtGui import QUndoStack
        from flograph.core import Graph
        from flograph.ui.properties.params_panel import ParamsPanel
        graph = Graph()
        node = graph.add_node(registry.instantiate(IMAGE_TYPE, pos=(0, 0)))
        node.params["path"] = self.BIG
        panel = ParamsPanel(graph, QUndoStack())
        qtbot.addWidget(panel)
        panel.set_node(node.id)
        edit = panel.findChild(QLineEdit, "param_path")
        return panel, node, edit

    def test_summary_not_the_data(self, panel):
        _panel, _node, edit = panel
        assert edit.text() == ""
        assert edit.placeholderText().startswith("Embedded GIF image · 2.4 MB")

    def test_leaving_the_box_keeps_the_picture(self, panel):
        _panel, node, edit = panel
        edit.editingFinished.emit()
        assert node.params["path"] == self.BIG

    def test_typing_a_path_replaces_it(self, panel):
        _panel, node, edit = panel
        edit.setText("/pictures/logo.png")
        edit.editingFinished.emit()
        assert node.params["path"] == "/pictures/logo.png"
        assert edit.text() == "/pictures/logo.png"

    def test_a_plain_path_shows_as_itself(self):
        from flograph.ui.properties.params_panel import _embedded_summary
        assert _embedded_summary("/home/me/logo.png") == ""
        assert _embedded_summary("") == ""
        assert _embedded_summary("A" * 8000).startswith("Embedded image")


class TestBigValuesSurviveTheEditors:
    """QLineEdit silently truncates at 32767 characters by default, and a
    base64 image is far longer than that. A truncated PNG/GIF still carries
    valid magic bytes, so it half-renders rather than erroring — the failure
    is invisible right up until an animation won't play.
    """

    BIG = "A" * 200_000

    def _param_editor(self, qtbot, registry, type_id, param):
        from PySide6.QtWidgets import QLineEdit
        from PySide6.QtGui import QUndoStack
        from flograph.core import Graph
        from flograph.ui.properties.params_panel import ParamsPanel
        graph = Graph()
        node = graph.add_node(registry.instantiate(type_id, pos=(0, 0)))
        panel = ParamsPanel(graph, QUndoStack())
        qtbot.addWidget(panel)
        panel.set_node(node.id)
        spec = next(p for p in node.spec.params if p.name == param)
        widget, _setter = panel._make_widget(spec, "")
        qtbot.addWidget(widget)  # the host owns the edit; keep it alive
        edits = (widget.findChildren(QLineEdit)
                 if not isinstance(widget, QLineEdit) else [widget])
        assert edits, f"no line edit built for {type_id}.{param}"
        return widget, edits[0]

    def test_image_file_param_is_not_capped(self, qtbot, registry):
        _host, edit = self._param_editor(qtbot, registry, IMAGE_TYPE, "path")
        edit.setText(self.BIG)
        assert len(edit.text()) == len(self.BIG)

    def test_text_control_is_not_capped(self, qtbot):
        from flograph.ui.controls import TextControl
        control = TextControl()
        qtbot.addWidget(control)
        control._edit.setText(self.BIG)
        assert len(control._edit.text()) == len(self.BIG)

    def test_a_full_animated_gif_survives_as_base64(self, registry, gif_file,
                                                     qtbot):
        """End to end: the bytes a real GIF encodes to must come back out of
        the editor intact and still animate."""
        import base64 as b64
        blob = b64.b64encode(open(gif_file, "rb").read()).decode()
        _host, edit = self._param_editor(qtbot, registry, IMAGE_TYPE, "path")
        edit.setText(blob)
        assert edit.text() == blob

        item = _make_item(registry, path=edit.text(), width=200, height=200)
        _render(item)
        image = item._card_image()
        assert not image.error
        assert image.is_animated()
        assert image._movie is not None
        assert image._movie.frameCount() == 2


# ------------------------------------------------------------ clipboard paste

class TestClipboardImageBytes:
    def test_prefers_the_raw_flavour_over_re_encoding(self):
        """Taking the clipboard's own GIF bytes is what keeps a pasted
        animation animated — re-encoding the decoded QImage would flatten it
        to a single frame."""
        from PySide6.QtCore import QByteArray, QMimeData
        from flograph.ui.image_paste import clipboard_image_bytes
        mime = QMimeData()
        mime.setData("image/gif", QByteArray(ANIMATED_GIF))
        mime.setImageData(_solid(4, 4))
        data, suffix = clipboard_image_bytes(mime)
        assert suffix == ".gif"
        assert data == ANIMATED_GIF

    def test_falls_back_to_png_for_a_bare_image(self):
        from PySide6.QtCore import QMimeData
        from flograph.ui.image_paste import clipboard_image_bytes
        mime = QMimeData()
        mime.setImageData(_solid(8, 8))
        data, suffix = clipboard_image_bytes(mime)
        assert suffix == ".png"
        assert data.startswith(b"\x89PNG")

    def test_no_image_returns_none(self):
        from PySide6.QtCore import QMimeData
        from flograph.ui.image_paste import clipboard_image_bytes
        mime = QMimeData()
        mime.setText("just some text")
        assert clipboard_image_bytes(mime) is None


class TestClipboardImageSource:
    def test_returns_a_data_uri_that_round_trips(self):
        from PySide6.QtCore import QMimeData
        from flograph.core.images import resolve_source
        from flograph.ui.image_paste import clipboard_image_source
        mime = QMimeData()
        mime.setImageData(_solid(20, 20))
        uri = clipboard_image_source(mime)
        assert uri.startswith("data:image/")
        data, mime_type, path = resolve_source(uri)
        assert path is None and mime_type.startswith("image/")
        assert not QImage.fromData(data).isNull()

    def test_picks_a_lossless_encoding_no_bigger_than_the_source(self):
        from PySide6.QtCore import QMimeData
        from flograph.core.images import decode_base64
        from flograph.ui.image_paste import clipboard_image_bytes, clipboard_image_source
        mime = QMimeData()
        mime.setImageData(_solid(400, 400))
        source_len = len(clipboard_image_bytes(mime)[0])
        uri = clipboard_image_source(mime)
        encoded = decode_base64(uri.split(",", 1)[1])
        assert len(encoded) <= source_len
        assert not QImage.fromData(encoded).isNull()

    def test_keeps_an_animation_byte_for_byte(self):
        from PySide6.QtCore import QByteArray, QMimeData
        from flograph.core.images import decode_base64
        from flograph.ui.image_paste import clipboard_image_source
        mime = QMimeData()
        mime.setData("image/gif", QByteArray(ANIMATED_GIF))
        uri = clipboard_image_source(mime)
        assert decode_base64(uri.split(",", 1)[1]) == ANIMATED_GIF

    def test_no_image_returns_none(self):
        from PySide6.QtCore import QMimeData
        from flograph.ui.image_paste import clipboard_image_source
        mime = QMimeData()
        mime.setText("just some text")
        assert clipboard_image_source(mime) is None


class TestEmbedSource:
    def test_a_file_becomes_a_data_uri(self, png_file):
        from flograph.core.images import embed_source
        assert embed_source(png_file).startswith("data:image/png;base64,")

    def test_leaves_a_data_uri_untouched(self):
        from flograph.core.images import embed_source
        uri = "data:image/png;base64,iVBORw0KGgo="
        assert embed_source(uri) == uri

    def test_leaves_a_missing_path_and_empty_string_alone(self, tmp_path):
        from flograph.core.images import embed_source
        assert embed_source("") == ""
        ghost = str(tmp_path / "absent.png")
        assert embed_source(ghost) == ghost


class TestPasteOntoCanvas:
    @pytest.fixture
    def window(self, qtbot, registry, tmp_path, monkeypatch):
        monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "profile"))
        from flograph.ui.mainwindow import MainWindow
        win = MainWindow(registry)
        win.confirm_close = False
        qtbot.addWidget(win)
        return win

    def _put_image_on_clipboard(self):
        from PySide6.QtCore import QMimeData
        from PySide6.QtWidgets import QApplication
        mime = QMimeData()
        mime.setImageData(_solid(20, 20))
        QApplication.clipboard().setMimeData(mime)

    def test_paste_creates_an_image_node_holding_a_data_uri(self, window):
        self._put_image_on_clipboard()
        assert window._paste_clipboard_image() is True
        assert len(window.graph.nodes) == 1
        node = next(iter(window.graph.nodes.values()))
        assert node.type_id == IMAGE_TYPE
        assert node.params["path"].startswith("data:image/")
        item = window.scene.node_items[node.id]
        _render(item)
        assert not item._card_image().error

    def test_paste_is_one_undo_step(self, window):
        self._put_image_on_clipboard()
        window._paste_clipboard_image()
        window.undo_stack.undo()
        assert len(window.graph.nodes) == 0

    def test_paste_with_no_image_on_the_clipboard_does_nothing(self, window):
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText("not a picture")
        assert window._paste_clipboard_image() is False
        assert len(window.graph.nodes) == 0

    def _copy_files_like_dolphin(self, *paths):
        """A file manager's Copy: the files' addresses, no picture data."""
        from PySide6.QtCore import QMimeData, QUrl
        from PySide6.QtWidgets import QApplication
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        QApplication.clipboard().setMimeData(mime)

    def test_a_copied_png_file_pastes_embedded_with_its_transparency(
            self, window, tmp_path):
        """The transparent PNG case: there was no picture on the clipboard
        to paste at all. Now the file's own bytes go into the flow as a
        data: URI — byte-for-byte, so every pixel keeps its alpha."""
        from flograph.core.images import parse_data_uri
        path = tmp_path / "cutout.png"
        image = QImage(20, 10, QImage.Format_ARGB32)
        image.fill(QColor(0, 0, 0, 0))
        assert image.save(str(path), "PNG")
        self._copy_files_like_dolphin(path)
        window._paste()
        node = next(iter(window.graph.nodes.values()))
        assert node.type_id == IMAGE_TYPE
        data, kind = parse_data_uri(node.params["path"])
        assert kind == "image/png"
        assert data == path.read_bytes()
        assert QImage.fromData(data).pixelColor(0, 0).alpha() == 0
        window.undo_stack.undo()
        assert not window.graph.nodes

    def test_a_dropped_picture_is_embedded_too(self, window, png_file):
        from pathlib import Path
        from flograph.core.images import parse_data_uri
        window._add_reader_nodes_for_files([png_file], QPointF(0, 0))
        node = next(iter(window.graph.nodes.values()))
        data, _kind = parse_data_uri(node.params["path"])
        assert data == Path(png_file).read_bytes()

    def test_copied_files_paste_like_a_drop(self, window, tmp_path,
                                            gif_file):
        csv = tmp_path / "data.csv"
        csv.write_text("a,b\n1,2\n")
        self._copy_files_like_dolphin(gif_file, csv)
        # as paths: Qt hands back forward slashes on Windows too
        assert [Path(f) for f in window._clipboard_files()] == [
            Path(gif_file), csv]
        window._paste()
        nodes = {n.type_id: n for n in window.graph.nodes.values()}
        assert sorted(nodes) == ["flograph.io.read_csv", IMAGE_TYPE]
        # the picture is embedded, the data file stays a link
        assert nodes[IMAGE_TYPE].params["path"].startswith("data:image/gif")
        assert Path(nodes["flograph.io.read_csv"].params["path"]) == csv

    def test_a_copied_file_nothing_reads_pastes_nothing(self, window,
                                                        tmp_path):
        other = tmp_path / "notes.txt"
        other.write_text("hi")
        self._copy_files_like_dolphin(other)
        assert window._clipboard_files() == []
        window._paste()
        assert not window.graph.nodes

    def test_copied_nodes_still_paste_as_nodes(self, window, registry):
        """A picture on the clipboard must never hijack a node copy/paste."""
        from flograph.ui.commands import AddNodeCommand
        node = registry.instantiate("flograph.io.read_csv", pos=(0, 0))
        window.undo_stack.push(AddNodeCommand(window.graph, node))
        window.scene.node_items[node.id].setSelected(True)
        window._copy_selection()
        window._paste()
        types = {n.type_id for n in window.graph.nodes.values()}
        assert types == {"flograph.io.read_csv"}
        assert len(window.graph.nodes) == 2


class TestEmbedImageMenu:
    @pytest.fixture
    def window(self, qtbot, registry, tmp_path, monkeypatch):
        monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "profile"))
        from flograph.ui.mainwindow import MainWindow
        win = MainWindow(registry)
        win.confirm_close = False
        qtbot.addWidget(win)
        return win

    def _image_node(self, window, path):
        from flograph.ui.commands import AddNodeCommand
        node = window.registry.instantiate(IMAGE_TYPE, pos=(0, 0))
        node.params["path"] = path
        window.undo_stack.push(AddNodeCommand(window.graph, node))
        return node

    def test_offered_only_for_a_linked_file(self, window, png_file):
        assert window._image_node_links_a_file(
            self._image_node(window, png_file).id)
        assert not window._image_node_links_a_file(
            self._image_node(window, "").id)
        assert not window._image_node_links_a_file(
            self._image_node(window, "data:image/png;base64,iVBORw0KGgo=").id)
        assert not window._image_node_links_a_file(
            self._image_node(window, "/no/such/file.png").id)

    def test_embed_converts_the_path_and_undoes(self, window, png_file):
        node = self._image_node(window, png_file)
        window._embed_node_image(node.id)
        assert node.params["path"].startswith("data:image/png;base64,")
        window.undo_stack.undo()
        assert node.params["path"] == png_file
