"""The words of the question whether to keep something: each thing that was put
in, before and now (ui.keep_question)."""
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QScrollArea

from flograph.core import Graph
from flograph.core.managed_folder import FILES_PARAM, METADATA_PARAM
from flograph.ui import keeping
from flograph.ui.app_refresh import clock_time
from flograph.ui.keep_question import (
    Answer, Entry, KeepDialog, Offer, entries)


def _changed(registry, what, now, before, **settings):
    """The lines for one step whose settings were `before` and are `now`."""
    graph = Graph()
    node = graph.add_node(registry.instantiate(what))
    for name, value in {**settings, **now}.items():
        graph.set_param(node.id, name, value)
    was = {(node.id, name): value for name, value in before.items()}
    return [entry.text for entry in entries(graph, was, list(was))]


def _sheet(*rows, columns=("goal",)):
    return json.dumps({"columns": [{"name": name, "type": "auto"}
                                   for name in columns],
                       "rows": [list(row) for row in rows]})


@pytest.mark.parametrize("what, settings, before, now, said", [
    ("choice", {"items": "North\nSouth", "all_option": True}, "", "North",
     "North (was All)"),
    ("choice", {"items": "North\nSouth", "all_option": True}, "North", "",
     "All (was North)"),
    # it shows the first in the list then, which only the list can say
    ("choice", {"items": "North\nSouth"}, "", "South", "South"),
    ("multi_choice", {}, "", '["North", "South"]', "North, South (was All)"),
    ("multi_choice", {"none_means": "nothing"}, '["North"]', "",
     "none (was North)"),
    ("checklist", {}, '["a"]', '["a", "b"]', "a, b (was a)"),
    ("number", {}, 3, 5, "5 (was 3)"),
    ("number", {"suffix": " %"}, 3.0, 12.0, "12 % (was 3 %)"),
    ("slider", {}, 3, 4, "4 (was 3)"),
    ("between_slider", {}, "", "[10, 20]", "10 to 20"),
    ("between_slider", {}, "[10, 20]", "[10, 30]", "10 to 30 (was 10 to 20)"),
    ("date", {}, "2026-01-31", "2026-02-28", "2026-02-28 (was 2026-01-31)"),
    ("date_range", {}, "last 30 days", '["2026-01-01", "2026-01-31"]',
     "2026-01-01 to 2026-01-31 (was last 30 days)"),
    ("toggle", {}, False, True, "on (was off)"),
    ("text", {}, "", "two\nlines", "two lines"),
    ("text", {}, "x" * 90, "y", f"y (was {'x' * 39}…)"),
    ("text", {"mask": True}, "made up", "made up too", "changed"),
    ("file_pick", {}, "C:\\in\\old.csv", "C:\\in\\new.csv",
     "new.csv (was old.csv)"),
    ("file_pick", {}, "/in/2025/sales.csv", "/in/2026/sales.csv",
     "2026/sales.csv (was 2025/sales.csv)")])
def test_a_control(registry, what, settings, before, now, said):
    label = registry.get(f"flograph.input.{what}").label
    assert _changed(registry, f"flograph.input.{what}", {"value": now},
                    {"value": before}, **settings) == [f"{label}: {said}"]


def test_it_is_called_as_on_the_page(registry):
    assert _changed(registry, "flograph.input.number", {"value": 5},
                    {"value": 3}, caption="Target") == ["Target: 5 (was 3)"]


@pytest.mark.parametrize("now, said", [
    ({"region": "North", "rate": 2}, "Region, North (was South)"),
    ({"region": "North", "rate": 3}, "2 fields")])
def test_an_input_panel(registry, now, said):
    assert _changed(
        registry, "flograph.input.input_panel", {"value": json.dumps(now)},
        {"value": json.dumps({"region": "South", "rate": 2})},
        fields="Region = choice region\nRate = number") == [
            f"Input Panel: {said}"]


def test_a_form_does_not_say_what_is_in_it(registry):
    before = {"who": "Ann", "word": "made up"}
    (said,) = _changed(
        registry, "flograph.input.user_form",
        {"value": json.dumps({"who": "Ann", "word": "made up too"})},
        {"value": json.dumps(before)}, fields="who|text|Who|\n"
                                              "word|password|Word|")
    assert said == "User Form: 1 field"


@pytest.mark.parametrize("rows, said", [
    ([("4",), ("6",)], "1 cell"), ([("5",), ("6",)], "2 cells"),
    ([("4",), ("5",), ("6",)], "the table was changed")])
def test_a_table(registry, rows, said):
    assert _changed(registry, "flograph.io.table", {"data": _sheet(*rows)},
                    {"data": _sheet(("4",), ("5",))}) == [f"Table: {said}"]


def test_what_is_not_submitted_is_no_line_of_its_own(registry):
    old, new = _sheet(("4",)), _sheet(("5",))
    table = "flograph.io.table"
    assert _changed(registry, table, {"draft": new}, {"draft": ""}) == []
    assert _changed(registry, table, {"data": new, "draft": new},
                    {"data": old, "draft": ""}) == ["Table: 1 cell"]
    assert _changed(registry, table, {"draft": ""}, {"draft": new}) == [
        "Table: what was typed there before, and not submitted, is gone"]


