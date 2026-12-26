"""The Rules dialog — the builder produces parseable DSL, the manager
round-trips a rules box."""
import pytest

from flograph.core.table_format import parse_rules
from flograph.ui.properties.table_rule_wizard import (
    ColorChoice, RuleBuilder, RuleManager,
    K_AUTO, K_BAR, K_HIDE, K_HIGHLIGHT, K_ICONS, K_LAYOUT,
    K_NUMBER, K_SCALE, K_SHOW, K_TIP, K_WRAP,
)

COLUMNS = ["revenue", "units", "status", "sla", "gross margin"]


@pytest.fixture
def build(qtbot):
    def make(rule=None):
        b = RuleBuilder(COLUMNS, rule=rule)
        qtbot.addWidget(b)
        return b
    return make


def _select(b, *names):
    b._col_list.clearSelection()
    for i in range(b._col_list.count()):
        if b._col_list.item(i).text() in names:
            b._col_list.item(i).setSelected(True)


def _valid(line):
    assert line
    rules = parse_rules(line)          # must not raise
    assert rules
    return rules[0]


def test_colour_scale(build):
    b = build()
    b._kind.setCurrentIndex(K_SCALE)
    _select(b, "revenue")
    assert _valid(b.line()).mode == "color_scale"


def test_data_bars_multiple_columns(build):
    b = build()
    b._kind.setCurrentIndex(K_BAR)
    _select(b, "revenue", "units")
    rule = _valid(b.line())
    assert rule.mode == "data_bar" and rule.columns == ["revenue", "units"]


def test_highlight_between_bold(build):
    b = build()
    b._kind.setCurrentIndex(K_HIGHLIGHT)
    _select(b, "units")
    idx = [b._op.itemData(i) for i in range(b._op.count())].index("between")
    b._op.setCurrentIndex(idx)
    b._val1.setText("10")
    b._val2.setText("20")
    b._bold.setChecked(True)
    rule = _valid(b.line())
    assert rule.op == "between" and rule.value == [10, 20] and rule.bold


def test_whole_row_highlight(build):
    b = build()
    b._kind.setCurrentIndex(K_HIGHLIGHT)
    _select(b, "status")
    b._op.setCurrentIndex(4)          # equals
    b._val1.setText("fail")
    b._scope.setCurrentIndex(1)
    assert _valid(b.line()).scope == "row"


def test_icons_reverse(build):
    b = build()
    b._kind.setCurrentIndex(K_ICONS)
    _select(b, "units")
    b._icon_reverse.setChecked(True)
    assert _valid(b.line()).reverse is True


def test_iconmap(build):
    b = build()
    b._kind.setCurrentIndex(K_ICONS)                # Icons
    b._icon_style.setCurrentIndex(1)          # Map exact values to icons
    _select(b, "units")
    _pick_other(b._icon_by, "sla")
    b._map.item(0, 0).setText("breach")
    b._map.cellWidget(0, 1).setText("x")
    b._map.cellWidget(0, 2).set_value("red")
    rule = _valid(b.line())
    assert rule.mode == "icon_map" and rule.source == "sla"
    assert rule.mapping["breach"][0] == "x"


def test_iconmap_free_text_glyph_and_custom_hex_colour(build):
    b = build()
    b._kind.setCurrentIndex(K_ICONS)
    b._icon_style.setCurrentIndex(1)
    _select(b, "units")
    _pick_other(b._icon_by, "sla")
    b._map.item(0, 0).setText("warn")
    b._map.cellWidget(0, 1).setText("🙂")
    b._map.cellWidget(0, 2).set_value("#ff8800")
    rule = _valid(b.line())
    assert rule.mapping["warn"] == ["🙂", "#ff8800"]


def test_number_format(build):
    b = build()
    b._kind.setCurrentIndex(K_NUMBER)
    _select(b, "revenue")
    b._numfmt.setCurrentText("$,.0f")
    assert _valid(b.line()).number_spec == "$,.0f"


def test_hide_quotes_a_spaced_name(build):
    b = build()
    b._kind.setCurrentIndex(K_HIDE)
    _select(b, "gross margin")
    assert b.line() == 'hide "gross margin"'


