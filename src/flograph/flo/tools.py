"""What the Flo Assistant can do to a flow, as tools a model calls.

Two rules shape everything here:

- **Every change is an undo command**, the same ones a click makes
  (`ui.commands`), pushed inside one macro per assistant turn — so a turn
  is one Ctrl+Z, and the canvas, dirtying, caching and saving all behave
  exactly as if you had done it by hand.
- **Every result goes out through the Disclosure.** Node params, labels,
  status messages and output descriptions pass `scrub()` / `describe()`,
  so the level in force is what the model sees. A tool that would need more
  than the level allows is not offered at all (`specs()`). What the model
  sends back may hold the marks the Disclosure left in place of something —
  `<hidden>` for a password, `<column>` for a hidden name — and one of those
  is never stored: `_real` puts back what it stands for, or refuses.

A model refers to nodes by short handles (`n1`, `n2`) rather than the 32-
character ids, which cost tokens and confuse small models; the handles
stay stable for the life of the Toolbox (one chat).

Mistakes come back as `{"error": ...}` naming what *would* be valid — the
ports a node has, the params a type takes, the options a choice allows —
so the model can correct itself on the next step instead of guessing.
"""
from __future__ import annotations

import inspect
import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from ..core import ai_disclosure as disc
from ..core.ai_disclosure import Disclosure
from ..core.datatypes import can_connect
from ..core.find_node import FAR, NAME_BEGINS, NEAR, WORD
from ..core.graph import Graph, GraphError
from ..core.params import PARAM_TYPES
from ..core.ports import PortType, is_flow
from ..core.script import NodeScriptError, UnreadableSpec, parse_spec, read_spec
from ..llm.toolcall import ToolCall, ToolSpec
from ..secrets import (
    count_marks, in_dots, only_refers, put_back, typed, values, without_dotted,
)
from ..sources import tracks

ADVISE, PROPOSE, ACT = "advise", "propose", "act"
# the levels that change the flow: Propose makes the same changes as Act,
# held as a proposal the user keeps or discards (Graph.proposed_*)
CHANGES = (PROPOSE, ACT)
MAX_DESCRIBED_NODES = 150
_X_STEP, _Y_STEP = 280.0, 160.0


def _schema(properties: dict, required: tuple = ()) -> dict:
    out = {"type": "object", "properties": properties}
    if required:
        out["required"] = list(required)
    return out


_NODE = {"type": "string", "description": "a node handle, e.g. n3"}

_READ_TOOLS = [
    ToolSpec("describe_flow",
             "The flow as it stands: every node with its handle, type, label, "
             "changed settings, run status, and which node feeds each input.",
             _schema({})),
    ToolSpec("get_node",
             "One node in full: all its settings with their types and choices, "
             "its inputs and outputs, what is wired to it, and its last error.",
             _schema({"node": _NODE}, ("node",))),
    ToolSpec("find_node_types",
             "Search the node library by what you want to do ('bar chart', "
             "'read excel', 'group by'). Returns type ids to use with add_node.",
             _schema({"query": {"type": "string"}}, ("query",))),
    ToolSpec("get_node_type",
             "A node type's inputs, outputs, settings (with defaults and "
             "choices) and documentation — read it before add_node.",
             _schema({"type_id": {"type": "string"}}, ("type_id",))),
    ToolSpec("get_node_code",
             "A node's Python code, as its code editor shows it. Read it "
             "before write_node_code changes it.",
             _schema({"node": _NODE}, ("node",))),
]

_PAGE = {"type": "string", "description": "a page handle, e.g. p2, or its title"}
_NODES = {"type": "array", "items": _NODE}

_PAGE_READ = ToolSpec(
    "get_page",
    "One page in full: a dashboard's tiles (which node each shows), or a "
    "report's markdown and the nodes its ![[...]] embeds show. css: true "
    "also brings a report's CSS — read it before changing its look.",
    _schema({"page": _PAGE, "css": {"type": "boolean"}}, ("page",)))

_CHART_VARS = (
    "Live charts on the page take their colours from CSS variables: "
    "--fg-chart-paper, --fg-chart-plot, --fg-chart-ink, --fg-chart-grid, "
    "--fg-chart-font. Live tables are .flograph-table. Qt writes inline "
    "styles, so rules that must win need !important.")

# what goes after the bars of an embed — core.report.EMBED_OPTIONS and
# EMBED_FLAGS, said in words; the model can't use a flag it was never told of
_EMBED_HELP = (
    "Options go after bars: height=300 (points), width=50% or 280, "
    "ratio=16:9, scale=2, rows=20 (a table), radius=8. Flags are bare "
    "words: live — in the Web preview and the saved web page the real chart "
    "(hover, zoom, legend clicks) or a table that sorts and folds, instead "
    "of a picture; this is what 'interactive' or 'live' charts means — "
    "search — a live table with a search box — and fit — shrink to the "
    "space left on a printed page. E.g. ![[n3|live|height=400]].")

_PAGE_WRITES = [
    ToolSpec("add_page",
             "Make a page. A dashboard lays out tiles of the given nodes in a "
             "grid; only nodes that show something (charts, tables, KPIs, "
             "slicers, controls, buttons, notes…) can be tiles. A report is "
             "markdown: embed a node's output with ![[n3]] (its handle; it "
             "becomes the node's label). Give a report nodes and no markdown "
             "and each node is embedded under the title. " + _EMBED_HELP,
             _schema({"kind": {"type": "string", "enum": ["dashboard", "report"]},
                      "title": {"type": "string"},
                      "nodes": _NODES,
                      "markdown": {"type": "string",
                                   "description": "report pages only"}},
                     ("kind", "title"))),
    ToolSpec("add_tiles",
             "Add tiles of nodes to a dashboard page, below what is there.",
             _schema({"page": _PAGE, "nodes": _NODES}, ("page", "nodes"))),
    ToolSpec("remove_tiles",
             "Take the tiles of nodes off a dashboard page (the nodes stay).",
             _schema({"page": _PAGE, "nodes": _NODES}, ("page", "nodes"))),
    ToolSpec("write_report",
             "Set a report page's markdown, or add to its end with append. "
             "Embed a node's output with ![[n3]]. " + _EMBED_HELP + " "
             "Link to another page with "
             "[words](page:p4) — its handle, never a bare (p4). A '# ' "
             "heading starts a section, which the web layout can show on "
             "its own (set_report_layout).",
             _schema({"page": _PAGE, "markdown": {"type": "string"},
                      "append": {"type": "boolean"}}, ("page", "markdown"))),
    ToolSpec("write_report_css",
             "Set a report page's CSS — its whole look in the Web preview "
             "and the saved web page — or add rules to its end with append. "
             "For a look of your own, or to change the one it has. "
             + _CHART_VARS,
             _schema({"page": _PAGE, "css": {"type": "string"},
                      "append": {"type": "boolean"}}, ("page", "css"))),
    ToolSpec("set_report_layout",
             "How a report reads in the Web preview and saved web page. "
             "navigation: none, sidebar (its headings down the left), topbar "
             "(its '# ' sections across the top) or both. one_at_a_time: "
             "show one '# ' section at a time, picked from the navigation — "
             "\"its own page when clicked\" without a separate page. "
             "pager: Previous / Next links under each section.",
             _schema({"page": _PAGE,
                      "navigation": {"type": "string", "enum": [
                          "none", "sidebar", "topbar", "both"]},
                      "one_at_a_time": {"type": "boolean"},
                      "pager": {"type": "boolean"}}, ("page",))),
    ToolSpec("rename_page",
             "Give a page a new title.",
             _schema({"page": _PAGE, "title": {"type": "string"}},
                     ("page", "title"))),
    ToolSpec("delete_page",
             "Delete a page and its tiles (the nodes stay). Only when asked.",
             _schema({"page": _PAGE}, ("page",))),
]

_STYLE_TOOL = ToolSpec(
    "set_report_style",
    "Give a report page a look: one of the starter themes or the user's "
    "saved CSS snippets (\"Saved: …\"), by name, or none for the plain "
    "page. It replaces the page's CSS; extra_css is added after it for any "
    "change of your own. Shows in the Web preview and the saved web page.",
    _schema({"page": _PAGE,
             "style": {"type": "string"},
             "extra_css": {"type": "string"}}, ("page", "style")))

_OUTPUT_TOOL = ToolSpec(
    "get_output",
    "What a node last produced: for a table its row count and columns with "
    "their types{profile}. {rows} Empty if the node has not run.",
    _schema({"node": _NODE,
             "port": {"type": "string", "description": "output name; "
                      "optional — the first table output is used"}}, ("node",)))

_ROWS_TOOL = ToolSpec(
    "get_rows",
    "Rows of a table a node produced — the user chose to share their data. "
    "Up to 200 at a time; page with start.",
    _schema({"node": _NODE,
             "port": {"type": "string", "description": "output name; "
                      "optional — the first table output is used"},
             "start": {"type": "integer", "description": "first row, from 0"},
             "count": {"type": "integer", "description": "how many, up to 200"}},
            ("node",)))

_RUN_TOOL = ToolSpec(
    "run_nodes",
    "Run nodes on this PC, with whatever feeds them, and wait for them. "
    "Returns each node's status and error, and for each output what "
    "get_output would show. Use it to check a change works, or to see the "
    "columns of something that has not run yet. Running a node does what "
    "the node does — a writer writes its file — so run only what you need.",
    _schema({"nodes": {"type": "array", "items": _NODE}}, ("nodes",)))

# The script rules a model gets wrong without being told (Haiku took four
# tries to learn them from errors, resending the whole script each time) —
# built from the same tables the check uses, so they cannot drift from it.
_SCRIPT_RULES = (
    "The script: NODE = {\"label\": ..., \"category\": ..., \"version\": "
    "\"1.0\", \"inputs\": [(\"name\", type) or (\"name\", type, "
    "{\"optional\": True})], \"outputs\": [(\"name\", type)]} with type one "
    "of " + ", ".join(t.value for t in PortType if t is not PortType.FLOW)
    + ". PARAMS = [dicts: {\"name\": ..., \"type\": ..., \"default\": ..., "
    "\"label\": ...}] with type one of " + ", ".join(sorted(PARAM_TYPES))
    + "; a choice needs \"options\": [...]; int/float take \"min\"/\"max\"; "
    "{\"visible_when\": {\"other_param\": [\"value\"]}} shows a param only "
    "for those values of another. NODE and PARAMS are plain values, not built "
    "by code. def run(ctx, <one keyword per input>): read ctx.params[\"name\"], "
    "import inside run(), never change an input in place, and return "
    "{\"output_name\": value}.")

