"""Finding a node by what people call it (core/find_node, core/node_words).

"vlookup" is Join and "remove duplicates" is Duplicate Row Filter. The same
search answers in the Tab palette, the Node Library and Flo.
"""
import ast
import dataclasses

import pytest
from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QGraphicsProxyWidget, QLabel

from flograph.core import NodeRegistry, parse_spec
from flograph.core.find_node import (
    CATEGORY, FAR, NAME, NAME_BEGINS, NAME_HAS, NEAR, WORD, WORD_BEGINS)
from flograph.core.node_words import WORDS
from flograph.ui import mainwindow as mod
from flograph.ui.canvas.palette import EXTRA_ROLE, FRAME_ID_ROLE
from flograph.ui.mainwindow import MainWindow
from flograph.ui.spreadsheet import SpreadsheetView


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


def labels(registry, query):
    return [match.spec.label for match in registry.find(query)]


def own_node(type_id, label, category="Mine"):
    return parse_spec(
        f'NODE = {{"label": {label!r}, "category": {category!r}, '
        '"version": "1.0", "inputs": [("table", "dataframe")], '
        '"outputs": [("table", "dataframe")]}\n'
        "def run(ctx, table):\n    return table\n", type_id, builtin=False)


class TestTheWords:
    """core/node_words.py says what makes a good word. This says that every
    step has some, and that each of them finds its step."""

    def test_every_built_in_step_has_words(self, registry):
        """A new step: add a line to core/node_words.py, beside its kind,
        with what somebody would type who doesn't know its name."""
        missing = [spec.type_id for spec in registry.all()
                   if not WORDS.get(spec.type_id)]
        assert not missing, f"no words in core/node_words.py: {missing}"

    def test_every_list_belongs_to_a_built_in_step(self, registry):
        unknown = [type_id for type_id in WORDS
                   if registry.maybe_get(type_id) is None]
        assert not unknown, f"in core/node_words.py, but no step: {unknown}"

    def test_every_word_finds_its_step(self, registry):
        """Not as a guess, and not under a heading that says so."""
        lost = [(type_id, word) for type_id, words in WORDS.items()
                for word in words
                if not any(m.spec.type_id == type_id and m.how <= WORD
                           for m in registry.find(word))]
        assert not lost

    def test_no_step_has_a_word_twice(self):
        for type_id, words in WORDS.items():
            assert len(set(words)) == len(words), type_id

    def test_a_built_in_step_does_not_carry_its_own_words(self, registry):
        """One more line in a script makes the step, and all below it, run
        again in every saved flow."""
        def keys(spec):
            for line in ast.parse(spec.source).body:
                if isinstance(line, ast.Assign) \
                        and line.targets[0].id == "NODE":
                    return [key.value for key in line.value.keys]
        assert not [spec.type_id for spec in registry.all()
                    if "words" in keys(spec)]

    @pytest.mark.parametrize("word", [
        # There is no such step, or the nearest does something else, and a
        # wrong one costs more than none.
        "gauge meter dial", "speedometer", "forecast", "copilot", "password",
        "secret", "interpolate"])
    def test_what_flograph_has_no_step_for_finds_none(self, registry, word):
        assert not [m for m in registry.find(word) if m.how < NEAR]


