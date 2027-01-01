"""The `flograph` command — a small subcommand dispatcher.

    flograph                             open the GUI
    flograph path/to/flow.flograph       open the GUI with that project loaded
    flograph open path/to/flow.flograph  the same, and says so if it can't
    flograph open flow.flograph --app    ... showing only its pages
    flograph open flow.flograph --edit   ... for changing how it is made
    flograph run flow.flograph           run the flow to completion, no GUI
    flograph run flow.flograph --var region=North   ... with a Variables override
    flograph run flow.flograph --unattended   ... with nobody there: keeps a
                                         log, and a note beside a late report
    flograph check flow.flograph         what an update changes (see check_cli)
    flograph pack list|install|link|...  manage node packs (see pack_cli)
    flograph --version

`run` is the headless path (see `flograph.engine.headless`): it loads the
file, applies any `--var name=value` overrides, runs the whole graph on a
`QCoreApplication` — no widgets, no display — and exits non-zero if a node
failed. A flow that saves a report is drawn with Qt's widgets and the
machine's fonts, and still shows nothing. Run Flow uses internal output-capture flags to return a value from a
named Flow Output node. It still needs PySide6 installed, because the engine
uses Qt signals and an event loop; it does not need a screen.

`run --unattended [--timeout 2h]` is the same with a second, small process
beside it that sees to the end of the run (see `flograph.unattended`).
`--timeout` alone asks for it too.

`open` takes a .flograph or a .flowf, in small letters or capitals. A file
that isn't there, or that is no flow, is told in the window.

Anything that is not a recognised subcommand or flag opens the GUI, so
`flograph` and `flograph some.flograph` behave exactly as before.
"""
from __future__ import annotations

import os
import sys


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("flograph")
    except PackageNotFoundError:  # a source tree with no install
        return "unknown"


def _schedule_in(args: list[str]) -> str:
    """The file after --schedule, or ""."""
    for arg, after in zip(args, [*args[1:], ""]):
        name, given, value = arg.partition("=")
        if name == "--schedule":
            return value if given else after
    return ""


def _find_what_lies_here(args: list[str]) -> None:
    """The folder flograph is started in comes last on Python's path (see
    `allowed.find_here`). Not where a flow lies that is to be opened: nobody
    may have said yes to it yet, and its own folder comes there once it is
    open."""
    from flograph import allowed
    command, *names = args or [""]
    if command == "open":
        names = [name for name in names if name not in ("--app", "--edit")]
    else:
        names = [name for name in args
                 if name.lower().endswith((".flograph", ".flowf"))]
    allowed.find_here(but=[] if command == "run" else [
        os.path.dirname(os.path.abspath(name)) for name in names])


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] != ["run"]:         # there it may fail, and somebody is told
        _find_what_lies_here(args)
    # A crash inside Qt — an abort, a segfault — leaves nothing behind but an
    # exit code, and a coredump too truncated to walk. faulthandler catches
    # those signals and prints the Python stack of every thread to stderr on
    # the way down, which is the difference between a repro hunt and a line
    # number. Only on the CLI path, so imports and tests are untouched.
    # Guarded: it writes to stderr's file descriptor, and a captured stderr
    # (pytest, a pipe a caller has replaced) has none — a diagnostic must
    # never be the reason the program won't start. Under pythonw.exe, which
    # is what every Windows shortcut launches, there is no stderr at all and
    # enable() raises RuntimeError; uncaught, the app died before its first
    # window with nowhere to say why.
    import faulthandler
    try:
        faulthandler.enable()
    except (ValueError, OSError, RuntimeError):
        pass

    if args and args[0] == "run":
        try:
            _find_what_lies_here(args)
            from flograph import unattended
            if unattended.is_asked_for(args[1:]):
                return unattended.main(args[1:])
        except Exception:
            schedule = _schedule_in(args)
            if not schedule:
                raise
            from flograph.notifications import could_not_start
            return could_not_start(schedule)
        from flograph.engine.headless import main as headless_main
        return headless_main(args[1:])

    if args and args[0] == "check":
        from flograph.check_cli import main as check_main
        return check_main(args[1:])

    if args and args[0] == "pack":
        from flograph.pack_cli import main as pack_main
        return pack_main(args[1:])

    if args and args[0] in ("-V", "--version"):
        print(f"flograph {_version()}")
        return 0

    if args and args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0

    named = [arg for arg in args[1:] if arg not in ("--app", "--edit")]
    if args and args[0] == "open" and (len(named) != 1
                                       or named[0][:1] == "-"):
        helped = named in (["-h"], ["--help"])
        print("Usage: flograph open FILE [--app | --edit]",
              file=sys.stdout if helped else sys.stderr)
        return 0 if helped else 2

    # Not a subcommand — open the GUI. app.main() reads the real sys.argv
    # itself (Qt wants argv[0] to be the program name), so hand it nothing.
    # It finds the file in there as well: `opening.asked_for`.
    from flograph.app import main as gui_main
    return gui_main()


if __name__ == "__main__":
    raise SystemExit(main())