_CODE_TOOL = ToolSpec(
    "write_node_code",
    "Write a node's Python code: the whole script, NODE, PARAMS and "
    "run(ctx, **inputs), as get_node_code shows it. {applied} For a "
    "node of your own, add_node flograph.scripting.python_script first and "
    "write its code. Use it only when no library node does the job. "
    + _SCRIPT_RULES,
    _schema({"node": _NODE,
             "code": {"type": "string",
                      "description": "the complete script, no markdown fences"}},
            ("node", "code")))

_APPLIED = ("It is applied at once, as part of this reply's undo step: the "
            "node runs your code from now on, so run_nodes it to check it.")
_HELD = ("It is NOT applied: it goes to the user's code editor, they read it "
         "and press Apply, and until then the node keeps its old code "
         "(run_nodes runs the old code).")

_WRITE_TOOLS = [
    ToolSpec("add_node",
             "Add a node of a library type, wired to the node that feeds it. "
             "Give input_from (a handle like n3, or n3.output) and the new "
             "node is placed beside it and wired at once — almost every node "
             "needs this. Optionally set its settings and a label. Returns "
             "its handle and any required input still unwired.",
             _schema({"type_id": {"type": "string"},
                      "input_from": {"type": "string", "description":
                                     "the node (or node.output) whose output "
                                     "feeds the new node"},
                      "label": {"type": "string"},
                      "params": {"type": "object",
                                 "description": "setting name -> value"},
                      "near": _NODE}, ("type_id",))),
    ToolSpec("connect",
             "Wire an output of one node into an input of another. Port names "
             "may be left out: the ports that fit are picked.",
             _schema({"from_node": _NODE, "from_port": {"type": "string"},
                      "to_node": _NODE, "to_port": {"type": "string"}},
                     ("from_node", "to_node"))),
    ToolSpec("disconnect",
             "Remove the wire going into one input of a node.",
             _schema({"node": _NODE, "port": {"type": "string"}},
                     ("node", "port"))),
    ToolSpec("set_params",
             "Change settings on a node: setting name -> new value.",
             _schema({"node": _NODE, "params": {"type": "object"}},
                     ("node", "params"))),
    ToolSpec("rename_node",
             "Give a node a label of its own (empty to go back to the type's).",
             _schema({"node": _NODE, "label": {"type": "string"}},
                     ("node", "label"))),
    ToolSpec("delete_nodes",
             "Delete nodes and every wire attached to them.",
             _schema({"nodes": {"type": "array", "items": _NODE}}, ("nodes",))),
]


@dataclass
class Action:
    """One change a turn made, for the chat to show as a card."""
    tool: str
    summary: str
    node_ids: list = field(default_factory=list)
    code: str = ""          # write_node_code: what was put in the editor


