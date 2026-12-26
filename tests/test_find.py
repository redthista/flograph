"""What Find (Ctrl+F) looks in, what it leaves out, and in what order it
lists what it found. No window: the bar itself is in test_find_canvas."""
import base64
import sys
import uuid

import pytest

from flograph import secrets
from flograph.core import Frame, Graph, NodeRegistry, Page, search
from flograph.core.graph import Shape
from flograph.core.search import (
    CODE, COLUMN, FILE, NAME, SETTING, TEXT, Index, find)
from flograph.engine.cache import OutputCache

OWN_CODE = '''NODE = {"label": "Tidy", "category": "Scripting", "version": "1.0",
        "inputs": [("table", "dataframe")],
        "outputs": [("table", "dataframe")]}
PARAMS = []


def run(ctx, table):
    df = table.copy()
    df["net"] = df["unit price"] * 0.8
    return {"table": df}
'''


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def flow(registry):
    return Flow(registry)


class Flow:
    """A flow to look in, put together a line at a time."""

    def __init__(self, registry):
        self.registry = registry
        self.graph = Graph()
        self.results = OutputCache()

    def step(self, kind, label=None, **params):
        node = self.registry.instantiate(f"flograph.{kind}")
        assert set(params) <= {spec.name for spec in node.spec.params}
        node.params.update(params)
        node.label_override = label
        return self.graph.add_node(node)

    def result(self, node, *columns, port=None):
        import pandas as pd
        self.results.set(node.id, {
            port or node.spec.outputs[0].name:
                pd.DataFrame({column: [1] for column in columns})}, 0.1)

    def wire(self, above, below, port=None):
        self.graph.connect(above.id, above.spec.outputs[0].name,
                           below.id, port or below.spec.inputs[0].name)

    def index(self):
        index = Index(self.graph, self.results)
        while not index.read_on():
            pass
        return index

    def find(self, typed, kind=None):
        """`[(place id, kind, label, text), ...]`, the best match of each."""
        hits, _counts = find(self.index().entries, typed, kind)
        return [(hit.place[1], hit.entries[0].kind, hit.entries[0].label,
                 hit.entries[0].text) for hit in hits]

    def ids(self, typed, kind=None):
        return [row[0] for row in self.find(typed, kind)]