class TestTooltipPage:
    def test_it_writes_a_tooltip_line(self, build):
        b = build()
        b._kind.setCurrentIndex(K_TIP)
        _select(b, "revenue")
        b._tip_by.setCurrentIndex(b._tip_by.findData("sla"))
        assert b.line() == "revenue tooltip sla"

    def test_no_note_column_writes_no_rule(self, build):
        """The one "another column" rule that cannot fall back to this
        one: a cell explaining itself is the value already on screen."""
        b = build()
        b._kind.setCurrentIndex(K_TIP)
        _select(b, "revenue")
        assert b.line() == ""

    def test_it_quotes_a_spaced_note_column(self, build):
        b = build()
        b._kind.setCurrentIndex(K_TIP)
        _select(b, "revenue")
        b._tip_by.setCurrentIndex(b._tip_by.findData("gross margin"))
        assert b.line() == 'revenue tooltip "gross margin"'

    def test_it_comes_back_to_its_own_page(self, build):
        b = build(parse_rules("revenue tooltip sla")[0])
        assert b._kind.currentIndex() == K_TIP
        assert b.line() == "revenue tooltip sla"


class TestShowColumnsPage:
    """`hide` says what to lose; `show` says what to keep, in the order it
    names them."""

    def test_it_writes_a_show_line(self, build):
        b = build()
        b._kind.setCurrentIndex(K_SHOW)
        _select(b, "revenue", "units")
        assert b.line() == "show revenue, units"

    def test_it_quotes_a_spaced_name_the_way_hide_does(self, build):
        b = build()
        b._kind.setCurrentIndex(K_SHOW)
        _select(b, "gross margin")
        assert b.line() == 'show "gross margin"'

    def test_naming_no_columns_writes_no_rule(self, build):
        """An empty keep-list means *every* column, so writing `show` on
        its own would be a rule that says the opposite of nothing."""
        b = build()
        b._kind.setCurrentIndex(K_SHOW)
        _select(b)
        assert b.line() == ""

    def test_the_typed_order_is_what_gets_written(self, build):
        """The list ticks in the table's own order, so the box below is how
        a different one is asked for — and the rule text has to follow it."""
        b = build()
        b._kind.setCurrentIndex(K_SHOW)
        _select(b)
        b._col_edit.setText("units, revenue")
        assert b.line() == "show units, revenue"

    def test_it_comes_back_to_its_own_page(self, build):
        b = build(parse_rules("show revenue, units")[0])
        assert b._kind.currentIndex() == K_SHOW
        assert b.line() == "show revenue, units"

    def test_hide_still_lands_on_the_hide_page(self, build):
        assert build(parse_rules("hide sla")[0])._kind.currentIndex() == K_HIDE


def test_builder_prefills_from_a_rule(build):
    rule = parse_rules("units icons check reverse")[0]
    b = build(rule)
    assert b._kind.currentIndex() == K_ICONS
    assert b._chosen_columns() == ["units"]
    assert b._iconset.currentData() == "check"
    assert b._icon_reverse.isChecked() is True
    assert b.line() == "units icons check reverse"


def test_builder_prefills_a_highlight(build):
    rule = parse_rules("status = fail => row red")[0]
    b = build(rule)
    assert b._op.currentData() == "=" and b._val1.text() == "fail"
    assert b._scope.currentIndex() == 1