class Toolbox:
    def __init__(self, graph: Graph, registry, undo_stack, *,
                 disclosure: Disclosure, autonomy: str = ACT,
                 cache=None, runner=None, suggest_code=None,
                 apply_code: bool = False) -> None:
        self.graph = graph
        self.registry = registry
        self.stack = undo_stack
        self.disclosure = disclosure
        self.autonomy = autonomy
        self.cache = cache
        # runner(node_ids, cancelled) -> "done" | "cancelled" | "timed out":
        # runs nodes and waits, from the worker thread (the dock gives one)
        self.runner = runner
        # suggest_code(node_id, code): put code in the node's editor for the
        # user to read and Apply — never applied here (the dock gives one)
        self.suggest_code = suggest_code
        # the user's choice (Can ▸ Apply Code It Writes): code goes straight
        # onto the node, in the turn's undo step, instead of waiting in the
        # editor — and so runs without anyone having read it
        self.apply_code = apply_code
        self.added: list[str] = []              # node ids added this turn
        # (tool, arguments) -> the number of changes made when it was last
        # called, so a repeat with nothing changed since can be called out
        self._seen: dict[tuple, int] = {}
        self._last_run: dict[tuple, str] = {}
        self._handles: dict[str, str] = {}      # handle -> node id
        self._by_id: dict[str, str] = {}        # node id -> handle
        self._page_handles: dict[str, str] = {}  # p1 -> page id
        self._page_by_id: dict[str, str] = {}
        self._macro_open = False
        self._macro_text = "Flo Assistant"
        # whether this turn put anything on the undo stack: a turn that only
        # wrote code has changes to show but no step to undo
        self.pushed = False
        self.actions: list[Action] = []
        self._learn_cached_columns()
        self._learn_secrets()

    def set_view(self, disclosure: Disclosure, autonomy: Optional[str] = None) -> None:
        """Change what the model may see and do, between turns. The flow's
        columns are learned again: a node run since the last turn may have
        brought new names that level 0 has to hide."""
        self.disclosure = disclosure
        if autonomy is not None:
            self.autonomy = autonomy
        self._learn_cached_columns()
        self._learn_secrets()

    # -- turn bracketing ----------------------------------------------------------

    def begin_turn(self, text: str = "") -> None:
        """Start a turn. The undo macro opens lazily, on the first change,
        so a turn that only reads leaves no empty step on the stack."""
        self.actions = []
        self.added = []
        self.pushed = False
        self._seen = {}
        self._last_run = {}
        summary = " ".join((text or "").split())
        self._macro_text = "Flo Assistant" + (f": {summary[:50]}" if summary else "")
        self._learn_secrets()

    def end_turn(self) -> None:
        if self._macro_open:
            self.stack.endMacro()
            self._macro_open = False

    def _push(self, command) -> None:
        if not self._macro_open:
            self.stack.beginMacro(self._macro_text)
            self._macro_open = True
        self.pushed = True
        self.stack.push(command)

    # -- what is offered ----------------------------------------------------------

    def specs(self) -> list[ToolSpec]:
        tools = list(_READ_TOOLS) + [_PAGE_READ]
        if self.disclosure.allows(disc.SCHEMA):
            profile = (", and per column its empty share, distinct count, "
                       "range and what it looks like"
                       if self.disclosure.allows(disc.PROFILE) else "")
            rows = ("It also brings its first 20 rows." if
                    self.disclosure.allows(disc.FULL) else "Never any rows.")
            tools.append(ToolSpec(_OUTPUT_TOOL.name,
                                  _OUTPUT_TOOL.description.format(
                                      profile=profile, rows=rows),
                                  _OUTPUT_TOOL.parameters))
            if self.disclosure.allows(disc.FULL):
                tools.append(_ROWS_TOOL)
        if self.autonomy in CHANGES:
            tools.extend(_WRITE_TOOLS)
            tools.extend(_PAGE_WRITES)
            names = ["none"] + [self.disclosure.scrub(n) for n in report_styles()]
            params = json.loads(json.dumps(_STYLE_TOOL.parameters))
            params["properties"]["style"]["enum"] = names
            tools.append(ToolSpec(_STYLE_TOOL.name, _STYLE_TOOL.description,
                                  params))
            if self.runner is not None:
                tools.append(_RUN_TOOL)
            if self.suggest_code is not None or self.applies_code:
                tools.append(ToolSpec(
                    _CODE_TOOL.name,
                    _CODE_TOOL.description.replace(
                        "{applied}", _APPLIED if self.applies_code else _HELD),
                    _CODE_TOOL.parameters))
        return tools

    @property
    def applies_code(self) -> bool:
        """Code goes straight onto the node only under Act: a proposal is
        something to look at before it counts, so its code waits in the
        editor whatever Apply Code It Writes says."""
        return self.apply_code and self.autonomy == ACT

    def _mark_proposed(self, since: int) -> None:
        """Under Propose, what the changes since action `since` touched
        joins the proposal on the canvas: the nodes added, and the existing
        nodes whose settings, name or inputs changed."""
        changed: list = []
        for action in self.actions[since:]:
            if action.tool == "connect":
                changed += action.node_ids[-1:]      # the end it feeds
            elif action.tool in _CHANGES_A_NODE:
                changed += action.node_ids
        self.graph.propose(new=self.added, changed=changed)

    def execute(self, call: ToolCall) -> str:
        """Run one tool call; the result as JSON text, ready to send."""
        offered = {spec.name for spec in self.specs()}
        before = len(self.actions)
        if call.bad_arguments is not None:
            result: dict = {"error": "the arguments were not valid JSON: "
                            f"{call.bad_arguments[:200]!r} — send a JSON object"}
        elif call.name not in offered:
            result = {"error": f"there is no tool {call.name!r} here; the tools "
                      f"are: {', '.join(sorted(offered))}"}
        else:
            args = self.disclosure.unalias(call.arguments or {})
            key = (call.name, json.dumps(args, sort_keys=True, default=str))
            repeat = (call.name in _REPEAT_FREE
                      and self._seen.get(key) == len(self.actions))
            self._seen[key] = len(self.actions)
            method = getattr(self, f"_tool_{call.name}")
            known = inspect.signature(method).parameters
            ignored = sorted(k for k in args if k not in known)
            args = {k: v for k, v in args.items() if k in known}
            try:
                result = method(**args)
                if ignored and isinstance(result, dict):
                    result["ignored_arguments"] = ignored
                if repeat and isinstance(result, dict):
                    result["note"] = ("you already made this exact call this "
                                      "turn and nothing has changed since — "
                                      "use what it told you and move on")
            except TypeError as exc:
                result = {"error": f"bad arguments for {call.name}: {exc}"}
            except _ToolError as exc:
                # it may quote code or a setting that has just had a password
                # put back into it
                result = {"error": self.disclosure.hide(str(exc))}
            except GraphError as exc:
                result = {"error": self.disclosure.scrub(str(exc))}
        if self.autonomy == PROPOSE and len(self.actions) > before:
            self._mark_proposed(before)
        if isinstance(result, dict) and self.actions and call.name in _WRITES:
            result["this_turn_so_far"] = self.progress()
        return self._sent(result)

    def _sent(self, result: dict) -> str:
        """A result as the text that goes to the model."""
        return json.dumps(self.disclosure.outgoing(result), default=str,
                          ensure_ascii=False)

    def progress(self) -> list[str]:
        """What this turn has changed, short — handed back with every change
        so a model that loses its place can see what it already did."""
        out = []
        for action in self.actions:
            handles = [self.handle(n) for n in action.node_ids
                       if n in self.graph.nodes]
            out.append(self.disclosure.scrub(action.summary)
                       + (f" ({', '.join(handles)})" if handles else ""))
        return out[-25:]

    # -- handles ----------------------------------------------------------------

    def runs_off_ui(self, call: ToolCall) -> bool:
        """run_nodes waits for the engine, so it can't hold the GUI thread."""
        return call.name == "run_nodes" and self.runner is not None \
            and call.bad_arguments is None and self.autonomy in CHANGES

    def execute_run(self, call: ToolCall, on_ui, cancelled) -> str:
        """run_nodes, from the worker: resolve on the GUI thread, run and wait
        here, then read the results on the GUI thread again."""
        def resolve() -> list:
            nodes = (call.arguments or {}).get("nodes") or []
            if isinstance(nodes, str):
                nodes = [nodes]
            ids = [self._node(n).id for n in nodes]
            held = [self.handle(i) for i in ids if i in self.graph.proposed_new]
            if held:
                raise _ToolError(
                    f"{', '.join(held)} {'is' if len(held) == 1 else 'are'} "
                    "proposed, and a proposed node runs only once the user "
                    "keeps the proposal — run the existing nodes, and read "
                    "their output, instead")
            return ids
        try:
            ids = on_ui(resolve)
            if not ids:
                raise _ToolError("name at least one node to run")
        except _ToolError as exc:
            return json.dumps({"error": str(exc)})
        key = (tuple(sorted(ids)), len(self.actions))
        if key in self._last_run:
            result = json.loads(self._last_run[key])
            result["note"] = ("you already ran these this turn and nothing has "
                              "changed since — this is that result again")
            return json.dumps(result, ensure_ascii=False)
        outcome = self.runner(ids, cancelled)
        text = self._sent(on_ui(lambda: _run_result(self, ids, outcome)))
        self._last_run[key] = text
        return text

    def handle(self, node_id: str) -> str:
        if node_id not in self._by_id:
            name = f"n{len(self._handles) + 1}"
            self._handles[name] = node_id
            self._by_id[node_id] = name
        return self._by_id[node_id]

    def _node(self, handle: Any):
        node_id = self._handles.get(str(handle or "").strip())
        if node_id is None or node_id not in self.graph.nodes:
            known = ", ".join(self.handle(n) for n in self.graph.nodes) or "none"
            raise _ToolError(f"no node {handle!r} — the nodes are: {known}. "
                             "Call describe_flow to see them.")
        return self.graph.node(node_id)

    def _learn_cached_columns(self) -> None:
        """Teach the Disclosure every column name already in hand, so even
        level 0 can hide them wherever they turn up."""
        if self.cache is None:
            return
        for node_id in self.graph.nodes:
            for value in self._outputs(node_id).values():
                self.disclosure.learn(disc.column_names(value))
            # a result restored from a saved file stays on disk until asked
            # for, but its column names are on record — and level 0 has to
            # hide them in settings whether or not the value was ever loaded
            entry = getattr(self.cache, "get", lambda _id: None)(node_id)
            for names in (getattr(entry, "column_names", None) or {}).values():
                self.disclosure.learn(names)

    def _learn_secrets(self) -> None:
        """Teach the Disclosure the passwords and keys this flow uses, typed
        into it or kept in its .env file, so each is replaced wherever it
        turns up and not only in the setting it belongs to."""
        self.disclosure.learn_secrets(values(self.graph) | typed(self.graph))

    # -- what the marks stand for ---------------------------------------------------

    def _real(self, proposed, current, shown, what: str, *,
              names: bool = True):
        """What the model wrote for something it was `shown` with pieces
        replaced, with those pieces as they are really stored (`current`).

        A model edits what it was shown, so the marks come back in what it
        writes. Storing one would put "<hidden 1>" where a password was. Each
        is replaced by the one its number stands for, as long as that still
        belongs there; otherwise the whole change is refused. `names` is off
        for prose, in which "<column>" can be meant.
        """
        # as it was sent: every known secret was taken out on the way
        shown = self.disclosure.outgoing(shown)
        if shown != current and proposed == shown:
            return current
        text = proposed
        if isinstance(proposed, str):
            text = put_back(proposed, current if isinstance(current, str) else "",
                            shown if isinstance(shown, str) else "")
        if text is None or (not isinstance(text, str)
                            and count_marks(str(text))):
            raise _ToolError(
                f"{what} holds {disc.ABOUT_HIDDEN} you were not shown, in a "
                "place where flograph cannot tell that it belongs. Nothing "
                "was changed. Leave the line or address it is in, and the "
                "lines next to it, as you were shown them, or leave that part "
                "to the user: they can type it in themselves, or keep it in "
                "Tools > Secrets and refer to it as ${env:NAME}")
        if names:
            mark = _MARKS.search(str(text))
            if mark is not None and mark.group() not in str(current):
                raise _ToolError(
                    f"{what} holds {mark.group()!r}, which stands for "
                    "something you were not shown. Nothing was changed. Ask "
                    "the user what it should be, or leave it to them")
        return text

    def _outputs(self, node_id: str, load: bool = False) -> dict:
        """What the node last produced. `load` reads a result that is on
        disk (restored from a saved file) back in; otherwise only what is
        already in memory."""
        if self.cache is None:
            return {}
        try:
            if load and hasattr(self.cache, "outputs_for"):
                return dict(self.cache.outputs_for(node_id) or {})
            return dict(self.cache.peek(node_id) or {})
        except Exception:
            return {}

    def _twin(self, type_id: str, source, params: dict) -> Optional[str]:
        """A node this turn already added with the same type, source and
        settings — the duplicate a model makes when it loses its place."""
        for node_id in self.added:
            if node_id not in self.graph.nodes:
                continue
            inst = self.graph.node(node_id)
            if inst.type_id != type_id:
                continue
            feeds = {c.src_node for c in self.graph.connections.values()
                     if c.dst_node == node_id}
            if (source is None) != (not feeds):
                continue
            if source is not None and source.id not in feeds:
                continue
            if all(inst.params.get(k) == v for k, v in params.items()):
                return node_id
        return None

    def column_warnings(self, inst, names: Optional[list] = None) -> list[str]:
        """Column settings checked against what actually comes in: a name
        that isn't there, or a text column given to a chart's y. Silent at
        Structure — the warning would name the columns."""
        if not self.disclosure.allows(disc.SCHEMA):
            return []
        incoming: dict[str, str] = {}      # column -> kind ("" if unknown)
        for conn in self.graph.connections.values():
            if conn.dst_node != inst.id or is_flow(conn.dst_port):
                continue
            outputs = self._outputs(conn.src_node)
            value = outputs.get(conn.src_port)
            if value is not None and hasattr(value, "dtypes"):
                for column in value.columns:
                    incoming[str(column)] = disc._kind_of(value[column].dtype)
                continue
            entry = getattr(self.cache, "get", lambda _id: None)(conn.src_node)
            for column in ((getattr(entry, "column_names", None) or {})
                           .get(conn.src_port) or ()):
                incoming.setdefault(str(column), "")
        # a hidden column is not there, as far as the model may know
        incoming = {c: k for c, k in incoming.items()
                    if not self.disclosure.hides(c)}
        if not incoming:
            return []
        warnings = []
        for pspec in inst.spec.params:
            if pspec.type != "columns" or (names and pspec.name not in names):
                continue
            value = inst.params.get(pspec.name)
            wanted = [v.strip() for v in (value if isinstance(value, list)
                                          else str(value or "").split(","))
                      if str(v).strip()]
            for column in wanted:
                if self.disclosure.hides(column):
                    continue
                shown = column
                if column not in incoming:
                    real = ", ".join(list(incoming)[:40])
                    warnings.append(f"{pspec.name}: no column {shown!r} comes "
                                    f"into {self.handle(inst.id)} — it gets: {real}")
                elif pspec.name.startswith("y") and incoming[column] == "text":
                    warnings.append(
                        f"{pspec.name}: {shown!r} is text here, not numbers — "
                        "feed this from a node where it has been converted, "
                        "or convert it first")
        return warnings

    def needs(self, inst) -> list[str]:
        """Required inputs with nothing wired into them."""
        return [p.name for p in inst.spec.inputs
                if not p.optional and not p.spare
                and self.graph.input_connection(inst.id, p.name) is None]

    def unwired_added(self) -> list[str]:
        """'n5 (Bar Chart): table' for each node added this turn that still
        has a required input empty — the agent's check before 'done'."""
        out = []
        for node_id in self.added:
            if node_id in self.graph.nodes:
                inst = self.graph.node(node_id)
                missing = self.needs(inst)
                if missing:
                    out.append(f"{self.handle(node_id)} "
                               f"({self.disclosure.scrub(inst.label)}): "
                               f"{', '.join(missing)}")
        return out

    # -- describing ----------------------------------------------------------------

    def _status(self, node) -> dict:
        status = getattr(node.status, "value", str(node.status))
        out = {"status": "error" if status == "error" else
               ("out of date" if node.dirty else "up to date")}
        if status == "error" and node.status_message:
            said, unseen, error = node.status_message, "", node.error
            if error is not None:       # by hand: a chat has no button
                said, unseen = error.by_hand or said, error.without_cells
            out["error"] = self.disclosure.error_text(
                said, unseen, self._own_words(node),
                self._kept_comes_in(node))[:500]
        return out

    def _kept_comes_in(self, node) -> Optional[bool]:
        """Whether a column whose cells the model never sees comes into this
        step, None where that can't be told: it reads something itself, or is
        given what is no table. A table that is no longer here, or has yet to
        be made, may have had one."""
        told = False
        for conn in self.graph.in_connections(node.id):
            if is_flow(conn.dst_port):
                continue
            value = self._outputs(conn.src_node).get(conn.src_port)
            names = disc.column_names(value)
            if value is None:
                entry = getattr(self.cache, "get", lambda _: None)(conn.src_node)
                if entry is None:
                    return True
                names = (getattr(entry, "column_names", None) or {}).get(
                    conn.src_port, ())
            if any(map(self.disclosure.keeps, names)):
                return True
            if not names:
                return None
            told = True
        return False if told and not tracks(node) else None

    def _own_words(self, node) -> list:
        """What an error of a step may quote that is no cell: its settings,
        as they are told here, and what it calls its ports and settings."""
        spec = node.spec
        return [self._changed_params(node),
                [port.name for port in (*spec.inputs, *spec.outputs)],
                [(p.name, p.label, p.options, p.default if p.type !=
                  "password" and isinstance(p.default, str) else "")
                 for p in spec.params]]

    def _changed_params(self, node) -> dict:
        out = {}
        for spec in node.spec.params:
            if spec.hidden:
                continue
            value = node.params.get(spec.name, spec.default)
            if value != spec.default:
                out[spec.name] = self._setting(node, spec)
        return out

    def _setting(self, node, spec) -> Any:
        """A step's setting as the model is shown it."""
        value = node.params.get(spec.name, spec.default)
        return self.disclosure.param_value(
            without_dotted(node, spec, value), spec.type, spec.name)

    def _wired_inputs(self, node) -> dict:
        out = {}
        for conn in self.graph.in_connections(node.id):
            if is_flow(conn.dst_port):
                continue
            out[conn.dst_port] = f"{self.handle(conn.src_node)}.{conn.src_port}"
        return out

    def _tool_describe_flow(self) -> dict:
        nodes = []
        for node_id in self.graph.topo_order():
            node = self.graph.node(node_id)
            entry = {"node": self.handle(node_id), "type": node.type_id,
                     "label": self.disclosure.scrub(node.label)}
            params = self._changed_params(node)
            if params:
                entry["settings"] = params
            wired = self._wired_inputs(node)
            if wired:
                entry["inputs"] = wired
            missing = self.needs(node)
            if missing:
                entry["unwired_inputs"] = missing
            entry.update(self._status(node))
            nodes.append(entry)
        out: dict = {"node_count": len(nodes),
                     "nodes": nodes[:MAX_DESCRIBED_NODES]}
        if len(nodes) > MAX_DESCRIBED_NODES:
            out["note"] = (f"only the first {MAX_DESCRIBED_NODES} are listed; "
                           "use get_node for the others")
        if not nodes:
            out["note"] = "the flow is empty"
        pages = [self._page_brief(page) for page in self._pages()]
        if pages:
            out["pages"] = pages
        return out

    def _tool_get_node(self, node) -> dict:
        inst = self._node(node)
        params = []
        for spec in inst.spec.params:
            if spec.hidden:
                continue
            entry = {"name": spec.name, "type": spec.type,
                     "value": self._setting(inst, spec)}
            if spec.label and spec.label != spec.name:
                entry["label"] = self._told(inst.type_id, spec.label,
                                            inst.forked)
            if spec.options:
                entry["choices"] = [str(self._told(inst.type_id, o, inst.forked))
                                    for o in spec.options]
            params.append(entry)
        out = {"node": self.handle(inst.id), "type": inst.type_id,
               "label": self.disclosure.scrub(inst.label),
               "inputs": [{"name": p.name, "type": p.type.value,
                           **({"optional": True} if p.optional else {})}
                          for p in inst.spec.inputs if not p.spare],
               "outputs": [{"name": p.name, "type": p.type.value}
                           for p in inst.spec.outputs],
               "wired_inputs": self._wired_inputs(inst),
               "feeds": [f"{c.src_port} -> {self.handle(c.dst_node)}.{c.dst_port}"
                         for c in self.graph.out_connections(inst.id)
                         if not is_flow(c.dst_port)],
               "settings": params}
        missing = self.needs(inst)
        if missing:
            out["unwired_inputs"] = missing
        out.update(self._status(inst))
        return out

    def _own_code(self, inst) -> bool:
        """Code the user wrote or changed, as opposed to the library's."""
        return inst.forked or inst.type_id.startswith("user.")

    def _tool_get_node_code(self, node) -> dict:
        inst = self._node(node)
        source = inst.source or ""
        out = {"node": self.handle(inst.id), "type": inst.type_id}
        if self._own_code(inst) and not self.disclosure.allows(disc.SCHEMA):
            # what someone types into their own code is data too: a filter
            # on "Jane Smith", a path, a figure
            lines = source.count("\n") + 1
            out["code"] = (f"<code of the user's own, {lines} lines — not "
                           f"shared at Nothing from my data>")
            return out
        out["code"] = self._code_shown(inst)
        if not self._own_code(inst):
            out["library_code"] = True       # unchanged; the receipt reads it
        return out

    def _code_shown(self, inst) -> str:
        """A node's code as the model sees it. flograph's own holds nobody's
        password, and reads oddly with its examples masked."""
        source = inst.source or ""
        if _ships_with_flograph(inst.type_id) and not inst.forked:
            return self.disclosure.scrub_names(source)
        return self.disclosure.scrub(source, code=True)

    def _tool_write_node_code(self, node, code) -> dict:
        inst = self._node(node)
        handle = self.handle(inst.id)
        if inst.locked:
            raise _ToolError(f"{handle} is locked — the user has to unlock it "
                             "before its code can change")
        code = _unfenced(str(code or ""))
        if not code.strip():
            raise _ToolError("send the whole script as code")
        code = code.rstrip("\n") + "\n"
        code = self._real(code, inst.source or "", self._code_shown(inst),
                          "the code")
        if code == inst.source:
            raise _ToolError(f"that is {handle}'s code already")
        out: dict = {"node": handle}
        if self.applies_code:
            return self._apply_code(inst, code, out)
        try:
            # read, never run: nobody has looked at this code yet
            spec = read_spec(code, inst.type_id)
        except UnreadableSpec:
            spec = None
            out["checked"] = ("syntax and run() only: NODE or PARAMS is built "
                              "by code, so the rest is checked when the user "
                              "presses Apply")
        except NodeScriptError as exc:
            raise _ToolError(f"the code does not load as a node: {exc} — fix "
                             "it and send the whole script again") from None
        if spec is not None:
            ports = {p.name for p in spec.inputs}
            lost = sorted({c.dst_port for c in self.graph.in_connections(inst.id)
                           if not is_flow(c.dst_port) and c.dst_port not in ports})
            if lost:
                out["wires_lost_on_apply"] = lost
        self.suggest_code(inst.id, code)
        self.actions.append(Action(
            "write_node_code",
            f"Wrote code for {inst.label} — not applied: read it in the code "
            f"editor and press Apply to use it", [inst.id], code=code))
        out["status"] = ("waiting for the user: the code is in their code "
                         "editor, NOT applied. It runs only after they read "
                         "it and press Apply — tell them to review it; "
                         "run_nodes would still run the old code")
        return out

    def _apply_code(self, inst, code: str, out: dict) -> dict:
        """write_node_code when the user lets Flo apply its own code: the
        full check (which loads the script, as the editor's Apply does),
        then the same command Apply pushes, inside this turn's undo step."""
        from ..ui.commands import SetCodeCommand
        try:
            spec = parse_spec(code, inst.type_id)
        except NodeScriptError as exc:
            raise _ToolError(f"the code does not load as a node: {exc} — fix "
                             "it and send the whole script again") from None
        ports = {p.name for p in spec.inputs}
        lost = sorted({c.dst_port for c in self.graph.in_connections(inst.id)
                       if not is_flow(c.dst_port) and c.dst_port not in ports})
        self._push(SetCodeCommand(self.graph, inst.id, code))
        self.actions.append(Action(
            "write_node_code", f"Applied new code to {inst.label}", [inst.id]))
        if lost:
            out["wires_dropped"] = lost
        out["status"] = ("applied: the node runs this code now — run_nodes "
                         "it to check it works")
        return out

    def _tool_find_node_types(self, query) -> dict:
        hits = search_types(self.registry, str(query or ""))
        if not hits:
            return {"types": [], "note": "nothing matched — try other words, "
                    "e.g. what the node reads, makes or does"}
        scrub = self.disclosure.scrub
        for hit in hits:
            if not _ships_with_flograph(hit["type_id"]):
                hit.update((key, scrub(hit[key])) for key in ("label", "about")
                           if key in hit)
        return {"types": hits}

    def _tool_get_node_type(self, type_id) -> dict:
        spec = self._type(type_id)

        def told(text):
            return self._told(spec.type_id, text)

        def default(p):
            return p.default if _ships_with_flograph(spec.type_id) \
                else self.disclosure.param_value(p.default, p.type, p.name)
        return {"type_id": spec.type_id, "label": told(spec.label),
                "category": told(spec.category),
                "inputs": [{"name": p.name, "type": p.type.value,
                            **({"optional": True} if p.optional else {})}
                           for p in spec.inputs if not p.spare],
                "outputs": [{"name": p.name, "type": p.type.value}
                            for p in spec.outputs],
                "settings": [{"name": p.name, "type": p.type,
                              "default": default(p),
                              **({"choices": [told(o) for o in p.options]}
                                 if p.options else {}),
                              **({"label": told(p.label)} if p.label else {})}
                             for p in spec.params if not p.hidden],
                "documentation": told(spec.doc or "")[:1500]}

    def _told(self, type_id: str, text, forked: bool = False):
        """What a node type says of itself. In somebody's own node, or in a
        step whose code they changed (`forked`), what they wrote is theirs: a
        connection string as a choice, a name in a label."""
        if _ships_with_flograph(type_id) and not forked \
                or not isinstance(text, str):
            return text
        return self.disclosure.scrub(text)

    def _tool_get_output(self, node, port=None) -> dict:
        inst = self._node(node)
        outputs = self._outputs(inst.id, load=True)
        names = [p.name for p in inst.spec.outputs]
        if not names:
            raise _ToolError(f"{self.handle(inst.id)} has no outputs")
        if port in (None, ""):
            tables = [p.name for p in inst.spec.outputs
                      if getattr(p.type, "value", "") == "dataframe"]
            port = (tables or names)[0]
        if port not in names:
            raise _ToolError(f"{self.handle(inst.id)} has no output {port!r}; "
                             f"it has {names}")
        if port not in outputs:
            note = ("nothing yet — the node has not run since it changed"
                    if inst.dirty or not self.cache or not self.cache.has(inst.id)
                    else "nothing on this output")
            if inst.id in self.graph.proposed_new:
                note = ("nothing yet — it is proposed, and runs once the user "
                        "keeps the proposal")
            elif self.runner is not None and self.autonomy in CHANGES:
                note += "; run_nodes runs it"
            return {"node": self.handle(inst.id), "port": port, "note": note}
        return {"node": self.handle(inst.id), "port": port,
                **self.disclosure.describe(outputs[port],
                                           self._kept_comes_in(inst))}

    def _tool_get_rows(self, node, port=None, start=0, count=50) -> dict:
        inst = self._node(node)
        outputs = self._outputs(inst.id, load=True)
        names = [p.name for p in inst.spec.outputs]
        if port in (None, ""):
            tables = [p.name for p in inst.spec.outputs
                      if getattr(p.type, "value", "") == "dataframe"]
            port = (tables or names or [""])[0]
        if port not in outputs:
            return {"node": self.handle(inst.id), "port": port,
                    "note": "nothing yet — the node has not run"}
        return {"node": self.handle(inst.id), "port": port,
                **self.disclosure.rows(outputs[port], start, count)}

    # -- changing ----------------------------------------------------------------

    def _type(self, type_id):
        type_id = str(type_id or "").strip()
        spec = self.registry.maybe_get(type_id)
        if spec is None and not type_id.startswith(("flograph.", "user.", "pack.")):
            spec = self.registry.maybe_get("flograph." + type_id)
        if spec is None or spec.broken:
            close = [s.type_id for s in self.registry.search(
                str(type_id or "").rsplit(".", 1)[-1])[:5]]
            raise _ToolError(f"no node type {type_id!r}"
                             + (f" — did you mean one of {close}?" if close else
                                " — use find_node_types"))
        return spec

    def _checked_params(self, spec, params: dict, forked: bool = False
                        ) -> dict:
        if not isinstance(params, dict):
            raise _ToolError("params must be an object of setting name -> value")
        valid = {p.name: p for p in spec.params if not p.hidden}
        out = {}
        for name, value in params.items():
            pspec = valid.get(name)
            if pspec is None:
                raise _ToolError(f"{spec.label} has no setting {name!r}; its "
                                 f"settings are {sorted(valid)}")
            choices = [self._told(spec.type_id, o, forked)
                       for o in pspec.options]
            if value not in pspec.options and choices.count(value) == 1:
                # picked as it was shown, with its password masked
                value = pspec.options[choices.index(value)]
            out[name] = _coerce(pspec, value, choices)
        return out

    def _place(self, near_id: Optional[str]) -> tuple[tuple[float, float], str]:
        if near_id is not None:
            near = self.graph.node(near_id)
            taken = {(round(n.pos[0]), round(n.pos[1]))
                     for n in self.graph.nodes.values()}
            x, y = near.pos[0] + _X_STEP, near.pos[1]
            while (round(x), round(y)) in taken:
                y += _Y_STEP
            return (x, y), near.canvas
        if not self.graph.nodes:
            return (0.0, 0.0), ""
        right = max(self.graph.nodes.values(), key=lambda n: n.pos[0])
        return (right.pos[0] + _X_STEP, right.pos[1]), right.canvas

    def _tool_add_node(self, type_id, label=None, params=None, near=None,
                       input_from=None) -> dict:
        from ..ui.commands import AddNodeCommand, SetLabelCommand, SetParamCommand
        spec = self._type(type_id)
        checked = self._checked_params(spec, params or {})
        for name, value in checked.items():
            checked[name] = self._real(value, "", "", f"the setting {name}")
        if label:
            label = self._real(str(label), "", "", "the label", names=False)
        source, source_port = None, None
        if input_from:
            handle, _, source_port = str(input_from).partition(".")
            source = self._node(handle)
        twin = self._twin(spec.type_id, source, checked)
        if twin is not None:
            inst = self.graph.node(twin)
            unset = [p.name for p in inst.spec.params
                     if p.type == "columns" and not inst.params.get(p.name)][:6]
            raise _ToolError(
                f"{self.handle(twin)} is already that node, added earlier this "
                "turn — use it instead of adding another"
                + (f". Its {', '.join(unset)} are not set yet: set them with "
                   f"set_params on {self.handle(twin)}" if unset else ""))
        near_id = (self._node(near).id if near else
                   source.id if source is not None else None)
        pos, canvas = self._place(near_id)
        node = self.registry.instantiate(spec.type_id, pos)
        node.canvas = canvas
        self._push(AddNodeCommand(self.graph, node))
        for name, value in checked.items():
            self._push(SetParamCommand(self.graph, node.id, name, value, merge=False))
        if label:
            self._push(SetLabelCommand(self.graph, node.id, str(label)))
        handle = self.handle(node.id)
        self.added.append(node.id)
        self.actions.append(Action("add_node", f"Added {node.label}", [node.id]))
        out = {"node": handle, "label": self.disclosure.scrub(node.label),
               "inputs": [p.name for p in spec.inputs if not p.spare],
               "outputs": [p.name for p in spec.outputs]}
        if source is not None:
            out["wired"] = self._tool_connect(
                self.handle(source.id), handle, source_port or None)["connected"]
        missing = self.needs(node)
        if missing:
            out["unwired_inputs"] = missing
        warnings = self.column_warnings(node, list(checked))
        if warnings:
            out["warnings"] = warnings
        return out

    def _port(self, inst, port, direction: str) -> str:
        ports = [p.name for p in (inst.spec.outputs if direction == "out"
                                  else inst.spec.inputs) if not p.spare]
        if direction == "in":
            ports += [p.name for p in inst.spec.inputs if p.spare][:1]
        if port in (None, ""):
            real = [p for p in ports if not any(
                s.spare and s.name == p for s in inst.spec.inputs)]
            if len(real) == 1:
                return real[0]
            kind = "outputs" if direction == "out" else "inputs"
            raise _ToolError(f"{self.handle(inst.id)} has {kind} {real}; "
                             f"say which")
        if port not in ports:
            kind = "output" if direction == "out" else "input"
            raise _ToolError(f"{self.handle(inst.id)} has no {kind} {port!r}; "
                             f"it has {ports}")
        return port

    def _fit(self, src, dst, from_port, to_port) -> tuple[str, str]:
        """The two ports to wire when the model left one or both out: an
        output that fits an input still free, ranked the way the canvas
        ranks a dropped wire (`core.wire_fit`): the input that asked for
        this node type, then the same name, then the same type."""
        outs = [p for p in src.spec.outputs
                if not from_port or p.name == from_port]
        inputs = [p for p in dst.spec.inputs if not to_port or p.name == to_port]
        free = [p for p in inputs
                if self.graph.input_connection(dst.id, p.name) is None]
        for pool in (free, inputs):
            for out_spec in outs:
                fits = [p for p in pool if can_connect(out_spec.type, p.type)]
                if fits:
                    best = min(fits, key=lambda p: (
                        src.type_id not in p.suggest, p.name != out_spec.name,
                        p.type != out_spec.type))
                    return out_spec.name, best.name
        return (self._port(src, from_port, "out"), self._port(dst, to_port, "in"))

    def _tool_connect(self, from_node, to_node, from_port=None, to_port=None) -> dict:
        from ..ui.commands import ConnectCommand
        src, dst = self._node(from_node), self._node(to_node)
        if from_port and from_port not in [p.name for p in src.spec.outputs]:
            self._port(src, from_port, "out")       # raises with the choices
        if to_port and to_port not in [p.name for p in dst.spec.inputs]:
            self._port(dst, to_port, "in")
        src_port, dst_port = self._fit(src, dst, from_port or None, to_port or None)
        if self.graph.would_cycle(src.id, dst.id):
            raise _ToolError("that wire would make a loop — "
                             f"{self.handle(dst.id)} already feeds "
                             f"{self.handle(src.id)}")
        self._push(ConnectCommand(self.graph, src.id, src_port, dst.id, dst_port))
        self.actions.append(Action(
            "connect", f"Connected {src.label} → {dst.label}", [src.id, dst.id]))
        out = {"connected": f"{self.handle(src.id)}.{src_port} -> "
                            f"{self.handle(dst.id)}.{dst_port}"}
        missing = self.needs(dst)
        if missing:
            out["still_unwired"] = missing
        return out

    def _tool_disconnect(self, node, port) -> dict:
        from ..ui.commands import DisconnectCommand
        inst = self._node(node)
        conn = self.graph.input_connection(inst.id, str(port))
        if conn is None:
            raise _ToolError(f"nothing is wired into {self.handle(inst.id)}.{port}")
        self._push(DisconnectCommand(self.graph, conn.id))
        self.actions.append(Action("disconnect", f"Unwired {inst.label}.{port}",
                                   [inst.id]))
        return {"disconnected": f"{self.handle(inst.id)}.{port}"}

    def _tool_set_params(self, node, params) -> dict:
        from ..ui.commands import SetParamCommand
        inst = self._node(node)
        checked = self._checked_params(inst.spec, params, inst.forked)
        kept = []
        for name, value in list(checked.items()):
            pspec = inst.spec.param(name)
            current = inst.params.get(name, pspec.default)
            shown = self.disclosure.outgoing(self._setting(inst, pspec))
            checked[name] = self._real(value, current, shown,
                                       f"the setting {name}")
            if shown != current and checked[name] == current:
                kept.append(name)       # sent back as it was shown
                del checked[name]
        if kept and not checked:
            return {"node": self.handle(inst.id), "changed": [],
                    "left_as_they_are": sorted(kept)}
        # With the dots off it is a setting like any other, and the next
        # get_node would show it.
        if not checked.get("mask", True) and any(
                text and not only_refers(text)
                and text in str(checked.get("value", text))
                for text in in_dots(inst)):
            raise _ToolError(
                f"{self.handle(inst.id)} hides what is typed in it, and only "
                "the user can turn that off while there is text in the box. "
                "Nothing was changed")
        card_report = (inst.spec.card == "report"
                       and isinstance(checked.get("text"), str))
        problems: list = []
        if card_report:
            checked["text"], problems = self._card_report_text(
                inst, checked["text"])
        for name, value in checked.items():
            self._push(SetParamCommand(self.graph, inst.id, name, value, merge=False))
        self.actions.append(Action(
            "set_params", f"Changed {', '.join(checked)} on {inst.label}", [inst.id]))
        out = {"node": self.handle(inst.id), "changed": sorted(checked)}
        if kept:
            out["left_as_they_are"] = sorted(kept)
        if card_report:
            out["embeds"] = self._card_embeds(inst, checked["text"])
            problems += [f"{e['embed']}: {e['problem']}"
                         for e in out["embeds"] if "problem" in e]
        warnings = self.column_warnings(inst, list(checked)) + problems
        if warnings:
            out["warnings"] = warnings
        return out

    # -- a Report node: markdown on the canvas -----------------------------------
    #
    # A Report *node* finds an embed by its own input names first and by a
    # node's label after (ui.report.render.by_wired_input); a page has no
    # inputs, so only labels. The model writes ![[n3]] either way, and this
    # is where it becomes what the card will look up.

    def _card_report_text(self, inst, markdown: str) -> tuple[str, list]:
        """![[n3]] becomes the input n3 is wired into on this Report, or
        failing that n3's label — which shows it but is no wire: the card
        is neither ordered after n3 nor re-run with it, so that is said."""
        from ..core.report import EMBED_RE
        wired: dict = {}
        for conn in self.graph.in_connections(inst.id):
            if not is_flow(conn.dst_port):
                wired.setdefault(conn.src_node, conn.dst_port)
        problems: list = []
        unwired: list = []

        def name(match) -> str:
            ref = match.group(1).strip()
            node_id = self._handles.get(ref)
            if node_id is None or node_id not in self.graph.nodes:
                return match.group(0)
            if node_id in wired:
                return f"![[{wired[node_id]}{match.group(2)}]]"
            label = self.graph.node(node_id).label
            if any(ch in label for ch in "[]|"):
                problems.append(f"{ref}'s label has a [, ] or | in it, which "
                                "an embed can't hold — rename the node")
            elif ref not in unwired:
                unwired.append(ref)
            return f"![[{label}{match.group(2)}]]"

        text = EMBED_RE.sub(name, markdown)
        if unwired:
            free = [p.name for p in inst.spec.inputs
                    if not p.spare and not is_flow(p.name)
                    and self.graph.input_connection(inst.id, p.name) is None]
            problems.append(
                f"{', '.join(unwired)} not wired into this Report, so shown by "
                "label: it shows, but the Report won't wait for it or re-run "
                "with it" + (f" — connect it to a free input ({', '.join(free)})"
                             " for that" if free else ""))
        return text, problems

    def _card_embeds(self, inst, text: str) -> list:
        """Each ![[...]] in a Report node and what it shows, looked up the
        way the card will."""
        from ..core.report import find_embeds
        inputs = {p.name for p in inst.spec.inputs if not p.spare}
        out = []
        for embed in find_embeds(text):
            ref = embed.ref.strip()
            if ref not in inputs:
                out.extend(self._embeds(embed.raw))
                continue
            entry = {"embed": self.disclosure.scrub(embed.raw), "input": ref}
            conn = self.graph.input_connection(inst.id, ref)
            if conn is None:
                entry["problem"] = (f"nothing is wired into input {ref} — "
                                    "connect something to it")
            else:
                entry["node"] = self.handle(conn.src_node)
                if embed.unknown:
                    from ..core.report import EMBED_FLAGS
                    entry["problem"] = (
                        f"unknown option {', '.join(embed.unknown)} — "
                        f"flags are {', '.join(EMBED_FLAGS)}")
            out.append(entry)
        return out

    def _tool_rename_node(self, node, label) -> dict:
        from ..ui.commands import SetLabelCommand
        inst = self._node(node)
        old = inst.label
        label = self._real(str(label), old, self.disclosure.scrub(old),
                           "the label", names=False)
        self._push(SetLabelCommand(self.graph, inst.id, label or None))
        self.actions.append(Action("rename_node",
                                   f"Renamed {old} to {inst.label}", [inst.id]))
        return {"node": self.handle(inst.id),
                "label": self.disclosure.scrub(inst.label)}

    def _tool_delete_nodes(self, nodes) -> dict:
        from ..ui.commands import RemoveSelectionCommand
        if isinstance(nodes, str):
            nodes = [nodes]
        insts = [self._node(n) for n in nodes or []]
        if not insts:
            raise _ToolError("name at least one node to delete")
        labels = [n.label for n in insts]
        self._push(RemoveSelectionCommand(self.graph, [n.id for n in insts]))
        self.actions.append(Action("delete_nodes", f"Deleted {', '.join(labels)}"))
        return {"deleted": [self._by_id[n.id] for n in insts]}

    # -- pages ------------------------------------------------------------------
    #
    # Dashboards and reports, never canvas tabs: a canvas tab is a way of
    # looking at the flow, not something made for whoever reads it. Titles
    # and report text are words the user typed, so they go out like a
    # label and a text setting do — at Nothing, a report's text is withheld.

    def _pages(self) -> list:
        return [p for p in self.graph.pages.values()
                if p.kind in ("dashboard", "report")]

    def page_handle(self, page_id: str) -> str:
        if page_id not in self._page_by_id:
            name = f"p{len(self._page_handles) + 1}"
            self._page_handles[name] = page_id
            self._page_by_id[page_id] = name
        return self._page_by_id[page_id]

    def _page(self, ref: Any, kind: Optional[str] = None):
        text = str(ref or "").strip()
        page_id = self._page_handles.get(text)
        pages = self._pages()
        if page_id is None:
            titled = [p for p in pages if p.title.casefold() == text.casefold()]
            page_id = titled[0].id if len(titled) == 1 else None
        page = self.graph.pages.get(page_id) if page_id else None
        if page is None or page.kind not in ("dashboard", "report"):
            known = ", ".join(f"{self.page_handle(p.id)} "
                              f"({self.disclosure.scrub(p.title)})"
                              for p in pages) or "none"
            raise _ToolError(f"no page {ref!r} — the pages are: {known}")
        if kind and page.kind != kind:
            raise _ToolError(f"{self.page_handle(page.id)} is a {page.kind} "
                             f"page, not a {kind}")
        return page

    def _page_brief(self, page) -> dict:
        out = {"page": self.page_handle(page.id), "kind": page.kind,
               "title": self.disclosure.scrub(page.title)}
        if page.kind == "report":
            out["style"] = self.disclosure.scrub(style_of(page.custom_css))
        shows = (self._tile_nodes(page) if page.kind == "dashboard"
                 else [e["node"] for e in self._embeds(page.body)
                       if "node" in e])
        out["shows"] = shows
        return out

    def _tile_nodes(self, page) -> list:
        return [self.handle(t.node_id) for t in page.tiles.values()
                if t.node_id in self.graph.nodes]

    def _embeds(self, body: str) -> list:
        """Each ![[...]] in a report and the node it shows, by handle."""
        from ..core.report import find_embeds, nodes_labelled
        out = []
        from ..core.app_facts import FACTS, fact_name
        for embed in find_embeds(body):
            entry = {"embed": self.disclosure.scrub(embed.raw)}
            fact = fact_name(embed.ref)
            if fact is not None:          # flograph.date: the app, not a node
                if fact not in FACTS:
                    entry["problem"] = ("no such app fact — they are: "
                                        + ", ".join("flograph." + k for k in FACTS))
                out.append(entry)
                continue
            found = nodes_labelled(self.graph, embed.ref)
            if len(found) == 1:
                entry["node"] = self.handle(found[0].id)
                problem = self._embed_tail_problem(embed, found[0])
                if problem:
                    entry["problem"] = problem
            elif not found:
                entry["problem"] = "no node has this label"
            else:
                entry["problem"] = ("several nodes have this label ("
                                    + ", ".join(self.handle(n.id) for n in found)
                                    + ") — rename one so the embed is sure")
            out.append(entry)
        return out

    def _embed_tail_problem(self, embed, inst) -> str:
        """What is wrong after the bars: an option nobody reads, or a bare
        word that is neither a flag nor one of the node's outputs — which
        the renderer would take as a port name, so `|interactive` fails
        quietly where `|live` was meant."""
        from ..core.report import EMBED_FLAGS, EMBED_OPTIONS
        said = []
        if embed.unknown:
            said.append(f"unknown option {', '.join(embed.unknown)}")
        outputs = [p.name for p in inst.spec.outputs]
        if embed.port and embed.port not in outputs:
            said.append(f"{embed.port!r} is not an output of "
                        f"{self.handle(inst.id)} (it has {', '.join(outputs)})")
        if not said:
            return ""
        return ("; ".join(said) + " — options are " + ", ".join(
            f"{o}=" for o in EMBED_OPTIONS) + "; flags are "
            + ", ".join(EMBED_FLAGS))

    def _tool_get_page(self, page, css=False) -> dict:
        found = self._page(page)
        out = self._page_brief(found)
        if found.kind == "dashboard":
            out["tiles"] = [
                {"node": self.handle(t.node_id),
                 "label": self.disclosure.scrub(self.graph.node(t.node_id).label),
                 "at": [round(v) for v in t.rect]}
                for t in found.tiles.values() if t.node_id in self.graph.nodes]
            missing = sum(t.node_id not in self.graph.nodes
                          for t in found.tiles.values())
            if missing:
                out["note"] = f"{missing} tile(s) show a node that was deleted"
            out.pop("shows")
        else:
            out["markdown"] = self.disclosure.param_value(
                self._links_as_handles(found.body), "text")
            out["embeds"] = self._embeds(found.body)
            out["layout"] = _layout_of(found.web)
            if css:
                out["css"] = self.disclosure.param_value(found.custom_css, "text")
            out.pop("shows")
        return out

    def _tile_able(self, nodes) -> list:
        from ..ui.dashboard.tile_item import is_tile_able
        if isinstance(nodes, str):
            nodes = [nodes]
        insts = [self._node(n) for n in nodes or []]
        refused = [f"{self.handle(n.id)} ({self.disclosure.scrub(n.label)})"
                   for n in insts if not is_tile_able(n)]
        if refused:
            raise _ToolError(
                "these show nothing on a dashboard: " + ", ".join(refused)
                + " — a tile needs a node that shows something: add a "
                "Show Table (flograph.viz.show_table) or a chart fed by it, "
                "and tile that")
        return insts

    def _lay_out(self, page_id: Optional[str], insts: list) -> list:
        """Tiles for nodes, in rows under what the page already has."""
        import uuid
        from ..core.graph import Tile
        from ..ui.dashboard.tile_item import default_tile_port, default_tile_size
        gap, row_width = 20.0, 1300.0
        page = self.graph.pages.get(page_id) if page_id else None
        taken = {t.node_id for t in page.tiles.values()} if page else set()
        y = max((t.rect[1] + t.rect[3] for t in page.tiles.values()),
                default=-gap) + gap if page else 0.0
        x, row_height, tiles = 0.0, 0.0, []
        for inst in insts:
            if inst.id in taken:
                continue                # already on the page
            taken.add(inst.id)
            width, height = default_tile_size(inst)
            if x and x + width > row_width:
                x, y, row_height = 0.0, y + row_height + gap, 0.0
            tiles.append(Tile(id=uuid.uuid4().hex, node_id=inst.id,
                              port=default_tile_port(inst),
                              rect=(x, y, width, height)))
            x += width + gap
            row_height = max(row_height, height)
        return tiles

    def _report_text(self, markdown: Any) -> tuple[str, list]:
        """The model's markdown with ![[n3]] turned into the node's label,
        which is what a report page resolves an embed by."""
        from ..core.report import EMBED_RE
        problems: list = []

        def label(match) -> str:
            ref = match.group(1).strip()
            node_id = self._handles.get(ref)
            if node_id is None or node_id not in self.graph.nodes:
                return match.group(0)
            name = self.graph.node(node_id).label
            if any(ch in name for ch in "[]|"):
                problems.append(f"{ref}'s label has a [, ] or | in it, which "
                                "an embed can't hold — rename the node")
            return f"![[{name}{match.group(2)}]]"

        text = EMBED_RE.sub(label, str(markdown or ""))
        return self._links_as_ids(text, problems), problems

    def _links_as_ids(self, text: str, problems: list) -> str:
        """[words](p4), (page:p4) and (<page:p4>) become a link to that
        page by id — which keeps working when the page is renamed. A page
        link naming no page is reported."""
        from ..core.page_nav import page_for_link

        def link(match) -> str:
            target = match.group(2).strip().strip("<>").strip()
            bare = target[5:].strip() if target.lower().startswith("page:") else target
            page_id = self._page_handles.get(bare)
            if page_id in self.graph.pages:
                return f"{match.group(1)}(page:{page_id})"
            if target.lower().startswith("page:") \
                    and page_for_link(self.graph.pages, target) is None:
                problems.append(f"the link to {bare!r} goes to no page — use "
                                "a page handle, e.g. (page:p2)")
            elif _HANDLE.fullmatch(target):
                problems.append(f"({target}) is not a page — use a page "
                                "handle, e.g. (page:p2)")
            return match.group(0)

        return _LINK.sub(link, text)

    def _links_as_handles(self, text: str) -> str:
        """The other way, for reading: (page:<id>) shows the page's handle."""
        def link(match) -> str:
            target = match.group(2).strip().strip("<>").strip()
            if target.lower().startswith("page:") \
                    and target[5:].strip() in self.graph.pages:
                return (f"{match.group(1)}"
                        f"(page:{self.page_handle(target[5:].strip())})")
            return match.group(0)

        return _LINK.sub(link, text or "")

    def _report_result(self, page, problems: list) -> dict:
        out = {"page": self.page_handle(page.id),
               "title": self.disclosure.scrub(page.title),
               "embeds": self._embeds(page.body)}
        problems = problems + [f"{e['embed']}: {e['problem']}"
                               for e in out["embeds"] if "problem" in e]
        if problems:
            out["warnings"] = problems
        return out

    def _tool_add_page(self, kind, title, nodes=None, markdown=None) -> dict:
        import uuid
        from ..core.graph import Page
        from ..ui.commands import AddPageCommand, AddTileCommand
        kind = str(kind or "").strip().lower()
        if kind not in ("dashboard", "report"):
            raise _ToolError("kind is 'dashboard' or 'report'")
        title = str(title or "").strip() or kind.capitalize()
        self._real(title, "", "", "the title", names=False)
        self._real(str(markdown or ""), "", "", "the text", names=False)
        if kind == "dashboard":
            insts = self._tile_able(nodes)
            page = Page(id=uuid.uuid4().hex, title=title)
            self._push(AddPageCommand(self.graph, page))
            for tile in self._lay_out(None, insts):
                self._push(AddTileCommand(self.graph, page.id, tile))
            self.actions.append(Action(
                "add_page", f"Made dashboard page {title} with "
                f"{len(page.tiles)} tile{'' if len(page.tiles) == 1 else 's'}",
                [n.id for n in insts]))
            return {"page": self.page_handle(page.id),
                    "tiles": self._tile_nodes(page)}
        if not markdown and nodes:
            insts = [self._node(n) for n in
                     ([nodes] if isinstance(nodes, str) else nodes)]
            markdown = f"# {title}\n\n" + "\n\n".join(
                f"![[{self.handle(n.id)}]]" for n in insts) + "\n"
        body, problems = self._report_text(markdown or f"# {title}\n")
        page = Page(id=uuid.uuid4().hex, title=title, kind="report",
                    body=body, preview_mode="web")
        self._push(AddPageCommand(self.graph, page))
        self.actions.append(Action("add_page", f"Made report page {title}"))
        return self._report_result(page, problems)

    def _tool_add_tiles(self, page, nodes) -> dict:
        from ..ui.commands import AddTileCommand
        found = self._page(page, "dashboard")
        insts = self._tile_able(nodes)
        tiles = self._lay_out(found.id, insts)
        for tile in tiles:
            self._push(AddTileCommand(self.graph, found.id, tile))
        if tiles:
            self.actions.append(Action(
                "add_tiles", f"Added {len(tiles)} tile"
                f"{'' if len(tiles) == 1 else 's'} to {found.title}",
                [t.node_id for t in tiles]))
        out = {"page": self.page_handle(found.id),
               "tiles": self._tile_nodes(found)}
        if len(tiles) < len(insts):
            out["note"] = "some were on the page already and were left as they are"
        return out

    def _tool_remove_tiles(self, page, nodes) -> dict:
        from ..ui.commands import RemoveTileCommand
        found = self._page(page, "dashboard")
        insts = [self._node(n) for n in
                 ([nodes] if isinstance(nodes, str) else nodes or [])]
        wanted = {n.id for n in insts}
        gone = [t for t in found.tiles.values() if t.node_id in wanted]
        if not gone:
            raise _ToolError(f"none of those are on {self.page_handle(found.id)}"
                             f"; it shows: {', '.join(self._tile_nodes(found)) or 'nothing'}")
        for tile in gone:
            self._push(RemoveTileCommand(self.graph, found.id, tile.id))
        self.actions.append(Action(
            "remove_tiles", f"Took {len(gone)} tile{'' if len(gone) == 1 else 's'} "
            f"off {found.title}"))
        return {"page": self.page_handle(found.id),
                "tiles": self._tile_nodes(found)}

    def _tool_write_report(self, page, markdown, append=False) -> dict:
        from ..ui.commands import SetPageBodyCommand
        found = self._page(page, "report")
        stored = "" if append else self._links_as_handles(found.body)
        markdown = self._real(str(markdown or ""), stored,
                              self.disclosure.param_value(stored, "text"),
                              "the text", names=False)
        body, problems = self._report_text(markdown)
        if append and found.body.strip():
            body = found.body.rstrip("\n") + "\n\n" + body
        self._push(SetPageBodyCommand(self.graph, found.id, body))
        self.actions.append(Action("write_report",
                                   f"{'Added to' if append else 'Wrote'} "
                                   f"report {found.title}"))
        return self._report_result(found, problems)

    def _tool_set_report_style(self, page, style, extra_css=None) -> dict:
        from ..ui.commands import SetPageCustomCssCommand
        found = self._page(page, "report")
        styles = report_styles()
        self._real(str(extra_css or ""), "", "", "extra_css", names=False)
        wanted = str(style or "").strip().casefold()
        if wanted in ("none", "", "plain"):
            css, name = "", "none"
        else:
            name = next((n for n in styles if wanted in (
                n.casefold(), n.casefold().removeprefix("saved: "))), None)
            if name is None:
                raise _ToolError(
                    f"no style {style!r} — the styles are: none, "
                    + ", ".join(self.disclosure.scrub(n) for n in styles))
            css = styles[name].rstrip() + "\n"
        if extra_css and str(extra_css).strip():
            css += ("\n" if css else "") + str(extra_css).rstrip() + "\n"
        out: dict = {"page": self.page_handle(found.id),
                     "style": self.disclosure.scrub(name)}
        old = found.custom_css
        if old.strip() and style_of(old) == "custom CSS":
            out["note"] = (f"this replaced {len(old)} characters of CSS the "
                           "page had of its own — Undo brings them back")
        self._push(SetPageCustomCssCommand(self.graph, found.id, css,
                                           merge=False))
        self.actions.append(Action("set_report_style",
                                   f"Styled report {found.title}: {name}"))
        return out

    def _tool_write_report_css(self, page, css, append=False) -> dict:
        from ..ui.commands import SetPageCustomCssCommand
        found = self._page(page, "report")
        stored = "" if append else found.custom_css
        text = self._real(str(css or "").rstrip(), stored.rstrip(),
                          self.disclosure.param_value(stored.rstrip(), "text"),
                          "the CSS", names=False) + "\n"
        if append and found.custom_css.strip():
            text = found.custom_css.rstrip() + "\n\n" + text
        self._push(SetPageCustomCssCommand(self.graph, found.id, text,
                                           merge=False))
        self.actions.append(Action("write_report_css",
                                   f"{'Added to' if append else 'Restyled'} "
                                   f"report {found.title}"))
        return {"page": self.page_handle(found.id),
                "style": self.disclosure.scrub(style_of(text)),
                "css_characters": len(text)}

    def _tool_set_report_layout(self, page, navigation=None,
                                one_at_a_time=None, pager=None) -> dict:
        from ..ui.commands import SetPageWebCommand
        found = self._page(page, "report")
        web = found.web.copy()
        if navigation is not None:
            nav = str(navigation).strip().lower()
            if nav not in ("none", "sidebar", "topbar", "both"):
                raise _ToolError("navigation is none, sidebar, topbar or both")
            web.sidebar = "open" if nav in ("sidebar", "both") else "off"
            web.topbar = nav in ("topbar", "both")
        if one_at_a_time is not None:
            web.paged = "sections" if one_at_a_time else "off"
        if pager is not None:
            web.pager = bool(pager)
        out: dict = {"page": self.page_handle(found.id), "layout": _layout_of(web)}
        if web.paged != "off" and not web.has_nav():
            web.topbar = True
            out["layout"] = _layout_of(web)
            out["note"] = ("one section at a time needs navigation to pick "
                           "from, so the top bar is on")
        self._push(SetPageWebCommand(self.graph, found.id, web))
        self.actions.append(Action("set_report_layout",
                                   f"Laid out report {found.title} for the web"))
        sections = sum(1 for line in found.body.splitlines()
                       if line.startswith("# "))
        if web.paged != "off" and sections < 2:
            out["warning"] = (f"the report has {sections} '# ' section"
                              f"{'' if sections == 1 else 's'} — each one is a "
                              "page of its own, so start each part with '# '")
        return out

    def _tool_rename_page(self, page, title) -> dict:
        from ..ui.commands import RenamePageCommand
        found = self._page(page)
        title = str(title or "").strip()
        if not title:
            raise _ToolError("give the page a title")
        old = found.title
        title = self._real(title, old, self.disclosure.scrub(old),
                           "the title", names=False)
        self._push(RenamePageCommand(self.graph, found.id, title))
        self.actions.append(Action("rename_page", f"Renamed page {old} to {title}"))
        return {"page": self.page_handle(found.id),
                "title": self.disclosure.scrub(title)}

    def _tool_delete_page(self, page) -> dict:
        from ..ui.commands import RemovePageCommand
        found = self._page(page)
        self._push(RemovePageCommand(self.graph, found.id))
        self.actions.append(Action("delete_page", f"Deleted page {found.title}"))
        return {"deleted": self.page_handle(found.id)}