# What people type, and the step they mean.
MEANT = """
vlookup: Join
xlookup: Join
index match: Join
left join: Join
sumif: Group By
subtotal: Group By
sum: Group By
average: Group By
pivot table: Pivot
remove duplicates: Duplicate Row Filter
drop_duplicates: Duplicate Row Filter
dedupe: Duplicate Row Filter
text to columns: Split Column
find and replace: Replace Values
if statement: Conditional Column
case when: Conditional Column
conditional formatting: Show Table
concat: Concatenate
append queries: Concatenate
union all: Concatenate
trim: String Manipulation
proper case: String Manipulation
clean: Sanitise Columns
substring: Text Extract
spreadsheet: Table
xlsx: Read Excel
export to excel: Write Excel
save as csv: Write CSV
datedif: Date Arithmetic
working days: Date Arithmetic
financial year: Date Part
drop down list: Choice
bar chart: Show Plotly
line graph: Show Plotly
chart: Show Plotly
treemap: Show Plotly
custom column: Expression
formula: Expression
round: Expression
change type: Convert Types
use first row as headers: Headers
fill down: Fill
remove columns: Select Columns
where: Filter Rows
anti join: Filter Rows
order by: Sort
running total: Window Function
moving average: Window Function
rank: Window Function
year on year: Period Comparison
top 10: Row Sampling
melt: Unpivot
from web: Read HTML Tables
from folder: Read CSV (Folder)
api: HTTP Request
postgres: SQL Query
upsert: SQL Write
kpi: Card
traffic light: Status Light
project plan: Gantt Chart
what changed: Diff Tables
gdpr: PII Scan
slack: Notify
mail merge: Draft Emails
outliers: Outlier Detection
random forest: Train Model
chatgpt: LLM Enrich
print to pdf: Save Report
delete duplicates: Duplicate Row Filter
promote headers: Headers
last 30 days: Filter Rows
not in: Filter Rows
append tables: Concatenate
append two tables: Concatenate
year from date: Date Part
number of rows: Group By
write data: Write CSV
% change: Period Comparison
% of total: Window Function
left outer join: Join
stdev: Statistics
"""


class TestWhatItFinds:
    @pytest.mark.parametrize("typed, label", [
        line.split(": ") for line in MEANT.strip().splitlines()])
    def test_what_people_call_it(self, registry, typed, label):
        """Among the first three, and not as a guess."""
        found = registry.find(typed)
        assert label in [m.spec.label for m in found[:3]], labels(
            registry, typed)[:5]
        assert found[0].how < NEAR

    def test_a_full_name_comes_first(self, registry):
        for spec in registry.all():
            for typed in (spec.label, spec.label.upper()):
                first = registry.find(typed)[0]
                assert (first.spec, first.how) == (spec, NAME), typed

    def test_a_name_comes_before_an_everyday_word(self, registry):
        """People who know the names have typed "merge" for Merge Columns."""
        assert labels(registry, "merge")[:2] == ["Merge Columns", "Join"]

    def test_the_word_it_was_found_by(self, registry):
        assert registry.find("vlookup")[0].why == "vlookup"
        assert registry.find("read csv")[0].why == ""

    @pytest.mark.parametrize("typed, label, how", [
        ("fr", "Filter Rows", NAME_BEGINS),
        ("rcsv", "Read CSV", NAME_BEGINS),
        ("vlook", "Join", WORD_BEGINS),
        ("excel", "Read Excel", NAME_HAS),
        ("transform", "Fill", CATEGORY)])
    def test_how_it_was_found(self, registry, typed, label, how):
        assert how in [m.how for m in registry.find(typed)
                       if m.spec.label == label]

    @pytest.mark.parametrize("one, other", [
        ("summarise", "summarize"), ("colour picker", "color picker"),
        ("group by", "groupby"), ("read_csv", "ReadCSV"),
        ("remove duplicate", "Remove  Duplicates "), ("k-means", "k means")])
    def test_one_spelling_is_as_good_as_the_other(self, registry, one, other):
        assert registry.find(one)[0] == registry.find(other)[0]
        assert registry.find(one)[0].how < NEAR

    def test_two_letters_begin_a_word_only_where_no_name_begins_so(
            self, registry):
        """"re" begins half of the names, so it says nothing of words. "vl"
        begins none, and to say "nothing matches" on the way to "vlookup"
        would be wrong."""
        assert WORD_BEGINS not in {m.how for m in registry.find("re")}
        assert labels(registry, "vl")[0] == "Join"
        assert {m.how for m in registry.find("vl")} == {WORD_BEGINS}

    def test_nothing_typed_is_the_whole_library(self, registry):
        for typed in ("", "   "):
            assert [m.spec for m in registry.find(typed)] == registry.all()

    def test_search_is_the_same_without_the_reasons(self, registry):
        assert registry.search("vlookup") == [
            m.spec for m in registry.find("vlookup")]


