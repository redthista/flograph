"""The Markdown Wiki node: the contract, the canvas card and the dashboard
tile, and that navigating it never re-runs the flow.

Card/tile checks build an offscreen NodeGraphScene / DashboardScene — never a
shown MainWindow (see the teardown-crash note in the testing memory)."""
from pathlib import Path

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QUndoStack

from flograph.core import Graph, NodeRegistry, compile_run
from flograph.core.graph import Page, Tile
from flograph.core.node import NodeStatus
from flograph.core.script import CARD_KINDS
from flograph.engine.introspect import wiki_folder

WIKI = "flograph.viz.markdown_wiki"
PYTHON = "flograph.scripting.python_script"
VARIABLES = "flograph.util.variables"

#: a step that gives the folder in its setting
GIVES_A_FOLDER = '''
NODE = {"label": "Guide folder", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("where", "string")]}
PARAMS = [{"name": "where", "type": "string", "default": ""}]
def run(ctx):
    return {"where": ctx.params["where"]}
'''


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def notes(tmp_path):
    (tmp_path / "Home.md").write_text(
        "# Home\n\nStart at [[Setup]].\n", encoding="utf-8")
    (tmp_path / "Setup.md").write_text("# Setup\n\nDo the thing.\n", encoding="utf-8")
    (tmp_path / "_Sidebar.md").write_text(
        "- [[Home]]\n- **Guide**\n  - [[Setup]]\n", encoding="utf-8")
    return tmp_path


class TestContract:
    def test_it_declares_the_wiki_card(self, registry):
        spec = registry.get(WIKI)
        assert spec.card == "wiki"
        assert "wiki" in CARD_KINDS
        assert [p.name for p in spec.outputs] == []

    def test_run_is_a_noop(self, registry):
        run = compile_run(registry.get(WIKI).source, "t")

        class Ctx:
            params = {"folder": ""}

            def log(self, *a):
                pass

        assert run(Ctx(), folder=None) == {}

    def test_page_and_show_nav_are_cosmetic(self, registry):
        spec = registry.get(WIKI)
        assert spec.param("page").cosmetic
        assert spec.param("show_nav").cosmetic


@pytest.fixture
def scene_of(qtbot, registry):
    from flograph.ui.canvas import NodeGraphScene
    made = []

    def build(graph):
        stack = QUndoStack()
        scene = NodeGraphScene(graph, stack, registry=registry)
        made.append((scene, stack))  # keep the C++ objects alive
        return scene

    yield build


class TestCanvasCard:
    def test_the_card_shows_the_bundled_handbook_by_default(self, scene_of, registry):
        graph = Graph()
        node = graph.add_node(registry.instantiate(WIKI))
        item = scene_of(graph).node_items[node.id]
        assert item.wiki_card and item._wiki_view is not None
        assert item._resizable()
        assert item._wiki_view.current_slug() == "home"

    def test_a_folder_param_points_it_at_that_folder(self, scene_of, registry, notes):
        graph = Graph()
        node = graph.add_node(registry.instantiate(WIKI))
        graph.set_param(node.id, "folder", str(notes))
        item = scene_of(graph).node_items[node.id]
        assert set(item._wiki_view._slug_items) == {"home", "setup"}

    def test_following_a_wikilink_persists_the_page_without_a_rerun(
            self, scene_of, registry, notes):
        graph = Graph()
        node = graph.add_node(registry.instantiate(WIKI))
        graph.set_param(node.id, "folder", str(notes))
        node.status = NodeStatus.DONE
        node.dirty = False

        item = scene_of(graph).node_items[node.id]
        item._wiki_view.browser._on_anchor(QUrl("setup.md"))

        assert graph.node(node.id).params["page"] == "setup"
        assert graph.node(node.id).dirty is False  # cosmetic — no re-run

    def test_toggling_the_nav_persists_show_nav(self, scene_of, registry):
        graph = Graph()
        node = graph.add_node(registry.instantiate(WIKI))
        item = scene_of(graph).node_items[node.id]
        item._wiki_view.set_nav_visible(False)
        assert graph.node(node.id).params["show_nav"] is False

    def test_a_persisted_page_is_restored_on_build(self, scene_of, registry, notes):
        graph = Graph()
        node = graph.add_node(registry.instantiate(WIKI))
        graph.set_param(node.id, "folder", str(notes))
        graph.set_param(node.id, "page", "setup")
        item = scene_of(graph).node_items[node.id]
        assert item._wiki_view.current_slug() == "setup"