def _run_result(box: "Toolbox", node_ids: list, outcome: str) -> dict:
    """After a run, on the GUI thread: how each node came out."""
    nodes = []
    for node_id in node_ids:
        if node_id not in box.graph.nodes:
            continue
        inst = box.graph.node(node_id)
        entry = {"node": box.handle(node_id), **box._status(inst)}
        if entry.get("status") != "error":
            outputs = box._outputs(node_id, load=True)
            shown = {}
            for name, value in list(outputs.items())[:4]:
                shown[name] = box.disclosure.describe(
                    value, box._kept_comes_in(inst))
            if shown:
                entry["outputs"] = shown
        nodes.append(entry)
    out: dict = {"run": outcome, "nodes": nodes}
    return out


# reads that return the same thing until something changes
_LINK = re.compile(r"(\[[^\]\n]*\])\(\s*(<[^>\n]*>|[^)\s]+)\s*\)")
_HANDLE = re.compile(r"p\d+")
# the other marks a Disclosure leaves: a hidden column's name, and typed text
# and code at Nothing from my data
_MARKS = re.compile(r"<column>|<text, \d+ characters?>|<code of the user's own,")


def _ships_with_flograph(type_id: str) -> bool:
    """One of flograph's own node types, not the user's or a pack's."""
    return type_id.startswith("flograph.")