class TestAGuess:
    """Only when nothing fits, and always marked as one."""

    def test_a_slip_of_the_finger(self, registry):
        for typed in ("vlokup", "vlookpu", "vloookup", "vlookyp"):
            found = registry.find(typed)
            assert found[0].spec.label == "Join", typed
            assert {m.how for m in found} == {FAR}

    def test_no_slip_is_looked_for_where_something_fits(self, registry):
        """"form" is one swap from "from"."""
        found = registry.find("form")
        assert "From" not in [m.spec.label for m in found]
        assert all(m.how < NEAR for m in found)

    @pytest.mark.parametrize("fits, doesnt", [
        ("year to date", "date to year"),           # the other way round
        ("append to table", "append from table"),   # one word is not in it
        ("write to database", "write database file"),
        ("split column", "column split")])          # nor in a name
    def test_all_the_words_in_their_order_or_it_is_a_guess(
            self, registry, fits, doesnt):
        """"year from date" is not the "year to date" of Window Function."""
        assert registry.find(fits)[0].how < NEAR
        assert {m.how for m in registry.find(doesnt)} == {NEAR}

    @pytest.mark.parametrize("typed, label, why", [
        # a whole phrase of the question
        ("sum by category", "Group By", "sum by"),
        ("count by region", "Group By", "count by"),
        # its own name, before a phrase that has the word
        ("duplicates in a list", "Duplicate Row Filter", ""),
        ("my headers", "Headers", ""),
        # or a word used for it, and not only as part of a phrase
        ("sales chart", "Show Plotly", "chart"),
        # and "world" may be no slip for "word"
        ("world map", "Tile Map", "")])
    def test_the_likeliest_comes_first(self, registry, typed, label, why):
        first = registry.find(typed)[0]
        assert (first.spec.label, first.why) == (label, why), labels(
            registry, typed)[:4]

    @pytest.mark.parametrize("typed, label", [
        ("join two tables together", "Join"),
        ("add up sales by region", "Group By"),
        ("take out duplicates", "Duplicate Row Filter"),
        ("how do i get the month from a date", "Date Part")])
    def test_a_sentence(self, registry, typed, label):
        found = registry.find(typed)
        assert label in [m.spec.label for m in found[:3]]
        assert {m.how for m in found} == {NEAR}

    def test_a_guess_is_short(self, registry):
        assert len(registry.find("remove the column that has the date")) == 8

    @pytest.mark.parametrize("typed", ["zzzzqqq", "#", "é", "12345"])
    def test_nothing_at_all(self, registry, typed):
        assert registry.find(typed) == []

    def test_a_page_pasted_in_by_accident(self, registry, monkeypatch):
        """It is read as far as a name could go. Every slip of a word of
        5,000 letters would be 270,000 words of that length."""
        from flograph.core import find_node
        tried = []
        edits = find_node._edits
        monkeypatch.setattr(find_node, "_edits",
                            lambda word: tried.append(word) or edits(word[:200]))
        for page in ("x" * 5_000, "lorem ipsum " * 5_000):
            registry.find(page)
        assert tried and max(map(len, tried)) <= 100
        assert len(tried) < 50


class TestSomebodysOwnNodes:
    def test_found_by_name_and_after_flographs_own(self):
        registry = NodeRegistry()
        registry.load_builtins()
        registry.register(own_node("user.crm", "CRM Orders", "Transform"))
        assert labels(registry, "crm") == ["CRM Orders"]
        assert labels(registry, "transform")[-1] == "CRM Orders"

    def test_a_node_loaded_again_goes_by_its_new_name(self):
        registry = NodeRegistry()
        registry.register(own_node("user.crm", "CRM Orders"))
        assert labels(registry, "crm orders") == ["CRM Orders"]
        registry.register(own_node("user.crm", "Sales Book"))
        assert labels(registry, "crm orders") == []
        assert labels(registry, "sales book") == ["Sales Book"]

    def test_a_name_without_letters(self):
        registry = NodeRegistry()
        registry.register(own_node("user.plus", "+ £"))
        assert labels(registry, "£") == ["+ £"]


class TestTheWorkIsTheLibrarys:
    def test_names_are_cut_up_once(self, monkeypatch):
        """A keystroke compares. It doesn't take 168 names and 1,400 words
        apart again."""
        from flograph.core import find_node
        registry = NodeRegistry()
        registry.load_builtins()
        cut = []
        pieces = find_node._pieces
        monkeypatch.setattr(find_node, "_pieces",
                            lambda text: cut.append(text) or pieces(text))
        registry.find("v")
        first = len(cut)
        assert first > 1000
        for typed in ("vl", "vlo", "vlok", "vloku", "vlokup"):
            registry.find(typed)
        assert len(cut) == first + 5

        registry.register(dataclasses.replace(
            registry.get("flograph.transform.join"), label="Side by Side"))
        assert labels(registry, "side by side")[0] == "Side by Side"
        assert len(cut) < first + 100