class TestManager:
    @pytest.fixture
    def mgr(self, qtbot):
        text = ("revenue scale green\n# a note\n"
                "status = fail => row red\nbroken !\nhide sla")
        m = RuleManager(text, COLUMNS)
        qtbot.addWidget(m)
        m._text = text
        return m

    def test_lists_rules_notes_and_errors(self, mgr):
        kinds = [e[1].mode if e[1] else ("err" if e[2] else "note")
                 for e in mgr._entries]
        assert kinds == ["color_scale", "note", "highlight", "err", "hide"]

    def test_unchanged_round_trips_exactly(self, mgr):
        assert mgr.result_text() == mgr._text

    @pytest.mark.parametrize("line", [
        "show units, revenue",                      # they show in this order
        "revenue > 5 => bg red, only",
        "revenue > 5 => bg red, on groups",
        "total => bg red, height 40",
        "revenue scale green   # the big one",
        "  revenue   scale green",
        '"a, b", revenue bar blue',
    ])
    def test_ok_on_a_rule_only_looked_at_leaves_it_as_it_was(
            self, qtbot, monkeypatch, line):
        """The pages can't show all that a line may say. OK used to write
        back only what they could."""
        from PySide6.QtWidgets import QDialog
        assert parse_rules(line)
        m = RuleManager(f"# a note\n{line}", COLUMNS)
        qtbot.addWidget(m)
        seen = []
        monkeypatch.setattr(RuleBuilder, "exec", lambda self: (
            seen.append(self._preview.text()), QDialog.Accepted)[1])
        m._list.setCurrentRow(1)
        m._edit()
        assert m.result_text() == f"# a note\n{line}"
        assert seen == [line]                       # and it said so

    def test_a_change_is_written(self, qtbot, monkeypatch):
        from PySide6.QtWidgets import QDialog

        def tick(self):
            self._bold.setChecked(True)
            return QDialog.Accepted

        m = RuleManager("revenue > 5 => bg red", COLUMNS)
        qtbot.addWidget(m)
        monkeypatch.setattr(RuleBuilder, "exec", tick)
        m._list.setCurrentRow(0)
        m._edit()
        assert m.result_text() == "revenue > 5 => bg red, bold"

    def test_remove_a_rule(self, mgr):
        mgr._list.setCurrentRow(0)
        mgr._remove()
        assert "revenue scale green" not in mgr.result_text()
        assert "# a note" in mgr.result_text()      # note untouched

    def test_reorder(self, mgr):
        mgr._list.setCurrentRow(2)                  # the highlight
        mgr._move(-1)
        lines = mgr.result_text().splitlines()
        assert lines.index("status = fail => row red") < lines.index("# a note")

    def test_add_appends_a_line(self, mgr):
        mgr._entries.append(mgr._entry_for("units bar blue"))
        mgr._reload()
        assert mgr.result_text().splitlines()[-1] == "units bar blue"

    def test_edit_button_disabled_on_a_note(self, mgr):
        mgr._list.setCurrentRow(1)                  # the comment
        assert not mgr._edit_btn.isEnabled()


def _pick_other(box, name):
    box.setCurrentIndex([box.itemData(i) for i in range(box.count())].index(name))


def test_scale_by_another_column(build):
    b = build()
    b._kind.setCurrentIndex(K_SCALE)
    _select(b, "status")
    _pick_other(b._scale_by, "revenue")
    rule = _valid(b.line())
    assert rule.mode == "color_scale" and rule.columns == ["status"]
    assert rule.source == "revenue"


def test_data_bar_sized_by_another_column(build):
    b = build()
    b._kind.setCurrentIndex(K_BAR)
    _select(b, "status")
    _pick_other(b._bar_by, "units")
    assert _valid(b.line()).source == "units"


def test_icons_ranked_by_another_column(build):
    b = build()
    b._kind.setCurrentIndex(K_ICONS)
    _select(b, "status")
    _pick_other(b._icon_by, "revenue")
    b._icon_reverse.setChecked(True)
    rule = _valid(b.line())
    assert rule.source == "revenue" and rule.reverse is True


def test_highlight_tested_on_another_column(build):
    b = build()
    b._kind.setCurrentIndex(K_HIGHLIGHT)
    _select(b, "gross margin")
    _pick_other(b._hl_test, "revenue")
    b._op.setCurrentIndex(2)              # is less than
    b._val1.setText("0")
    rule = _valid(b.line())
    assert rule.mode == "highlight" and rule.columns == ["gross margin"]
    assert rule.source == "revenue" and rule.op == "<" and rule.value == 0


def test_by_clause_round_trips_through_the_builder(build):
    rule = parse_rules("units icons traffic by revenue")[0]
    b = build(rule)
    assert b._icon_by.currentData() == "revenue"
    assert b.line() == "units icons traffic by revenue"


def test_if_clause_round_trips_through_the_builder(build):
    rule = parse_rules("status if revenue < 0 => bg red")[0]
    b = build(rule)
    assert b._hl_test.currentData() == "revenue"
    assert _valid(b.line()).source == "revenue"