class TestWhatIsLookedIn:
    def test_a_setting_is_found_by_its_value(self, flow):
        node = flow.step("transform.filter_rows", column="unit price")
        assert flow.find("Unit Price") == [
            (node.id, SETTING, "Column", "unit price")]

    def test_a_setting_left_as_it_came_is_not(self, flow):
        node = flow.step("transform.filter_rows")
        assert node.params["match"]             # setup: it does have a value
        assert flow.ids(node.params["match"], SETTING) == []

    def test_a_number_and_a_date_are_found_and_a_tick_is_not(self, flow):
        slider = flow.step("input.slider", value=37.5, show_reset=False)
        date = flow.step("input.date", value="2026-03-04")
        assert flow.ids("37.5") == [slider.id]
        assert flow.ids("2026-03") == [date.id]
        assert flow.ids("false") == []

    def test_a_path_is_found_whichever_way_its_slashes_go(self, flow):
        node = flow.step("io.read_csv", path="C:/data/2026/sales.csv")
        other = flow.step("io.write_csv", path="C:\\data\\out\\sales.csv")
        assert flow.ids("C:\\data\\2026\\sales.csv") == [node.id]
        # Copy as Path in Explorer puts it in quotes
        assert flow.ids('"C:\\data\\2026\\sales.csv"') == [node.id]
        assert flow.ids("data/out") == [other.id]

    def test_a_variable_is_found_where_it_is_made_and_where_it_is_used(
            self, flow):
        made = flow.step("util.variables", assignments="cutoff = 20")
        used = flow.step("transform.filter_rows", query="qty > ${cutoff}")
        bound = flow.step("input.slider", value="${cutoff}")
        named = flow.step("input.slider", variable="cutoff")
        assert set(flow.ids("cutoff")) == {
            made.id, used.id, bound.id, named.id}
        assert set(flow.ids("${cutoff}")) == {used.id, bound.id}

    def test_a_setting_that_picks_a_step_or_a_page_is_found_by_its_name(
            self, flow):
        goto = flow.step("util.goto_from", label="Clean orders")
        come = flow.step("util.goto_from", source=goto.id)
        flow.graph.add_page(Page(id="p1", title="Month end"))
        button = flow.step("util.action_button", page="p1")
        assert (come.id, SETTING, "Goto", "Clean orders") \
            in flow.find("clean orders", SETTING)
        assert flow.ids("month end", SETTING) == [button.id]
        assert flow.ids(goto.id) == []

    def test_the_cells_of_a_table_are_not_looked_in(self, flow):
        flow.step("io.table", data='{"columns": ["Name"], "x": "Zanzibar"}')
        assert flow.ids("zanzibar") == []

    def test_a_setting_that_is_not_showing_counts_and_says_so(self, flow):
        node = flow.step("transform.filter_rows", match="is blank",
                         value="old 2025")
        shown = flow.step("transform.filter_rows", value="old 2025")
        hits, _ = find(flow.index().entries, "old 2025")
        assert [hit.place[1] for hit in hits] == [shown.id, node.id]
        assert [hit.entries[0].shown for hit in hits] == [True, False]
        assert hits[1].entries[0].param == "value"

    def test_own_code_is_looked_in_and_flographs_is_not(self, flow):
        own = flow.step("transform.sort")
        flow.step("transform.sort")
        flow.graph.set_code(own.id, OWN_CODE)
        assert flow.ids("unit price") == [own.id]
        assert flow.ids("def run") == [own.id]
        (_, kind, label, text), = flow.find("unit price")
        assert (kind, label) == (CODE, "Code")
        number, _, line = search.line_at(text, text.index("unit price"))
        assert (number, line) == (9, '    df["net"] = df["unit price"] * 0.8')

    def test_the_code_of_a_node_pack_is_not_the_users_own(self, flow):
        node = flow.step("transform.sort")
        node.spec = search_spec(node.spec, "pack.pictures.crop")
        assert flow.ids("def run") == []
        node.spec = search_spec(node.spec, "user.crop")
        assert flow.ids("def run") == [node.id]

    def test_notes_shapes_descriptions_and_reports(self, flow):
        note = flow.step("util.note", text="Ask Priya about returns")
        card = flow.step("viz.report_card", text="# Returns\nby region")
        dot = flow.step("util.reroute")
        dot.description = "the returns go this way"
        flow.graph.add_shape(Shape(id="s1", text="returns here"))
        flow.graph.add_page(Page(id="r1", title="Monthly", kind="report",
                                 body="All returns\n"))
        found = flow.find("returns")
        assert {row[0]: row[2] for row in found} == {
            note.id: "Markdown", card.id: "Report text", dot.id: "Description",
            "s1": "Text", "r1": "Report text"}
        assert {row[1] for row in found} == {TEXT}

    def test_names_of_frames_and_pages(self, flow):
        flow.graph.add_frame(Frame(id="f1", title="Month end"))
        for kind in ("dashboard", "report", "canvas"):
            flow.graph.add_page(Page(id=kind, title=f"Month {kind}",
                                     kind=kind))
        assert {row[0]: row[2] for row in flow.find("month")} == {
            "f1": "Frame", "dashboard": "Dashboard page",
            "report": "Report page", "canvas": "Canvas tab"}

    def test_a_pasted_picture_is_cut_out(self, flow):
        picture = base64.b64encode(bytes(range(256)) * 40).decode()
        flow.graph.add_page(Page(
            id="r1", title="Report", kind="report",
            body=f"before\n![x](data:image/png;base64,{picture})\nafter"))
        assert flow.ids(picture[80:90]) == []
        assert flow.ids("before") == flow.ids("after") == ["r1"]
        assert all(len(e.text) < 100 for e in flow.index().entries)


def search_spec(spec, type_id):
    from dataclasses import replace
    return replace(spec, type_id=type_id, builtin=False)