# ---------------------------------------------------------------- the window


@pytest.fixture
def window(qtbot, registry, tmp_path, monkeypatch):
    ini_path = str(tmp_path / "test_settings.ini")
    monkeypatch.setattr(
        mod, "QSettings",
        lambda *a, **k: QSettings(ini_path, QSettings.IniFormat))
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    win = MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    yield win
    win._palette_popup.hide()


def rows(popup):
    return [popup._list.item(i).text().strip()
            for i in range(popup._list.count())]


def said(note: QLabel) -> str:
    return note.text() if not note.isHidden() else ""


class TestThePalette:
    @pytest.fixture
    def popup(self, window):
        window._palette_popup.popup_at(QPoint(0, 0))
        return window._palette_popup

    @staticmethod
    def type(popup, text):
        popup._search.clear()
        QTest.keyClicks(popup._search, text)

    def test_tab_on_the_canvas_opens_it(self, window, qtbot):
        """Tab is also the key that goes to the next button of a window, or
        into the first card on the canvas. Shift+Tab goes on doing that."""
        window.show()
        qtbot.waitUntil(window.isActiveWindow)
        view, popup = window.view, window._palette_popup
        view.setFocus()
        QTest.keyClick(view, Qt.Key_Tab, Qt.ShiftModifier)
        assert popup.isHidden() and not view.hasFocus()
        for kind in ("", "input.text", "io.table", "viz.show_table"):
            if kind:
                window.graph.add_node(window.registry.instantiate(
                    f"flograph.{kind}", pos=(-2000.0, 0.0)))
            empty = view.viewport().rect().center()
            assert view.itemAt(empty) is None               # setup
            QTest.mouseClick(window.windowHandle(), Qt.LeftButton,
                             pos=view.viewport().mapTo(window, empty))
            QTest.keyClick(window.windowHandle(), Qt.Key_Tab)
            assert popup.isVisible(), kind
            popup.hide()

    def test_tab_in_a_card_is_the_cards(self, window, qtbot):
        window.show()
        qtbot.waitUntil(window.isActiveWindow)
        table = window.graph.add_node(
            window.registry.instantiate("flograph.io.table"))
        proxy, grid = next(
            (child, grid)
            for child in window.scene.node_items[table.id].childItems()
            if isinstance(child, QGraphicsProxyWidget)
            for grid in child.widget().findChildren(SpreadsheetView))
        window.view.setFocus()
        proxy.setFocus()
        grid.setFocus()
        grid.setCurrentIndex(grid.model().index(0, 0))
        QTest.keyClick(window.view, Qt.Key_Tab)
        assert window._palette_popup.isHidden()
        assert grid.currentIndex().column() == 1

    def test_typing_an_everyday_word_and_enter_adds_the_step(
            self, window, popup):
        self.type(popup, "vlookup")
        assert rows(popup)[0] == "Join    · vlookup"
        assert said(popup._note) == ""
        QTest.keyClick(popup._search, Qt.Key_Return)
        assert [n.label for n in window.graph.nodes.values()] == ["Join"]

    def test_found_by_its_name_it_shows_the_category(self, popup):
        self.type(popup, "join")
        assert rows(popup)[0] == "Join    (Transform)"

    def test_a_guess_says_that_it_is_one(self, popup):
        self.type(popup, "vlokup")
        assert rows(popup)[0] == "Join    · vlookup"
        assert said(popup._note) == \
            "Nothing matches “vlokup”. The nearest:"
        self.type(popup, "vlookup")
        assert said(popup._note) == ""

    def test_nothing_at_all_says_so_and_enter_does_nothing(
            self, window, popup):
        self.type(popup, "zzzzqqq")
        assert rows(popup) == []
        assert said(popup._note) == (
            "Nothing matches “zzzzqqq”. Try a word for what it does, "
            "such as “sort” or “chart”.")
        for key in (Qt.Key_Down, Qt.Key_Up, Qt.Key_Return):
            QTest.keyClick(popup._search, key)
        assert not window.graph.nodes and popup.isVisible()

    def test_the_note_is_gone_when_it_opens_again(self, popup):
        self.type(popup, "zzzzqqq")
        popup.hide()
        popup.popup_at(QPoint(0, 0))
        assert said(popup._note) == ""

    def test_what_was_typed_is_shown_as_it_was_typed(self, popup):
        """Not as a page: <b> is somebody's text, not bold."""
        self.type(popup, "<b>zq</b>")
        assert popup._note.textFormat() == Qt.PlainText
        assert "“<b>zq</b>”" in said(popup._note)

    def test_a_long_text_is_cut_in_the_note(self, popup):
        popup._search.setText("q" * 5000)
        assert len(said(popup._note)) < 150

    def test_a_favorite_leads_only_among_equals(self, window, popup):
        window.favorites.toggle("flograph.transform.duplicate_filter")
        window.favorites.toggle("flograph.viz.filter_page")
        self.type(popup, "filter")
        assert [r.split("    ")[0] for r in rows(popup)[:3]] == [
            "★ Filter Page", "Filter Rows", "★ Duplicate Row Filter"]
        self.type(popup, "filter rows")
        assert rows(popup)[0].startswith("Filter Rows")

    def test_a_favorite_does_not_lead_the_guesses(self, window, popup):
        """They have no equals: the nearest is the nearest."""
        window.favorites.toggle("flograph.io.table")
        self.type(popup, "vlokup")
        assert rows(popup)[0] == "Join    · vlookup"
        assert "★ Table    · vlookup" in rows(popup)

    def test_with_nothing_typed_favorites_come_first(self, window, popup):
        window.favorites.toggle("flograph.transform.sort")
        popup.popup_at(QPoint(0, 0))
        assert rows(popup)[0].startswith("★ Sort")

    def test_no_guesses_where_frame_was_meant(self, window):
        """"fram" is a slip away from "From"."""
        popup = window._palette_popup
        popup.popup_at(QPoint(0, 0), extras=(("Frame", "frame"),))
        self.type(popup, "fram")
        assert rows(popup) == ["Frame    (canvas)"]
        assert popup._list.currentItem().data(EXTRA_ROLE) == "frame"
        assert said(popup._note) == ""

    def _drop_a_wire(self, window, type_id, port):
        node = window.registry.instantiate(type_id, pos=(0, 0))
        window.graph.add_node(node)
        window._on_wire_dropped(
            window.scene.node_items[node.id].output_ports[port],
            QPoint(300, 0))
        return window._palette_popup

    def test_what_matches_but_cannot_take_the_wire(self, window):
        popup = self._drop_a_wire(window, "flograph.viz.show_plotly",
                                  "figure")
        self.type(popup, "dedupe")
        assert rows(popup) == []
        assert said(popup._note) == (
            "Duplicate Row Filter matches, but can't take this wire.")
        self.type(popup, "distinct")
        assert rows(popup) == []
        assert said(popup._note) == (
            "Duplicate Row Filter and 3 more match, but can't take this "
            "wire.")
        self.type(popup, "distnict")
        assert rows(popup) == []
        assert said(popup._note).startswith("Nothing matches “distnict”. Try")

    def test_a_dropped_wire_finds_by_word_too(self, window):
        popup = self._drop_a_wire(window, "flograph.io.read_csv", "table")
        self.type(popup, "dedupe")
        assert rows(popup) == ["Duplicate Row Filter    · dedupe"]
        assert popup._list.item(0).data(Qt.UserRole) == \
            "flograph.transform.duplicate_filter"