def test_column_pattern_typed_alongside_the_list(build):
    b = build()
    b._kind.setCurrentIndex(K_SCALE)
    _select(b, "revenue")
    b._col_edit.setText("Q?_*, units")
    rule = _valid(b.line())
    assert rule.mode == "color_scale"
    assert rule.columns == ["revenue", "Q?_*", "units"]


def test_builder_prefills_a_pattern_into_the_field(build):
    rule = parse_rules("20* bar blue")[0]
    b = build(rule)
    assert b._kind.currentIndex() == K_BAR
    assert b._col_edit.text() == "20*"
    assert b.line() == "20* bar blue"


def test_color_choice_presets_and_custom_hex(qtbot):
    cc = ColorChoice([("Red", "red", "#c00"), ("Blue", "blue", "#00c")])
    qtbot.addWidget(cc)
    cc.set_value("blue")
    assert cc.value() == "blue"
    cc.set_value("#ff8800")            # a hex it has no preset for
    assert cc.value() == "#ff8800"
    cc.set_value("red")
    assert cc.value() == "red"


def test_highlight_fill_accepts_a_custom_hex(build):
    rule = parse_rules("score >= 90 => bg #123456")[0]
    b = build(rule)
    assert b._fill.value() == "#123456"
    assert _valid(b.line()).bg == "#123456"


def test_manager_duplicate_copies_the_selected_rule(qtbot):
    m = RuleManager("revenue scale green\nunits bar blue", COLUMNS)
    qtbot.addWidget(m)
    m._list.setCurrentRow(0)
    m._duplicate()
    lines = m.result_text().splitlines()
    assert lines == ["revenue scale green", "revenue scale green", "units bar blue"]
    assert m._list.currentRow() == 1


def test_manager_duplicate_disabled_on_a_note(qtbot):
    m = RuleManager("# just a note", COLUMNS)
    qtbot.addWidget(m)
    m._list.setCurrentRow(0)
    assert not m._dup_btn.isEnabled()


@pytest.mark.parametrize("columns", [[], ["jan"]])
@pytest.mark.parametrize("name", [
    "a, b", 'size "in"', "it's", "'tis", "#1", "heading", "total", "group",
    "wrap", "20*"])
def test_a_column_of_any_name_comes_back(qtbot, columns, name):
    """Typed or loaded, whether the table has the column or not."""
    from flograph.core.table_format import quote_column
    for names in (columns, columns + [name]):
        rule = parse_rules(f"{quote_column(name)}, jan bar blue")[0]
        assert rule.columns == [name, "jan"]
        b = RuleBuilder(names, rule=rule)
        qtbot.addWidget(b)
        assert set(parse_rules(b.line())[0].columns) == {name, "jan"}


def test_typed_column_names(qtbot):
    b = RuleBuilder([])
    qtbot.addWidget(b)
    b._col_edit.setText(""" jan , "a, b",it's, 'size "in"', "x" y,, """)
    assert b._chosen_columns() == ["jan", "a, b", "it's", 'size "in"',
                                   '"x" y']


def test_free_text_columns_when_none_known(qtbot):
    b = RuleBuilder([])
    qtbot.addWidget(b)
    b._kind.setCurrentIndex(K_SCALE)
    b._col_edit.setText("a, b")
    assert b.line() == "a, b scale green"


class TestColumnLayoutPage:
    """One property per rule — the page's *Set* dropdown picks which."""

    def _page(self, build, prop):
        b = build()
        b._kind.setCurrentIndex(K_LAYOUT)
        _select(b, "revenue")
        _pick_other(b._layout_prop, prop)
        return b

    def test_a_fixed_width(self, build):
        b = self._page(build, "width")
        b._layout_width.setValue(160)
        assert b.line() == "revenue width 160"
        assert _valid(b.line()).width == 160

    def test_the_bottom_of_the_spin_box_means_auto(self, build):
        b = self._page(build, "width")
        b._layout_width.setValue(b._layout_width.minimum())
        assert b.line() == "revenue width auto"
        assert _valid(b.line()).width is None

    def test_an_alignment(self, build):
        b = self._page(build, "align")
        _pick_other(b._layout_align, "center")
        assert b.line() == "revenue align center"

    def test_a_header_label_is_quoted(self, build):
        """Unquoted, "Revenue (£m), net" would read as two column names."""
        b = self._page(build, "label")
        b._layout_label.setText("Revenue (£m), net")
        assert b.line() == 'revenue label "Revenue (£m), net"'
        assert _valid(b.line()).label == "Revenue (£m), net"

    def test_an_empty_label_produces_no_rule(self, build):
        assert self._page(build, "label").line() == ""

    def test_each_property_round_trips_through_the_builder(self, build):
        for line in ('revenue width 160', 'revenue align right',
                     'revenue label "Money"'):
            b = build(parse_rules(line)[0])
            assert b.line() == line

    def test_wrap_is_its_own_kind_and_names_no_columns(self, build):
        b = build()
        b._kind.setCurrentIndex(K_WRAP)
        assert b.line() == "wrap"
        assert _valid(b.line()).mode == "wrap"