class TestColumns:
    def test_a_column_is_listed_where_it_first_appears(self, flow):
        read = flow.step("io.read_csv")
        sort = flow.step("transform.sort")
        rename = flow.step("transform.rename_columns")
        flow.wire(read, sort)
        flow.wire(sort, rename)
        flow.result(read, "region", "price")
        flow.result(sort, "region", "price")
        flow.result(rename, "region", "unit price")
        assert flow.find("region") == [
            (read.id, COLUMN, "New column", "region")]
        assert [row[0] for row in flow.find("price")] == [read.id, rename.id]

    def test_a_heading_that_reads_the_same_is_not_a_new_one(self, flow):
        read, sort = flow.step("io.read_csv"), flow.step("transform.sort")
        flow.wire(read, sort)
        flow.result(read, "unit  price ")
        flow.result(sort, "unit price")
        assert flow.find("unit price") == [
            (read.id, COLUMN, "New column", "unit price")]

    def test_with_an_input_that_is_not_known_it_does_not_say_new(self, flow):
        read, sort = flow.step("io.read_csv"), flow.step("transform.sort")
        flow.wire(read, sort)
        flow.result(sort, "margin")
        assert flow.find("margin") == [
            (sort.id, COLUMN, "Column in its result", "margin")]
        assert flow.index().no_result == 1

    def test_a_number_coming_in_is_no_table_to_wait_for(self, flow):
        slider = flow.step("input.slider")
        own = flow.step("scripting.python_script")
        flow.wire(slider, own)
        flow.result(own, "margin")
        assert flow.find("margin")[0][2] == "New column"
        assert flow.index().no_result == 0

    def test_an_order_wire_and_a_variable_bring_no_columns(self, flow):
        first, then = flow.step("io.read_csv"), flow.step("io.read_csv")
        flow.graph.connect(first.id, "flow", then.id, "flow")
        flow.step("util.variables", assignments="folder = C:/data")
        flow.graph.set_param(then.id, "path", "${folder}/sales.csv")
        assert len(flow.graph.in_connections(then.id)) == 2     # setup
        flow.result(then, "margin")
        assert flow.find("margin")[0][2] == "New column"

    def test_a_result_on_disk_is_not_read_for_it(self, flow):
        read, old = flow.step("io.read_csv"), flow.step("io.read_csv")
        loaded = []
        flow.results.set_loader(lambda entry: loaded.append(entry) or {})
        flow.results.register_spilled(
            read.id, "there.flograph", 0.1, port_names=("table",),
            column_names={"table": ("margin",)})
        # saved before columns were noted down
        flow.results.register_spilled(old.id, "there.flograph", 0.1)
        assert flow.ids("margin") == [read.id]
        assert flow.index().no_result == 1
        assert not loaded
        assert not flow.results.get(read.id).resident

    def test_the_file_a_step_read_is_found_by_its_real_path(self, flow):
        node = flow.step("io.read_csv", path="${folder}/sales.csv")
        same = flow.step("io.read_csv", path="C:\\data\\sales.csv")
        for each in (node, same):
            flow.results.reads[each.id] = {"when": 1.0, "reads": [
                {"kind": "file", "path": "C:/data/sales.csv", "sig": [1, 1]},
                {"kind": "clock", "path": "day", "sig": [1]}]}
        # once for a path that is in the setting already
        assert flow.find("c:/data/sales.csv") == [
            (same.id, SETTING, "CSV file", "C:\\data\\sales.csv"),
            (node.id, FILE, "Read", "C:/data/sales.csv")]
        assert flow.ids("day", FILE) == []


class TestOrder:
    def test_names_come_first_and_a_type_name_after_them(self, flow):
        value = flow.step("transform.filter_rows", "Tidy", column="sort by")
        by_type = flow.step("transform.sort", "Newest on top")
        by_name = flow.step("transform.filter_rows", "Sort")
        assert flow.ids("sort") == [by_name.id, by_type.id, value.id]

    def test_beginnings_of_words_find_a_name(self, flow):
        node = flow.step("transform.filter_rows")
        flow.step("util.note", text="from Africa")
        assert flow.ids("fr")[0] == flow.ids("filro")[0] == node.id

    def test_letters_scattered_over_a_name_come_last(self, flow):
        """"net" is in Convert Types only in that its letters are there. It is
        still found, but not ahead of the column really called net."""
        convert = flow.step("transform.convert_types")
        node = flow.step("transform.sort", by="net")
        assert flow.ids("net") == [node.id, convert.id]
        assert flow.ids("cvtyp") == [convert.id]

    def test_a_whole_word_comes_before_part_of_one(self, flow):
        part = flow.step("transform.sort", by="width")
        whole = flow.step("transform.sort", by="customer id")
        assert flow.ids("id", SETTING) == [whole.id, part.id]

    def test_then_it_goes_downstream(self, flow):
        last, first = (flow.step("transform.sort", by="qty")
                       for _ in range(2))
        flow.wire(first, last)
        assert flow.ids("qty") == [first.id, last.id]

    def test_a_step_is_one_row_with_all_that_matches(self, flow):
        node = flow.step("transform.filter_rows", "Price check",
                         column="price", conditions="price > 1\nprice < 9")
        hits, counts = find(flow.index().entries, "price")
        assert [hit.place for hit in hits] == [("node", node.id)]
        assert [(e.kind, e.label) for e in hits[0].entries] == [
            (NAME, "Filter Rows"), (SETTING, "Column"),
            (SETTING, "Conditions")]
        assert counts == {None: 1, NAME: 1, SETTING: 1}

    def test_the_counts_stay_when_one_kind_is_chosen(self, flow):
        node = flow.step("transform.filter_rows", "Price check",
                         column="price")
        flow.step("util.note", text="price list")
        hits, counts = find(flow.index().entries, "price", SETTING)
        assert [(hit.place[1], len(hit.entries)) for hit in hits] == [
            (node.id, 1)]
        assert counts == {None: 2, NAME: 1, SETTING: 1, TEXT: 1}

    def test_nothing_typed_is_every_step_by_name(self, flow):
        for label in ("Zebra", "apple", "Mango"):
            flow.step("util.constant", label)
        flow.graph.add_frame(Frame(id="f1", title="Boxes"))
        hits, counts = find(flow.index().entries, "  ")
        assert [hit.entries[0].text for hit in hits] == [
            "apple", "Mango", "Zebra"]
        assert not counts


