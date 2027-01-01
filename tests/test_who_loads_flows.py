"""To load a flow is to run code of it. So whatever loads one, or runs the
script of a step, or takes in saved results, is listed here with the reason why
nobody has to be asked there (ui/ask_first.py). Something new fails until
somebody has decided."""
import ast
from pathlib import Path

import flograph

SOURCE = Path(flograph.__file__).parent

LOADERS = {
    "serialization.load": "serialization.load",
    "serialization.salvage": "serialization.salvage",
    "graph_from_dict": "graph_from_dict", "_graph_from_text": "graph_from_dict",
    "register_cache": "register_cache", "parse_spec": "parse_spec",
}

ASKED = "after the question in the window: _open_file is reached by open_path"
THE_USERS = "the user's own, from their folder or typed here"
KNOWN = {
    "check_cli.py": {},
    "core/graph.py": {"parse_spec": "code that was typed or proposed here"},
    "core/registry.py": {
        "parse_spec": f"flograph's own steps, a pack's, and {THE_USERS}"},
    "core/serialization.py": {
        "graph_from_dict": "the loaders themselves",
        "parse_spec": "the loaders themselves"},
    "core/user_nodes.py": {"parse_spec": THE_USERS},
    "engine/check.py": {
        "serialization.load": "check_cli refuses a flow that isn't known; the "
                              "window's own check is of the flow that is open"},
    "engine/headless.py": {
        "serialization.load": "flograph run: to name the file is the yes",
        "register_cache": "the same"},
    "engine/take_over.py": {
        "register_cache": "the results in the file of the flow that is open, "
                          "which somebody else has saved since: a yes is for "
                          "a file where it lies, whoever saves it there "
                          "(allowed.PLACE)"},
    "flo/tools.py": {"parse_spec": "code that was proposed and applied here"},
    "ui/editor/code_popout.py": {"parse_spec": THE_USERS},
    "ui/editor/editor_dock.py": {"parse_spec": THE_USERS},
    "ui/mainwindow.py": {
        "serialization.load": f"{ASKED}, and an example of flograph's or of "
                              f"an installed pack",
        "serialization.salvage": ASKED, "register_cache": ASKED,
        "parse_spec": "a component of the user's own folder, and what is "
                      "pasted, which is not asked about yet (may_paste)"},
    "ui/recovery.py": {
        "graph_from_dict": "the copy flograph made of a flow that was open"},
    "ui/schedule_dialog.py": {
        "serialization.load": "a flow with a schedule, made for it while it "
                              "was open here, and run by that anyway"},
}


def _name(call: ast.Call) -> str:
    called = call.func
    if isinstance(called, ast.Attribute):
        owner = called.value
        owner = owner.id if isinstance(owner, ast.Name) else ""
        return LOADERS.get(f"{owner}.{called.attr}",
                           LOADERS.get(called.attr, ""))
    return LOADERS.get(called.id, "") if isinstance(called, ast.Name) else ""


def _imported(tree) -> dict[str, str]:
    """`from flograph.core.serialization import load as x` hides the name."""
    return {(alias.asname or alias.name): f"serialization.{alias.name}"
            for each in ast.walk(tree) if isinstance(each, ast.ImportFrom)
            and (each.module or "").endswith("serialization")
            for alias in each.names if alias.name in ("load", "salvage")}


def test_everybody_who_loads_a_flow_is_known():
    found = {}
    for path in SOURCE.rglob("*.py"):
        name = path.relative_to(SOURCE).as_posix()
        if name.startswith("nodes/"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        other = _imported(tree)
        calls = {_name(each) or other.get(getattr(each.func, "id", ""), "")
                 for each in ast.walk(tree) if isinstance(each, ast.Call)}
        if calls := calls - {""}:
            found[name] = calls
    assert found == {name: set(why) for name, why in KNOWN.items() if why}