class TestTheDock:
    @staticmethod
    def shown(tree):
        out = []

        def walk(item):
            if item.isHidden():
                return
            if item.data(0, Qt.UserRole) or item.data(0, FRAME_ID_ROLE):
                out.append(item.text(0))
            for i in range(item.childCount()):
                walk(item.child(i))
        for i in range(tree.topLevelItemCount()):
            walk(tree.topLevelItem(i))
        return out

    @pytest.fixture
    def panel(self, window):
        return window.library_panel

    def test_the_word_stands_beside_the_name_while_it_searches(self, panel):
        before = self.shown(panel.tree)
        QTest.keyClicks(panel.search, "vlookup")
        assert self.shown(panel.tree) == [
            "Table  · vlookup", "Join  · vlookup",
            "Lookup Chooser  · vlookup"]
        assert said(panel.note) == ""
        panel.search.clear()
        assert self.shown(panel.tree) == before
        assert not any("·" in text for text in before)

    def test_a_star_stays(self, window, panel):
        window.favorites.toggle("flograph.transform.join")
        panel.search.setText("vlookup")
        assert "★ Join  · vlookup" in self.shown(panel.tree)
        # starred while it searches: the rows are built afresh
        window.favorites.toggle("flograph.io.table")
        assert "★ Table  · vlookup" in self.shown(panel.tree)
        panel.search.clear()
        assert "★ Join" in self.shown(panel.tree)

    def test_a_guess_and_nothing_at_all(self, panel):
        panel.search.setText("vlokup")
        assert "Join  · vlookup" in self.shown(panel.tree)
        assert said(panel.note) == "Nothing matches “vlokup”. The nearest:"
        panel.search.setText("zzzzqqq")
        assert self.shown(panel.tree) == []
        assert said(panel.note).startswith("Nothing matches “zzzzqqq”. Try")
        panel.search.clear()
        assert said(panel.note) == ""

    def test_none_of_the_favorites(self, window, panel):
        window.favorites.toggle("flograph.io.read_csv")
        panel.favs_only.setChecked(True)
        assert said(panel.note) == ""
        panel.search.setText("bar chart")
        assert said(panel.note) == \
            "Nothing in your favorites matches “bar chart”."
        panel.favs_only.setChecked(False)
        assert said(panel.note) == ""
        assert "Show Plotly  · bar chart" in self.shown(panel.tree)

    def test_a_component_of_that_name_needs_no_guess(self, window, panel):
        from flograph.core import user_frames
        from flograph.paths import user_frames_dir
        user_frames.write_user_frame(user_frames_dir(), None, "Vlokup block", {
            "flograph_clipboard": 1,
            "nodes": [{"id": "n1", "type": "flograph.util.note",
                       "label": "Note", "pos": [0, 0], "params": {}}],
            "connections": [],
            "frames": [{"id": "f1", "title": "Vlokup", "nodes": ["n1"]}]})
        panel.tree.reload()
        panel.search.setText("vlokup")
        assert self.shown(panel.tree) == ["Vlokup block"]
        assert said(panel.note) == ""

    def test_a_long_word_does_not_make_the_dock_wider(self, panel):
        before = panel.minimumSizeHint().width()
        panel.search.setText("w" * 60)
        assert said(panel.note)
        assert panel.minimumSizeHint().width() == before