def test_a_text_is_searched_letter_for_letter():
    """A position in what is searched has to be one in what is shown."""
    every = "".join(chr(n) for n in range(sys.maxunicode + 1)
                    if not 0xD800 <= n < 0xE000)
    assert len(search.folded(every)) == len(every)
    assert search.folded("ΟΔΟΣ") == search.folded("οδος")


# ------------------------------------------------------------------ secrets

# in two pieces, so that nobody's scanner takes it for a real one
KEY = "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789"

#: What is typed where, and the secret in it that must not be found.
SECRETS = [
    ("connect.sql_query",
     {"url": "postgresql://report:Tr0ub4dor&3x@db.example.test/sales"},
     "Tr0ub4dor&3x"),
    ("connect.http_request",
     {"url": "https://api.example.test/v1?api_key=Zx81kQ7plm09sTTy"},
     "Zx81kQ7plm09sTTy"),
    ("connect.http_request", {"headers": f"Authorization: Bearer {KEY}"},
     KEY),
    ("connect.http_request", {"headers": "X-API-Key: abc123def456"},
     "abc123def456"),
    ("connect.http_request",
     {"auth": "bearer", "auth_token": "correct-horse-9"}, "correct-horse-9"),
    ("util.variables", {"assignments": "rate = 2\ndb_password = Sw0rd-77x"},
     "Sw0rd-77x"),
    ("automation.notify", {"smtp_password": "invoices"}, "invoices"),
    ("io.read_pdf", {"password": "summer24"}, "summer24"),
    ("util.note", {"text": "the password is summer2024"}, "summer2024"),
    # What the box itself shows as dots, though it may be an ordinary word
    ("input.text", {"mask": True, "value": "tulip meadow"}, "tulip meadow"),
    ("input.user_form",
     {"fields": "name|text|Name|Ann\nplace|password*|Born in|Ambleside"},
     "Ambleside"),
    ("input.user_form",
     {"fields": 'place|Password|"Born | in"|"the ""Lakes"""|'},
     'the ""Lakes""'),
]


def everything(index):
    return "\n".join(part for entry in index.entries
                     for part in (entry.label, entry.text, entry.low,
                                  entry.param))


def assert_not_in(index, secret):
    held = everything(index)
    assert secret not in held
    assert search.folded(secret) not in held
    for typed in (secret, secret[:6], secret[-6:]):
        assert find(index.entries, typed)[0] == []