class TestValueHidden:
    """The `only` tickbox on the scale, bar and icon pages."""

    def test_a_bar_only_rule_is_written(self, build):
        b = build()
        b._kind.setCurrentIndex(K_BAR)
        _select(b, "units")
        b._bar_only.setChecked(True)
        assert b.line() == "units bar blue only"
        assert _valid(b.line()).hide_value

    def test_an_icon_map_puts_only_before_the_mapping(self, build):
        """A trailing one would be read as the last pair's colour."""
        b = build()
        b._kind.setCurrentIndex(K_ICONS)                # Icons
        b._icon_style.setCurrentIndex(1)          # Map exact values to icons
        _select(b, "units")
        _pick_other(b._icon_by, "sla")
        b._map.item(0, 0).setText("breach")
        b._map.cellWidget(0, 1).setText("✗")
        b._icon_only.setChecked(True)
        assert b.line() == "units iconmap only sla: breach=✗"
        assert _valid(b.line()).hide_value

    def test_an_icon_map_can_show_every_matching_icon(self, build):
        b = build()
        b._kind.setCurrentIndex(K_ICONS)
        b._icon_style.setCurrentIndex(1)
        _select(b, "units")
        _pick_other(b._icon_by, "sla")
        b._map.item(0, 0).setText("*a*")
        b._map.cellWidget(0, 1).setText("✓")
        b._map_all.setChecked(True)
        assert b.line() == "units iconmap all sla: *a*=✓"
        rule = _valid(b.line())
        assert rule.map_all and rule.source == "sla"
        assert build(rule)._map_all.isChecked()

    def test_an_icon_map_can_set_the_gap_between_icons(self, build):
        b = build()
        b._kind.setCurrentIndex(K_ICONS)
        b._icon_style.setCurrentIndex(1)
        _select(b, "units")
        _pick_other(b._icon_by, "sla")
        b._map.item(0, 0).setText("*a*")
        b._map.cellWidget(0, 1).setText("✓")
        b._map_all.setChecked(True)
        b._map_gap.setValue(0)
        assert b.line() == "units iconmap all gap 0 sla: *a*=✓"
        rule = _valid(b.line())
        assert rule.mark_gap == 0
        assert build(rule)._map_gap.value() == 0

    def test_it_round_trips_through_the_builder(self, build):
        rule = parse_rules("score icons traffic only")[0]
        b = build(rule)
        assert b._icon_only.isChecked()
        assert b.line() == "score icons traffic only"

    def test_an_ordinary_rule_leaves_it_off(self, build):
        rule = parse_rules("units bar blue")[0]
        b = build(rule)
        assert not b._bar_only.isChecked()
        assert b.line() == "units bar blue"


# ---------------------------------------------------------------- T1: places
#
# The wizard's job here is only to emit a line the parser reads back the
# way the boxes were ticked. That is worth its own tests because the
# modifiers strip outward-in: a *leading* block reads `only place pill`
# and a *trailing* one reads `pill place only`, so the two orders are
# reversed and neither is guessable from the other.

def _set_place(box, token):
    box.setCurrentIndex(box.findData(token))


def test_a_highlight_can_place_its_icon_on_the_right(build):
    b = build()
    b._kind.setCurrentIndex(K_HIGHLIGHT)
    _select(b, "status")
    b._op.setCurrentIndex(b._op.findData("="))
    b._val1.setText("breach")
    b._hl_pill.setChecked(True)
    b._hl_badge.setText("OT")
    _set_place(b._hl_place, "right")
    rule = _valid(b.line())
    assert (rule.as_pill, rule.glyph, rule.glyph_where) == (True, "OT", "right")