def _layout_of(web) -> dict:
    """A report's web layout, in set_report_layout's words."""
    nav = {(False, False): "none", (True, False): "sidebar",
           (False, True): "topbar", (True, True): "both"}[
        (web.sidebar != "off", bool(web.topbar))]
    return {"navigation": nav, "one_at_a_time": web.paged != "off",
            "pager": bool(web.pager)}


def report_styles() -> dict:
    """Every look a report page can be given by name: the starter themes,
    then the user's saved snippets — the same list as the CSS tab's."""
    from ..ui.report.css_snippets import list_snippets, read_snippet
    from ..ui.report.html import CSS_TEMPLATES
    out = dict(sorted(CSS_TEMPLATES.items(), key=lambda i: i[0].casefold()))
    for path in list_snippets():
        out[f"Saved: {path.stem}"] = read_snippet(path)
    return out


def style_of(css: str) -> str:
    """Which style a page's CSS is: a name, a name "with changes", "none",
    or "custom CSS" for one written by hand."""
    text = (css or "").strip()
    if not text:
        return "none"
    for name, theme in report_styles().items():
        theme = theme.strip()
        if theme and text == theme:
            return name
        if theme and text.startswith(theme):
            return f"{name} with changes"
    return "custom CSS"


# tools whose Action's node_ids are nodes the change altered (connect is
# special: only the node it feeds, not the one it reads from)
_CHANGES_A_NODE = {"set_params", "rename_node", "disconnect",
                   "write_node_code"}