class TestSecrets:
    @pytest.mark.parametrize("kind, params, secret", SECRETS)
    def test_a_secret_is_not_shown_and_not_found(self, flow, kind, params,
                                                 secret):
        flow.step(kind, **params)
        assert_not_in(flow.index(), secret)

    def test_one_that_is_known_is_hidden_wherever_it_stands(self, flow):
        secret = "Tr0ub4dor&3x"
        flow.graph.env = {"DB_PASSWORD": "Sw0rdfish-77x", "REGION": "North"}
        flow.step("connect.sql_query",
                  url=f"postgresql://report:{secret}@db.example.test/sales")
        for each in (secret, "Sw0rdfish-77x"):
            told = f"use {each} for it"
            named = flow.step("util.note", f"Login {each}", text=told)
            named.description = told
            flow.graph.add_frame(Frame(id=f"f{each}", title=told))
            flow.graph.add_shape(Shape(id=f"s{each}", text=told))
            flow.graph.add_page(Page(id=f"p{each}", title=told,
                                     kind="report", body=told))
            own = flow.step("transform.sort", by=told)
            flow.graph.set_code(own.id, OWN_CODE + f"# {told}\n")
            flow.result(own, each)
            flow.results.reads[own.id] = {"when": 1.0, "reads": [
                {"kind": "file", "path": f"C:/{each}/a.csv", "sig": [1, 1]}]}
        index = flow.index()
        known = secrets.typed(flow.graph) | secrets.values(flow.graph)
        assert known >= {secret, "Sw0rdfish-77x"}       # setup
        for each in known:
            assert_not_in(index, each)
        assert "North" not in everything(index)     # nor what .env holds

    def test_only_names_are_there_before_the_secrets_are_known(self, flow):
        """A big flow is read over many turns, and can be searched during."""
        for kind, params, _ in SECRETS:
            flow.step(kind, **params)
        index = Index(flow.graph, flow.results)
        while not index.read_on(lambda: True):
            for _, _, secret in SECRETS:
                assert secret not in everything(index)

    def test_where_the_key_is_can_be_found(self, flow):
        """`${env:NAME}` in a password box is not the password."""
        node = flow.step("connect.http_request", auth="bearer",
                         auth_token="${env:ORDERS_TOKEN}")
        assert flow.ids("orders_token") == [node.id]

    def test_a_box_that_hides_nothing_is_looked_in(self, flow):
        text = flow.step("input.text", value="tulip meadow")
        pin = flow.step("input.text", mask=True, value="${env:DOOR_PIN}",
                        caption="Front door")
        form = flow.step("input.user_form", fields=(
            "town|text|Town|Ambleside\ncode|password|Code|${env:DOOR_PIN}\n"
            "born|password|Born in|Kendal"))
        assert flow.ids("tulip") == [text.id]
        assert flow.ids("front door") == [pin.id]
        assert flow.ids("door_pin") == [pin.id, form.id]
        assert flow.ids("ambleside") == flow.ids("born in") == [form.id]
        assert flow.ids("kendal") == []

    def test_what_stands_for_a_secret_is_shown_and_not_found(self, flow):
        flow.step("util.variables", assignments="db_password = Sw0rd-77x")
        entry, = [e for e in flow.index().entries if e.kind == SETTING]
        assert "<hidden " in entry.text
        assert flow.ids("hidden") == []
        assert len(entry.low) == len(entry.text)

    def test_no_password_box_of_any_step_gets_in(self, flow, registry):
        """Of steps to come as well: whatever flograph itself takes for a
        password box is filled in, and looked for in all there is."""
        secret, boxes = "Kj83hsQ9zz-4tyu", 0
        for spec in registry.all():
            node = registry.instantiate(spec.type_id)
            for param in spec.params:
                if secrets._is_password(param):
                    node.params[param.name] = secret
                    boxes += 1
            flow.graph.add_node(node)
        assert boxes > 10
        assert_not_in(flow.index(), secret)


# ----------------------------------------------------- a small piece at a time

def test_reading_a_flow_is_cut_into_small_pieces(flow, monkeypatch):
    """What one turn of the window waits for: one script, one long text, or
    one step's settings. Counted, not timed."""
    def fresh(n):       # nothing `secrets` can remember from another test
        return f"{n} {uuid.uuid4().hex} "

    for n in range(12):
        own = flow.step("transform.sort", by=fresh(n))
        flow.graph.set_code(own.id, OWN_CODE + f"# {fresh(n)}\n")
        flow.step("util.note", text=fresh(n) + "word " * 1000)
        flow.step("io.table", data=f'{{"token": "{fresh(n)}"}}' + " " * 4000)
    looked_through = set()
    lowered = secrets._lowered
    monkeypatch.setattr(secrets, "_lowered", lambda text: (
        looked_through.add(text), lowered(text))[1])

    index = Index(flow.graph, flow.results)
    work = []
    done = False
    while not done:
        looked_through.clear()
        done = index.read_on(lambda: True)
        work.append(sum(map(len, looked_through)))
    assert sum(work) > 12 * 9000        # setup: it was all new
    assert max(work) < 5200             # the longest single text, and change


def test_a_place_in_a_report_is_found_in_its_own_text(flow):
    """The list has a report without its passwords and pictures, so a place
    in that text is somewhere else in the report."""
    picture = base64.b64encode(bytes(range(256)) * 40).decode()
    body = (f"![x](data:image/png;base64,{picture})\n"
            "password: Tr0ub4dor-margin-3x\n\nThe margin rose.\n")
    flow.graph.add_page(Page(id="r1", kind="report", body=body))
    entry, = [e for e in flow.index().entries if e.kind == TEXT]
    assert "Tr0ub4dor" not in entry.text        # setup
    at = search.place_in(body, entry, entry.low.index("margin"))
    assert body[at:].startswith("margin rose")
    assert search.place_in("quite another text", entry,
                           entry.low.index("rose")) == -1