class TestFlo:
    """Flo reads whole requests, and wants to know the setting too. It goes
    by the same words."""

    @staticmethod
    def found(registry, query):
        from flograph.flo.tools import search_types
        return [hit["label"] for hit in search_types(registry, query)]

    def test_everyday_words(self, registry):
        assert self.found(registry, "vlookup")[0] == "Join"
        assert self.found(registry, "remove duplicates")[0] == \
            "Duplicate Row Filter"
        assert self.found(registry, "a bar chart of sales by region")[0] == \
            "Show Plotly"

    @pytest.mark.parametrize("typed, label", [
        ("chart", "Show Plotly"), ("plot", "Show Plotly"),
        ("graph", "Show Plotly"), ("visualize", "Show Plotly"),
        ("join", "Join"), ("merge two tables", "Join"),
        ("group", "Group By"), ("aggregate", "Group By"),
        ("summarise", "Group By"), ("filter", "Filter Rows"),
        ("table", "Show Table")])
    def test_the_usual_node(self, registry, typed, label):
        assert self.found(registry, typed)[0] == label

    def test_nothing_is_nothing(self, registry):
        """It used to answer with twelve nodes that had nothing to do with
        it, short names first."""
        assert self.found(registry, "zzzzqqq") == []

    def test_a_slip_away_is_not_what_a_model_meant(self, registry):
        assert self.found(registry, "crm") == []

    def test_a_wrong_type_id_is_told_the_nearest(self, registry):
        assert "Read CSV" in [s.label for s in registry.search("csv_reader")]
