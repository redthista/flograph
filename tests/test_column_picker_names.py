"""What the column picker shows as ticked is what the step will use, whatever
the headings: a comma in one, spaces round one, a number for one. And what it
writes reads back as the columns that were ticked."""
from types import SimpleNamespace

import pandas as pd
import pytest
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit

from flograph.core import headings
from flograph.core.script import compile_run
from flograph.ui.properties.params_panel import _ColumnsMenu, named_columns
from tests.conftest import FakeContext
from tests.test_column_picker_ux import CONSUMER, _columns, _panel_for

TABLE = pd.DataFrame([[1] * 7], columns=[
    "region", "Net, GBP", "Net", "2025", " padded ", '12" pipe', "a, b, c"])


@pytest.fixture
def picker(qtbot):
    """The menu for a setting of `text`, and the box it writes to."""
    panel, _graph, node = _panel_for(qtbot, CONSUMER, TABLE)

    def picker(text, name="columns"):
        menu, edit = _ColumnsMenu(), QLineEdit(text)
        spec = next(p for p in node.spec.params if p.name == name)
        panel._fill_columns_menu(menu, edit, spec)
        return menu, edit
    return picker


def ticked(menu):
    return [a.data() for a in _columns(menu) if a.isChecked()]


@pytest.mark.parametrize("setting, used", [
    ("", []),
    ("region, Net", ["region", "Net"]),
    ('region, "Net, GBP"', ["region", "Net, GBP"]),
    ("region, Net, GBP", ["region", "Net, GBP"]),       # as saved until now
    ("a, b, c", ["a, b, c"]),
    ("2025", ["2025"]),
    ("2025.0", ["2025"]),
    ("padded, region", ["region", " padded "]),
    ('12" pipe, region', ["region", '12" pipe']),
    ("Region", []),                                     # the step stops
])
def test_ticks_are_what_the_step_uses(picker, setting, used):
    menu, _edit = picker(setting)
    assert ticked(menu) == used
    try:
        by_step = headings.find_all(TABLE, setting)
    except ValueError:
        by_step = []
    assert sorted(by_step) == sorted(used)


@pytest.mark.parametrize("name", list(TABLE.columns))
def test_ticking_a_column_picks_that_one(picker, name):
    menu, edit = picker("region")
    if name != "region":
        next(a for a in _columns(menu) if a.data() == name).trigger()
    want = list(dict.fromkeys(["region", name]))
    assert headings.find_all(TABLE, edit.text()) == want
    again, edit = picker(edit.text())
    assert sorted(ticked(again)) == sorted(want)
    next(a for a in _columns(again) if a.data() == name).trigger()
    assert headings.find_all(TABLE, edit.text()) == [
        n for n in want if n != name]


def test_select_all_reads_back_as_all(picker):
    menu, edit = picker("")
    menu.actions()[0].trigger()
    assert headings.find_all(TABLE, edit.text()) == list(TABLE.columns)
    assert ticked(menu) == list(TABLE.columns)


def test_a_missing_column_is_kept_as_typed(picker):
    """It may be one that a change further up brings back."""
    menu, edit = picker('gone, "also, gone", Net')
    assert ticked(menu) == ["Net"]
    next(a for a in _columns(menu) if a.data() == "2025").trigger()
    assert edit.text() == 'gone, "also, gone", Net, 2025'


def test_a_setting_of_one_column_has_no_quotes(picker):
    menu, edit = picker("region", "x")
    next(a for a in _columns(menu) if a.data() == "Net, GBP").trigger()
    assert edit.text() == "Net, GBP"
    assert headings.find(TABLE, edit.text()) == "Net, GBP"


# ---------------------------------------- a box with a line for each column

#: `a = b` and `# units` as lines would be another column's, and a note
LINES = pd.DataFrame([[1] * 9], columns=[
    "region", "a", "a=b", "a = b", "# units", "#", " padded ", "2025",
    "Net, GBP"])


@pytest.fixture
def rename(qtbot, registry):
    """Rename Columns with its box, and what it makes of the headings."""
    spec = registry.get("flograph.transform.rename_columns")
    panel, _graph, node = _panel_for(qtbot, spec.source, LINES)
    param = next(p for p in node.spec.params if p.name == "mapping")
    box = panel.findChild(QPlainTextEdit, "param_mapping")

    def menu(fill=panel._fill_insert_menu, *mode):
        found = _ColumnsMenu()
        fill(found, box, param, *mode)
        return {a.text(): a for a in found.actions()}, found

    def headings_now():
        ctx = FakeContext({"mapping": box.toPlainText()})
        out = compile_run(spec.source, "rename")(ctx, table=LINES)
        return list(out.columns), ctx.logs
    return SimpleNamespace(panel=panel, box=box, menu=menu,
                           headings=headings_now)


@pytest.mark.parametrize("name", list(LINES))
@pytest.mark.parametrize("before", ["", "region = area\n"])
def test_the_line_renames_the_column_that_was_ticked(rename, name, before):
    if before and name == "region":
        return
    rename.box.setPlainText(before)
    actions, _menu = rename.menu(rename.panel._fill_insert_menu, "mapping")
    actions[name].trigger()
    rename.box.insertPlainText("new")
    area = {"region": "area"} if before else {}
    assert rename.headings() == (
        [{**area, name: "new"}.get(c, c) for c in LINES],
        [f"renamed {len(area) + 1} column(s)"])
    actions, _menu = rename.menu(rename.panel._fill_insert_menu, "mapping")
    assert [c for c in LINES if actions[c].isChecked()] == [
        c for c in LINES if c in (*area, name)]
    actions[name].trigger()
    assert rename.box.toPlainText() == before.strip()


@pytest.mark.parametrize("name", list(LINES))
def test_so_does_one_from_the_bigger_editor(rename, name):
    actions, _menu = rename.menu(rename.panel._fill_pop_out_menu)
    actions[name].trigger()
    rename.box.insertPlainText("new")
    assert rename.headings()[0] == [
        "new" if c == name else c for c in LINES]


@pytest.mark.parametrize("line, column", [
    ("padded = x", " padded "), ("2025.0 = x", "2025"), ("`a` = x", "a"),
    ("`a=b`", "a=b"), ("`a=b", None), ("# units = x", None),
    ("gone = x", None), ("", None)])
def test_a_line_ticks_the_column_the_step_finds(rename, line, column):
    rename.box.setPlainText(line)
    actions, _menu = rename.menu(rename.panel._fill_insert_menu, "mapping")
    assert [c for c in LINES if actions[c].isChecked()] == (
        [column] if column else [])


def test_two_columns_that_read_the_same_are_both_ticked():
    """The table has both, and a step that takes each by itself uses both."""
    table = SimpleNamespace(columns=["Units", "Units ", "x"])
    assert named_columns(table.columns, "Units") == ["Units"]
    assert named_columns(["Units ", " Units"], "Units") == ["Units ", " Units"]