def test_a_pill_with_no_text_wraps_the_value(build):
    b = build()
    b._kind.setCurrentIndex(K_HIGHLIGHT)
    _select(b, "status")
    b._op.setCurrentIndex(b._op.findData("="))
    b._val1.setText("breach")
    b._hl_pill.setChecked(True)
    rule = _valid(b.line())
    assert rule.as_pill is True and rule.glyph is None


def test_left_is_not_spelled_out(build):
    """The default place has an empty token, so the generated line stays
    as short as it was before there was anywhere else to put a mark."""
    b = build()
    b._kind.setCurrentIndex(K_HIGHLIGHT)
    _select(b, "status")
    b._op.setCurrentIndex(b._op.findData("="))
    b._val1.setText("breach")
    b._hl_pill.setChecked(True)
    assert " left" not in b.line()


def test_a_graduated_icon_set_carries_place_and_pill(build):
    b = build()
    b._kind.setCurrentIndex(K_ICONS)
    _select(b, "revenue")
    b._icon_style.setCurrentIndex(0)
    b._icon_pill.setChecked(True)
    _set_place(b._icon_place, "above")
    rule = _valid(b.line())
    assert (rule.mode, rule.as_pill, rule.glyph_where) == \
        ("icons", True, "above")


def test_and_still_does_with_a_by_clause_and_only(build):
    """The place and the pill sit before `by`, or the column name after it
    would swallow them."""
    b = build()
    b._kind.setCurrentIndex(K_ICONS)
    _select(b, "revenue")
    b._icon_style.setCurrentIndex(0)
    b._icon_pill.setChecked(True)
    _set_place(b._icon_place, "right")
    b._icon_only.setChecked(True)
    b._icon_by.setCurrentIndex(b._icon_by.findText("units"))
    rule = _valid(b.line())
    assert rule.source == "units"
    assert (rule.as_pill, rule.glyph_where, rule.hide_value) == \
        (True, "right", True)


def test_an_icon_map_carries_them_in_the_leading_block(build):
    b = build()
    b._kind.setCurrentIndex(K_ICONS)
    _select(b, "sla")
    b._icon_style.setCurrentIndex(1)
    b._map.item(0, 0).setText("breach")
    b._map.cellWidget(0, 1).setText("✗")
    b._map.cellWidget(0, 2).set_value("red")
    b._icon_pill.setChecked(True)
    _set_place(b._icon_place, "right")
    b._icon_only.setChecked(True)
    rule = _valid(b.line())
    assert (rule.as_pill, rule.glyph_where, rule.hide_value) == \
        (True, "right", True)
    assert rule.mapping


class TestAutoColourPage:
    """T4's page. It offers no value list on purpose — the categories are
    not known when the rule is written, which is the whole point of the
    rule. Anything typed here would be a `colormap` wearing another name."""

    def test_the_default_line_is_the_shortest_useful_one(self, build):
        b = build()
        b._kind.setCurrentIndex(K_AUTO)
        _select(b, "status")
        rule = _valid(b.line())
        assert rule.mode == "auto_color"
        assert (rule.as_pill, rule.ink_only) == (True, False)

    @pytest.mark.parametrize("shape,as_pill,ink", [
        ("", True, False), ("fill", False, False), ("text", False, True)])
    def test_each_shape_is_written_and_reads_back(self, build, shape,
                                                  as_pill, ink):
        b = build()
        b._kind.setCurrentIndex(K_AUTO)
        _select(b, "status")
        b._auto_shape.setCurrentIndex(b._auto_shape.findData(shape))
        rule = _valid(b.line())
        assert (rule.as_pill, rule.ink_only) == (as_pill, ink)

    def test_the_palette_is_named_in_the_line(self, build):
        b = build()
        b._kind.setCurrentIndex(K_AUTO)
        _select(b, "status")
        b._auto_palette.setCurrentIndex(b._auto_palette.findData("vivid"))
        assert _valid(b.line()).palette == "vivid"

    def test_the_shape_word_goes_before_the_by_clause(self, build):
        """Written after it, the column name the clause hands back would
        swallow it — the same trap the icon page has."""
        b = build()
        b._kind.setCurrentIndex(K_AUTO)
        _select(b, "status")
        b._auto_shape.setCurrentIndex(b._auto_shape.findData("fill"))
        b._auto_by.setCurrentIndex(b._auto_by.findText("units"))
        b._auto_only.setChecked(True)
        rule = _valid(b.line())
        assert rule.source == "units"
        assert (rule.as_pill, rule.hide_value) == (False, True)

    @pytest.mark.parametrize("line", [
        "status autocolour mixed",
        "status autocolour vivid fill",
        "status autocolour cool text",
        "status autocolour mixed by units",
        "status autocolour vivid fill by units only",
        "status autocolour earth text by units only",
    ])
    def test_every_line_the_page_can_write_loads_back_into_it(self, build,
                                                              line):
        rule = parse_rules(line)[0]
        b = build(rule)
        assert b._kind.currentIndex() == K_AUTO
        assert b.line() == line

    def test_the_palette_combo_is_taken_from_the_chart_palettes(self, build):
        from flograph.core.table_format import PALETTES
        b = build()
        offered = {b._auto_palette.itemData(i)
                   for i in range(b._auto_palette.count())}
        assert offered == set(PALETTES)