class TestObsidianVault:
    @pytest.fixture
    def vault(self, tmp_path):
        from PySide6.QtGui import QImage
        (tmp_path / "Home.md").write_text(
            "# Home\n\nSee [[Deep Note]] and ![[pic.png]].\n", encoding="utf-8")
        (tmp_path / "notes").mkdir()
        (tmp_path / "notes" / "Deep Note.md").write_text(
            "# Deep Note\n\n![a chart](../assets/chart.png)\n", encoding="utf-8")
        (tmp_path / "assets").mkdir()
        QImage(20, 20, QImage.Format_RGB32).save(str(tmp_path / "pic.png"))
        QImage(30, 10, QImage.Format_RGB32).save(str(tmp_path / "assets" / "chart.png"))
        (tmp_path / ".obsidian").mkdir()
        (tmp_path / ".obsidian" / "app.md").write_text("# ignore\n", encoding="utf-8")
        return tmp_path

    def test_the_card_shows_a_nested_vault_and_renders_its_images(
            self, scene_of, registry, vault):
        graph = Graph()
        node = graph.add_node(registry.instantiate(WIKI))
        graph.set_param(node.id, "folder", str(vault))
        view = scene_of(graph).node_items[node.id]._wiki_view

        assert set(view._slug_items) == {"home", "deep-note"}  # notes/ recursed
        assert "<img" in view.browser.document().toHtml()      # ![[pic.png]]

        view.browser.show_page("deep-note")
        assert "<img" in view.browser.document().toHtml()      # ../assets/chart.png


class TestDashboardTile:
    def test_the_tile_renders_and_navigates(self, qtbot, registry, notes):
        from flograph.engine import ExecutionEngine
        from flograph.ui.dashboard.dashboard_scene import DashboardScene
        from flograph.ui.dashboard.tile_item import is_tile_able

        graph = Graph()
        node = graph.add_node(registry.instantiate(WIKI))
        graph.set_param(node.id, "folder", str(notes))
        assert is_tile_able(node)
        graph.add_page(Page(id="p1"))
        graph.add_tile("p1", Tile(id="t1", node_id=node.id))
        stack = QUndoStack()
        scene = DashboardScene(graph, ExecutionEngine(graph), stack, "p1")
        try:
            tile = scene.tile_items["t1"]
            assert tile._kind() == "wiki" and tile._wiki_view is not None
            tile._wiki_view.browser._on_anchor(QUrl("setup.md"))
            assert graph.node(node.id).params["page"] == "setup"
        finally:
            scene.dispose()


class TestWhereThePagesAre:
    """The folder of a wiki can come by wire or by a variable. Card and tile
    ask the one function (flograph issue #191)."""

    @pytest.fixture
    def flow(self, registry):
        from flograph.engine import ExecutionEngine
        graph = Graph()
        wiki = graph.add_node(registry.instantiate(WIKI))
        return graph, ExecutionEngine(graph).cache, wiki

    def test_a_wire_is_named_until_its_step_has_run(self, flow, registry):
        graph, cache, wiki = flow
        source = graph.add_node(registry.instantiate(PYTHON))
        graph.set_code(source.id, GIVES_A_FOLDER)
        graph.set_label(source.id, "Where")
        graph.set_param(wiki.id, "folder", "the setting")
        graph.connect(source.id, "where", wiki.id, "folder")

        found = wiki_folder(graph, cache, wiki)
        assert found.path == "" and "**Where**" in found.why
        assert "Press **Run**" in found.why

        cache.set(source.id, {"where": "wired"}, 0.0)
        assert wiki_folder(graph, cache, wiki)[:2] == ("wired", "")
        cache.set(source.id, {"where": Path("wired")}, 0.0)
        assert wiki_folder(graph, cache, wiki)[:2] == ("wired", "")
        cache.set(source.id, {"where": "  "}, 0.0)
        assert wiki_folder(graph, cache, wiki)[:2] == ("the setting", "")

        cache.evict(source.id)
        graph.set_drop_output(source.id, True)
        graph.set_released(source.id, True)
        why = wiki_folder(graph, cache, wiki).why
        assert "Drop Output" in why and "Run" not in why

    def test_a_variable_is_filled_in(self, flow, registry):
        graph, cache, wiki = flow
        graph.set_param(wiki.id, "folder", "${base}/notes")
        assert "no variable named 'base'" in wiki_folder(graph, cache,
                                                         wiki).why

        source = graph.add_node(registry.instantiate(VARIABLES))
        graph.set_param(source.id, "assignments", "base = D:/guides")
        why = wiki_folder(graph, cache, wiki).why
        assert source.label in why and "Press **Run**" in why
        cache.set(source.id, {"vars": {"base": "D:/guides"}}, 0.0)
        assert wiki_folder(graph, cache, wiki)[:2] == ("D:/guides/notes", "")

        second = graph.add_node(registry.instantiate(VARIABLES))
        graph.set_param(second.id, "assignments", "base = E:/")
        assert "more than one" in wiki_folder(graph, cache, wiki).why

    def test_one_from_the_env_file(self, flow):
        graph, cache, wiki = flow
        graph.set_param(wiki.id, "folder", "${env:GUIDES}")
        assert "'GUIDES'" in wiki_folder(graph, cache, wiki).why
        graph.set_env({"GUIDES": "D:/guides"})
        assert wiki_folder(graph, cache, wiki).path == "D:/guides"