_REPEAT_FREE = {"describe_flow", "get_node", "get_output", "get_node_type",
                "find_node_types", "get_rows", "get_page", "get_node_code"}
_WRITES = {"add_node", "connect", "disconnect", "set_params", "rename_node",
           "delete_nodes", "add_page", "add_tiles", "remove_tiles",
           "write_report", "rename_page", "delete_page", "set_report_style",
           "write_report_css", "set_report_layout", "write_node_code"}


class _ToolError(Exception):
    """A mistake the model can fix; the message says how."""


_FENCED = re.compile(r"^\s*```[\w+-]*[ \t]*\n(.*?)\n?```\s*$", re.DOTALL)


def _unfenced(code: str) -> str:
    """A script the model wrapped in a markdown fence anyway, unwrapped."""
    match = _FENCED.match(code)
    return match.group(1) if match else code


_STOP_WORDS = {"a", "an", "the", "of", "to", "for", "and", "or", "in", "on",
               "by", "with", "from", "node", "nodes", "make", "show", "me"}


def catalogue(registry, scrub=lambda text: text) -> str:
    """Every node type, one line per category: 'Label=type_id; …'. The labels
    of nodes that are not flograph's own go through `scrub`.

    Small enough to send with every request (~1,100 tokens for the built-in
    library), and it is what lets a model know a capability exists without
    having to guess the words to search for it."""
    groups: dict[str, list[str]] = {}
    for spec in registry.all():
        if spec.broken:
            continue
        type_id = spec.type_id.removeprefix("flograph.")
        label = spec.label if _ships_with_flograph(spec.type_id) \
            else scrub(spec.label)
        groups.setdefault(spec.category or "Other", []).append(
            f"{label}={type_id}")
    return "\n".join(f"{category}: " + "; ".join(sorted(entries))
                     for category, entries in sorted(groups.items()))