@pytest.mark.parametrize("before, now, said", [
    ({}, {"a.pdf": "MQ=="}, "a.pdf added"),
    ({"a.pdf": "MQ=="}, {}, "a.pdf removed"),
    ({"a.pdf": "MQ=="}, {"a.pdf": "Mg=="}, "a.pdf replaced"),
    ({"a.pdf": "MQ=="}, {"b.pdf": "MQ==", "c.pdf": "MQ=="}, "3 files")])
def test_uploaded_files(registry, before, now, said):
    folder = next(spec for spec in registry.all()
                  if spec.card == "managed_folder")
    assert _changed(registry, folder.type_id,
                    {FILES_PARAM: now, METADATA_PARAM: {}},
                    {FILES_PARAM: before, METADATA_PARAM: {}}) == [
        f"{folder.label}: {said}"]


def _flow(registry):
    graph, changed = Graph(), {}
    for x, (label, what, name, before, now) in enumerate((
            ("Target", "input.number", "value", 3, 5),
            ("Sales", "io.read_csv", "path", "old.csv", "new.csv"),
            ("Region", "input.choice", "value", "South", "North"),
            ("Costs", "io.read_csv", "path", "old.csv", "new.csv"))):
        node = graph.add_node(registry.instantiate(f"flograph.{what}",
                                                   (x * 300, 0)))
        graph.set_label(node.id, label)
        graph.set_param(node.id, name, now)
        changed[node.id, name] = before
    return graph, changed


def test_lists_come_first_and_one_file_is_one_line(registry):
    graph, changed = _flow(registry)
    found = entries(graph, changed, reversed(list(changed)))
    assert [entry.text for entry in found] == [
        "Region: North (was South)", "Target: 5 (was 3)",
        "Sales, Costs: new.csv (was old.csv)"]
    assert set(found[-1].settings) == {
        each for each in changed if each[1] == "path"}


def test_when_the_figures_are_from(monkeypatch):
    noon = datetime(2026, 5, 20, 12, 0)
    monkeypatch.setattr(keeping, "time",
                        SimpleNamespace(time=noon.timestamp))
    today = datetime(2026, 5, 20, 9, 5).timestamp()
    at = f"at {clock_time(today)}"      # as this PC writes it
    assert keeping._clock(today) == f"today {at}"
    before = keeping._clock(datetime(2026, 5, 19, 9, 5).timestamp())
    assert "today" not in before and before.endswith(at)


# ------------------------------------------------------------- the dialog

def test_it_says_only_what_there_is(qtbot, registry):
    dialog = KeepDialog(None, Offer("a.flograph", lambda: ""))
    qtbot.addWidget(dialog)
    assert dialog.news.isHidden() and not dialog.submit and not dialog.keep
    dialog._save()
    assert dialog.answer == Answer(True, [], [])


def test_the_news_can_change_while_it_is_up(qtbot):
    said = ["Refresh is still going (42 %)."]
    dialog = KeepDialog(None, Offer("a.flograph", lambda: said[0]))
    qtbot.addWidget(dialog)
    assert dialog.news.text() == said[0]
    said[0] = "Figures refreshed today at 14:10."
    dialog.say_news()
    assert dialog.news.text() == said[0]


def test_enter_saves_and_esc_goes_on(qtbot, registry):
    from PySide6.QtCore import Qt
    graph, changed = _flow(registry)
    offer = Offer("a.flograph", lambda: "",
                  entries=entries(graph, changed, changed))
    for key, save in ((Qt.Key_Return, True), (Qt.Key_Escape, None)):
        dialog = KeepDialog(None, offer)
        qtbot.addWidget(dialog)
        dialog.show()
        qtbot.waitExposed(dialog)
        dialog.keep[0].setChecked(False)
        qtbot.keyClick(dialog, key)
        assert (dialog.answer and dialog.answer.save) is save
    assert dialog.answer is None


def test_a_long_line_can_be_read_to_its_end(qtbot):
    said = ["x" * 60, "a line of words " * 40]
    for text in said:
        dialog = KeepDialog(None, Offer("a.flograph", lambda: "", entries=[
            Entry(text, (("step", "value"),))]))
        qtbot.addWidget(dialog)
        dialog.show()
        qtbot.waitExposed(dialog)
        (tick,) = dialog.keep
        area = dialog.findChild(QScrollArea)
        assert (area.viewport().width() >= tick.sizeHint().width()
                or area.horizontalScrollBar().maximum() > 0)


def test_what_is_unticked_is_named_in_the_answer(qtbot, registry):
    graph, changed = _flow(registry)
    found = entries(graph, changed, changed)
    dialog = KeepDialog(None, Offer("a.flograph", lambda: "", entries=found,
                                    typed={"step": "Costs"}))
    qtbot.addWidget(dialog)
    dialog.keep[2].setChecked(False)
    dialog.submit["step"].setChecked(False)
    dialog._save()
    assert dialog.answer.submit == []
    assert dialog.answer.back == [("step", "draft"), *found[2].settings]