class TestAfterARun:
    """In the whole window, since that is what tells the cards."""

    @pytest.fixture
    def window(self, qtbot, registry, tmp_path, monkeypatch):
        from PySide6.QtCore import QSettings
        from flograph.ui import mainwindow as mw
        ini = str(tmp_path / "settings.ini")
        monkeypatch.setattr(mw, "QSettings",
                            lambda *a, **k: QSettings(ini, QSettings.IniFormat))
        win = mw.MainWindow(registry)
        win.confirm_close = False
        qtbot.addWidget(win)
        return win

    @staticmethod
    def add(window, folder=""):
        """A wiki on the canvas and on a page: its step, and both views."""
        graph = window.graph
        wiki = graph.add_node(window.registry.instantiate(WIKI))
        graph.set_param(wiki.id, "folder", folder)
        if "p1" not in graph.pages:
            graph.add_page(Page(id="p1", title="Guide"))
        graph.add_tile("p1", Tile(id=wiki.id, node_id=wiki.id))
        window.page_bar.select_page("p1")
        card = window.scene.node_items[wiki.id]._wiki_view
        tile = window._dashboard_pages["p1"].scene.tile_items[
            wiki.id]._wiki_view
        return wiki, (card, tile)

    @staticmethod
    def both_say(views, text):
        return all(text in view.browser.toPlainText() for view in views)

    def until(self, qtbot, views, text):
        qtbot.waitUntil(lambda: self.both_say(views, text), timeout=20000)

    def run_all(self, qtbot, window, views=()):
        with qtbot.waitSignal(window.engine.run_finished, timeout=20000):
            window.engine.run_all()
        # the look that a Run asks for is over as well
        qtbot.waitUntil(lambda: not window._wiki_look.isActive()
                        and all(view._answer is None for view in views),
                        timeout=20000)

    def test_a_wired_folder_shows(self, window, qtbot, notes):
        graph = window.graph
        source = graph.add_node(window.registry.instantiate(PYTHON))
        graph.set_code(source.id, GIVES_A_FOLDER)
        graph.set_param(source.id, "where", str(notes))
        wiki, views = self.add(window)
        graph.set_param(wiki.id, "page", "setup")
        graph.connect(source.id, "where", wiki.id, "folder")
        self.until(qtbot, views, "Press Run")

        self.run_all(qtbot, window)
        self.until(qtbot, views, "Do the thing.")
        assert not window.undo_stack.count()    # a Run is nobody's edit

        graph.set_param(source.id, "where", str(notes / "gone"))
        self.run_all(qtbot, window)
        self.until(qtbot, views, "not on this PC")
        assert self.both_say(views, source.label)
        assert graph.nodes[wiki.id].params["page"] == "setup"

        graph.disconnect(graph.input_connection(wiki.id, "folder").id)
        self.until(qtbot, views, "handbook")

    def test_a_folder_from_a_variable_shows(self, window, qtbot, notes):
        source = window.graph.add_node(window.registry.instantiate(VARIABLES))
        window.graph.set_param(source.id, "assignments", f"base = {notes}")
        _wiki, views = self.add(window, "${base}")
        assert self.both_say(views, "Press Run")
        self.run_all(qtbot, window)
        self.until(qtbot, views, "Start at Setup.")

    def test_a_folder_put_back_is_seen_when_nothing_had_to_run(
            self, window, qtbot, tmp_path):
        folder = tmp_path / "late"
        _wiki, views = self.add(window, str(folder))
        self.run_all(qtbot, window, views)
        assert self.both_say(views, "not on this PC")

        folder.mkdir()
        (folder / "Home.md").write_text("# Here at last", encoding="utf-8")
        with qtbot.waitSignal(window.engine.nothing_to_run, timeout=20000):
            window.engine.run_all()
        self.until(qtbot, views, "Here at last")

    def test_a_folder_put_back_is_seen_when_the_mouse_comes(
            self, window, qtbot, tmp_path):
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QEnterEvent
        from PySide6.QtWidgets import QApplication
        folder = tmp_path / "late"
        _wiki, (card, _tile) = self.add(window, str(folder))
        folder.mkdir()
        (folder / "Home.md").write_text("# Here at last", encoding="utf-8")
        QApplication.sendEvent(card, QEnterEvent(
            QPointF(5, 5), QPointF(5, 5), QPointF(5, 5)))
        self.until(qtbot, [card], "Here at last")

    def test_another_folder_is_one_step_to_undo(self, window, qtbot, notes,
                                                tmp_path):
        """The card wrote the new folder's first page into the step while the
        change was being made or undone, and the redo was gone."""
        from flograph.ui.commands import SetParamCommand
        other = tmp_path / "other"
        other.mkdir()
        (other / "Home.md").write_text("# Another", encoding="utf-8")
        wiki, views = self.add(window, str(notes))
        window.graph.set_param(wiki.id, "page", "setup")

        window.undo_stack.push(SetParamCommand(
            window.graph, wiki.id, "folder", str(other)))
        assert self.both_say(views, "Another")
        assert window.undo_stack.count() == 1
        window.undo_stack.undo()
        assert self.both_say(views, "Do the thing.")
        assert window.undo_stack.canRedo()