def search_types(registry, query: str, limit: int = 12) -> list[dict]:
    """Node types for what a model *says* it wants, which can be a sentence.
    What the palette finds counts most: it knows that "vlookup" is Join. But a
    model needs more than that: for "bar chart" it has to be told that Show
    Plotly wants kind = bar. So every word is also looked for in the label, the
    type id, the category, the documentation and the settings' choices, and a
    choice that matches is returned as the setting to use."""
    words = [w for w in "".join(c if c.isalnum() else " "
                                for c in query.lower()).split()
             if w not in _STOP_WORDS]
    if not words:
        return []
    # A model doesn't mistype, so what is only a slip away isn't what it meant.
    found = {match.spec.type_id: max((8 if match.how == NEAR else 10) - place, 0)
             for place, match in enumerate(registry.find(query))
             if match.how != FAR}
    # In a sentence each word has a node that most people mean by it: none is
    # called just "chart", and Show Plotly is the usual one.
    for word in words[:12]:
        matches = registry.find(word)
        usual = next((m for m in matches if m.how == WORD), None)
        if usual is not None:
            weight = 8
        elif matches and matches[0].how == NAME_BEGINS:
            usual, weight = matches[0], 4       # "filter" is Filter Rows
        else:
            continue
        type_id = usual.spec.type_id
        found[type_id] = found.get(type_id, 0) + weight
    scored = []
    for spec in registry.all():
        if spec.broken:
            continue
        label, doc = spec.label.lower(), (spec.doc or "").lower()
        score, settings = found.get(spec.type_id, 0.0), {}
        for word in words:
            hit = 0.0
            if word in label.split():
                hit += 5
            elif word in label:
                hit += 3
            if word in spec.type_id.lower():
                hit += 1
            if word in spec.category.lower():
                hit += 1
            # a choice naming the word: one per word, the first such setting
            # (Show Plotly has four "group" modes; that is not four matches)
            for param in spec.params:
                match = next((o for o in param.options
                              if str(o).lower() == word), None)
                if match is not None:
                    settings.setdefault(param.name, match)
                    hit += 4
                    break
            count = doc.count(word)
            hit += 1 if count else 0
            hit += 1 if count >= 3 else 0
            score += hit
        # all the words is worth more than one word many times over
        if all(w in label or w in doc for w in words):
            score += 2
        if score:
            # a general node beats a special-purpose one with a longer name
            scored.append((score - len(label) * 0.15, spec, settings))
    scored.sort(key=lambda item: (-item[0], item[1].label))
    out = []
    for _score, spec, settings in scored[:limit]:
        entry = {"type_id": spec.type_id, "label": spec.label,
                 "category": spec.category}
        if spec.doc:
            entry["about"] = _first_line(spec.doc)
        if settings:
            entry["set"] = settings
        out.append(entry)
    return out


def _first_line(doc: str) -> str:
    for line in (doc or "").strip().splitlines():
        if line.strip():
            return line.strip()[:160]
    return ""


def _coerce(pspec, value, choices):
    """A model's value as the param's type, or a _ToolError saying why not.
    `choices` are the param's own, as the model may see them."""
    ptype = pspec.type
    try:
        if ptype == "int" and not isinstance(value, bool):
            return int(value)
        if ptype == "float" and not isinstance(value, bool):
            return float(value)
    except (TypeError, ValueError):
        raise _ToolError(f"{pspec.name!r} wants a {ptype}, not {value!r}") from None
    if ptype == "bool":
        if isinstance(value, str):
            return value.strip().lower() in ("true", "yes", "1", "on")
        return bool(value)
    if ptype == "choice" and pspec.options and value not in pspec.options:
        raise _ToolError(f"{pspec.name!r} must be one of {choices}, "
                         f"not {value!r}")
    if ptype == "columns" and isinstance(value, list):
        return ", ".join(str(v) for v in value) if pspec.multi else \
            (str(value[0]) if value else "")
    return value