# ----------------------------------------------------- editing a rule twice
#
# The manager edits a rule by parsing its line, filling the builder from the
# Rule, and reading the line back out. So anything `_load` does not restore
# is not "left alone" — it is rebuilt from whatever the widgets happened to
# hold, and silently written back. That cost a rule its place ("on the
# right" came home on the left), a highlight its icon, and an icon set its
# pill, every single edit.
#
# One test over a table of lines rather than one per field: the property is
# that the round trip is the identity, and the next thing somebody adds to
# the builder is the next thing that will forget to restore itself.

ROUND_TRIPS = [
    # highlights: a fill, a pill, a pill with text and a place
    "status = breach => bg red",
    "status = breach => bg red, bold",
    'status = breach => pill red "OT" right',
    "status = breach => pill red",
    "status = breach => row red",
    "status = breach => row red, bold",
    "status = breach => bg red, height 40",
    # a highlight whose whole style is one glyph — no fill at all
    "status = breach => icon X",
    "status = breach => icon X green",
    "status = breach => icon X green right",
    "status = breach => icon X above",
    "status = breach => bg red, icon X green right",
    # the tests that read another column, and the wordier operators
    'status = breach if sla => bg red',
    "revenue between 10 20 => bg amber",
    "status contains fail => bg red",
    "status is empty => bg grey",
    # icon sets and icon maps carry the same two modifiers
    "revenue icons traffic",
    "revenue icons traffic reverse",
    "revenue icons traffic pill above",
    "revenue icons traffic right by units",
    "revenue icons traffic pill right by units only",
    "sla iconmap sla: ok=T green, breach=X red",
    "sla iconmap right sla: ok=T green",
    "sla iconmap only pill sla: ok=T green",
    # value patterns, and the quoting that turns one back into text
    "status = late* => bg red",
    "status != late* => bg red",
    'status = "10*" => bg red',
    "sla iconmap sla: A*=T green, B?=X red",
]


@pytest.mark.parametrize("line", ROUND_TRIPS)
def test_editing_a_rule_without_touching_it_changes_nothing(build, line):
    rule = parse_rules(line)[0]
    assert build(rule).line() == line


@pytest.mark.parametrize("line", ROUND_TRIPS)
def test_and_it_is_still_the_same_rule_after_two_edits(build, line):
    """Twice, because a field that comes back wrong on the first pass can
    still look stable on the second — the drift has already happened."""
    once = build(parse_rules(line)[0]).line()
    assert build(parse_rules(once)[0]).line() == line


def test_a_highlights_icon_survives_being_edited(build):
    """The reported symptom, named: 'on the right' had to be set again on
    every edit."""
    b = build(parse_rules("status = breach => icon X green right")[0])
    assert b._hl_icon.text() == "X"
    assert b._hl_icon_color.value() == "green"
    assert b._hl_place.currentData() == "right"


def test_an_icon_sets_pill_and_place_survive_being_edited(build):
    b = build(parse_rules("revenue icons traffic pill above")[0])
    assert b._icon_pill.isChecked() is True
    assert b._icon_place.currentData() == "above"


def test_a_pills_text_and_place_survive_being_edited(build):
    b = build(parse_rules('status = breach => pill red "OT" right')[0])
    assert b._hl_pill.isChecked() is True
    assert b._hl_badge.text() == "OT"
    assert b._hl_place.currentData() == "right"


class TestEmptyingAnAutoBox:
    """A width box whose lowest step reads "auto" goes back to it when the
    number is deleted. It used to put the old width straight back, so a
    spark's width could not be taken off once set."""

    @staticmethod
    def _clear(qtbot, box, typed=""):
        from PySide6.QtCore import Qt
        edit = box.lineEdit()
        qtbot.keyClick(edit, Qt.Key_A, Qt.ControlModifier)
        qtbot.keyClick(edit, Qt.Key_Backspace)
        if typed:
            qtbot.keyClicks(edit, typed)
        qtbot.keyClick(edit, Qt.Key_Return)

    def test_a_spark_width_deleted_is_auto(self, qtbot):
        b = RuleBuilder(COLUMNS + ["jan", "feb", "mar"], rule=parse_rules(
            "trend spark 90px from jan..mar")[0])
        qtbot.addWidget(b)
        assert "90px" in b.line()
        self._clear(qtbot, b._spark_width)
        assert b._spark_width.value() == b._spark_width.minimum()
        assert b._spark_width.text() == "auto"
        assert "px" not in b.line()
        _valid(b.line())

    def test_typing_the_word_is_auto_too(self, qtbot):
        b = RuleBuilder(COLUMNS + ["jan", "feb", "mar"], rule=parse_rules(
            "trend spark 90px from jan..mar")[0])
        qtbot.addWidget(b)
        self._clear(qtbot, b._spark_width, "au")
        assert b._spark_width.text() == "auto"
        assert "px" not in b.line()

    def test_a_number_still_types(self, qtbot):
        b = RuleBuilder(COLUMNS + ["jan", "feb", "mar"], rule=parse_rules(
            "trend spark from jan..mar")[0])
        qtbot.addWidget(b)
        self._clear(qtbot, b._spark_width, "120")
        assert b._spark_width.value() == 120
        assert "120px" in b.line()

    def test_a_column_width_deleted_is_auto(self, build, qtbot):
        b = build()
        self._clear(qtbot, b._layout_width)
        assert b._layout_width.value() == b._layout_width.minimum()


def test_a_highlight_icon_takes_a_size(build):
    b = build()
    b._kind.setCurrentIndex(K_HIGHLIGHT)
    _select(b, "status")
    b._op.setCurrentIndex(b._op.findData("="))
    b._val1.setText("breach")
    b._hl_icon.setText("✓")
    b._hl_icon_size.setValue(24)
    rule = _valid(b.line())
    assert (rule.glyph, rule.picture_size) == ("✓", 24)
    assert build(rule)._hl_icon_size.value() == 24


def test_an_icon_map_takes_a_size(build):
    b = build()
    b._kind.setCurrentIndex(K_ICONS)
    b._icon_style.setCurrentIndex(1)
    _select(b, "units")
    _pick_other(b._icon_by, "sla")
    b._map.item(0, 0).setText("*a*")
    b._map.cellWidget(0, 1).setText("✓")
    b._icon_size.setValue(20)
    assert b.line() == "units iconmap 20px sla: *a*=✓"
    assert build(_valid(b.line()))._icon_size.value() == 20


def test_an_icon_set_takes_a_size():
    rule = parse_rules("score icons traffic right 24px")[0]
    assert (rule.icon_set, rule.glyph_where, rule.picture_size) == (
        "traffic", "right", 24)


def test_an_icon_set_round_trips_its_size(build):
    rule = parse_rules("score icons traffic 24px")[0]
    b = build(rule)
    assert b._icon_size.value() == 24
    assert b.line() == "score icons traffic 24px"


def test_no_size_writes_none(build):
    rule = parse_rules("score icons traffic")[0]
    assert build(rule).line() == "score icons traffic"
